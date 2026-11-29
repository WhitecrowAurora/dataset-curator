"""本机累计结果：按来源和图片去重，TAG / NL 合并为一张图片。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path


NAMES = {1: 'successful', 2: 'skipped', 3: 'failed'}
SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    source TEXT NOT NULL, image_id TEXT NOT NULL,
    tag INTEGER NOT NULL, nl INTEGER NOT NULL,
    PRIMARY KEY (source, image_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS totals (state INTEGER PRIMARY KEY, count INTEGER NOT NULL);
INSERT OR IGNORE INTO totals VALUES (1, 0), (2, 0), (3, 0);
"""


def _state(row):
    if 3 in row:
        return 3
    if 2 in row:
        return 2
    return 1 if 1 in row else 2


def read(path):
    """看板只读三个累计值；暂时读不到时让调用方保留上一次读数。"""
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=0.2)) as db:
            return {NAMES[state]: count for state, count in db.execute('SELECT state, count FROM totals')}
    except (OSError, sqlite3.Error):
        return None


class Recorder:
    def __init__(self, path, source, mode):
        self.path, self.source = Path(path), source
        self.parts = (0, 1) if mode == 'both' else ((0,) if mode == 'tag' else (1,))
        self.pending = {}
        self.ready = False
        self.warned_at = 0.0

    @classmethod
    def from_environment(cls, mode):
        path = os.environ.get('FOXLABEL_TOTALS_FILE')
        repo, package = os.environ.get('FOXLABEL_REPO'), os.environ.get('FOXLABEL_PACKAGE')
        if path and repo and package:
            source = json.dumps([repo, package, os.environ.get('FOXLABEL_SOURCE_SHA256', '')], ensure_ascii=False)
            return cls(path, hashlib.sha256(source.encode()).hexdigest(), mode)

    def record(self, kind, task, outcome):
        if kind == 'done':
            value = 1
        elif kind == 'failed':
            value = 3
        elif kind in ('skipped', 'blacklisted', 'excused', 'retired'):
            # 已有产物不覆盖此前成功记录；第一次发现的旧产物计入跳过。
            value = 4 if kind == 'skipped' and outcome is None else 2
        else:
            return
        row = self.pending.setdefault(str(task.image_id), [0, 0])
        for part in self.parts:
            if value == 4 and row[part] == 3:
                row[part] = 1
            elif value != 4 or not row[part]:
                row[part] = value

    def flush(self):
        if not self.pending:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=1)) as db:
                if not self.ready:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.executescript(SCHEMA)
                    self.ready = True
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    changes = {state: 0 for state in NAMES}
                    for image_id, updates in self.pending.items():
                        key = (self.source, image_id)
                        old = db.execute('SELECT tag, nl FROM images WHERE source=? AND image_id=?', key).fetchone()
                        prior = old or (0, 0)
                        row = tuple((1 if before == 3 else before or 4) if value == 4 else value or before
                                    for before, value in zip(prior, updates))
                        if row == prior:
                            continue
                        db.execute('INSERT INTO images VALUES (?, ?, ?, ?) ON CONFLICT(source,image_id) '
                                   'DO UPDATE SET tag=excluded.tag, nl=excluded.nl', (*key, *row))
                        if old:
                            changes[_state(old)] -= 1
                        changes[_state(row)] += 1
                    db.executemany('UPDATE totals SET count=count+? WHERE state=?',
                                   [(change, state) for state, change in changes.items() if change])
            self.pending.clear()
        except (OSError, sqlite3.Error) as exc:
            now = time.monotonic()
            if now - self.warned_at >= 30 or not self.warned_at:
                print(f'[center] 累计统计暂未保存，将重试：{exc}', file=sys.stderr, flush=True)
                self.warned_at = now
