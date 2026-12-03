"""调度子进程读取本机工作强度，在当前批次边界确认生效。"""
import os
import time
from pathlib import Path

from ..storage.atomic import read_json, write_json


class LiveDuty:
    def __init__(self, guard, config_path, feedback_path):
        self.guard = guard
        self.config_path = Path(config_path)
        self.feedback_path = Path(feedback_path) if feedback_path is not None else None
        self.next_read = self.next_report = 0.

    def poll(self):
        now = time.monotonic()
        if now < self.next_read:
            return
        self.next_read = now + 0.4
        cfg = read_json(self.config_path) or {}
        value = (cfg.get('guard_policy') or {}).get('duty_cycle')
        if value is not None and value != self.guard.requested_duty:
            self.guard.set_duty(value)
            self.next_report = 0.
        if self.feedback_path is not None and now >= self.next_report:
            self.next_report = now + 2.
            try:
                write_json(self.feedback_path, {**self.guard.duty_state(), 'pid': os.getpid(), 'at': time.time()})
            except OSError:
                pass
