"""Rotary pointwise kernels preserving the model's explicit rounding order."""
from __future__ import annotations

import torch
import triton
import triton.language as tl


@triton.jit
def _vision(Q, K, COS, SIN, OQ, OK, COUNT: tl.constexpr, HEADS: tl.constexpr, WIDTH: tl.constexpr,
            QT: tl.constexpr, QH: tl.constexpr, QD: tl.constexpr,
            KT: tl.constexpr, KH: tl.constexpr, KD: tl.constexpr,
            CT: tl.constexpr, CD: tl.constexpr, ST: tl.constexpr, SD: tl.constexpr, BLOCK: tl.constexpr):
    index = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    mask = index < COUNT
    token = index // (HEADS * WIDTH)
    head = index // WIDTH % HEADS
    dim = index % WIDTH
    paired = (dim + WIDTH // 2) % WIDTH
    q = tl.load(Q + token * QT + head * QH + dim * QD, mask, 0).to(tl.float32)
    k = tl.load(K + token * KT + head * KH + dim * KD, mask, 0).to(tl.float32)
    qr = tl.load(Q + token * QT + head * QH + paired * QD, mask, 0).to(tl.float32)
    kr = tl.load(K + token * KT + head * KH + paired * KD, mask, 0).to(tl.float32)
    qr = tl.where(dim < WIDTH // 2, -qr, qr)
    kr = tl.where(dim < WIDTH // 2, -kr, kr)
    cos = tl.load(COS + token * CT + dim * CD, mask, 0).to(tl.float32)
    sin = tl.load(SIN + token * ST + dim * SD, mask, 0).to(tl.float32)
    tl.store(OQ + index, (q * cos) + (qr * sin), mask)
    tl.store(OK + index, (k * cos) + (kr * sin), mask)


@triton.jit
def _language(X, COS, SIN, Y, COUNT: tl.constexpr, HEADS: tl.constexpr,
              TOKENS: tl.constexpr, WIDTH: tl.constexpr, ROTARY: tl.constexpr,
              XB: tl.constexpr, XH: tl.constexpr, XT: tl.constexpr, XD: tl.constexpr,
              CB: tl.constexpr, CT: tl.constexpr, CD: tl.constexpr,
              SB: tl.constexpr, ST: tl.constexpr, SD: tl.constexpr, BLOCK: tl.constexpr):
    index = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    valid = index < COUNT
    dim = index % WIDTH
    token = index // WIDTH % TOKENS
    head = index // (WIDTH * TOKENS) % HEADS
    batch = index // (WIDTH * TOKENS * HEADS)
    base = batch * XB + head * XH + token * XT
    value = tl.load(X + base + dim * XD, valid, 0).to(tl.float32)
    paired = (dim + ROTARY // 2) % ROTARY
    partner = tl.load(X + base + paired * XD, valid & (dim < ROTARY), 0).to(tl.float32)
    partner = tl.where(dim < ROTARY // 2, -partner, partner)
    cos = tl.load(COS + batch * CB + token * CT + dim * CD, valid & (dim < ROTARY), 0).to(tl.float32)
    sin = tl.load(SIN + batch * SB + token * ST + dim * SD, valid & (dim < ROTARY), 0).to(tl.float32)
    first = (value * cos).to(tl.float16).to(tl.float32)
    second = (partner * sin).to(tl.float16).to(tl.float32)
    rotated = first + second
    tl.store(Y + index, tl.where(dim < ROTARY, rotated, value), valid)


def vision(q, k, cos, sin):
    output_q = torch.empty(q.shape, device=q.device, dtype=q.dtype)
    output_k = torch.empty(k.shape, device=k.device, dtype=k.dtype)
    with torch.cuda.device(q.device):
        _vision[(triton.cdiv(q.numel(), 256),)](
            q, k, cos, sin, output_q, output_k, q.numel(), q.shape[1], q.shape[2],
            *q.stride(), *k.stride(), *cos.stride(), *sin.stride(), 256,
            num_warps=4, enable_fp_fusion=False, enable_reflect_ftz=False)
    return output_q, output_k


def language(q, k, cos, sin):
    outputs = []
    with torch.cuda.device(q.device):
        for value in (q, k):
            output = torch.empty(value.shape, device=value.device, dtype=value.dtype)
            _language[(triton.cdiv(value.numel(), 256),)](
                value, cos, sin, output, value.numel(), value.shape[1], value.shape[2],
                value.shape[3], cos.shape[-1], *value.stride(), *cos.stride(), *sin.stride(), 256,
                num_warps=4, enable_fp_fusion=False, enable_reflect_ftz=False)
            outputs.append(output)
    return tuple(outputs)
