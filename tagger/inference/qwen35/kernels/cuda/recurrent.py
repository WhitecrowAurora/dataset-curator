"""Fuse recurrence products while retaining Torch's FP32 reduction order."""
from __future__ import annotations

import ctypes as C
from pathlib import Path

import torch

from ....qwen3vl.kernels.cuda.runtime import get_runtime


def _pointer(tensor):
    return C.c_void_p(tensor.data_ptr())


class Recurrent:
    def __init__(self, reference):
        self.reference = reference

    def __call__(self, query, key, value, g, beta, initial_state, output_final_state,
                 use_qk_l2norm_in_kernel=False):
        # Torch's reduction order depends on strides; keep unusual state layouts
        # on the reference path instead of changing their floating-point result.
        if (not query.is_cuda or query.shape[1] != 1 or query.dtype != torch.float16
                or initial_state is None or initial_state.dtype != torch.float32
                or not initial_state.is_contiguous()):
            return self.reference(query, key, value, g, beta, initial_state, output_final_state,
                                  use_qk_l2norm_in_kernel=use_qk_l2norm_in_kernel)
        runtime = get_runtime(Path(__file__).with_suffix(".cu"), ("decay_product", "update_product"))
        if runtime is None:
            return self.reference(query, key, value, g, beta, initial_state, output_final_state,
                                  use_qk_l2norm_in_kernel=use_qk_l2norm_in_kernel)
        if use_qk_l2norm_in_kernel:
            query = query * torch.rsqrt((query * query).sum(-1, keepdim=True) + 1e-6)
            key = key * torch.rsqrt((key * key).sum(-1, keepdim=True) + 1e-6)
        query, key, value, beta, g = [
            x.transpose(1, 2).contiguous().float() for x in (query, key, value, beta, g)]
        query = query * (1 / query.shape[-1] ** 0.5)
        state = initial_state
        batch, heads, keys, values = state.shape
        decay = g.exp()
        product = torch.empty_like(state)
        updated = torch.empty_like(state)
        dimensions = [C.c_int(batch * heads), C.c_int(keys), C.c_int(values)]
        grid = ((state.numel() + 255) // 256, 1, 1)
        with torch.cuda.device(query.device):
            stream = torch.cuda.current_stream(query.device).cuda_stream
            functions = runtime.functions(query.device, 0)
            runtime.call(functions["decay_product"], grid, 256, stream,
                         [_pointer(x) for x in (state, decay, key, product)] + dimensions)
            memory = product.sum(-2)
            runtime.call(functions["update_product"], grid, 256, stream,
                         [_pointer(x) for x in (state, decay, key, query, value, beta, memory, updated, product)]
                         + dimensions)
            output = product.sum(-2).unsqueeze(1).to(torch.float16)
        return output, updated if output_final_state else None
