"""配置层：把「硬件 + 分档表」解析成一个可直接启动的运行 profile。

设计原则：
- 硬件的限制是硬的（没有 FP8 tensor core 就是没有），配置写了也会被拒。
  宁可启动时明确报错，也不要跑起来之后发现走了反量化路径、慢一倍还没人知道。
- 模型是可换的（4B / 8B 都支持），分档表决定哪张卡跑哪个。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .bucket import Bucket, compute_buckets
from .hardware import GPUInfo


class ConfigError(Exception):
    """配置或硬件不满足要求。启动前就要抛出，不要带病运行。"""


# 分档表的默认位置。web/UI 与 CLI 必须指向同一份，否则界面上填的默认值
# 和命令行读到的配置分叉。之前 web 侧传了 None，Path(None) 抛 TypeError
# 被 except 吞掉，界面永远显示代码里的兜底值。
DEFAULT_TIERS = "configs/tiers.yaml"

# 「模型管理」页写的那份覆盖清单。单独一个文件，不回写 tiers.yaml：
# 那份是手写配置，注释和排版都是口径的一部分，程序化改写迟早把说明吃掉。
# 结构见 load_model_overlay()；文件不存在 = 没有任何覆盖。
MODEL_OVERLAY = "configs/models.json"


@dataclass(slots=True)
class ModelSpec:
    key: str
    path: str
    revision: str | None
    family: str
    quantized_path: str | None
    precision: str
    # GGUF 路径（相对仓库根）。只有 engine=llamacpp 才用；
    # 与 quantized_path 是两套东西：前者是给 llama.cpp 的成品权重，
    # 后者是给 vLLM 的 compressed-tensors 目录，互相不能替代。
    gguf: str = ""
    mmproj: str = ""
    # 同一份权重的多个 GGUF 量化档：{"q4": path, "q6": path}。选哪个档
    # 由 precision 决定（q4/q6...），缺省回落到上面的 gguf。这是"同一模型
    # 换压缩比"，与换模型是两回事：显存差一倍，输出质量差一点。
    gguf_quants: dict[str, str] | None = None

    @property
    def resolved_path(self) -> str:
        """优先用量化后的本地/远端路径，没有则回退到原始模型。"""
        return self.quantized_path or self.path

    @property
    def revision_tag(self) -> str:
        rev = (self.revision or "unpinned")[:8]
        return f"{self.key}@{rev}"

    @property
    def model_id(self) -> str:
        """写进 provenance 的模型指纹。precision 也算在内，因为换精度等于换一代数据。"""
        return f"{self.revision_tag}/{self.precision}"


@dataclass(slots=True)
class TierSpec:
    name: str
    vram_min: float
    vram_max: float
    model: str
    precision: str | None = None
    max_model_len: int = 8192
    max_num_seqs: int = 8
    # llama.cpp 的分档推算槽位（-np）。与 max_num_seqs 同义但不能混用：
    # max_num_seqs 是 vLLM 的连续批处理上限，llama.cpp 根本没有那条参数，
    # 它的等价物是 --parallel。两者都给一个数，是为了"分档表同时服务两个引擎"
    # 时不至于逼用户按引擎手改表。
    # 0 / 缺省 = 不写，由 nl_engine.SLOT_TIERS 按显存推。
    slots: int = 0
    # 单步最多处理多少 token（prefill + decode 合计）。0 = 用 vLLM 默认。
    max_num_batched_tokens: int = 0
    cc_min: tuple[int, int] | None = None
    note: str = ""


# 对外只暴露三档。它们不是"同一件事的三个数字"，落到 vLLM 上是三条不同的路：
#   bf16  —— 不传 --quantization，按权重自带 dtype 加载（最稳，显存最贵）
#   fp8   —— 传 --quantization fp8，由 vLLM 在线把权重转成 FP8（Ada 起）
#   w4a16 —— 权重以 4bit 存、激活仍 16bit；必须已有 AWQ/GPTQ 量化权重
QUANT_PRECISIONS = ("bf16", "fp8", "w4a16")

# llama.cpp 的 GGUF 档位。f16 是**未压缩**的完整权重（8B 约 15.6 GB），
# 也是默认档：质量口径优先，谁嫌慢/嫌占显存就自己量化成下面几档。
# Q4_K_M 是吞吐/质量的分水岭，Q6_K 显存约 1.4× Q4 但长尾 tag 更稳，
# Q8_0 基本等于原精度（16G 卡放不下 8B 的 Q8）。
GGUF_PRECISIONS = ("f16", "q4", "q5", "q6", "q8")


def normalize_quant_precision(value: str | None, *, engine: str | None = None) -> str | None:
    """归一化精度名称。None 或空串表示"没指定"。"""
    if value is None:
        return None
    key = str(value).strip().lower()
    if not key:
        return None
    if key in ("bf16", "bfloat16"):
        return "bf16"
    if key in ("fp16", "float16"):
        if engine is not None and engine != "native":
            raise ConfigError(f"未知精度档位: {value!r}。FP16 safetensors 请使用专用引擎。")
        return "fp16"
    if key in ("int8", "w8a8"):
        if engine is not None and engine != "native":
            raise ConfigError(f"未知精度档位: {value!r}。INT8 请使用专用引擎。")
        return "int8"
    if key in ("fp8", "fp8_e4m3", "fp8_dynamic"):
        return "fp8"
    if key == "mxfp8":
        if engine is not None and engine != "native":
            raise ConfigError("MXFP8 请使用 lulynx 专用引擎。")
        return "mxfp8"
    if key in ("w4a16", "int4", "awq", "gptq"):
        return "w4a16"
    # GGUF 的量化档（llama.cpp 专用）：q4/q5/q6/q8 原样保留。它与上面三档
    # 不是一回事——那是"vLLM 怎么加载"，这是"权重文件本身压到几位"。
    # 保留原值是因为它还要用来挑文件（见 nl_engine.resolve_weights）。
    if key in GGUF_PRECISIONS:
        return key
    raise ConfigError(
        f"未知精度档位: {value!r}。可选：bf16 / fp8 / mxfp8 / w4a16，"
        f"或 GGUF 档 {' / '.join(GGUF_PRECISIONS)}；专用引擎另支持 fp16 / int8。")


def detect_quant_method(model: "ModelSpec") -> str | None:
    """推断 4bit 权重是哪种格式，供 vLLM 的 --quantization 使用。

    返回 None = 交给 vLLM 读权重里的 quantization_config 自己判断。只在证据
    明确时才返回名字：把 AWQ 权重标成 gptq 会让服务启动直接失败，而那句报错
    里只有形状/键名，离真正原因很远。
    """
    marks = f"{model.precision or ''} {model.quantized_path or ''}".lower()
    if "gptq" in marks:
        return "gptq"
    if "awq" in marks:
        return "awq"
    return None


@dataclass(slots=True)
class RunProfile:
    """一个可以直接用来起服务的完整配置。"""

    tier: str
    model: ModelSpec
    precision: str
    max_pixels: int
    max_model_len: int
    max_num_seqs: int
    # 0 = 不传 --max-num-batched-tokens，沿用 vLLM 默认（v1 是 8192）
    max_num_batched_tokens: int
    gpu_memory_utilization: float
    temperature: float
    top_p: float
    max_tokens: int
    request_timeout_s: int
    device_name: str
    vram_gb: float
    # llama.cpp 的 -np（每卡槽位数）。0 = 不指定，由 nl_engine 按显存推。
    # 与 max_num_seqs 分开存，但**默认同值**：`--max-num-seqs 12` 在
    # llama.cpp 上就该得到 12 个槽位（Bug 1：以前它只落到 profile 上，
    # 而 build_command 只认 slots_override，用户传了等于没传）。
    # 放在 buckets 之前是因为 dataclass 不允许"带默认值的字段"排在
    # 无默认值字段前面，而这些字段都在构造末尾、无默认值的都在前面。
    slots: int = 0
    # 分桶表。max_pixels 是总预算，buckets 是这预算在五种宽高比下的具体落点。
    # 空列表表示只用单一尺寸，不分桶。
    buckets: list[Bucket] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def model_id(self) -> str:
        return f"{self.model.revision_tag}/{self.precision}"

    @property
    def quantization(self) -> str | None:
        """vLLM 启动时的 --quantization 值；None = 不传。

        这是一个**能力**而不是意图：precision=w4a16 却没有 quantized_path 时
        返回 None，服务实际按 bf16 加载。不做静默降级——resolve_profile 会在
        warnings 里写清，页面上看得见。
        """
        p = normalize_quant_precision(self.precision) or "bf16"
        if p == "fp8":
            return "fp8"
        if p == "w4a16" and self.model.quantized_path:
            return detect_quant_method(self.model)
        return None

    @property
    def weights_path(self) -> str:
        """这次实际加载哪套权重。

        bf16 / fp8 必须用**原始**权重：quantized_path 只表示"另有一份 4bit
        版本"，不代表这次就要用它。否则页面上选 BF16、实际却加载了 4bit，
        等于换了一代数据还看不出来。只有 W4A16 档（含分档表写的 int4/awq/
        gptq）且量化权重存在时才切过去。
        """
        p = normalize_quant_precision(self.precision) or "bf16"
        if p == "w4a16" and self.model.quantized_path:
            return self.model.quantized_path
        return self.model.path

    @property
    def weight_quantized(self) -> bool:
        """W4A16 档是否真的有 4bit 权重可用。

        与 quantization 分开：compressed-tensors 的产物不需要显式
        --quantization（vLLM 读 config.json 自己认），但权重确实已经压过。
        页面要靠这个区分"真 4bit"和"选了 W4A16 却回退 BF16"。
        """
        if normalize_quant_precision(self.precision) != "w4a16":
            return True
        return bool(self.model.quantized_path)

    @property
    def bucket_spec(self) -> str:
        """写进 provenance 的分桶指纹。换桶等于换一套数据分布。"""
        if not self.buckets:
            return "none"
        return "+".join(f"{b.name}:{b.width}x{b.height}" for b in self.buckets)

    def summary(self) -> str:
        lines = [
            f"tier          : {self.tier}",
            f"device        : {self.device_name} ({self.vram_gb} GiB)",
            f"model         : {self.weights_path}",
            f"model_id      : {self.model_id}",
            f"precision     : {self.precision}",
            f"max_pixels    : {self.max_pixels}",
            f"max_model_len : {self.max_model_len}",
            f"max_num_seqs  : {self.max_num_seqs}",
            # 两个引擎的并发不是一个字段：vLLM 连续批处理看上面那行，
            # llama.cpp 只认 -np。都打出来，用户才对得上自己传的参数。
            f"slots         : {self.slots or 'auto'}",
        ]
        if self.max_num_batched_tokens:
            lines.append(f"max_batched   : {self.max_num_batched_tokens}")
        if self.buckets:
            lines.append("buckets       :")
            lines.extend(f"  {b.describe(self.max_pixels)}" for b in self.buckets)
        if self.warnings:
            lines.append("warnings      :")
            lines.extend(f"  - {w}" for w in self.warnings)
        return "\n".join(lines)


def _parse_cc(value: Any) -> tuple[int, int] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return (int(value[0]), int(value[1]))
    text = str(value).strip()
    if not text:
        return None
    major, _, minor = text.partition(".")
    return (int(major), int(minor or 0))


def _check_precision_supported(precision: str, gpu: GPUInfo,
                               model_key: str = "") -> None:
    """精度与硬件的硬性校验。不兼容就抛错，不做静默降级。"""
    p = precision.lower()
    if p in ("fp8", "fp8_e4m3", "fp8_dynamic"):
        if not gpu.supports_fp8:
            raise ConfigError(
                f"{gpu.name} (compute capability {gpu.cc_str}) 不支持 FP8 tensor core。"
                f"FP8 需要 CC >= 8.9（Ada / Hopper / Blackwell 起）。"
                f"请改用 int4 或 bf16。"
            )
    elif p in ("fp4", "nvfp4"):
        if not gpu.supports_fp4:
            raise ConfigError(
                f"{gpu.name} (CC {gpu.cc_str}) 不支持 FP4。NVFP4 需要 Blackwell (CC >= 12.0)。"
            )
    elif p == "mxfp8":
        if not gpu.supports_mxfp8:
            raise ConfigError(
                f"{gpu.name} (CC {gpu.cc_str}) 不支持 MXFP8。此格式需要 SM120（RTX 50 系）。"
            )
    elif p in ("int4", "awq", "gptq", "w4a16"):
        if not gpu.supports_int4:
            raise ConfigError(f"{gpu.name} 太旧，不支持 int4 反量化推理。")
    elif p in GGUF_PRECISIONS and p != "f16":
        # GGUF 量化档由 llama.cpp 反量化，显存与算力门槛比 vLLM 低得多；
        # 装不装得下由文件大小决定，警告交给 _estimate_vram_headroom_check。
        return
    elif p in ("bf16", "bfloat16", "fp16", "f16"):
        # f16（GGUF 的完整权重）与 bf16 是同一档显存开销，一起按"装不装得下"判。
        # 只检查装得下，不检查算力。装不装得下由**模型**决定（8B 的 bf16
        # 权重就要 16GB），之前错查显卡型号里有没有 "8b"——显卡名里永远
        # 没有，于是任何卡都按 16GB 那档放行。
        need = 20.0 if "8b" in model_key.lower() else 16.0
        if gpu.vram_gb < need * 0.6:
            raise ConfigError(
                f"{gpu.name} 只有 {gpu.vram_gb} GiB，跑 {model_key or 'bf16 模型'} "
                f"的完整权重很可能 OOM。建议改用 q4（GGUF 量化档，需先在"
                f"「模型管理」页压出来）或换更大的卡。"
            )
    else:
        raise ConfigError(f"未知精度档位: {precision}")


def _estimate_vram_headroom_check(profile: RunProfile, gpu: GPUInfo) -> list[str]:
    """粗估显存，给一条警告而不是硬拦截（估算不准，实测为准）。"""
    warns: list[str] = []
    small = "4b" in profile.model.key.lower()
    tb = 0.5 if small else 1.0  # 每 B 参数 int4 约 0.5GB
    if profile.precision.lower() in ("bf16", "bfloat16", "fp16", "f16"):
        tb = 2.2 if small else 4.4
    elif "fp8" in profile.precision.lower() or profile.precision == "int8":
        tb = 1.1 if small else 2.2
    elif (profile.precision.lower() in ("int4", "awq", "gptq", "w4a16")
          and not profile.model.quantized_path):
        # 4bit 档但没量化权重 = 实际按 bf16 加载。按 int4 估算会乐观一倍，
        # 正好把最该提醒的 OOM 风险藏起来。
        tb = 2.2 if small else 4.4

    approx = tb * 4 + 2.5  # 权重 + KV + 激活 + 框架余量
    if approx > gpu.vram_gb * 0.95:
        warns.append(
            f"粗估需要约 {approx:.1f} GiB 显存，本卡 {gpu.vram_gb} GiB，可能 OOM。"
            f"建议降低 max_model_len，或把权重压成 q4/q6 再用（默认档是完整权重）。"
        )
    return warns


def parse_caption_chars(value) -> tuple[int, int] | None:
    """把各种写法归一成 (下限, 上限)，空值 → None。

    接受 `"250-500"`、`[250, 500]`、`(250, 500)`、`None`、`0`。
    越界（<100 或 >3000）一律报错：那已经不是"调长度"，而是把任务改成了
    别的形态 —— 100 字符塞不下 prompt 要求的六段要素。
    """
    if value is None or value == 0 or value == "" or value == []:
        return None
    if isinstance(value, str):
        parts = value.replace("，", ",").replace("~", "-").replace(",", "-").split("-")
        if len(parts) != 2:
            raise ConfigError(f"caption_chars 要写成 '下限-上限'，收到 {value!r}")
        try:
            lo, hi = int(parts[0]), int(parts[1])
        except ValueError:
            raise ConfigError(
                f"caption_chars 两边必须是整数，收到 {value!r}") from None
    else:
        try:
            lo, hi = int(value[0]), int(value[1])
        except (TypeError, ValueError, IndexError):
            raise ConfigError(
                f"caption_chars 要是一对数，收到 {value!r}") from None
    if not 100 <= lo < hi <= 3000:
        raise ConfigError(
            f"caption_chars 要求 100 ≤ 下限 < 上限 ≤ 3000，收到 {lo}-{hi}。\n"
            f"低于 100 塞不下 prompt 要求的六段要素（主体/外观/环境/构图/光线/文字）；"
            f"高于 3000 会让单张耗时翻几倍。")
    return lo, hi


def _as_flag(value: Any, default: bool) -> bool:
    """配置里的布尔开关。None = 用默认值。

    yaml 的 false 会被解析成 bool，但 WebUI/命令行传进来的常是字符串
    "false" / "0" / "no"，而 `bool("false")` 是 True——直接套 bool()
    会让"显式关掉"变成"开着"，这种错只在跑完一批之后才看得出。
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in ("", "0", "false", "no", "off", "none")


