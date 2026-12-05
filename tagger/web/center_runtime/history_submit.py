"""一个按钮顺序核对已有产物；只创建核验会话，不启动打标。"""
from contextlib import contextmanager, nullcontext
import threading
from pathlib import Path

from .managed import ManagedSession


class BackgroundHistory:
    """共享正式历史清单，但不占用前台打标状态。"""
    background = True

    def __init__(self, history):
        self.owner = history
        self.center = history.center
        self.inventory = history.inventory
        self.cancel = threading.Event()
        self.running = True

    @property
    def comparison(self):
        return self.owner.comparison

    @comparison.setter
    def comparison(self, value):
        self.owner.comparison = value

    def snapshot(self):
        return self.owner.snapshot()

    def report(self, *args, **kwargs):
        return self.owner.report(*args, **kwargs)

    def phase(self, status, message):
        self.owner._background_status = status
        self.owner._background_message = message
        if message:
            self.center._push('[history]后台核验：' + message)


def _has_local_conflicts(item):
    from ...verification.history import reconcile
    from ...verification.local import rows
    from ...verification.source import source_ids

    expected = source_ids(item['source'])
    _, report = reconcile(expected, rows([Path(path) for path in item['files']], expected))
    return bool(report.get('conflicts'))


@contextmanager
def _keep_connected(session, state, inventory, cancel):
    finished = threading.Event()
    session_id = session.id

    def heartbeat():
        while not finished.wait(60):
            if cancel.is_set() or session.closed:
                return
            try:
                session.poll(state, {}, inventory=inventory)
            except Exception as exc:
                session.failed(exc)
            if session.id != session_id:
                cancel.set()
                return

    thread = threading.Thread(target=heartbeat, daemon=True, name="history-heartbeat")
    thread.start()
    try:
        yield
    finally:
        finished.set()
        thread.join()


def execute(history, *, submit, reinject='', candidate_id='', background=False):
    from ...fox_worker import api
    from .history_check import execute as check
    from .history_discovery import discover
    center = history.center
    session = None
    owned = False
    state = {'running': bool(center.running),
             'progress': center.progress() if center.running else {},
             'history_running': not background, 'history_only': True, 'status': 'checking'}
    errors = []
    try:
        history.phase('discovering', '自动识别本地历史产物')
        history.comparison = {}
        if not background:
            discover(history.inventory)
        if history.cancel.is_set():
            history.phase('idle', '历史核对已停止，已完成结果保留')
            return
        from .history_comparison import compare
        if not reinject or background:
            history.phase('checking', '正在对照本设备在服务器上的上报记录')
            compare(history, candidate_id=candidate_id if background else '')
        if not submit:
            history.phase('idle', '本地产物与服务器对账完成')
            return
        items = [r for r in history.snapshot()['items'] if r['local_status'] == 'ready'
                 and (not candidate_id or r['id']==candidate_id)
                 and (r['remote_status'] in ('unreported', 'uploaded') if background
                      else reinject or r['remote_status'] in ('unreported', 'uploaded'))]
        if not items:
            history.phase('idle', '没有新增待上报产物；来源不明的结果可在下方补充关联')
            return
        session = center.runtime.session
        owned = session is None or session.closed
        if owned:
            session = ManagedSession(center, history_only=True)
        poll_session = not background or owned
        if poll_session:
            session.poll(state, {}, inventory=[])
        for index, item in enumerate(items, 1):
            if history.cancel.is_set() or session.closed:
                break
            task = None
            try:
                history.phase('checking', f'核对并上报 {index}/{len(items)}：{item["package"]}')
                inventory = [{k: item[k] for k in ('id','repo','package','fingerprint')}
                             | {'status': item['local_status']}]
                if poll_session:
                    session.poll(state, {}, inventory=inventory)
                selected_reinject = reinject
                if not selected_reinject and _has_local_conflicts(item):
                    selected_reinject = 'force'
                    history.phase('checking', f"{item['package']} 存在重复正文冲突，先按中心画师总表强制修正画师字段")
                try:
                    result = api(session.identity, '/api/v1/history/begin',
                                 {'session_id': session.id, 'candidate_id': item['id'],
                                  'reinject': selected_reinject},
                                 timeout=120 if selected_reinject else 20, retries=0)
                except Exception as exc:
                    from ...fox_worker import ApiError
                    if (reinject or selected_reinject != 'force' or not isinstance(exc, ApiError)
                            or exc.code not in (400, 422) or '画师表' not in exc.msg):
                        raise
                    selected_reinject = ''
                    result = api(session.identity, '/api/v1/history/begin',
                                 {'session_id': session.id, 'candidate_id': item['id'], 'reinject': ''},
                                 timeout=20, retries=0)
                task = result['task']
                # 托管中的会话由 Controller 轮询；独立核对在长时间扫描或上传时自行报活。
                with _keep_connected(session, state, inventory, history.cancel) if owned else nullcontext():
                    check(history, {'config': task}, session, history.cancel)
            except Exception as exc:
                message = center.credentials.redact(str(exc))
                current = next((r for r in history.inventory.scan() if r['id']==item['id']), item)
                history.report(item['id'], {**getattr(exc,'report',{}), 'error': message}, 'failed', current['fingerprint'])
                errors.append(item['package'] + '：' + message)
                if task:
                    try:
                        api(session.identity, '/api/v1/history/cancel',
                            {'session_id': session.id, 'check_id': task['check_id']}, timeout=10, retries=1)
                    except Exception:
                        pass
        if history.cancel.is_set() or session.closed:
            history.phase('idle', '历史核对已停止，已完成结果保留')
            return
        if poll_session:
            session.poll(state, {}, inventory=[])
        compare(history, candidate_id=candidate_id if background else '')
        history.phase('failed' if errors else 'completed',
                      '；'.join(errors) if errors else '核对并上报完成，缺项分片已保留成功结果并等待续做')
    except Exception as exc:
        history.phase('failed', center.credentials.redact(str(exc)))
    finally:
        if owned and session:
            try:
                with session.lock:
                    session.closed = True
                    session._persist()
                session.poll(state, {}, released=True, inventory=[])
            except Exception:
                pass
        history.running = False
