"""当前租约的画师处理、补报和继续；复用交付及推理启动流程。"""
import json
import threading
import time

from ...center_runtime.delivery_state import snapshot, save, update_current


def pending(current):
    if not current or current['status'] not in ('artist_review', 'rejected'):
        return False
    return bool(current.get('report', {}).get('artist_reinject', {}).get('review_count'))


def automatic(cfg, current):
    if not current or cfg.get('artist_conflict_policy') != 'force' or not cfg.get('auto_upload'):
        return False
    report = current['report']
    if (report.get('artist_review_queue') or {}).get('status') == 'pending':
        return False
    if report.get('auto_force_failed') and not (
            cfg.get('ignore_artist_conflicts_and_continue') and pending(current)):
        return False
    if current['status'] != 'incomplete':
        return pending(current) or current['status'] == 'artist_review' and bool(report.get('registration'))
    if report.get('partial_registered') or report.get('artist_reinject', {}).get('policy') != 'force':
        return False
    from ...center_delivery import partially_labeled
    # 旧补报记录没有获派分项。先找有失败的分项，登记前再按实际租约验收。
    assigned = current.get('assigned_parts') or [p for p, c in report.get('parts', {}).items() if c.get('failed')]
    return partially_labeled(report, assigned)


def retry_automatic(center):
    """显式恢复接单时重试自动注入；保留用户的暂停/忽略策略。"""
    cfg = center.config()
    current = snapshot(cfg['out_dir'])
    if not current or not current['report'].get('auto_force_failed'):
        return
    report = {k: v for k, v in current['report'].items()
              if k not in ('auto_force_failed', 'auto_attempts', 'auto_retry_at')}
    if automatic(cfg, {**current, 'report': report}):
        update_current(cfg['out_dir'], current['lease_id'], error='', report=report)


def notice(center):
    cfg = center.config()
    current = snapshot(cfg['out_dir'])
    runtime = center.runtime
    if pending(current):
        review = current['report']['artist_reinject']
        server_queued = (current['report'].get('artist_review_queue') or {}).get('status') == 'pending'
        handling = (runtime.active and automatic(cfg, current) and runtime.session
                    and runtime.session.status in ('online', 'connecting', 'retrying')
                    and can_auto(runtime.session))
        return {'lease_id': current['lease_id'], 'package': current['package'], 'review': review,
                'available': not (server_queued or handling or runtime.working or runtime.pending or runtime.probing
                                  or getattr(center, 'leases', None) and center.leases.running
                                  or getattr(center, 'offline', None) and center.offline.running),
                'message': ('已上传到服务器画师待处理队列，请在调度面板或 MCP 中处理'
                            if server_queued else current.get('error') or center.history.message)}

    from ...storage.atomic import read_json
    saved = read_json(center.dir / 'artist-conflict-notice.json') or {}
    if not saved.get('lease_id') or not saved.get('review'):
        return None
    return {'lease_id': saved['lease_id'], 'package': saved['package'], 'review': saved['review'],
            'available': False, 'automatic_ignored': True,
            'message': '该分片已保留冲突原文并继续派工，请稍后手动核对。'}


def can_auto(session):
    policy = session.automation
    return policy.get('desired') != 'paused' or policy.get('pause_reason') == 'failure'


def try_automatic(center, session, current):
    runtime = center.runtime
    with runtime.lock:
        if (not runtime.active or runtime.session is not session or session.closed or not can_auto(session)
                or runtime.working or runtime.pending or runtime.probing or center.leases.running or center.offline.running):
            return False
        cfg = center.config()
        latest = snapshot(cfg['out_dir'])
        if not automatic(cfg, latest) or latest['lease_id'] != current['lease_id']:
            return False
        if latest['report'].get('auto_retry_at', 0) <= time.time():
            start(center, 'force', latest['lease_id'], session=session, auto=True)
        return True


def start(center, policy, lease_id, command=None, session=None, *, auto=False):
    if policy not in ('ignore', 'force') or not isinstance(lease_id, str) or not lease_id:
        raise ValueError('请选择仅记录继续或按表强制注入')
    runtime, history = center.runtime, center.history
    with runtime.lock:
        if runtime.working or runtime.pending or runtime.probing or center.leases.running or center.offline.running:
            raise ValueError('请等待当前执行或调整结束')
        backlog = getattr(center, '_artist_backlog', None)
        if backlog and backlog.processing(lease_id):
            raise ValueError('该分片正在后台扫描处理，请稍后刷新结果')
        current = snapshot(center.config()['out_dir'])
        if (not current or current['lease_id'] != lease_id
                or not (pending(current) or auto and automatic(center.config(), current))):
            raise ValueError('当前分片画师核对记录已变化，请刷新后重试')
        history.running = True
        history.cancel = threading.Event()
        history.thread = threading.Thread(target=execute, args=(center, policy, current, command, session, auto),
                                          name='center-artist-review', daemon=True)
        history.thread.start()
    return {'accepted': True}


