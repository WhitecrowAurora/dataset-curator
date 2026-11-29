"""Model-local rotary fusion with the reference vision and text rounding."""
from __future__ import annotations

import inspect
from types import FunctionType, MethodType

import torch


def vision(q, k, cos, sin):
    from transformers.models.qwen3_5.modeling_qwen3_5 import apply_rotary_pos_emb_vision

    if (not q.is_cuda or torch.is_grad_enabled() or q.dtype != torch.float16 or k.dtype != torch.float16
            or q.ndim != 3 or q.shape != k.shape or not q.numel() or q.shape[-1] % 2
            or cos.shape != (q.shape[0], q.shape[-1]) or sin.shape != cos.shape
            or any(value.device != q.device or value.layout != torch.strided for value in (q, k, cos, sin))
            or any(value.dtype not in (torch.float16, torch.bfloat16, torch.float32) for value in (cos, sin))):
        return apply_rotary_pos_emb_vision(q, k, cos, sin)
    from .kernels.rotary import vision as fused

    return fused(q, k, cos, sin)


def language(q, k, cos, sin, unsqueeze_dim=1):
    from transformers.models.qwen3_5.modeling_qwen3_5 import apply_rotary_pos_emb

    if (not q.is_cuda or torch.is_grad_enabled() or unsqueeze_dim != 1
            or any(value.dtype != torch.float16 or value.device != q.device
                   or value.layout != torch.strided for value in (q, k, cos, sin))
            or q.ndim != 4 or k.ndim != 4 or cos.ndim != 3 or sin.shape != cos.shape
            or not q.numel() or not k.numel() or q.shape[0] != k.shape[0]
            or q.shape[2:] != k.shape[2:] or cos.shape[:2] != (q.shape[0], q.shape[2])
            or not 0 < cos.shape[-1] <= q.shape[-1] or cos.shape[-1] % 2):
        return apply_rotary_pos_emb(q, k, cos, sin, unsqueeze_dim)
    from .kernels.rotary import language as fused

    return fused(q, k, cos, sin)


def _bind(attention, name, function):
    original = inspect.unwrap(attention.forward)
    original = getattr(original, '__func__', original)
    # Copy the currently bound namespace, including this model's SDPA dispatch.
    namespace = dict(original.__globals__)
    namespace[name] = function
    forward = FunctionType(original.__code__, namespace, original.__name__,
                           original.__defaults__, original.__closure__)
    forward.__kwdefaults__ = original.__kwdefaults__
    attention.forward = MethodType(forward, attention)


def configure(model):
    for block in model.model.visual.blocks:
        _bind(block.attn, 'apply_rotary_pos_emb_vision', vision)
    for layer in model.model.language_model.layers:
        if hasattr(layer, 'self_attn'):
            _bind(layer.self_attn, 'apply_rotary_pos_emb', language)
