"""SM120 MXFP8: fused activation conversion and cuBLASLt block-scaled GEMM.

E8M0 buffers contain raw bytes throughout storage, upload and GEMM. A dtype
view names their interpretation for PyTorch; it never converts their values.
GEMM is supplied by cuBLASLt, never by a software scaled dot-product loop.
"""
from __future__ import annotations

import torch
import torch.nn.functional as F
import triton
import triton.language as tl

BACKEND = "cublasLt/mxfp8/VEC32_UE8M0/sm120"


def require_device(device):
    if device.type != "cuda" or torch.cuda.get_device_capability(device) != (12, 0):
        raise RuntimeError("MXFP8 hardware execution requires an SM120 CUDA GPU; no software fallback")
    version = tuple(int(part) for part in (torch.version.cuda or "0.0").split(".")[:2])
    if version < (12, 8) or not hasattr(F, "scaled_mm"):
        raise RuntimeError("MXFP8 requires CUDA >=12.8 and PyTorch block-scaled scaled_mm")


def pack_scales(scale):
    """One-time byte permutation into cuBLASLt's 128x4 scale tile layout."""
    if scale.dtype != torch.uint8 or scale.ndim != 2:
        raise ValueError("MXFP8 scale storage must be a two-dimensional uint8 E8M0 grid")
    rows, groups = scale.shape
    padded_rows, padded_groups = triton.cdiv(rows, 128)*128, triton.cdiv(groups, 4)*4
    padded = torch.full((padded_rows,padded_groups),127,dtype=torch.uint8,device=scale.device)
    padded[:rows,:groups] = scale
    return (padded.view(padded_rows//128,128,padded_groups//4,4)
            .permute(0,2,1,3).reshape(-1,4,32,4).transpose(1,2)
            .reshape(-1).contiguous())


@triton.jit(do_not_specialize=["M", "MP"])
def _quantize_pack(X,Q,S,M,K:tl.constexpr,MP,KG:tl.constexpr):
    rows=tl.program_id(0)*4+tl.arange(0,4)
    cols=tl.program_id(1)*128+tl.arange(0,128)
    value=tl.load(X+rows[:,None]*K+cols[None,:],(rows[:,None]<M)&(cols[None,:]<K),0).to(tl.float32)
    blocks=tl.reshape(value,(4,4,32))
    maximum=tl.max(tl.abs(blocks),2)
    ratio=tl.div_rn(maximum,448.0)
    bits=ratio.to(tl.int32,bitcast=True)
    exponent=(bits>>23)+((bits&0x7fffff)!=0).to(tl.int32)
    exponent=tl.where(ratio<=2.938735877055719e-39,0,exponent)
    exponent=tl.minimum(exponent,254)
    exponent=tl.where(maximum==0,127,exponent)
    # Scaling is transient register arithmetic used to form FP8 values. The
    # only stored scales are compact E8M0 bytes, consumed by block-scaled MMA.
    scale=tl.exp2(exponent.to(tl.float32)-127.0)
    quantized=tl.div_rn(blocks,scale[:,:,None])
    quantized=tl.minimum(tl.maximum(quantized,-448.0),448.0)
    tl.store(Q+rows[:,None]*K+cols[None,:],tl.reshape(quantized,(4,128)),
             (rows[:,None]<MP)&(cols[None,:]<K))
    groups=tl.program_id(1)*4+tl.arange(0,4)
    offsets=(rows[:,None]//128)*(KG//4)*512+(groups[None,:]//4)*512
    offsets+=(rows[:,None]%32)*16+((rows[:,None]%128)//32)*4+groups[None,:]%4
    tl.store(S+offsets,exponent.to(tl.uint8),groups[None,:]<KG)


def quantize_activations(x):
    require_device(x.device)
    if x.dtype not in (torch.float16,torch.bfloat16) or x.shape[-1]%128:
        raise ValueError("MXFP8 activations require FP16/BF16 with K divisible by 128")
    flat=x.reshape(-1,x.shape[-1]).contiguous()
    m,k=flat.shape
    mp=triton.cdiv(m,16)*16
    scale_rows=triton.cdiv(mp,128)*128
    groups=k//32
    q=torch.empty((mp,k),device=x.device,dtype=torch.float8_e4m3fn)
    scales=torch.empty(scale_rows*groups,device=x.device,dtype=torch.uint8)
    with torch.cuda.device(x.device):
        _quantize_pack[(scale_rows//4,k//128)](flat,q,scales,m,k,mp,groups,
                                            num_warps=4,enable_fp_fusion=False)
    return q,scales,m


def gemm(q,scales,weight,weight_scales,*,dtype=torch.float16):
    # Explicit recipes prevent accidentally selecting ordinary FP8 row scaling.
    return F.scaled_mm(q,weight.T,
        scales.view(torch.float8_e8m0fnu),F.ScalingType.BlockWise1x32,
        weight_scales.view(torch.float8_e8m0fnu),F.ScalingType.BlockWise1x32,
        F.SwizzleType.SWIZZLE_32_4_4,F.SwizzleType.SWIZZLE_32_4_4,
        output_dtype=dtype,use_fast_accum=False)


def linear(x,weight,weight_scales):
    q,scales,m=quantize_activations(x)
    result=gemm(q,scales,weight,weight_scales,dtype=x.dtype)
    return result[:m].reshape(*x.shape[:-1],weight.shape[0])


def linear_packed_group(x,group):
    """One GEMM over N-concatenated weights, returning storage-sharing views."""
    q,scales,m=quantize_activations(x)
    result=gemm(q,scales,group.weight,group.scale_blocked,dtype=x.dtype)
    combined=result[:m].view(*x.shape[:-1],group.out_features)
    return combined.split(group.widths,dim=-1)


def linear_group(x,matrices):
    group=getattr(matrices[0],"group",None)
    if (group is not None and len(matrices)==len(group.widths)
            and all(getattr(matrix,"group",None) is group and matrix.group_index==index
                    for index,matrix in enumerate(matrices))):
        return linear_packed_group(x,group)
    if any(getattr(matrix,"group",None) is not None for matrix in matrices):
        # A projection's packed scales belong to its entire group. Individual
        # or reordered calls must use its group-aware forward, never pair a
        # sliced weight with that full packed scale buffer.
        return tuple(matrix(x) for matrix in matrices)
    # Unmerged checkpoint matrices retain the original quantize-once path.
    q,scales,m=quantize_activations(x)
    return tuple(gemm(q,scales,matrix.weight,matrix.scale_blocked,dtype=x.dtype)[:m]
                 .reshape(*x.shape[:-1],matrix.out_features) for matrix in matrices)
