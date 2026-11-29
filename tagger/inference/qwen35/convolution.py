"""Prepare Gated DeltaNet decode inputs without intermediate layout copies."""
from __future__ import annotations

import torch


def prepare(attention, mixed, state):
    hidden_states = mixed.transpose(1, 2)
    conv_state = state.conv_states[0]
    weight = attention.conv1d.weight.squeeze(1)
    if (hidden_states.is_cuda and hidden_states.dtype == torch.float16
            and hidden_states.shape[-1] == 1 and weight.dtype == hidden_states.dtype
            and conv_state.dtype == hidden_states.dtype and weight.shape[-1] == conv_state.shape[-1]
            and attention.conv1d.bias is None and attention.key_dim % 128 == 0
            and attention.activation in ("silu", "swish")):
        from .kernels.convolution import split_update

        return split_update(hidden_states, conv_state, weight,
                            key_heads=attention.num_k_heads, value_heads=attention.num_v_heads,
                            key_width=attention.head_k_dim, value_width=attention.head_v_dim)

    output = attention.causal_conv1d_update(hidden_states, conv_state, weight,
                                           attention.conv1d.bias, attention.activation)
    query, key, value = output.transpose(1, 2).split(
        (attention.key_dim, attention.key_dim, attention.value_dim), dim=-1)
    batch, tokens = mixed.shape[:2]
    query = query.reshape(batch, tokens, -1, attention.head_k_dim)
    key = key.reshape(batch, tokens, -1, attention.head_k_dim)
    value = value.reshape(batch, tokens, attention.num_v_heads, attention.head_v_dim)
    ratio = attention.num_v_heads // attention.num_k_heads
    if ratio > 1:
        query = query.repeat_interleave(ratio, dim=2)
        key = key.repeat_interleave(ratio, dim=2)
    return query.contiguous(), key.contiguous(), value.contiguous()
