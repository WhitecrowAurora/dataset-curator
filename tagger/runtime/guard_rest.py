"""Carry active work and a pending rest across sequential managed client processes."""
import threading
import time
import math

from ..storage.atomic import read_json, write_json


class ManagedRest:
    def __init__(self, path, session):
        self.path, self.session = path, session
        saved = read_json(path) or {}
        if not isinstance(saved, dict) or saved.get("session") != session:
            saved = {}
        try:
            elapsed = float(saved.get("elapsed", 0.))
            until = float(saved.get("until", 0.))
            if not math.isfinite(elapsed) or not math.isfinite(until) or elapsed < 0 or until < 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            elapsed = until = 0.
        self.elapsed, self.until = elapsed, until
        self.last = time.time()
        self.closed = False
        self.write_failed = False
        self.lock = threading.Lock()

    def update(self, now, policy, *, closing=False):
        with self.lock:
            if not self.closed:
                self.elapsed += max(0., now - max(self.last, self.until))
                self.last = now
                if self.elapsed >= policy.continuous_minutes * 60 and now >= self.until:
                    self.elapsed = 0.
                    self.until = now + policy.rest_minutes * 60
                self.closed = closing
                try:
                    write_json(self.path, dict(session=self.session, elapsed=self.elapsed, until=self.until))
                    self.write_failed = False
                except OSError as exc:
                    if not self.write_failed:
                        print(f"[guard] 保存休息计时失败：{exc}", flush=True)
                    self.write_failed = True
            return self.elapsed / 60, now < self.until
