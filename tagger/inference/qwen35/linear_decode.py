"""Group independent Gated DeltaNet projections during single-token decoding."""
from __future__ import annotations

from types import MethodType

import torch

from ..qwen3vl.matrices.projections import project
from .convolution import prepare


def _project(value, first, second):
    outputs = project(value, first.matrix, second.matrix, optimized=True)
    return tuple(projection.reorder_output(output)
                 for output, projection in zip(outputs, (first, second)))


def _decode(self, hidden_states, cache_params=None, attention_mask=None, **kwargs):
    if (hidden_states.shape[1] != 1 or cache_params is None or attention_mask is not None
            or not cache_params.has_previous_state(self.layer_idx)):
        return self._separate_forward(hidden_states, cache_params=cache_params,
                                      attention_mask=attention_mask, **kwargs)
    batch = hidden_states.shape[0]
    state = cache_params.layers[self.layer_idx]
    mixed, z = _project(hidden_states, self.in_proj_qkv, self.in_proj_z)
    b, a = _project(hidden_states, self.in_proj_b, self.in_proj_a)
    query, key, value = prepare(self, mixed, state)
    from .kernels.gates import decode_gates

    beta, g = decode_gates(a, b, self.A_log, self.dt_bias)
    output, recurrent = self.recurrent_gated_delta_rule(
        query, key, value, g=g, beta=beta, initial_state=state.recurrent_states[0],
        output_final_state=True, use_qk_l2norm_in_kernel=True)
    cache_params.update_recurrent_state(recurrent, self.layer_idx)
    if (self._norm_output_heads is not None and output.is_cuda and output.dtype == torch.float16
            and self.norm.weight.dtype == torch.float16 and z.dtype == torch.float16):
        from .kernels.normalization import normalize

        output = normalize(output.reshape(-1, self.head_v_dim), self.norm.weight,
                           self.norm.variance_epsilon, z.reshape(-1, self.head_v_dim),
                           output_heads=self._norm_output_heads)
        return self.out_proj.matrix(output.reshape(batch, 1, -1))
    output = self.norm(output.reshape(-1, self.head_v_dim), z.reshape(-1, self.head_v_dim))
    return self.out_proj(output.reshape(batch, 1, -1))


def configure(attention):
    from .matrices import HeadProjection
    from ..qwen3vl.matrices.gguf import GGUFMatrix

    projections = (attention.in_proj_qkv, attention.in_proj_z, attention.in_proj_b, attention.in_proj_a)
    if all(isinstance(projection, HeadProjection) and not projection.input_order
           and isinstance(projection.matrix, GGUFMatrix) and projection.matrix.optimized
           for projection in projections):
        attention._norm_output_heads = None
        output = attention.out_proj
        if isinstance(output, HeadProjection) and output.input_order:
            heads, key_heads, width = attention.num_v_heads, attention.num_k_heads, attention.head_v_dim
            expected = torch.arange(heads * width, device=output.order.device).reshape(
                key_heads, heads // key_heads, width).transpose(0, 1).reshape(-1)
            if torch.equal(output.order, expected):
                attention._norm_output_heads = (heads, key_heads)
        attention._separate_forward = attention.forward
        attention.forward = MethodType(_decode, attention)
