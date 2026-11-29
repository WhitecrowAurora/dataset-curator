"""Fuse native decode gates while retaining Torch's FP32 activation math."""
from __future__ import annotations

import torch
from torch.nn import functional as F
import triton
import triton.language as tl
from triton.language.extra.cuda import libdevice


@triton.jit
def _gates(A, B, BIAS, ALOG, G, BETA, COUNT: tl.constexpr, HEADS: tl.constexpr, BLOCK: tl.constexpr):
    index = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    mask = index < COUNT
    a = tl.load(A + index, mask, 0).to(tl.float32)
    b = tl.load(B + index, mask, 0).to(tl.float32)
    bias = tl.load(BIAS + index % HEADS).to(tl.float32)
    A_log = tl.load(ALOG + index % HEADS).to(tl.float32)
    shifted = a + bias
    softplus = tl.where(shifted > 20.0, shifted, libdevice.log1p(libdevice.exp(shifted)))
    beta = tl.div_rn(1.0, 1.0 + libdevice.exp(-b))
    tl.store(G + index, -libdevice.exp(A_log) * softplus, mask)
    tl.store(BETA + index, beta, mask)


def decode_gates(a, b, A_log, dt_bias):
    # HeadProjection guarantees equal a/b shapes and one parameter per head.
    tensors = (a, b, A_log, dt_bias)
    if (not a.is_cuda or torch.is_grad_enabled()
            or a.dtype != torch.float16 or b.dtype != torch.float16
            or any(tensor.dtype not in (torch.float16, torch.float32) for tensor in (A_log, dt_bias))
            or any(tensor.device != a.device or not tensor.is_contiguous() for tensor in tensors)):
        return b.sigmoid(), -A_log.float().exp() * F.softplus(a.float() + dt_bias)
    g = torch.empty_like(a, dtype=torch.float32)
    beta = torch.empty_like(b)
    with torch.cuda.device(a.device):
        _gates[(triton.cdiv(a.numel(), 128),)](a, b, dt_bias, A_log, g, beta,
            a.numel(), a.shape[-1], 128, num_warps=4,
            enable_fp_fusion=False, enable_reflect_ftz=False)
    return beta, g
