"""跳过明细账本的变化检测；有变化时仍按完整账本核对。"""
from pathlib import Path


def ledger_signature(directory):
    signature = []
    for name in ("skipped.jsonl", "excused.jsonl"):
        try:
            stat = (Path(directory) / name).stat()
        except FileNotFoundError:
            signature.append(None)
        except OSError:
            return None
        else:
            signature.append((stat.st_dev, stat.st_ino, stat.st_size,
                              stat.st_mtime_ns, stat.st_ctime_ns))
    return tuple(signature)
