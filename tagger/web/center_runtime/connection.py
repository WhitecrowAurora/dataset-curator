"""连接提示按未成功通信的时长分级，不参与派工或租约判断。"""
import json
import threading
import time

import httpx


class ConnectionHealth:
    def __init__(self):
        self.lock = threading.RLock()
        self.started = time.monotonic()
        self.last_success = None
        self.error = ''
        self.problem = ''
        self.failures = 0
        self.announced = ''

    def success(self):
        with self.lock:
            recovered = bool(self.announced)
            self.last_success = time.monotonic()
            self.error = self.problem = self.announced = ''
            self.failures = 0
            return recovered

    def failure(self, exc, redact=str):
        code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        transient = (code in (408, 425, 429) or code is not None and code >= 500
                     or isinstance(exc, (httpx.TransportError, json.JSONDecodeError)))
        with self.lock:
            self.error = redact(str(exc) or type(exc).__name__)
            self.problem = 'network' if transient else 'error'
            self.failures += 1

    def unsupported(self, message):
        with self.lock:
            self.problem, self.error = 'unsupported', message

    def snapshot(self, *, next_poll=None, in_flight=False):
        with self.lock:
            ago = max(0, time.monotonic() - (self.last_success if self.last_success is not None else self.started))
            if self.problem in ('error', 'unsupported'):
                status = self.problem
            elif ago >= 300:
                status = 'unavailable'
            elif ago >= 60:
                status = 'retrying'
            elif self.problem:
                status = 'delayed'
            else:
                status = 'online' if self.last_success is not None else 'connecting'
            label = {'online': '已连接中心', 'connecting': '正在连接中心', 'delayed': '同步稍有延迟',
                     'retrying': '正在重连', 'unavailable': '长时间未连接中心',
                     'error': '连接或同步需要处理', 'unsupported': '等待服务端升级'}[status]
            return dict(status=status, label=label,
                        tone='success' if status == 'online' else 'danger' if status == 'error' else
                             'warning' if status in ('retrying', 'unavailable', 'unsupported') else 'neutral',
                        last_success_ago=round(ago, 1) if self.last_success is not None else None,
                        waiting_seconds=round(ago, 1), failures=self.failures, error=self.error,
                        next_in=max(0, round(next_poll - time.time())) if next_poll is not None else None,
                        in_flight=in_flight)

    def notice(self):
        with self.lock:
            state = self.snapshot()
            status = state['status']
            if status not in ('retrying', 'unavailable', 'error', 'unsupported') or status == self.announced:
                return ''
            self.announced = status
            if status in ('error', 'unsupported'):
                return state['label'] + '：' + self.error
            detail = ' '.join(self.error.split())
            if detail:
                return f"{state['label']}（{detail[:240]}），正在自动重试；指令结果已保留"
            return state['label'] + '，正在自动重试；指令结果已保留'
