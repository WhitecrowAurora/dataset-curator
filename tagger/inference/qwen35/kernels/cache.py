"""Write single-token K and V to their per-row cache positions in one launch."""
from __future__ import annotations

import torch
import triton
import triton.language as tl


@triton.jit
def _scatter_pair(K, V, KC, VC, POS, HEADS: tl.constexpr, WIDTH: tl.constexpr,
                  K0: tl.constexpr, K1: tl.constexpr, K3: tl.constexpr,
                  V0: tl.constexpr, V1: tl.constexpr, V3: tl.constexpr,
                  C0: tl.constexpr, C1: tl.constexpr, C2: tl.constexpr, C3: tl.constexpr,
                  D0: tl.constexpr, D1: tl.constexpr, D2: tl.constexpr, D3: tl.constexpr,
                  BLOCK: tl.constexpr):
    row = tl.program_id(0)
    index = tl.program_id(1) * BLOCK + tl.arange(0, BLOCK)
    head, column = index // WIDTH, index % WIDTH
    position = tl.load(POS + row)
    key = tl.load(K + row * K0 + head * K1 + column * K3, head < HEADS, other=0)
    value = tl.load(V + row * V0 + head * V1 + column * V3, head < HEADS, other=0)
    tl.store(KC + row * C0 + head * C1 + position * C2 + column * C3, key, head < HEADS)
    tl.store(VC + row * D0 + head * D1 + position * D2 + column * D3, value, head < HEADS)


def scatter_pair(key_states, value_states, keys, values, positions):
    with torch.cuda.device(key_states.device):
        _scatter_pair[(key_states.shape[0], triton.cdiv(key_states.shape[1] * key_states.shape[3], 256))](
            key_states, value_states, keys, values, positions,
            key_states.shape[1], key_states.shape[3],
            key_states.stride(0), key_states.stride(1), key_states.stride(3),
            value_states.stride(0), value_states.stride(1), value_states.stride(3),
            *keys.stride(), *values.stride(), 256)
