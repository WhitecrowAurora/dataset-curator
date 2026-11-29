"""Read per-shard, per-output retry state from the append-only ledgers."""
import json
from collections import defaultdict
from pathlib import Path

PARTS = ("tag", "nl")


def shard_name(value):
    return str(value or "").split("#", 1)[0].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def row_parts(row):
    parts = row.get("parts", PARTS)
    return tuple(part for part in PARTS if part in parts) if isinstance(parts, (tuple, list)) else PARTS


def rows(path):
    if path is None or not Path(path).is_file():
        return
    with Path(path).open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("image_id"):
                yield row


def entries(path):
    for row in rows(path):
        key = shard_name(row.get("shard")), str(row["image_id"])
        for part in row_parts(row):
            yield (*key, part), row


def exclusions(path):
    return {key: row for key, row in entries(path) if str(row.get("error") or "").strip()}


def redo_cutoffs(resolutions):
    return {(r["image_id"], r["part"]): r.get("received_at", r["updated_at"])
            for r in resolutions if r["state"] == "redone"}


def outstanding(path):
    latest = dict(entries(path))
    excluded = exclusions(path.with_name("excused.jsonl")) if path is not None else {}
    qualified = defaultdict(set)
    for shard, iid, part in latest:
        if shard:
            qualified[iid, part].add(shard)
    # Legacy events without a shard can be tied to a later event when there is
    # only one known source for that image and output.
    return {key: row for key, row in latest.items()
            if not row.get("resolved")
            and (key[0] or len(qualified[key[1:]]) != 1)
            and (key not in excluded or float(excluded[key].get("ts") or 0) < float(row.get("ts") or 0))}


class FailureLedger:
    def __init__(self, path, redo_since):
        from ..storage.collections import SpillMap

        self.counts = SpillMap()
        self.active = SpillMap()
        self.times = redo_since
        self.excluded = {}
        if path is not None:
            self.excluded.update(exclusions(path.with_name("skipped.jsonl")))
            self.excluded.update(exclusions(path.with_name("excused.jsonl")))
        for key, row in entries(path):
            if not self.current(key, row):
                continue
            if row.get("resolved"):
                self.clear(key)
            else:
                self.active[key] = True
                if row.get("failure_kind") == "model_output":
                    self.counts[key] = self.counts.get(key, 0) + 1

    def current(self, key, row):
        cutoff = self.times.get(key[1:])
        return cutoff is None or float(row.get("ts") or 0) > cutoff

    def clear(self, key):
        self.counts.pop(key, None)
        self.active.pop(key, None)

    def close(self):
        self.counts.close()
        self.active.close()
