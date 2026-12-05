"""后台扫描已完成的画师待审产物，补报时不占用推理进程。"""
import json
import hashlib
import threading
import time
from pathlib import Path

from ...center_runtime.artifacts import directory
from .artist_review import automatic, can_auto, execute


class ArtistBacklog:
    SCAN_INTERVAL = 30.0
    RECOVERY_RETRY_SECONDS = 180.0

    def __init__(self, center):
        self.center = center
        self._lock = threading.Lock()
        self._running = False
        self._active_lease = None
        self._next_scan = 0.0
        self._recovery_retry_at = {}

    def processing(self, lease_id):
        with self._lock:
            return self._active_lease == lease_id

    def schedule(self, session):
        """在托管轮询中轻量预约一次后台扫描。"""
        center = self.center
        if (not center.runtime.active or center.runtime.session is not session
                or session.closed or not can_auto(session)):
            return False
        cfg = center.config()
        if not cfg.get('auto_upload'):
            return False
        now = time.monotonic()
        with self._lock:
            if self._running or now < self._next_scan:
                return False
            self._running = True
            self._next_scan = now + self.SCAN_INTERVAL
        threading.Thread(target=self._run_cycle, args=(session,),
                         name='center-artist-backlog', daemon=True).start()
        return True

    @staticmethod
    def _current_lease(root):
        try:
            current = json.loads((root / '.fox-current.json').read_text(encoding='utf-8'))
            return current.get('lease_id') if isinstance(current, dict) else None
        except (OSError, ValueError, TypeError):
            return None

    def _candidates(self, root, cfg, current_lease):
        from .artist_review import pending

        source_root = root / 'sources'
        try:
            root_real = root.resolve()
            source_real = source_root.resolve()
            if not source_real.is_relative_to(root_real):
                return []
            records = source_root.glob('*/.fox-delivery.json')
        except OSError:
            return []
        found = []
        now = time.time()
        for path in records:
            try:
                output = path.parent.resolve()
                output.relative_to(source_real)
                record = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError, TypeError):
                continue
            if (not isinstance(record, dict) or not isinstance(record.get('report'), dict)
                    or record.get('lease_id') == current_lease
                    or not pending(record) or not automatic(cfg, record)):
                continue
            report = record.get('report') or {}
            if ((report.get('artist_review_queue') or {}).get('status') == 'pending'
                    or report.get('backlog_exhausted')
                    or report.get('backlog_retry_at', 0) > now):
                continue
            try:
                updated = float(record.get('updated_at') or path.stat().st_mtime)
            except (OSError, TypeError, ValueError):
                updated = 0
            found.append((updated, output, record))
        return sorted(found, key=lambda row: (row[0], row[2]['lease_id']))

    @staticmethod
    def _recovery_records(root, current_lease, progress):
        """Find local failed deliveries that still have their exact source archive."""
        source_root = root / 'sources'
        try:
            source_real = source_root.resolve()
            root_real = root.resolve()
            if not source_real.is_relative_to(root_real):
                return []
            records = source_root.glob('*/.fox-delivery.json')
        except OSError:
            return []
        current_repo = progress.get('repo') if isinstance(progress, dict) else None
        current_package = progress.get('package') if isinstance(progress, dict) else None
        eligible = {'processing', 'retrying', 'rejected', 'conflict', 'auth_failed',
                    'incomplete', 'artist_review'}
        found = []
        for path in records:
            try:
                output = path.parent.resolve()
                output.relative_to(source_real)
                saved = json.loads(path.read_text(encoding='utf-8'))
                if (not isinstance(saved, dict) or saved.get('status') not in eligible
                        or saved.get('lease_id') == current_lease):
                    continue
                repo, package = saved.get('repo'), saved.get('package')
                if not isinstance(repo, str) or not repo or not isinstance(package, str) or not package:
                    continue
                if (repo, package) == (current_repo, current_package):
                    continue
                report = saved.get('report') or {}
                if not isinstance(report, dict) or not isinstance(saved.get('lease_id'), str):
                    continue
                if (report.get('artist_review_queue') or {}).get('status') == 'pending':
                    continue
                source = (output / package).resolve()
                source.relative_to(output)
                if (not source.is_file()
                        or not str(source).lower().endswith(('.tar', '.tar.gz', '.tgz', '.zip'))):
                    continue
                updated = float(saved.get('updated_at') or path.stat().st_mtime)
            except (OSError, ValueError, TypeError):
                continue
            key = hashlib.sha256((repo + '\n' + package).encode()).hexdigest()
            found.append((updated, output, source, key, saved))
        return sorted(found, key=lambda row: (row[0], row[4]['lease_id']))

    def _run_cycle(self, session):
        center = self.center
        processed = False
        recovery_proxy = None
        try:
            if not center.runtime.active or center.runtime.session is not session or session.closed:
                return
            cfg = center.config()
            if not cfg.get('auto_upload'):
                return
            root = Path(cfg['out_dir']).expanduser()
            live = center.progress() if center.running else {}
            current_lease = (live or {}).get('lease_id') or self._current_lease(root)
            artist_candidates = (self._candidates(root, cfg, current_lease)
                                 if cfg.get('artist_conflict_policy') == 'force' else [])
            recovery_candidates = self._recovery_records(root, current_lease, live or {})
            if (not artist_candidates and not recovery_candidates
                    or center.history.running or center.history.background_running):
                return
            board = center._board_fetch()
            if not board.get('ok'):
                return
            active = {row.get('lease_id'): row for row in board.get('leases', [])
                      if isinstance(row, dict) and row.get('kind') == 'active'}
            active_packages = {(row.get('repo'), row.get('package')) for row in board.get('leases', [])
                               if isinstance(row, dict) and row.get('kind') in ('active', 'prelock')}
            live = center.progress() if center.running else {}
            current_lease = (live or {}).get('lease_id') or self._current_lease(root)
            for _, output, saved in artist_candidates:
                if (center.history.running or center.history.background_running
                        or saved['lease_id'] == current_lease
                        or not can_auto(session)):
                    return
                lease = active.get(saved['lease_id'])
                if (not lease or lease.get('repo') != saved.get('repo')
                        or lease.get('package') != saved.get('package')):
                    continue
                if not lease.get('assigned_parts'):
                    continue
                # Match the server lease to the canonical hash directory before touching files.
                expected = directory(root, lease).resolve()
                if output != expected:
                    continue
                latest = self._read_record(output)
                if (not latest or latest.get('lease_id') != saved['lease_id']
                        or not pending(latest) or not automatic(cfg, latest)):
                    continue
                if ((latest.get('report') or {}).get('artist_review_queue') or {}).get('status') == 'pending':
                    continue
                with center.runtime.lock:
                    if (not center.runtime.active or center.runtime.session is not session
                            or session.closed or center.history.running or center.history.cancel.is_set()):
                        return
                    with self._lock:
                        if self._active_lease is not None:
                            return
                        self._active_lease = saved['lease_id']
                try:
                    center._push(f"[center]后台画师回传：开始处理 {saved['package']}，不会占用推理进程")
                    execute(center, 'force', latest, None, session, auto=True, background=True)
                    processed = True
                finally:
                    with self._lock:
                        self._active_lease = None
                return

            from .history_submit import BackgroundHistory, execute as submit_history
            inventory = center.history.inventory
            bindings = {row['id']: row for row in inventory.bindings()}
            identity = session.identity
            now = time.monotonic()
            for _, output, source, candidate_id, saved in recovery_candidates:
                if (center.history.running or center.history.background_running
                        or saved['lease_id'] == current_lease or not can_auto(session)):
                    return
                if ((saved.get('repo'), saved.get('package')) in active_packages
                        or now < self._recovery_retry_at.get(candidate_id, 0.0)):
                    continue
                existing = bindings.get(candidate_id)
                if existing:
                    if (Path(existing['out_dir']).resolve() != output
                            or Path(existing['source']).resolve() != source):
                        continue
                else:
                    inventory.bind(saved['repo'], saved['package'], source, output, automatic=True)
                    bindings[candidate_id] = inventory.local(candidate_id)
                local = next((row for row in inventory.scan() if row['id'] == candidate_id), None)
                if not local or local['status'] != 'ready':
                    continue
                try:
                    from ...fox_worker import api
                    api(identity, '/api/v1/history/inventory', {
                        'session_id': session.id,
                        'item': {k: local[k] for k in ('id', 'repo', 'package', 'fingerprint')}
                                | {'status': 'ready'},
                    }, timeout=15, retries=1)
                    proxy = BackgroundHistory(center.history)
                    recovery_proxy = proxy
                    with center.runtime.lock, self._lock:
                        if (not center.runtime.active or center.runtime.session is not session
                                or session.closed or center.history.running
                                or center.history.background_running or not can_auto(session)):
                            return
                        self._active_lease = saved['lease_id']
                        center.history.background_running = True
                        center.history._background_proxy = proxy
                        center.history.background_status = 'checking'
                        center.history.background_message = '正在自动补报已释放租约的本地产物'
                    center._push(f"[center]后台历史补报：核对 {saved['package']}，不暂停当前打标")
                    reinject = 'force' if cfg.get('artist_conflict_policy') == 'force' else ''
                    submit_history(proxy, submit=True, reinject=reinject,
                                   candidate_id=candidate_id, background=True)
                    remote_status = center.history.comparison.get(candidate_id, (None, None))[1]
                    if center.history._background_status == 'completed' or remote_status == 'reported':
                        self._mark_recovered(inventory, output, candidate_id, saved['lease_id'])
                        processed = True
                        self._recovery_retry_at.pop(candidate_id, None)
                    else:
                        self._recovery_retry_at[candidate_id] = time.monotonic() + self.RECOVERY_RETRY_SECONDS
                    return
                except Exception as exc:
                    self._recovery_retry_at[candidate_id] = time.monotonic() + self.RECOVERY_RETRY_SECONDS
                    center._push('[center]自动历史补报暂缓：'
                                 + center.credentials.redact(str(exc)))
                    continue
        except Exception as exc:
            center._push('[center]后台画师回传扫描失败：' + center.credentials.redact(str(exc)))
        finally:
            if (recovery_proxy is not None
                    and center.history._background_proxy is recovery_proxy):
                center.history.background_running = False
                center.history.background_status = 'idle'
                center.history.background_message = ''
                center.history._background_proxy = None
            with self._lock:
                self._running = False
                self._active_lease = None
                if processed:
                    self._next_scan = 0.0

    @staticmethod
    def _read_record(output):
        try:
            record = json.loads((output / '.fox-delivery.json').read_text(encoding='utf-8'))
            return record if isinstance(record, dict) else None
        except (OSError, ValueError, TypeError):
            return None

    @staticmethod
    def _mark_recovered(inventory, output, candidate_id, lease_id):
        record = ArtistBacklog._read_record(output)
        if not record or record.get('lease_id') != lease_id:
            return
        from ...storage.atomic import write_json
        write_json(output / '.fox-delivery.json', {
            **record, 'status': 'history_recovered', 'error': '', 'updated_at': time.time(),
        })
        inventory.remove(candidate_id, automatic=True)


def schedule(center, session):
    """延迟创建单例，避免未启用托管的客户端启动扫描线程。"""
    worker = getattr(center, '_artist_backlog', None)
    if worker is None:
        with center._lock:
            worker = getattr(center, '_artist_backlog', None)
            if worker is None:
                worker = ArtistBacklog(center)
                center._artist_backlog = worker
    return worker.schedule(session)