class _BackgroundHistory:
    """把补报过程写入常规日志，不覆盖前台任务的历史状态。"""
    def __init__(self, center):
        self.cancel = threading.Event()
        self.running = False
        self.center = center

    def phase(self, status, message=''):
        if message and status in ('checking', 'completed', 'failed'):
            self.center._push('[center]后台画师回传：' + message)


def execute(center, policy, current, command, session, auto=False, *, background=False):
    history = _BackgroundHistory(center) if background else center.history
    runtime = center.runtime
    output = lease = None
    registered = False
    incomplete = False
    ignored_review = None
    resume_requested = False
    try:
        ids = current['report']['artist_reinject'].get('image_ids') or []
        review = current['report']['artist_reinject']
        if current['status'] == 'incomplete' or current['report'].get('registration'):
            history.phase('checking', '画师结果已补报，正在核对原租约并登记验收结果')
        else:
            history.phase('checking', ('自动按表强制注入画师' if auto else '正在处理画师冲突')
                          + f"，涉及 {review.get('image_count', len(ids))} 张图片，随后补报")
        cfg = center.config()
        from ...center_runtime.artifacts import cleanup_download, directory, inspect
        identity = json.loads(center.worker_cfg.read_text(encoding='utf-8'))
        from ...center_runtime.network import config as network_config
        identity.update(network_config(cfg))
        board = center._board_fetch()
        if not board.get('ok'):
            raise ConnectionError(board.get('reason') or '调度中心暂时无法连接')
        lease = next((r for r in board.get('leases', []) if r['lease_id'] == current['lease_id'] and r['kind'] == 'active'), None)
        if not lease and current.get('report', {}).get('registration'):
            # done 回执可能在传输途中丢失；用原租约和分项重送完全相同的登记。
            lease = dict(lease_id=current['lease_id'], repo=current['repo'], package=current['package'],
                         sha256=current['report']['registration']['sha256'])
        if not lease:
            raise ValueError('当前租约已结束或不属于本机，请使用本地已做结果核对并上报')
        output = directory(cfg['out_dir'], lease)
        if history.cancel.is_set():
            raise ValueError('画师处理已取消')
        registration = current['report'].get('registration')
        if not registration:
            source, _, expected, _, _, _ = inspect(lease, output)
        if not registration and policy == 'force' and current['status'] != 'incomplete':
            if background:
                lease_parts = lease.get('assigned_parts') or []
                if not lease_parts:
                    raise ValueError('当前租约缺少分配分项，跳过历史画师回传')
                if lease_parts != current.get('assigned_parts'):
                    raise ValueError('历史回传租约的分配分项已变化，保留原产物等待核对')
            from ...center_runtime.artist import prepare
            from ...verification.local import paths
            from .history_artist import rewrite, ReviewRequired
            prepare(identity, lease, output)
            table = json.loads((output / '.center-artist.json').read_text(encoding='utf-8'))
            assigned = lease['assigned_parts']
            annotation = lease['annotation']
            if not annotation.get('artist_table') or table['source'] != annotation['artist_table'] or table['shard'] != lease['package']:
                raise ValueError('当前租约没有匹配的画师表')
            options = {**annotation, 'artist_inject_tags': 'tag' in assigned and annotation.get('artist_inject_tags'),
                       'artist_inject': 'nl' in assigned and annotation.get('artist_inject')}
            try:
                report = rewrite(paths(output, lease['package'], isolated=True), expected, table,
                                 options, force=True, cancel=history.cancel)
                if report['review_count']:
                    raise ReviewRequired(report, force=True)
            except ReviewRequired as exc:
                if not auto or not cfg.get('ignore_artist_conflicts_and_continue'):
                    raise
                ignored_review = exc.report.get('artist_reinject')
                if not ignored_review or not ignored_review.get('review_count'):
                    raise
                policy = 'ignore'
                history.phase('checking', f"发现 {ignored_review['review_count']} 条画师前缀无法安全分离，保留原文并自动补报")
        from ...center_delivery import deliver, incomplete_detail, partially_labeled
        if not registration:
            try:
                report = deliver(identity, lease, output, source=source, artist_policy=policy, track=False)
            except Exception as exc:
                error_report = getattr(exc, 'report', None)
                center_review = error_report.get('artist_reinject') if isinstance(error_report, dict) else None
                if ('服务器已将该分片放入画师人工待处理队列' in str(exc)
                        and not (isinstance(error_report, dict) and error_report.get('artist_review_queue'))):
                    error_report = dict(error_report or {}, artist_review_queue={
                        'status': 'pending', 'lease_id': lease['lease_id']})
                    try:
                        exc.report = error_report
                    except (AttributeError, TypeError):
                        pass
                    if not isinstance(center_review, dict):
                        center_review = {'review_count': 0}
                if ((isinstance(error_report, dict) and error_report.get('artist_review_queue'))
                        or not auto or policy != 'force'
                        or not cfg.get('ignore_artist_conflicts_and_continue')
                        or not isinstance(center_review, dict) or not center_review.get('review_count')):
                    raise
                ignored_review = center_review
                policy = 'ignore'
                history.phase('checking', f"中心发现 {ignored_review['review_count']} 条画师前缀无法安全分离，保留原文并自动补报")
                report = deliver(identity, lease, output, source=source, artist_policy=policy, track=False)
            assigned = lease['assigned_parts']
            detail = incomplete_detail(report, assigned)
            partial = bool(detail and auto and partially_labeled(report, assigned))
            if detail and not partial:
                incomplete = True
                save(output, lease, 'incomplete', report=report, error=detail)
                raise ValueError(detail)
            registration = {'parts': {} if partial else {part: 'done' for part in assigned},
                            'total': len(expected), 'sha256': lease['sha256']}
            if partial:
                registration['reason'] = detail
            current['report'].update(registration=registration, accepted_report=report)
            save(output, lease, 'artist_review', report=current['report'])
        if history.cancel.is_set():
            raise ValueError('已取消继续；补报结果保留')
        from ...fox_worker import api
        reason = registration.get('reason', '')
        body = {'lease_id': lease['lease_id'], 'parts': registration['parts'],
                'progress': {'done': registration['total'], 'total': registration['total']}}
        if reason:
            body.update(reason=reason, fail_kind='incomplete', continue_partial=True)
        result = api(identity, '/api/v1/fail' if reason else '/api/v1/done', body, timeout=30, retries=2)
        accepted = {**current['report']['accepted_report'], 'artist_reviewed': {
            'policy': policy, 'automatic': auto, 'image_ids': ids,
            'automatic_ignore': bool(ignored_review)}}
        status = 'pending' if result.get('verification_pending') else 'completed'
        if reason:
            accepted['partial_registered'] = True
            status = 'incomplete'
        save(output, lease, status, error=reason, report=accepted)
        if ignored_review and report.get('artist_reinject', {}).get('review_count'):
            from ...storage.atomic import write_json
            write_json(center.dir / 'artist-conflict-notice.json', {
                'lease_id': lease['lease_id'], 'package': lease['package'],
                'review': report['artist_reinject'],
            })
        if status == 'completed':
            cleanup_download(output, lease['package'], center._push)
        registered = True
        history.phase('completed', (reason + '。已登记部分失败，等待下一片') if reason
                      else '补报完成，后续分片由中心按当前接单设置安排')
        if ignored_review:
            review = report.get('artist_reinject') or ignored_review
            ids = '、'.join(review.get('image_ids') or ignored_review.get('image_ids') or [])
            history.phase('completed', '发现画师冲突，已保留原文并继续派工，请手动核对'
                          + (f'：{ids}' if ids else ''))
            if (not background and auto and session and runtime.active and runtime.session is session
                    and can_auto(session)):
                session.request_start()
                resume_requested = True
                history.phase('completed', '冲突原文已保留并补报，正在恢复自动接单')
        if command and session:
            session.record(command, 'applied')
    except Exception as exc:
        message = center.credentials.redact(str(exc))
        if not incomplete:
            retained = {**current['report'], **(getattr(exc, 'report', None) or {})}
            if auto:
                from ...blob_client import BlobClientError
                from ...fox_worker import NetError, ApiError
                transient = (isinstance(exc, (ConnectionError, TimeoutError, NetError))
                             or isinstance(exc, BlobClientError) and not exc.permanent
                             or isinstance(exc, ApiError) and (exc.code in (408, 425, 429) or exc.code >= 500))
                if background:
                    attempts = (retained.get('backlog_attempts', 0)
                                if type(retained.get('backlog_attempts', 0)) is int else 0) + 1
                    delay = min(300, 5 * (2 ** min(attempts - 1, 6)))
                    retained.update(backlog_exhausted=not transient,
                                    backlog_attempts=attempts,
                                    backlog_retry_at=time.time() + delay)
                else:
                    attempts = retained.get('auto_attempts', 0) + 1
                    retained.update(auto_force_failed=not transient or attempts >= 3 or history.cancel.is_set(),
                                    auto_attempts=attempts, auto_retry_at=time.time() + 5 * attempts)
            if background and output is not None and lease is not None:
                save(output, lease, 'artist_review', error=message, report=retained)
            else:
                update_current(center.config()['out_dir'], current['lease_id'], error=message, report=retained)
        history.phase('failed', message)
        if command and session:
            session.record(command, 'canceled' if history.cancel.is_set() else 'failed', message)
    finally:
        with runtime.lock:
            if not background:
                history.running = False
            if (not background and registered and not history.cancel.is_set()
                    and not runtime.stopping):
                center._last_rc = 0
                if runtime.active:
                    runtime.error = ''
                    runtime.phase('managed_idle', '已补报，等待中心确认恢复接单' if resume_requested
                                  else '已补报，等待中心指令')
                elif not auto:
                    try:
                        runtime.start(request_start=False)
                    except Exception as exc:
                        history.phase('failed', '补报已完成，恢复托管失败：' + center.credentials.redact(str(exc)))


def router(center):
    from fastapi import APIRouter, HTTPException
    routes = APIRouter(prefix='/api/center/artist-review')

    @routes.post('')
    def resolve(body: dict):
        try:
            return start(center, body.get('policy'), body.get('lease_id'))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return routes
