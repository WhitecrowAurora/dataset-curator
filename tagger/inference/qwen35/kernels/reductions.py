"""FP32 square/mean in PyTorch's contiguous vec4 accumulation order."""
from __future__ import annotations

import triton
import triton.language as tl


def block_width(width: int, rows: int) -> int:
    """Reduce.cuh configuration for the model's widths 128, 256 and 2560."""
    dim0 = min(512, 1 << ((width // 4).bit_length() - 1))
    dim1 = min(512, 1 << (rows.bit_length() - 1))
    height = min(dim1, 512 // min(dim0, 32))
    return min(dim0, 512 // height)


@triton.jit
def square_mean(X, row, ROWS: tl.constexpr, WIDTH: tl.constexpr, BX: tl.constexpr, BR: tl.constexpr):
    lane = tl.arange(0, BX)
    offset = row[:, None] * WIDTH + lane[None, :] * 4
    a0 = tl.full((BR, BX), 0.0, tl.float32)
    a1 = tl.full((BR, BX), 0.0, tl.float32)
    a2 = tl.full((BR, BX), 0.0, tl.float32)
    a3 = tl.full((BR, BX), 0.0, tl.float32)
    for iteration in range(triton.cdiv(WIDTH, BX * 4)):
        column = lane[None, :] * 4 + iteration * BX * 4
        mask = (row[:, None] < ROWS) & (column < WIDTH)
        base = offset + iteration * BX * 4
        x0 = tl.load(X + base, mask, 0).to(tl.float32)
        x1 = tl.load(X + base + 1, mask, 0).to(tl.float32)
        x2 = tl.load(X + base + 2, mask, 0).to(tl.float32)
        x3 = tl.load(X + base + 3, mask, 0).to(tl.float32)
        a0 = a0 + x0 * x0
        a1 = a1 + x1 * x1
        a2 = a2 + x2 * x2
        a3 = a3 + x3 * x3
    value = ((a0 + a1) + a2) + a3
    # Keep the descending shared-memory/warp addition tree, including BX>32.
    for stage in tl.static_range(0, 9):
        distance = BX >> (stage + 1)
        if distance > 0:
            partner = tl.broadcast_to(tl.minimum(lane + distance, BX - 1)[None, :], (BR, BX))
            value = value + tl.gather(value, partner, axis=1)
    first = tl.sum(tl.where(lane[None, :] == 0, value, 0.0), axis=1)
    return first * (1.0 / WIDTH)
