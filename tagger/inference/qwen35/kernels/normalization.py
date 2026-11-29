"""Fuse RMS normalization while retaining PyTorch's FP32 reduction order."""
from __future__ import annotations

import torch
import triton
import triton.language as tl
from triton.language.extra.cuda.libdevice import exp

from .reductions import block_width, square_mean


@triton.jit
def _square(X, Y, COUNT: tl.constexpr, BLOCK: tl.constexpr):
    offsets = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    value = tl.load(X + offsets, offsets < COUNT, 0).to(tl.float32)
    tl.store(Y + offsets, value * value, offsets < COUNT)


@triton.jit
def _apply_tail(value, weight, gate, variance, EPS: tl.constexpr, GATED: tl.constexpr):
    value = value * tl.rsqrt(variance + EPS)
    if GATED:
        # The official gated norm rounds normalization and weighting to FP16.
        value = value.to(tl.float16).to(tl.float32)
        value = (value * weight).to(tl.float16).to(tl.float32)
        value = value * tl.div_rn(gate, 1.0 + exp(-gate))
    else:
        value = value * (1.0 + weight)
    return value


@triton.jit
def _tail(X, W, GATE, VARIANCE, Y, WIDTH: tl.constexpr, EPS: tl.constexpr,
          GATED: tl.constexpr, BLOCK: tl.constexpr):
    row = tl.program_id(0)
    columns = tl.arange(0, BLOCK)
    offset = row * WIDTH + columns
    value = tl.load(X + offset, columns < WIDTH, 0).to(tl.float32)
    variance = tl.load(VARIANCE + row)
    weight = tl.load(W + columns, columns < WIDTH, 0).to(tl.float32)
    gate = tl.full((BLOCK,), 0.0, tl.float32)
    if GATED:
        gate = tl.load(GATE + offset, columns < WIDTH, 0).to(tl.float32)
    output = _apply_tail(value, weight, gate, variance, EPS, GATED)
    tl.store(Y + offset, output, columns < WIDTH)


@triton.jit
def _fused(X, W, GATE, Y, ROWS: tl.constexpr, WIDTH: tl.constexpr, BX: tl.constexpr,
           BR: tl.constexpr, BLOCK: tl.constexpr, EPS: tl.constexpr, GATED: tl.constexpr,
           HEADS: tl.constexpr = 0, KEY_HEADS: tl.constexpr = 0):
    row = tl.program_id(0) * BR + tl.arange(0, BR)
    variance = square_mean(X, row, ROWS, WIDTH, BX, BR)
    columns = tl.arange(0, BLOCK)
    offset = row[:, None] * WIDTH + columns[None, :]
    mask = (row[:, None] < ROWS) & (columns[None, :] < WIDTH)
    value = tl.load(X + offset, mask, 0).to(tl.float32)
    weight = tl.load(W + columns, columns < WIDTH, 0).to(tl.float32)
    gate = tl.full((BR, BLOCK), 0.0, tl.float32)
    if GATED:
        gate = tl.load(GATE + offset, mask, 0).to(tl.float32)
    output = _apply_tail(value, weight[None, :], gate, variance[:, None], EPS, GATED)
    if HEADS:
        head = row % HEADS
        ratio = HEADS // KEY_HEADS
        destination = row // HEADS * HEADS + head % ratio * KEY_HEADS + head // ratio
        offset = destination[:, None] * WIDTH + columns[None, :]
    tl.store(Y + offset, output, mask)


def normalize(value, weight, eps, gate=None, *, output_heads=None):
    width = value.shape[-1]
    if value.is_contiguous() and value.dtype == torch.float16 and value.numel() and width in (128, 256, 2560):
        rows = value.numel() // width
        bx = block_width(width, rows)
        br = max(1, 128 // bx)
        weight = weight.contiguous()
        gate = gate.contiguous() if gate is not None else None
        output = torch.empty_like(value)
        with torch.cuda.device(value.device):
            _fused[(triton.cdiv(rows, br),)](value, weight, gate, output, rows, width, bx, br,
                triton.next_power_of_2(width), eps, gate is not None,
                *(output_heads or (0, 0)), num_warps=4,
                enable_fp_fusion=False, enable_reflect_ftz=False)
        return output

    # Other widths/layouts keep the original PyTorch reduction and launch options.
    if value.is_contiguous() and value.dtype == torch.float16:
        squared = torch.empty(value.shape, dtype=torch.float32, device=value.device)
        with torch.cuda.device(value.device):
            _square[(triton.cdiv(value.numel(), 1024),)](
                value, squared, value.numel(), 1024, enable_fp_fusion=False)
        variance = squared.mean(-1, keepdim=True)
        del squared
    else:
        variance = value.float().pow(2).mean(-1, keepdim=True)
    value, weight = value.contiguous(), weight.contiguous()
    gate = gate.contiguous() if gate is not None else None
    output = torch.empty_like(value)
    with torch.cuda.device(value.device):
        _tail[(value.numel() // width,)](value, weight, gate, variance, output, width, eps, gate is not None,
            triton.next_power_of_2(width), num_warps=4, enable_fp_fusion=False)
    if output_heads is not None:
        heads, key_heads = output_heads
        output = output.reshape(-1, key_heads, heads // key_heads, width).transpose(1, 2).reshape_as(output)
    return output