# 图中文字规则的默认文件（`prompts/` 下的文件名，不带后缀）。
#
# ★为什么默认开：混批（一个包里有的图有字、有的没有）不可能在中途改开关，
#   而文字条款的措辞本身就是条件式的（"any text visible" / "图中文字"），
#   无文字的图没有可转写的东西，规则自然不生效。所以"一律带上"才是正确默认，
#   关掉只应发生在"这批图肯定没字、连提都不想提"的场合。
DEFAULT_TEXT_RULES = "图中文字规则"


@dataclass(slots=True)
class OutputSpec:
    """产出什么、多长。决定一次打标要生成哪些字段。

    NL 下限用于发现过短回复，上限用于长度引导与提示，不因超过它判废。
    最终训练文本由 text_encoding 按真实 tokenizer 执行 512 token 硬上限。
    tag 数量仍按配置的上下限筛选。
    """

    # both | nl | tag
    mode: str = "both"
    nl_min_tokens: int = 32
    nl_max_tokens: int = 256
    tag_min_count: int = 12
    tag_max_count: int = 160
    # 描述长度的引导值（字符区间），不作为最终训练文本的裁剪边界。
    # None = 按 token 区间派生（400 ~ min(1200, max_tokens*4)），即今天的默认行为。
    # ★改它等于改产出分布，必须进 provenance/fingerprint，否则两批数据无法判断同源。
    #   实测（Q4 8B，126 张）：400-1024 → 250-500 时字数 −33%、延迟 −36%，
    #   而要素覆盖只掉 2~3pp（见 devtools/nl-quant-ab.md §5.2）。
    caption_chars: tuple[int, int] | None = None
    # 中文 NL 的比例（0~1）。按 (seed, image_id) 抽签，抽中的图用中文指令写
    # caption；tag 段永远是英文 danbooru，不受它影响——中文 tag 在训练侧没有
    # 对应词表，混进去只是脏数据。
    # ★它改变产出分布，与 caption_chars 同级，必须进缓存指纹/ provenance
    #   （client._cache_fingerprint 已含）。默认 0 = 全英文，老批次的复现不受影响。
    caption_zh_ratio: float = 0.0
    # 图中文字规则用 `prompts/` 下的哪一份（文件名不带后缀）。空 = 这批不加
    # 图中文字约束。规则是 markdown，主创自己改措辞不用动代码。
    # ★它进缓存指纹与 provenance：换了规则文本就是换了指令，两批不能混。
    # ★默认开。混批里不可能中途改开关，且文字条款的措辞是条件式的，无文字的
    #   图不会被它影响；显式写 `text_rules: ""` 才是关掉（见 from_dict）。
    text_rules: str = DEFAULT_TEXT_RULES
    # tag 数量达不到下限时的**降阈值重筛**（0 = 关，行为与老版本完全一致）。
    # 为什么不是"重跑一遍"：CPU 分类头是确定性的（同图同权重分数不变），
    # 重跑只会拿到同一份数字。正确做法是同一份分数按更低的线再筛一次。
    tag_fallback_threshold: float = 0.0
    # 降阈值重筛后仍 < tag_min_count 时，够这个数就如实采纳（不判废）。
    # 为什么必须有这条：素材里有信息量真的很少的图（纯色、简单图标），
    # 让它一条条进失败队列，等于用"达不到 12"去否定"这图确实只有 5 个东西"。
    # 0 = 不采纳，仍然判失败。
    tag_min_accept: int = 0
    # tag 数量超出上限时的**提阈值重筛**（0 = 关）。文字密集的图（包装上的
    # 品牌/规格/日期成串）实测能出 125~152 个长复合 tag，把 max_tokens 吃干，
    # caption 一个字都出不来。抬线比截断更合理：截断留下的是"重要性靠前的
    # 那批"，抬线留下的是"模型真的有把握的那批"，后者才是这张图的骨架。
    tag_retry_threshold: float = 0.0
    # 抬线重筛的触发线：tag 数超过它才认为"图被小字撑爆了"。
    # 必须 >= tag_max_count，否则正常图也会被抬线。0 = 用 tag_max_count。
    tag_overflow_count: int = 0
    # 回复被截断后重打时追加的规则文件名（`prompts/` 下，不带后缀）。
    # 空串 = 不追加，退化成原来的"抬高温度再打一次"。
    dense_retry_rules: str = ""
    # 截断重打时临时收紧的 tag 上限（0 = 不收紧，用 tag_max_count）。
    # 为什么重打还要另外压一次：文字密集图被打断，是因为 TAGS 段就吃光了预算。
    # 只改 prompt 措辞是软约束，模型照样能列满；把上限临时压到 24~32 才是硬闸。
    # 这一条只管那次重打，落盘后的产出仍守 tag_max_count。★进缓存指纹。
    dense_retry_tag_max: int = 0
    # 输入图字节下限（0 = 不限）。低于它的图直接判「跳过」，不算失败。
    # 依据：实测那批「tag 最多只出 3 个」的图全是 5~7 KB 的纯色占位图/缩略图,
    # 解出来是一块平涂，没有任何可标内容。这类图重试一万次也是同样结果，
    # 放进数据集还会把模型往「空白」上带。
    # ★为什么按字节而不按像素方差：字节判据零解码成本，且在入口就能挡；
    #   算方差要先解一张 20 MP 的图，为了丢掉它反而多花一次解码。
    # ★被跳过的图**不进 failures.jsonl**（写进 skipped.jsonl）：它们不是失败，
    #   是输入无效。分成两类之后，「失败率」这个数才说得清。
    min_image_bytes: int = 0
    # 拒答重打：模型拒答时是否换一份"直接出块、别解释"的指令再打一次。
    # 默认开。为什么值得多花一次推理：拒答是模板回复，对温度不敏感，但对
    # **指令**敏感——换掉"能不能回答"这一层预设，大多数就能正常产出。
    # 关掉它等于回到旧行为（拒答即 drop，那张图直接进失败账）。
    refusal_retry: bool = True
    # 「重试失败项」最多做几轮（0 = 不重试，失败项留在 failures.jsonl 里等人工）。
    #
    # 语义：失败项重新跑一轮，仍失败则**从分母里剔除**、记进 excused.jsonl，
    # 单样本归档，不再阻塞分片上报。为什么不是无限重试：CPU 分类头是确定性的，
    # 重试能改变结果的只有"模型那段"（拒答、截断、超时），连试两轮还不行，
    # 再试大概率是同样的结果，而那几张图会把整个分片永远卡在"未完成"。
    # 剔除是显式的：归档文件留在盘上，谁都可以事后人工捞回来。
    retry_failed_rounds: int = 2

    @property
    def wants_nl(self) -> bool:
        return self.mode in ("nl", "both")

    @property
    def wants_tag(self) -> bool:
        return self.mode in ("tag", "both")

    @classmethod
    def from_dict(cls, d: dict | None) -> "OutputSpec":
        d = d or {}
        mode = str(d.get("mode", "both")).lower()
        if mode not in ("nl", "tag", "both"):
            raise ConfigError(
                f"output.mode 只能是 nl / tag / both，收到 {mode!r}"
            )
        spec = cls(
            mode=mode,
            nl_min_tokens=int(d.get("nl_min_tokens", 32)),
            nl_max_tokens=int(d.get("nl_max_tokens", 256)),
            tag_min_count=int(d.get("tag_min_count", 12)),
            tag_max_count=int(d.get("tag_max_count", 160)),
            caption_chars=parse_caption_chars(d.get("caption_chars")),
            # 越界值夹到 0~1，不报错：0.3 与 30 是同一件事，用户手写配置时
            # 很容易写成百分数，为这个拦住整批任务不值得。
            caption_zh_ratio=min(1.0, max(0.0, float(
                d.get("caption_zh_ratio", 0.0) or 0.0))),
            # 规则文件名照原样留着（可带空格、中文），读文件那一步再补后缀。
            # ★"键不存在"和"显式空串"是两件事：前者用默认（开着），后者是用户
            #   主动关掉。写成 `d.get(...) or ""` 会让默认值永远不生效。
            text_rules=(DEFAULT_TEXT_RULES if d.get("text_rules") is None
                        else str(d.get("text_rules")).strip()),
            # 四条 tag 兜底参数一律夹到合法区间，不报错：它们只是"要不要救"
            # 的旋钮，写错一个数不该拦住整批任务。
            tag_fallback_threshold=min(1.0, max(0.0, float(
                d.get("tag_fallback_threshold", 0.0) or 0.0))),
            tag_min_accept=max(0, int(d.get("tag_min_accept", 0) or 0)),
            tag_retry_threshold=min(1.0, max(0.0, float(
                d.get("tag_retry_threshold", 0.0) or 0.0))),
            tag_overflow_count=max(0, int(d.get("tag_overflow_count", 0) or 0)),
            dense_retry_rules=str(d.get("dense_retry_rules", "") or "").strip(),
            dense_retry_tag_max=max(0, int(d.get("dense_retry_tag_max", 0) or 0)),
            min_image_bytes=max(0, int(d.get("min_image_bytes", 0) or 0)),
            # 拒答重打默认开：显式 false 才关（`or True` 会让 False 永远失效）。
            refusal_retry=(True if d.get("refusal_retry") is None
                           else bool(d.get("refusal_retry"))),
            retry_failed_rounds=max(0, int(d.get("retry_failed_rounds", 2) or 0)),
        )
        if spec.nl_max_tokens and spec.nl_min_tokens > spec.nl_max_tokens:
            raise ConfigError(
                f"output.nl_min_tokens({spec.nl_min_tokens}) 大于 "
                f"nl_max_tokens({spec.nl_max_tokens})，区间为空"
            )
        if spec.tag_max_count and spec.tag_min_count > spec.tag_max_count:
            raise ConfigError(
                f"output.tag_min_count({spec.tag_min_count}) 大于 "
                f"tag_max_count({spec.tag_max_count})，区间为空"
            )
        return spec


