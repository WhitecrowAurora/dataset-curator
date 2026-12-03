"""Learn the Native admission limit from completed work, per local language route."""
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

from ..storage.atomic import read_json, write_json


@dataclass
class Window:
    count: int = 0
    tokens: int = 0
    seconds: float = 0.

    def combine(self, other):
        return Window(self.count + other.count, self.tokens + other.tokens, self.seconds + other.seconds)

    def faster(self, other, factor):
        return (self.count * other.seconds >= factor * other.count * self.seconds
                and self.tokens * other.seconds >= .98 * other.tokens * self.seconds)


class LanguageConcurrency:
    def __init__(self, directory, identity, capacity, guard):
        self.directory, self.identity = Path(directory), identity
        self.capacity, self.guard = capacity, guard
        self.duty = None
        self.path = None
        self.dirty = False
        self.refresh()

    def refresh(self):
        guard = self.guard
        duty = guard.policy.duty_cycle if guard else 1.
        if self.duty == duty:
            return
        self.save()
        self.duty = duty
        policy = asdict(guard.policy) if guard else {}
        key = json.dumps([self.identity, self.capacity, duty, policy], sort_keys=True)
        self.path = self.directory / (hashlib.sha256(key.encode()).hexdigest() + '.json')
        saved = read_json(self.path) or {}
        self.level = saved.get('level', min(4, self.capacity))
        self.best = saved.get('best', self.level)
        self.locked = saved.get('locked', self.capacity == 1)
        self.window = Window(**saved.get('window', {}))
        self.baseline = Window(**saved.get('baseline', {}))
        self.first = Window(**saved.get('first', {}))
        if 'version' not in saved and self.locked and self.level < self.capacity:
            # Old profiles did not distinguish a pressure fallback from a measured plateau.
            self.restart_at(self.level)
        self.log('复用稳定档' if self.locked else '续测' if saved else '开始探测')

    def restart_at(self, level):
        self.best = self.level = level
        self.locked = self.capacity == 1
        self.window, self.first, self.baseline = Window(), Window(), Window()
        self.dirty = True

    def log(self, action):
        print(f"[自动并发] {self.identity['language']} · {self.identity['model']} · {action} "
              f"{self.level}/{self.capacity}", flush=True)

    @property
    def restricted(self):
        return self.guard and (self.guard.state.level != 'ok'
                               or self.guard.governor.effective_duty < self.duty)

    @property
    def target(self):
        return 1 if self.restricted else self.level

    def observe(self, results, seconds, *, full):
        from .devices import resource_failure
        if any(level == self.level and (r.rate_limited or resource_failure(r.error or ''))
               for level, r in results):
            self.restart_at(max(1, min(self.best, self.level - 1)))
            self.log('资源受限，降档重新测量')
            return
        if (self.locked or not full or self.restricted or seconds <= 0
                or not all(r.ok and not r.cached and not r.skipped and r.tokens > 0 for _, r in results)):
            return
        self.window = self.window.combine(Window(len(results), sum(r.tokens for _, r in results), seconds))
        self.dirty = True
        if self.window.count < 20:
            return
        window, self.window = self.window, Window()
        if self.baseline.count:
            good = window.faster(self.baseline, .98)
            if good and not self.first.count:
                self.first = window
                self.log('确认候选档')
                return
            window = self.first.combine(window)
            self.first = Window()
            if not good or not window.faster(self.baseline, 1.05):
                self.level, self.locked = self.best, True
                self.log('稳定档')
                return
        self.best, self.baseline = self.level, window
        if self.level == self.capacity:
            self.locked = True
            self.log('达到服务上限')
        else:
            self.level += 1
            self.log('试升至')

    def save(self):
        if not self.dirty:
            return
        try:
            write_json(self.path, dict(version=2, level=self.level, best=self.best, locked=self.locked,
                       window=asdict(self.window), baseline=asdict(self.baseline), first=asdict(self.first)))
        except OSError as exc:
            print(f'[自动并发] 保存探测记录失败：{exc}', flush=True)
        self.dirty = False
