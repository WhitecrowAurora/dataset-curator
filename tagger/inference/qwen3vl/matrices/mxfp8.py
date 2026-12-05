"""Compact MXFP8 checkpoint matrices with mandatory hardware block scaling."""
from __future__ import annotations
import torch
from torch import nn


class MXFP8Matrix(nn.Module):
    backend="cublasLt/mxfp8/VEC32_UE8M0/sm120"

    def __init__(self,weight,scale,*,optimized=True):
        super().__init__()
        if weight.dtype!=torch.float8_e4m3fn or weight.ndim!=2:
            raise ValueError("MXFP8 requires a two-dimensional E4M3 weight tensor")
        if scale.dtype!=torch.uint8 or tuple(scale.shape)!=(weight.shape[0],weight.shape[1]//32):
            raise ValueError("MXFP8 requires one raw uint8 E8M0 scale per 32 K elements")
        if weight.shape[0]%16 or weight.shape[1]%128:
            raise ValueError("MXFP8 requires N divisible by 16 and K divisible by 128")
        if bool(torch.any(scale==255)):
            raise ValueError("NaN E8M0 scale in MXFP8 checkpoint")
        from ..kernels.mxfp8 import pack_scales
        self.out_features,self.in_features=weight.shape
        self.optimized=optimized
        self.register_buffer("weight",weight.contiguous())
        self.register_buffer("scale_inv",scale.contiguous())
        self.register_buffer("scale_blocked",pack_scales(scale))

    def forward(self,x):
        if not self.optimized:
            raise RuntimeError("MXFP8 has no software execution fallback; enable native optimized execution")
        from ..kernels.mxfp8 import linear
        return linear(x,self.weight,self.scale_blocked)


class MXFP8Group(nn.Module):
    """One packed matrix for projections with a shared activation.

    ``weight`` and ``scale`` must already be concatenated along their raw N
    dimension. Swizzled scales cannot be concatenated: their padding and tile
    addresses depend on the combined matrix shape.
    """

    def __init__(self, weight, scale, widths, *, optimized=True):
        super().__init__()
        widths = tuple(int(width) for width in widths)
        if len(widths) < 2 or any(width <= 0 or width % 16 for width in widths):
            raise ValueError("MXFP8 groups require aligned positive projection widths")
        if sum(widths) != weight.shape[0]:
            raise ValueError("MXFP8 group widths must cover the concatenated N dimension")
        # Construct exactly one physical representation. Taking its buffers
        # retains no references to the original, separate checkpoint tensors.
        packed = MXFP8Matrix(weight, scale, optimized=optimized)
        self.widths = widths
        self.out_features, self.in_features = packed.out_features, packed.in_features
        self.optimized = optimized
        self.register_buffer("weight", packed.weight)
        self.register_buffer("scale_inv", packed.scale_inv)
        self.register_buffer("scale_blocked", packed.scale_blocked)

    def projections(self):
        return tuple(MXFP8Projection(self, index) for index in range(len(self.widths)))

    def forward(self, x):
        if not self.optimized:
            raise RuntimeError("MXFP8 has no software execution fallback; enable native optimized execution")
        from ..kernels.mxfp8 import linear_packed_group

        return linear_packed_group(x, self)


class MXFP8Projection(MXFP8Matrix):
    """A logical projection whose tensors are views of one registered owner.

    The parent attention/MLP registers the owner once. This wrapper deliberately
    has no buffers or child modules, so state_dict and device movement do not
    retain separate weight/scale copies for every logical projection.
    """

    def __init__(self, group, index):
        nn.Module.__init__(self)
        object.__setattr__(self, "_group", group)
        self.group_index = index
        self.start = sum(group.widths[:index])
        self.out_features, self.in_features = group.widths[index], group.in_features
        self.optimized = group.optimized

    @property
    def group(self):
        return self._group

    @property
    def weight(self):
        return self.group.weight.narrow(0, self.start, self.out_features)

    @property
    def scale_inv(self):
        return self.group.scale_inv.narrow(0, self.start, self.out_features)

    @property
    def scale_blocked(self):
        # This is the owner's complete packed grid, not an independently
        # addressable projection scale grid. Dispatch must use the whole group.
        return self.group.scale_blocked

    def _apply(self, fn, recurse=True):
        # Keep standalone projection.to(...) useful too. During parent.to(...)
        # later visits to the shared owner are same-device no-ops, and tensor
        # properties always resolve to its current buffers rather than stale views.
        self.group._apply(fn, recurse=recurse)
        return self

    def forward(self, x):
        return self.group(x)[self.group_index]
