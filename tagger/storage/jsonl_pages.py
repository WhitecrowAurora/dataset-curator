"""JSONL 稀疏分页索引；只记文件位置，内容始终从当前文件读取。"""
import bisect
import json
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field


@dataclass
class _Index:
    signature: tuple
    positions: list = field(default_factory=lambda: [(0, 0)])
    count: int | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class JsonlPages:
    def __init__(self, max_files=16, stride=256, max_positions=8192):
        self._max_files = max_files
        self._stride = stride
        self._max_positions = max_positions
        self._indexes = OrderedDict()
        self._lock = threading.Lock()

    def _index(self, path, fh):
        info = os.fstat(fh.fileno())
        signature = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        key = str(path.absolute())
        with self._lock:
            index = self._indexes.get(key)
            if index is None or index.signature != signature:
                index = _Index(signature)
                self._indexes[key] = index
            self._indexes.move_to_end(key)
            while len(self._indexes) > self._max_files:
                self._indexes.popitem(last=False)
            return index

    def _read(self, path, parse, offset, limit):
        rows, count = [], 0
        try:
            with path.open('r', encoding='utf-8') as fh:
                index = self._index(path, fh)
                with index.lock:
                    if index.count is not None and offset >= index.count:
                        return rows, index.count
                    pos = bisect.bisect_right(index.positions, offset, key=lambda p: p[0]) - 1
                    count, cookie = index.positions[pos]
                    fh.seek(cookie)
                    while len(rows) < limit:
                        line = fh.readline()
                        if not line:
                            index.count = count
                            break
                        try:
                            raw = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(raw, dict):
                            continue
                        row = parse(raw)
                        if row is None:
                            continue
                        if count >= offset:
                            rows.append(row)
                        count += 1
                        if (count % self._stride == 0 and count > index.positions[-1][0]
                                and len(index.positions) < self._max_positions):
                            index.positions.append((count, fh.tell()))
        except OSError:
            pass
        return rows, count

    def page(self, paths, parse, offset, limit):
        offset, limit = max(0, offset), max(0, limit)
        result = []
        for path in paths:
            if len(result) >= limit:
                break
            rows, count = self._read(path, parse, offset, limit - len(result))
            result.extend(rows)
            offset = max(0, offset - count)
        return result


PAGES = JsonlPages()