@dataclass(slots=True)
class OpsConfig:
    """非模型相关的运行参数：硬件保护、分包、质量、上传、画师标签。"""

    limits: dict[str, Any] = field(default_factory=dict)
    archive: dict[str, Any] = field(default_factory=dict)
    quality: dict[str, Any] = field(default_factory=dict)
    upload: dict[str, Any] = field(default_factory=dict)
    artist: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] = field(default_factory=dict)
    distribute: dict[str, Any] = field(default_factory=dict)
    merge: dict[str, Any] = field(default_factory=dict)
    tagging: dict[str, Any] = field(default_factory=dict)
    report: dict[str, Any] = field(default_factory=dict)
    variants: dict[str, Any] = field(default_factory=dict)
    # 抽样配额（规范 v0.2 §1–§3）。结构见 configs/tiers.yaml 的 sample 段。
    sample: dict[str, Any] = field(default_factory=dict)

    def sample_spec(self, profile: str | None = None):
        """抽样参数。延迟导入，避免 config 依赖 sample 的读取器。"""
        from .sample import SampleSpec

        return SampleSpec.from_dict(self.sample or {}, profile=profile)

    def report_batch_size(self) -> int:
        """报告的批次大小。配置只放默认值，命令行可覆盖。

        批次大小是尺度问题，不是对错问题：格越小越灵敏也越吵。
        所以它必须是配置项，而不是代码里的常量。
        """
        try:
            size = int((self.report or {}).get("batch_size", 1000))
        except (TypeError, ValueError):
            return 1000
        return size if size > 0 else 1000

    def output_spec(self) -> OutputSpec:
        return OutputSpec.from_dict(self.output)

    def artist_rule(self):
        from .artist import ArtistRule

        return ArtistRule.from_dict(self.artist)

    def guard_policy(self):
        """延迟导入，避免 config 依赖 guard。"""
        from .guard import GuardPolicy
        from .storage.disk_policy import load

        return GuardPolicy.from_dict({**(self.limits or {}), **load()})

    def quality_policy(self):
        from .quality import QualityPolicy

        p = QualityPolicy.from_dict(self.quality or {})
        # NL 预算只有一个真值源（output 段），质检这边跟着走。
        # 两处各写一份迟早会对不上，到时候"生成了 256 却按 128 判定不合格"。
        spec = self.output_spec()
        if spec.nl_min_tokens:
            p.nl_min_tokens = spec.nl_min_tokens
        if spec.nl_max_tokens:
            p.nl_max_tokens = spec.nl_max_tokens
        return p

    def pack_options(self):
        from .pack import PackOptions

        return PackOptions.from_dict(self.archive or {})

    def ftp_config(self):
        from .upload import FtpConfig

        u = self.upload or {}
        # 密码优先读环境变量，避免凭据进版本库
        import os

        password = os.environ.get("TAGGER_FTP_PASSWORD") or str(u.get("password") or "")
        return FtpConfig(
            host=str(u.get("host") or ""),
            user=str(u.get("user") or ""),
            password=password,
            remote_dir=str(u.get("remote_dir") or "/"),
            port=int(u.get("port", 21)),
            passive=bool(u.get("passive", True)),
            timeout_s=int(u.get("timeout_s", 120)),
            use_tls=str(u.get("protocol", "ftp")).lower() in ("ftps", "sftp-tls"),
        )


