"""CLI、worker 与调度页面共用的逐图进度文件。"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from ..storage.atomic import write_json

STAGE_PATH_ENV = "FOXLABEL_STAGE_PROGRESS"
FIELDS = ("done", "total", "phase", "total_known", "successful", "failed", "skipped",
          "rate_per_s", "elapsed_s", "updated_at", "image_id", "tag", "nl", "finished",
          "nl_language", "nl_model", "stage_done", "stage_total", "nl_training_tokens",
          "nl_training_samples", "nl_below_120", "shard_nl_training_tokens",
          "shard_nl_training_samples", "shard_nl_below_120", "refining",
          "refine_done", "refine_total")


def read(path: Path, *, since: float = 0) -> dict:
    try:
        if path.stat().st_mtime < since:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return {k: data[k] for k in FIELDS if k in data} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class LanguageProgress:
    """分片用 NL 去重计数，TAG 单独显示阶段进度。"""

    def __init__(self, output, total, routes, skipped, *, tag, models=None):
        self.path = output / ".fox-progress"
        self.stage_path = output / ".fox-stage-progress"
        self.total = total
        self.targets = dict(routes)
        self.models = dict(models or {})
        if tag:
            self.targets["tag"] = total
        self.skipped = skipped
        self.stages = {}
        self.started = time.time()

    def snapshot(self, part, language, data=None):
        key = language or part
        if data is not None:
            self.stages[key] = data
        stage = data or {}
        nl = [value for lang, value in self.stages.items() if lang != "tag"]
        successful = sum(value["successful"] for value in nl)
        failed = sum(value["failed"] for value in nl)
        skipped = self.skipped + sum(value["skipped"] for value in nl)
        token_fields = ("nl_training_tokens", "nl_training_samples", "nl_below_120",
                        "shard_nl_training_tokens", "shard_nl_training_samples",
                        "shard_nl_below_120", "refine_done", "refine_total")
        token_stats = {field: sum(int(value.get(field, 0) or 0) for value in nl)
                       for field in token_fields}
        now = time.time()
        payload = dict(phase=part, nl_language=language, nl_model=self.models.get(language, ""),
                       done=successful + failed + skipped,
                       total=self.total, total_known=True, successful=successful, failed=failed,
                       skipped=skipped, stage_done=stage.get("done", 0), stage_total=self.targets.get(key, 0),
                       rate_per_s=stage.get("rate_per_s", 0), elapsed_s=round(now - self.started, 1),
                       updated_at=stage.get("updated_at", now), image_id=stage.get("image_id", ""),
                       **token_stats, refining=any(bool(value.get("refining")) for value in nl),
                       finished=all(
                           self.stages.get(route, {}).get("finished")
                           and self.stages[route]["done"] == total for route, total in self.targets.items()))
        try:
            write_json(self.path, payload)
        except OSError:
            pass
        return payload


class ProgressWriter:
    def __init__(self, path: Path, mode="both", *, interval_s=1.0):
        from ..web.job_progress import OutputProgress

        self.path, self.mode = Path(path), mode
        self.interval_s = max(0.01, float(interval_s))
        self.parts = OutputProgress()
        self.started = time.time()
        self.last = 0.0
        self.stats = None
        self.image_id = ""
        self.lock = threading.RLock()
        from .totals import Recorder
        self.totals = Recorder.from_environment(mode)

    def on_part(self, part, task, stats):
        with self.lock:
            self.parts.ready(part, task)
            self._write(stats, task)

    def __call__(self, kind, task, outcome, stats):
        with self.lock:
            is_refinement = str(kind).startswith("refinement_")
            if task is not None and not is_refinement:
                self.parts.settle(kind, task, outcome, parts=("tag", "nl") if self.mode == "both" else (self.mode,))
                if self.totals:
                    self.totals.record(kind, task, outcome)
            if kind in ("refinement_started", "refinement_finished"):
                self.last = 0.0
            self._write(stats, task)

    def _write(self, stats, task=None, *, final=False):
        self.stats = stats
        if task is not None:
            self.image_id = task.image_id
        now = time.time()
        done = sum(getattr(stats, k, 0) for k in
                   ("done", "skipped", "failed", "blacklisted", "busy", "blank_skipped",
                    "artist_skipped", "excused"))
        end = bool(getattr(stats, "input_complete", done >= stats.total)) and done >= stats.total
        if not final and not end and now - self.last < self.interval_s:
            return
        self.last = now
        if self.totals:
            self.totals.flush()
        elapsed = max(0.001, now - self.started)
        known = bool(getattr(stats, "input_complete", False))
        parts = self.parts.snapshot(stats.total, self.started, finished=final, total_known=known)
        payload = {"done": done, "total": stats.total, "total_known": known, "phase": self.mode,
                   "successful": stats.done, "failed": stats.failed,
                   "skipped": max(0, done - stats.done - stats.failed),
                   "elapsed_s": round(elapsed, 1), "rate_per_s": round(max(0, stats.done - getattr(stats, 'cached', 0)) / elapsed, 3),
                   "updated_at": now, "image_id": self.image_id, "finished": final,
                   "nl_training_tokens": getattr(stats, "nl_training_tokens", 0),
                   "nl_training_samples": getattr(stats, "nl_training_samples", 0),
                   "nl_below_120": getattr(stats, "nl_below_120", 0),
                   "shard_nl_training_tokens": getattr(stats, "shard_nl_training_tokens", 0),
                   "shard_nl_training_samples": getattr(stats, "shard_nl_training_samples", 0),
                   "shard_nl_below_120": getattr(stats, "shard_nl_below_120", 0),
                   "refining": bool(getattr(stats, "refining", False)),
                   "refine_done": getattr(stats, "refine_done", 0),
                   "refine_total": getattr(stats, "refine_total", 0),
                   **{part: parts[part] for part in (("tag", "nl") if self.mode == "both" else (self.mode,))}}
        try:
            write_json(self.path, payload)
        except OSError:
            pass

    def finish(self):
        with self.lock:
            if self.stats is not None:
                self._write(self.stats, final=True)
