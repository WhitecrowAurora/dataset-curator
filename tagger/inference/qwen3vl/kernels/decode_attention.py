"""Single-token fused GQA attention with mask-safe online softmax.

Each Triton program owns one KV head and its four query heads. Query/key
products, online softmax statistics and value accumulators stay in registers;
no full-length FP32 score or probability tensor is materialized.
"""
from __future__ import annotations

import torch
import triton
import triton.language as tl


DEFAULT_VARIANT = "3A"
DEFAULT_NUM_SPLITS = 1
DEFAULT_BLOCK_N = 32
DEFAULT_NUM_WARPS = 4
DEFAULT_NUM_STAGES = 1


class AttentionWorkspace:
    """Session-owned scratch; a single instance is reusable across layers."""

    def __init__(self, out, partial_out, partial_lse, num_splits):
        self.out = out
        self.partial_out = partial_out
        self.partial_lse = partial_lse
        self.num_splits = num_splits


def allocate_workspace(batch, kvheads, dim, device, dtype, *, num_splits=None):
    splits = DEFAULT_NUM_SPLITS if num_splits is None else num_splits
    if splits not in (1, 2, 4, 8):
        raise ValueError("Static decode split count must be 1, 2, 4, or 8")
    out = torch.empty((batch, kvheads * 4, 1, dim), device=device, dtype=dtype)
    partial_out = partial_lse = None
    if splits > 1:
        partial_out = torch.empty((batch, kvheads, splits, 4, dim), device=device,
                                  dtype=torch.float32)
        partial_lse = torch.empty((batch, kvheads, splits, 4), device=device,
                                  dtype=torch.float32)
    return AttentionWorkspace(out, partial_out, partial_lse, splits)


@triton.jit
def _online_gqa(Q, K, V, MASK, batch, kvhead, START, END,
                DIM: tl.constexpr, SCALE: tl.constexpr, BLOCK_N: tl.constexpr,
                WIDTH: tl.constexpr, QB, QH, QD, KB, KH, KT, KD,
                VB, VH, VT, VD, MB, MT):
    groups = tl.arange(0, 16)
    dims = tl.arange(0, WIDTH)
    query = tl.load(Q + batch * QB + (kvhead * 4 + groups[:, None]) * QH
                    + dims[None, :] * QD,
                    (groups[:, None] < 4) & (dims[None, :] < DIM), 0)
    maximum = tl.full((16,), -float("inf"), tl.float32)
    denominator = tl.full((16,), 0, tl.float32)
    accumulator = tl.full((16, WIDTH), 0, tl.float32)
    for start in range(START, END, BLOCK_N):
        positions = start + tl.arange(0, BLOCK_N)
        valid = tl.load(MASK + batch * MB + positions * MT, positions < END, 0).to(tl.int1)
        # Mask operands at the load, before tensor-core arithmetic. The padded
        # query rows are internal only; each KV tile serves four real Q heads.
        key = tl.load(K + batch * KB + kvhead * KH
                      + positions[None, :] * KT + dims[:, None] * KD,
                      valid[None, :] & (positions[None, :] < END)
                      & (dims[:, None] < DIM), 0)
        scores = tl.dot(query, key) * (SCALE * SCALE)
        scores = tl.where(valid[None, :], scores, -float("inf"))
        updated_maximum = tl.maximum(maximum, tl.max(scores, 1))
        safe_maximum = tl.where(updated_maximum == -float("inf"), 0, updated_maximum)
        rescale = tl.exp(maximum - safe_maximum)
        probabilities = tl.exp(scores - safe_maximum[:, None])
        denominator = denominator * rescale + tl.sum(probabilities, 1)
        value = tl.load(V + batch * VB + kvhead * VH
                        + positions[:, None] * VT + dims[None, :] * VD,
                        valid[:, None] & (positions[:, None] < END)
                        & (dims[None, :] < DIM), 0)
        # Two components preserve substantially more probability precision than
        # a single low-precision cast, while using native FP16/BF16 MMA.
        probability_hi = probabilities.to(value.dtype)
        probability_lo = (probabilities - probability_hi.to(tl.float32)).to(value.dtype)
        accumulator = tl.dot(probability_lo, value, accumulator * rescale[:, None])
        accumulator = tl.dot(probability_hi, value, accumulator)
        maximum = updated_maximum
    return accumulator, maximum, denominator


