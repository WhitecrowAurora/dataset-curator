"""Torii 两种本地引擎共用的请求容量。"""
from __future__ import annotations

CONTEXT_PER_SLOT = 8192


def slot_count(engine: str, requested: int | None = None) -> int:
    """0 / 未指定使用 2；显式并发在对应引擎范围内生效。"""
    if engine == "native":
        from .qwen35.runtime import MAX_BATCH_SIZE
        limit = MAX_BATCH_SIZE
    else:
        limit = 64
    return min(limit, max(1, int(requested or 2)))