def load_ops(table: dict[str, Any]) -> OpsConfig:
    return OpsConfig(
        limits=table.get("limits") or {},
        archive=table.get("archive") or {},
        quality=table.get("quality") or {},
        upload=table.get("upload") or {},
        artist=table.get("artist") or {},
        output=table.get("output") or {},
        distribute=table.get("distribute") or {},
        merge=table.get("merge") or {},
        tagging=table.get("tagging") or {},
        report=table.get("report") or {},
        variants=table.get("variants") or {},
        sample=table.get("sample") or {},
    )


def load_tier_table(path: str | Path = DEFAULT_TIERS, *, overlay: bool = True) -> dict[str, Any]:
    """读分档表，并把「模型管理」写的覆盖清单叠上去。

    覆盖只作用于 `models` 与 `tagging.models` 两段——分档（tiers）是硬件口径，
    不该被模型清单连带改掉。overlay=False 用于"我要看原始配置"的场合（测试、
    诊断），默认开着，否则页面上加的模型对 CLI 不生效，等于两个世界。
    """
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"分档表不存在: {p}")
    with p.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ConfigError(f"分档表格式不对: {p}")
    return apply_model_overlay(data, load_model_overlay()) if overlay else data


def overlay_path() -> Path:
    """覆盖清单的位置。运行时读常量，测试才好把它指到临时目录。"""
    return Path(MODEL_OVERLAY)