@triton.jit(do_not_specialize=["LENGTH"])
def _fused_gqa(Q, K, V, MASK, OUT, LENGTH, DIM: tl.constexpr,
               SPAN: tl.constexpr, KVHEADS: tl.constexpr, SCALE: tl.constexpr,
               BLOCK_N: tl.constexpr, WIDTH: tl.constexpr,
               DEVICE_LENGTH: tl.constexpr, QB: tl.constexpr, QH: tl.constexpr, QD: tl.constexpr, KB: tl.constexpr, KH: tl.constexpr, KT: tl.constexpr, KD: tl.constexpr,
               VB: tl.constexpr, VH: tl.constexpr, VT: tl.constexpr, VD: tl.constexpr, MB: tl.constexpr, MT: tl.constexpr):
    row = tl.program_id(0)
    batch, kvhead = row // KVHEADS, row % KVHEADS
    if DEVICE_LENGTH:
        end = tl.load(LENGTH)
    else:
        end = LENGTH
    end = tl.minimum(tl.maximum(end, 0), SPAN)
    accumulator, maximum, denominator = _online_gqa(
        Q, K, V, MASK, batch, kvhead, 0, end, DIM, SCALE, BLOCK_N, WIDTH,
        QB, QH, QD, KB, KH, KT, KD, VB, VH, VT, VD, MB, MT)
    result = accumulator / tl.where(denominator > 0, denominator, 1)[:, None]
    groups = tl.arange(0, 16)
    dims = tl.arange(0, WIDTH)
    tl.store(OUT + (row * 4 + groups[:, None]) * DIM + dims[None, :],
             result, (groups[:, None] < 4) & (dims[None, :] < DIM))


@triton.jit(do_not_specialize=["LENGTH"])
def _split_gqa(Q, K, V, MASK, PARTIAL, LSE, LENGTH, DIM: tl.constexpr,
               SPAN: tl.constexpr, KVHEADS: tl.constexpr, SCALE: tl.constexpr,
               BLOCK_N: tl.constexpr, WIDTH: tl.constexpr,
               NUM_SPLITS: tl.constexpr, DEVICE_LENGTH: tl.constexpr,
               QB: tl.constexpr, QH: tl.constexpr, QD: tl.constexpr, KB: tl.constexpr, KH: tl.constexpr, KT: tl.constexpr, KD: tl.constexpr, VB: tl.constexpr, VH: tl.constexpr, VT: tl.constexpr, VD: tl.constexpr, MB: tl.constexpr, MT: tl.constexpr):
    row, split = tl.program_id(0), tl.program_id(1)
    batch, kvhead = row // KVHEADS, row % KVHEADS
    if DEVICE_LENGTH:
        end = tl.load(LENGTH)
    else:
        end = LENGTH
    end = tl.minimum(tl.maximum(end, 0), SPAN)
    split_width: tl.constexpr = triton.cdiv(SPAN, NUM_SPLITS)
    start = split * split_width
    stop = tl.minimum(start + split_width, end)
    result = tl.full((16, WIDTH), 0, tl.float32)
    logsumexp = tl.full((16,), -float("inf"), tl.float32)
    # A split beyond the dynamic extent does not read Q/K/V. Its neutral
    # scratch values are always written, including after a longer replay.
    if start < end:
        accumulator, maximum, denominator = _online_gqa(
            Q, K, V, MASK, batch, kvhead, start, stop, DIM, SCALE, BLOCK_N,
            WIDTH, QB, QH, QD, KB, KH, KT, KD, VB, VH, VT, VD, MB, MT)
        safe_denominator = tl.where(denominator > 0, denominator, 1)
        result = accumulator / safe_denominator[:, None]
        logsumexp = maximum + tl.log(safe_denominator)
    groups = tl.arange(0, 16)
    dims = tl.arange(0, WIDTH)
    offset = (row * NUM_SPLITS + split) * 4
    tl.store(PARTIAL + (offset + groups[:, None]) * DIM + dims[None, :],
             result, (groups[:, None] < 4) & (dims[None, :] < DIM))
    tl.store(LSE + offset + groups, logsumexp, groups < 4)


