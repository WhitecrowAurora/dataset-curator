"""只读看板缓存；失败响应与最近有效快照分别保存，绝不用于租约决策。"""
from __future__ import annotations

from copy import deepcopy
import threading
import time


class BoardCache:
    def __init__(self):
        self._lock = threading.RLock()
        self.clear()

    def clear(self):
        with self._lock:
            self._identity = None
            self._attempt = None
            self._success = None

    def get(self, identity, fetch) -> dict:
        with self._lock:
            key = identity()
            if key != self._identity:
                self.clear()
                self._identity = key
            now = time.monotonic()
            if self._attempt is None or now - self._attempt[0] >= 3.0:
                data = fetch()
                now = time.monotonic()
                # 请求期间退出或切换身份，不能把上一身份的结果写回看板。
                if key != identity():
                    self.clear()
                    return {"ok": False, "reason": "连接身份已变更，正在刷新"}
                self._attempt = (now, data)
                if data.get("ok"):
                    self._success = (now, data)
                elif not data.get("retryable"):
                    self._success = None
            data = self._attempt[1]
            stale = not data.get("ok") and self._success is not None
            sampled_at, sample = self._success if stale else self._attempt
            result = deepcopy(sample)
            age = max(0.0, now - sampled_at)
            for lease in result.get("leases") or []:
                if isinstance(lease.get("expires_in"), (int, float)):
                    lease["expires_in"] = max(0.0, lease["expires_in"] - age)
                if isinstance(lease.get("last_beat_ago"), (int, float)):
                    lease["last_beat_ago"] += age
            result.update(data if stale else {}, stale=stale, last_updated_ago=round(age, 1))
            return result
