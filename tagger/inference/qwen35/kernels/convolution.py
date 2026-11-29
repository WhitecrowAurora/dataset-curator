"""One-token depthwise convolution and in-place state shift in one launch."""
from __future__ import annotations

import torch
import triton
import triton.language as tl
from triton.language.extra.cuda.libdevice import exp


@triton.jit
def _update(X, STATE, WEIGHT, Y, CHANNELS: tl.constexpr, WIDTH: tl.constexpr,
            XB: tl.constexpr, XC: tl.constexpr, SB: tl.constexpr, SC: tl.constexpr,
            ST: tl.constexpr, WC: tl.constexpr, WT: tl.constexpr,
            BLOCK: tl.constexpr, K=None, V=None, SPLIT: tl.constexpr = False,
            KEY_DIM: tl.constexpr = 0, HEAD_DIM: tl.constexpr = 0,
            RATIO: tl.constexpr = 0, VALUE_DIM: tl.constexpr = 0):
    batch = tl.program_id(0)
    channel = tl.program_id(1) * BLOCK + tl.arange(0, BLOCK)
    valid = channel < CHANNELS
    state = STATE + batch * SB + channel * SC
    # Every program owns complete channel states. Reads precede the corresponding
    # earlier-position writes, so slots never race with neighbouring programs.
    total = tl.full((BLOCK,), 0, tl.float32)
    for offset in tl.static_range(WIDTH - 1):
        value = tl.load(state + (offset + 1) * ST, valid, 0)
        weight = tl.load(WEIGHT + channel * WC + offset * WT, valid, 0)
        total = tl.fma(value.to(tl.float32), weight.to(tl.float32), total)
        tl.store(state + offset * ST, value, valid)
    value = tl.load(X + batch * XB + channel * XC, valid, 0)
    weight = tl.load(WEIGHT + channel * WC + (WIDTH - 1) * WT, valid, 0)
    total = tl.fma(value.to(tl.float32), weight.to(tl.float32), total)
    tl.store(state + (WIDTH - 1) * ST, value, valid)
    # conv1d rounds before SiLU, which evaluates in FP32 and then rounds again.
    activated = total.to(value.dtype).to(tl.float32)
    activated = tl.div_rn(activated, 1.0 + exp(-activated))
    if SPLIT:
        if tl.program_id(1) * BLOCK < KEY_DIM * 2:
            feature = channel % KEY_DIM
            start = batch * KEY_DIM * RATIO + feature // HEAD_DIM * HEAD_DIM * RATIO + feature % HEAD_DIM
            for repeat in tl.static_range(RATIO):
                destination = start + repeat * HEAD_DIM
                tl.store(Y + destination, activated, valid & (channel < KEY_DIM))
                tl.store(K + destination, activated, valid & (channel >= KEY_DIM))
        else:
            tl.store(V + batch * VALUE_DIM + channel - KEY_DIM * 2, activated, valid)
    else:
        tl.store(Y + batch * CHANNELS + channel, activated, valid)


def update(hidden_states, conv_state, weight, bias=None, activation=None):
    from transformers.models.qwen3_5.modeling_qwen3_5 import torch_causal_conv1d_update

    if (not hidden_states.is_cuda or hidden_states.dtype != torch.float16
            or hidden_states.shape[-1] != 1 or weight.dtype != hidden_states.dtype
            or conv_state.dtype != hidden_states.dtype
            or conv_state.shape[-1] != weight.shape[-1] or bias is not None):
        return torch_causal_conv1d_update(hidden_states, conv_state, weight, bias, activation)
    batch, channels, _ = hidden_states.shape
    out = torch.empty_like(hidden_states, memory_format=torch.contiguous_format)
    with torch.cuda.device(hidden_states.device):
        _update[(batch, triton.cdiv(channels, 128))](
            hidden_states, conv_state, weight, out, channels, weight.shape[-1],
            *hidden_states.stride()[:2], *conv_state.stride(), *weight.stride(), 128,
            num_warps=4, enable_fp_fusion=False)
    return out


def split_update(hidden_states, conv_state, weight, *, key_heads, value_heads, key_width, value_width):
    """Write repeated Q/K and contiguous V while shifting each channel state once."""
    batch, channels, _ = hidden_states.shape
    query = hidden_states.new_empty(batch, 1, value_heads, key_width)
    key = torch.empty_like(query)
    value = hidden_states.new_empty(batch, 1, value_heads, value_width)
    with torch.cuda.device(hidden_states.device):
        _update[(batch, triton.cdiv(channels, 128))](
            hidden_states, conv_state, weight, query, channels, weight.shape[-1],
            *hidden_states.stride()[:2], *conv_state.stride(), *weight.stride(), 128,
            K=key, V=value, SPLIT=True, KEY_DIM=key_heads * key_width,
            HEAD_DIM=key_width, RATIO=value_heads // key_heads, VALUE_DIM=value_heads * value_width,
            num_warps=4, enable_fp_fusion=False)
    return query, key, value
