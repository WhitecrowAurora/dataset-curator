"""Reuse Torii's recurrent cache with FLA's unchanged one-token kernel."""
from __future__ import annotations

import torch
import triton
from fla.ops.gated_delta_rule.fused_recurrent import fused_recurrent_gated_delta_rule_fwd_kernel
from fla.utils import input_guard


@input_guard
def _decode(query, key, value, g, beta, state, normalize):
    batch, _, heads, keys = key.shape
    values = value.shape[-1]
    block_values = min(8, triton.next_power_of_2(values))
    output = torch.empty_like(value)
    # Each CTA owns disjoint state columns, loads all K rows before computing,
    # and writes the same columns last. There is no cross-CTA state dependency.
    fused_recurrent_gated_delta_rule_fwd_kernel[(triton.cdiv(values, block_values) * batch * heads,)](
        q=query, k=key, v=value, g=g, gk=None, gv=None, beta=beta,
        A_log=None, dt_bias=None, o=output, h0=state, ht=state,
        cu_seqlens=None, scale=keys ** -0.5, T=1,
        H=heads, HV=heads, K=keys, V=values,
        BK=triton.next_power_of_2(keys), BV=block_values,
        IS_BETA_HEADWISE=True, USE_QK_L2NORM_IN_KERNEL=normalize,
        APPLY_BETA_SIGMOID=False, ALLOW_NEG_EIGVAL=False, STATE_V_FIRST=False,
        num_warps=1, num_stages=3,
    )
    return output, state


class Recurrent:
    """Wrap one model's FLA function; unfamiliar calls retain its public API."""

    def __init__(self, reference):
        self.reference = reference

    def __call__(self, query, key, value, *args, **kwargs):
        # FLA's positional argument after g is gk, not beta. Do not reinterpret
        # positional or additional options: preserve the complete public function.
        supported = {'g', 'beta', 'initial_state', 'output_final_state', 'use_qk_l2norm_in_kernel'}
        if args or kwargs.keys() - supported or not torch.is_inference_mode_enabled():
            return self.reference(query, key, value, *args, **kwargs)
        state, g, beta = (kwargs.get(name) for name in ('initial_state', 'g', 'beta'))
        tensors = (query, key, value, g, beta, state)
        if (not kwargs.get('output_final_state', False)
                or not all(isinstance(tensor, torch.Tensor) for tensor in tensors)
                or not query.is_cuda or query.ndim != 4 or key.shape != query.shape
                or value.ndim != 4 or query.shape[1] != 1
                or not all(tensor.device == query.device for tensor in tensors)
                or not all(tensor.dtype == torch.float16 for tensor in (query, key, value, beta))
                or g.dtype != torch.float32 or state.dtype != torch.float32 or not state.is_contiguous()):
            return self.reference(query, key, value, **kwargs)
        batch, _, heads, keys = query.shape
        values = value.shape[-1]
        if (not all(size > 0 for size in (batch, heads, keys, values))
                or value.shape[:3] != query.shape[:3]
                or g.shape != query.shape[:3] or beta.shape != query.shape[:3]
                or state.shape != (batch, heads, keys, values)):
            return self.reference(query, key, value, **kwargs)
        return _decode(query, key, value, g, beta, state, kwargs.get('use_qk_l2norm_in_kernel', False))
