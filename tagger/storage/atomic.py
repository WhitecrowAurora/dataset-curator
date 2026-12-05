"""同目录写完、同步后替换，避免覆盖有效状态。"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


_REPLACE_RETRY_DELAYS = (0.025, 0.05, 0.1, 0.2, 0.25, 0.25)


def _replace_with_retry(source: Path, destination: Path) -> None:
    """短暂 Windows 共享冲突有界重试；保留原子替换和其他错误。"""
    for attempt in range(len(_REPLACE_RETRY_DELAYS) + 1):
        try:
            os.replace(source, destination)
            return
        except OSError as exc:
            if (os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33)
                    or attempt == len(_REPLACE_RETRY_DELAYS)):
                raise
            time.sleep(_REPLACE_RETRY_DELAYS[attempt])


def write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                          suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp, path)
        sync_directory(path.parent)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write_json(path: Path, value: object, *, backup: bool = False) -> None:
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if backup and path.is_file():
        try:
            previous = path.read_bytes()
            json.loads(previous)
        except (OSError, ValueError, UnicodeError):
            pass
        else:
            write_bytes(path.with_suffix(path.suffix + ".bak"), previous)
    write_bytes(path, data)


def read_json(path: Path, *, backup: bool = False):
    for candidate in (path, path.with_suffix(path.suffix + ".bak")) if backup else (path,):
        try:
            return json.loads(candidate.read_bytes())
        except (OSError, ValueError, UnicodeError):
            continue
    return None