@triton.jit
def _merge_gqa(PARTIAL, LSE, OUT, DIM: tl.constexpr, WIDTH: tl.constexpr,
               NUM_SPLITS: tl.constexpr):
    row = tl.program_id(0)
    splits = tl.arange(0, NUM_SPLITS)
    groups = tl.arange(0, 4)
    dims = tl.arange(0, WIDTH)
    offsets = (row * NUM_SPLITS + splits[:, None]) * 4 + groups[None, :]
    logsumexp = tl.load(LSE + offsets)
    maximum = tl.max(logsumexp, 0)
    safe_maximum = tl.where(maximum == -float("inf"), 0, maximum)
    weights = tl.exp(logsumexp - safe_maximum[None, :])
    denominator = tl.sum(weights, 0)
    partial = tl.load(PARTIAL + offsets[:, :, None] * DIM + dims[None, None, :],
                      dims[None, None, :] < DIM, 0)
    result = tl.sum(partial * weights[:, :, None], 0)
    result /= tl.where(denominator > 0, denominator, 1)[:, None]
    tl.store(OUT + (row * 4 + groups[:, None]) * DIM + dims[None, :],
             result, dims[None, :] < DIM)


def decode_attention(q, k, v, mask, *, length=None, workspace=None,
                     variant=None, num_splits=None, block_n=None,
                     num_warps=None, num_stages=None):
    batch, heads, seq, dim = q.shape
    kvheads, span = k.shape[1:3]
    if seq != 1 or heads != kvheads * 4 or dim > 256:
        raise ValueError("Fused decode requires one token, four query heads per KV head, and dim <=256")
    if k.shape != v.shape or mask.dtype != torch.bool or mask.shape[-1] < span:
        raise ValueError("Invalid decode K/V shape or boolean validity mask")
    chosen = DEFAULT_VARIANT if variant is None else variant.upper()
    splits = (1 if chosen == "3A" else DEFAULT_NUM_SPLITS) if num_splits is None else num_splits
    if chosen not in ("3A", "3B") or (chosen == "3A" and splits != 1) or (chosen == "3B" and splits not in (2, 4, 8)):
        raise ValueError("Use 3A with one split or 3B with 2, 4, or 8 static splits")
    block = DEFAULT_BLOCK_N if block_n is None else block_n
    warps = DEFAULT_NUM_WARPS if num_warps is None else num_warps
    stages = DEFAULT_NUM_STAGES if num_stages is None else num_stages
    if block not in (16, 32, 64, 128):
        raise ValueError("BLOCK_N must be a fixed supported tile")
    if workspace is None:
        workspace = allocate_workspace(batch, kvheads, dim, q.device, q.dtype, num_splits=splits)
    if workspace.out.shape != q.shape or workspace.out.dtype != q.dtype or workspace.out.device != q.device:
        raise ValueError("Decode workspace must match query layout, dtype, and device")
    if workspace.num_splits != splits:
        raise ValueError("Decode workspace split count must match the static launch")
    device_length = isinstance(length, torch.Tensor)
    extent = span if length is None else length
    with torch.cuda.device(q.device):
        if chosen == "3A":
            _fused_gqa[(batch * kvheads,)](
                q, k, v, mask, workspace.out, extent, dim, span, kvheads,
                dim ** -0.25, block, triton.next_power_of_2(dim), device_length,
                q.stride(0), q.stride(1), q.stride(3), *k.stride(), *v.stride(),
                mask.stride(0), mask.stride(-1), num_warps=warps,
                num_stages=stages, enable_fp_fusion=False)
        else:
            _split_gqa[(batch * kvheads, splits)](
                q, k, v, mask, workspace.partial_out, workspace.partial_lse,
                extent, dim, span, kvheads, dim ** -0.25, block,
                triton.next_power_of_2(dim), splits, device_length,
                q.stride(0), q.stride(1), q.stride(3), *k.stride(), *v.stride(),
                mask.stride(0), mask.stride(-1), num_warps=warps,
                num_stages=stages, enable_fp_fusion=False)
            _merge_gqa[(batch * kvheads,)](
                workspace.partial_out, workspace.partial_lse, workspace.out,
                dim, triton.next_power_of_2(dim), splits, num_warps=4,
                num_stages=1, enable_fp_fusion=False)
    return workspace.out