def _positive_int(value: Any) -> int:
    """覆盖文件里手写的数字：坏了就当 0（= 用默认值），别把整张清单带崩。"""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def load_model_overlay() -> dict[str, Any]:
    """读覆盖清单。文件不在 / 坏了都返回空覆盖——模型清单坏了不该让打标开不了机。

    结构（缺项一律当空）：
        vlm       {key: {path, precision, family, revision, quantized_path}}
        tag       {backend: repo}
        notes     {"vlm:<key>": 说明, "tag:<backend>": 说明}
        hidden    ["<vlm key>"]      ← 从 tiers.yaml 里删掉的
        tag_hidden["<backend>"]
    """
    empty: dict[str, Any] = {"vlm": {}, "tag": {}, "notes": {}, "dirs": {},
                             "proxy": "", "endpoint": "", "conns": 0,
                             "hidden": [], "tag_hidden": []}
    p = overlay_path()
    if not p.is_file():
        return empty
    try:
        import json

        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(raw, dict):
        return empty
    out = {
        "vlm": dict(raw.get("vlm") or {}),
        "tag": dict(raw.get("tag") or {}),
        "notes": {str(k): str(v) for k, v in (raw.get("notes") or {}).items()},
        # 按模型记的下载目录（"vlm:<key>" / "tag:<backend>"）。不属于分档表，
        # 只有 WebUI 的下载/删除会读，所以不进 apply_model_overlay。
        "dirs": {str(k): str(v) for k, v in (raw.get("dirs") or {}).items()},
        # 下载代理（http:// / socks5://），空 = 直连。同上，不进分档表。
        "proxy": str(raw.get("proxy") or ""),
        # 下载源（镜像站），空 = 跟随 HF_ENDPOINT / 默认。同上。
        "endpoint": str(raw.get("endpoint") or ""),
        # 大文件下载连接数，0 = 用默认值。同上。
        "conns": _positive_int(raw.get("conns")),
        "hidden": [str(k) for k in (raw.get("hidden") or [])],
        "tag_hidden": [str(k) for k in (raw.get("tag_hidden") or [])],
    }
    return out


