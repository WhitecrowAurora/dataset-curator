"""本地分片产物发现；聚合格式和逐图 JSON 使用相同的行契约。"""
import json
import os
import re
from pathlib import Path

from ..artifacts import shard_stem
from .history import read_rows
from ..center_runtime.snapshot import NAME as SNAPSHOT_NAME, superseded


def is_delivery(path):
    return '.delete' in Path(path).parts or (Path(path).name.startswith('artifacts-') and Path(path).name.endswith('-delivery.jsonl'))


class LocalFiles:
    """一次刷新内共用目录枚举；不跨刷新缓存磁盘状态。"""

    def __init__(self, output):
        output = Path(output)
        self.aggregate = []
        self.individual = []
        suffixes = ('-tag.json', '-nl.json', '-tag.jsonl', '-nl.jsonl')
        for p in output.rglob('*'):
            name = os.path.normcase(p.name)
            if p.parent == output and name.startswith('artifacts-') and p.suffix.lower() in ('.jsonl', '.json', '.parquet'):
                if not is_delivery(p) and not superseded(p):
                    self.aggregate.append(p)
            if ('.delete' not in p.parts and not p.name.startswith('artifacts-')
                    and name.endswith(suffixes) and p.is_file()):
                self.individual.append(p)
        snapshot = output / SNAPSHOT_NAME
        self.snapshot = [snapshot] if snapshot.is_file() else []

    def paths(self, package, isolated=False):
        stem = shard_stem(package)
        aggregate = [p for p in self.aggregate
                     if isolated or re.fullmatch(r'artifacts-\d+', p.stem)
                     or p.stem == f'artifacts-{stem}' or p.stem.startswith(f'artifacts-{stem}-')]
        return sorted(aggregate + self.individual + self.snapshot)


def paths(output, package, isolated=False):
    return LocalFiles(output).paths(package, isolated)


def rows(files, expected=None):
    known = set(expected) if expected is not None else None
    for path in files:
        part = next((p for p in ('tag', 'nl') if path.stem.endswith('-' + p)), None)
        if part and not path.name.startswith('artifacts-'):
            for value in read_rows([path]):
                iid = value.get('image_id', path.stem[:-len('-' + part)])
                if known is None or iid in known:
                    # 单图文件既有裸 payload，也有标准逐图行；保持同一内容的幂等归并。
                    raw = value.get(part) if 'image_id' in value and part in value else value
                    yield {**{k: value[k] for k in ('outcomes', 'excluded') if k in value},
                           'image_id': iid, part: raw, 'ts': value.get('ts', path.stat().st_mtime)}
        else:
            for row in read_rows([path]):
                if known is None or not re.fullmatch(r'artifacts-\d+', path.stem) or row.get('image_id') in known:
                    yield row


def failure_rows(path, package, expected):
    """逐侧取最后一条账本状态；一侧冲销不能消除另一侧失败。"""
    from ..inference.failure_ledger import entries, shard_name
    known, latest = set(expected), {}
    package = shard_name(package)
    for (shard, iid, part), row in entries(path):
        if iid in known and (not shard or shard == package):
            latest[iid, part] = row
    return [{'image_id': iid, 'ts': row.get('ts', 0), 'outcomes': {part: {'status': 'failed', 'reason': str(row.get('error') or '').strip()}}}
            for (iid, part), row in latest.items() if not row.get('resolved')]