# 默认下载源。默认值就是镜像站：官方在国内基本要挂代理，而权重动辄十几 G，
# 按流量付费的梯子扛不住。要回官方在「下载网络」里选一下，或设 HF_ENDPOINT。
DEFAULT_ENDPOINT = "https://hf-mirror.com"


def download_endpoint() -> str:
    """HF 直链前缀。优先级：页面设置 > HF_ENDPOINT > 默认（镜像站）。

    抽成一个函数，是因为下载、清单一堆地方要读它；优先级散在各调用点上，
    迟早出现"设置页显示镜像、实际请求还打官方"这种查不动的问题。

    镜像站（hf-mirror.com）跟官方是同一套 API 和 resolve 路径，只换前缀，
    国内可直连——所以它和「下载代理」是**替代关系**，用镜像就不用开梯子。
    """
    import os

    saved = str(load_model_overlay().get("endpoint") or "").strip()
    text = saved or (os.environ.get("HF_ENDPOINT") or "").strip()
    return (text or DEFAULT_ENDPOINT).rstrip("/")


DEFAULT_CONNS = 4


def download_conns() -> int:
    """大文件分几条连接。优先级：页面设置 > TAGGER_DL_CONNS > 默认 4。

    这个值直接决定 16 G 要下多久：镜像站实测是"每条 TCP 约 0.35 MB/s、
    总线速随连接数线性涨"（4 条 1.2、8 条 1.8、16 条 5.8 MB/s），所以它
    不是微调项。上限 32：再多镜像站会开始掐连接，反而更慢。
    """
    import os

    raw = load_model_overlay().get("conns") or 0
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        try:
            n = int(os.environ.get("TAGGER_DL_CONNS") or DEFAULT_CONNS)
        except ValueError:
            n = DEFAULT_CONNS
    return max(1, min(n, 32))


def apply_model_overlay(table: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """把覆盖清单合并进分档表（返回新 dict，不改入参）。"""
    if not overlay:
        return table
    models = dict(table.get("models") or {})
    tagging = dict(table.get("tagging") or {})
    tag_models = dict(tagging.get("models") or {})
    for key in overlay.get("hidden") or []:
        models.pop(str(key), None)
    for key, spec in (overlay.get("vlm") or {}).items():
        if isinstance(spec, dict) and str(spec.get("path") or "").strip():
            models[str(key)] = dict(spec)
    for key in overlay.get("tag_hidden") or []:
        tag_models.pop(str(key), None)
    for key, repo in (overlay.get("tag") or {}).items():
        if str(repo or "").strip():
            tag_models[str(key)] = str(repo)
    if not overlay.get("vlm") and not overlay.get("tag") \
            and not overlay.get("hidden") and not overlay.get("tag_hidden"):
        return table
    out = dict(table)
    out["models"] = models
    out["tagging"] = {**tagging, "models": tag_models}
    return out


def resolve_buckets(raw: Any, max_pixels: int) -> list[Bucket]:
    """解析 defaults.buckets，生成分桶表。

    支持三种写法：
        buckets: false              → 不分桶，只按 max_pixels 等比缩放
        buckets: [1.0, 1.5, 1.78]   → 只给比例，用默认对齐
        buckets: {ratios: [...], align: 32}
    """
    if raw is False:
        return []

    ratios: list[float] | None = None
    align = 32

    if isinstance(raw, dict):
        if raw.get("enabled") is False:
            return []
        if raw.get("ratios"):
            ratios = [float(r) for r in raw["ratios"]]
        align = int(raw.get("align", align))
    elif isinstance(raw, (list, tuple)):
        ratios = [float(r) for r in raw]
    elif isinstance(raw, str) and raw.lower() in ("off", "none", "false"):
        return []

    if ratios is None:
        from .bucket import DEFAULT_RATIOS

        ratios = list(DEFAULT_RATIOS)

    try:
        return compute_buckets(max_pixels, ratios, align=align)
    except ValueError as exc:
        raise ConfigError(
            f"分桶配置有误（max_pixels={max_pixels}, align={align}）：{exc}"
        ) from exc


def _positive(value: Any, *, name: str = "并发数") -> int:
    """把"用户填的数"转成正整数；None / 0 视为没填，负数直接拒绝。

    为什么不能只用 `or`：`--max-num-seqs 0` 会被 `or` 静默换成分档表默认值，
    用户以为改成了 0（"先不并发"），实际跑的是 8；而 `-4` 在另一条路径上会被
    `max(1, ...)` 变成 1。同一个非法输入三种结果，全程无提示——这类"看着生效
    其实没生效"正是上一轮 bug 的同一个病根。
    """
    if value is None:
        return 0
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{name}必须是整数，收到 {value!r}") from None
    if n < 0:
        raise ConfigError(f"{name}不能是负数，收到 {n}")
    return n


def resolve_profile(
    table: dict[str, Any],
    gpu: GPUInfo,
    *,
    model_override: str | None = None,
    tier_override: str | None = None,
    precision_override: str | None = None,
    max_pixels_override: int | None = None,
    max_model_len_override: int | None = None,
    max_num_seqs_override: int | None = None,
    max_num_batched_tokens_override: int | None = None,
    gpu_mem_override: float | None = None,
    engine: str = "vllm",
) -> RunProfile:
    """把分档表和硬件合成为一个可直接启动的 profile。"""

    defaults: dict[str, Any] = table.get("defaults") or {}
    raw_models: dict[str, Any] = table.get("models") or {}
    raw_tiers: list[dict[str, Any]] = table.get("tiers") or []

    if not raw_models:
        raise ConfigError("分档表里没有定义任何模型（models 段为空）")
    if not raw_tiers:
        raise ConfigError("分档表里没有定义任何分档（tiers 段为空）")

    models: dict[str, ModelSpec] = {}
    for key, m in raw_models.items():
        models[key] = ModelSpec(
            key=key,
            path=m["path"],
            revision=m.get("revision"),
            family=m.get("family", "unknown"),
            quantized_path=m.get("quantized_path"),
            precision=m.get("precision", "int4"),
            # GGUF 只在 engine=llamacpp 时用；没配就由 nl_engine 报一句
            # 带下载指引的人话，而不是在这里静默用 vLLM 的路径去启动。
            gguf=str(m.get("gguf") or ""),
            mmproj=str(m.get("mmproj") or ""),
            gguf_quants={
                str(k).lower(): str(v)
                for k, v in (m.get("gguf_quants") or {}).items()
            } or None,
        )

    # 选分档
    tier: TierSpec | None = None
    for t in raw_tiers:
        spec = TierSpec(
            name=t["name"],
            vram_min=float(t.get("vram_min", 0)),
            vram_max=float(t.get("vram_max", 999)),
            model=t["model"],
            precision=t.get("precision"),
            max_model_len=int(t.get("max_model_len", 8192)),
            max_num_seqs=int(t.get("max_num_seqs", 8)),
            slots=int(t.get("slots", 0) or 0),
            max_num_batched_tokens=int(t.get("max_num_batched_tokens", 0) or 0),
            cc_min=_parse_cc(t.get("cc_min")),
            note=t.get("note", ""),
        )
        if tier_override:
            if spec.name == tier_override:
                tier = spec
                break
            continue
        if not (spec.vram_min <= gpu.vram_gb < spec.vram_max):
            continue
        if spec.cc_min and gpu.compute_cap and gpu.compute_cap < spec.cc_min:
            continue
        tier = spec
        break

    if tier is None:
        available = ", ".join(f"{t['name']}({t.get('vram_min', 0)}-{t.get('vram_max', 999)}G)"
                              for t in raw_tiers)
        if tier_override:
            # 指定了档位却没匹配上，原因只有一个：名字写错了。这时候说
            # "没有匹配到分档：显存 16 GiB" 会把人引到显存上排查。
            raise ConfigError(
                f"分档表里没有 {tier_override!r} 这一档。可用分档：{available}。"
            )
        raise ConfigError(
            f"没有匹配到分档：显存 {gpu.vram_gb} GiB。可用分档：{available}。"
            f"可以用 --tier 强制指定。"
        )

    model_key = model_override or tier.model
    if model_key not in models:
        raise ConfigError(f"分档 {tier.name} 引用了不存在的模型 {model_key}，"
                          f"可用：{', '.join(models)}")
    model = models[model_key]

    # 精度优先级：界面/命令行显式指定 > 分档表 > 模型自带。显式指定的值先
    # 归一化（bf16/fp8/w4a16），否则同一个 fp8 会以 fp8_e4m3、fp8_dynamic
    # 等几种写法进指纹，事后没法按精度对账。未指定时保持分档表原样，避免
    # 把已有的 int4 口径改成新名字。
    wanted = normalize_quant_precision(precision_override, engine=engine)
    precision = wanted or ("q6" if engine == "native" else (tier.precision or model.precision or "int4").lower())
    if precision == "mxfp8" and engine != "native":
        raise ConfigError("MXFP8 仅支持 lulynx 专用引擎。")
    if engine == "native":
        from .inference.qwen3vl.runtime import PRECISIONS

        if precision not in PRECISIONS:
            raise ConfigError(f"专用引擎精度请选择 {' / '.join(PRECISIONS)}")
        if precision == "bf16" and gpu.compute_cap and gpu.compute_cap < (8, 0):
            raise ConfigError("本设备不支持 BF16，请选择 FP16 或量化精度")
        if precision == "mxfp8":
            _check_precision_supported(precision, gpu, model_key=model.key)
    else:
        _check_precision_supported(precision, gpu, model_key=model.key)

    max_pixels = int(max_pixels_override or defaults.get("max_pixels", 589824))
    buckets = resolve_buckets(defaults.get("buckets", True), max_pixels)

    profile = RunProfile(
        tier=tier.name,
        model=model,
        precision=precision,
        max_pixels=max_pixels,
        # 上下文长度可以自己填：分档表只有三档粗粒度，而"这张卡到底能开多大"
        # 取决于权重精度和预留显存，用户比配置更清楚。
        max_model_len=int(max_model_len_override or (min(4096, tier.max_model_len) if engine == "native" else tier.max_model_len)),
        max_num_seqs=(_positive(max_num_seqs_override, name="--max-num-seqs")
                      or (min(4, tier.max_num_seqs) if engine == "native" else tier.max_num_seqs)),
        # 槽位沿用同一个用户输入：`--max-num-seqs 12` 在两个引擎上都该是 12。
        # ★优先级必须是**用户 > 分档表**。反过来写（tier.slots 在前）会造出
        #   一模一样的 Bug 1：某档配了 slots: 6 之后，用户传 --max-num-seqs 12
        #   被静默吃掉，-np 仍是 6，而且没有任何提示。
        slots=int(_positive(max_num_seqs_override)
                  or tier.slots
                  or tier.max_num_seqs),
        max_num_batched_tokens=int(max_num_batched_tokens_override
                                   or tier.max_num_batched_tokens),
        gpu_memory_utilization=float(
            gpu_mem_override or defaults.get("gpu_memory_utilization", 0.88)
        ),
        temperature=float(defaults.get("temperature", 0.2)),
        top_p=float(defaults.get("top_p", 0.9)),
        max_tokens=int(defaults.get("max_tokens", 512)),
        request_timeout_s=int(defaults.get("request_timeout_s", 90)),
        device_name=gpu.name,
        vram_gb=gpu.vram_gb,
        buckets=buckets,
    )

    if not model.revision:
        profile.warnings.append(
            "模型 revision 未锁定（null）。换版本会让数据集出现代际差异，"
            "正式跑全量前必须 pin 到 commit hash。"
        )
    if not model.quantized_path and precision in ("int4", "awq", "gptq", "w4a16"):
        profile.warnings.append(
            f"precision={precision} 但 quantized_path 为空，将回退到原始权重 "
            f"({model.path})，实际会以 bf16 加载。请先生成或指定量化权重。"
        )
    profile.warnings.extend(_estimate_vram_headroom_check(profile, gpu))
    profile.warnings.extend(_bucket_warnings(profile))

    return profile


def _bucket_warnings(profile: RunProfile) -> list[str]:
    """分桶的坑要提前说，不要等数据出来了才发现某档桶天生填不满。"""
    warns: list[str] = []
    if not profile.buckets:
        return warns

    tok = [b.tokens for b in profile.buckets]
    spread = max(tok) / min(tok) if min(tok) else 0
    if spread > 1.15:
        thin = min(profile.buckets, key=lambda b: b.tokens)
        warns.append(
            f"分桶的 token 数不齐（{min(tok)}～{max(tok)}，差 {spread:.2f} 倍）。"
            f"最省的 {thin.name} 只有 {thin.pixels} px，是 32 对齐的几何限制，"
            f"不是配置写错。若在意均匀性，可把 max_pixels 上调到能整除的档位。"
        )
    return warns
