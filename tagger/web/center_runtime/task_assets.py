"""按模型来源准备任务专用 GGUF 和视觉投影。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from ... import gguf_convert, llama_runtime
from ...nl_api import resolve_hf_token
from ...storage.atomic import read_json, write_bytes
from .. import deps, downloads, models, review_models, torii_service

TARGETS = {"q4": "Q4_K_M", "q6": "Q6_K", "q8": "Q8_0", "f16": "F16"}


def ensure_extra(group, runtime, cancel):
    items = deps.load_extras().get(group)
    if not items:
        raise ValueError(f"缺少依赖清单 {group}")
    supported = [deps.describe(item) for item in items if item.supported]
    if group in deps.ACCEL_EXTRAS and (not supported or any(item["status"] == "mismatch" for item in supported)):
        raise ValueError(f"当前环境与 {group} 加速依赖不兼容，请在依赖页检查版本")
    if any(item["status"] == "missing" for item in supported):
        runtime.phase("installing", f"安装依赖 {group}")
        deps.DEPS.install_extra(group)
        runtime._wait(cancel, deps.DEPS.activity, group)


def ensure_llama(runtime, cancel):
    if llama_runtime.find_binary():
        return
    runtime.phase("installing", "安装 llama.cpp")
    llama_runtime.install()
    while (state := llama_runtime.status())["busy"]:
        if cancel.wait(.5):
            raise ValueError("已停止配置")
    if state["error"] or not state["installed"]:
        raise ValueError(state["error"] or "llama.cpp 安装失败")


def local_files(item, precision):
    if item["key"] == torii_service.KEY:
        if item["ready"] and precision == "q6":
            weight = Path(item["model_path"])
            return dict(gguf=str(weight), mmproj=str(weight.with_name("ToriiGate-0.5-fp16.mmproj.gguf")))
        return {}
    if precision not in item["gguf_ready"] or not item["mmproj"]:
        return {}
    def locate(raw):
        original = downloads.ROOT / raw
        return original if original.is_file() else Path(item["local_abs"]) / original.name
    weight, projection = locate(item["gguf_quants"][precision]), locate(item["mmproj"])
    return dict(gguf=str(weight), mmproj=str(projection)) if projection.is_file() and weight.is_file() else {}


def fetch(repo, dest, files, runtime, token, cancel, *, revision="main"):
    if not files:
        raise ValueError(f"{repo} 缺少所需文件")
    for name, size in files:
        path = PurePosixPath(name)
        if (path.is_absolute() or ".." in path.parts or any(c in name for c in '\\:*?[]"<>|')
                or not (dest / name).resolve().is_relative_to(dest.resolve()) or size <= 0):
            raise ValueError(f"模型仓库文件名或长度无效：{name}")
    if all((dest/name).is_file() and (dest/name).stat().st_size == size for name, size in files):
        return
    key = hashlib.sha256(str(dest).encode()).hexdigest()[:20]
    runtime.phase("downloading", f"下载 {repo} · {sum(size for _, size in files) / 1024**3:.2f} GiB")
    downloads.DOWNLOADS.start("vlm", key, repo, dest, proxy=models.proxy_url(), token=token,
                              allow=[name for name, _ in files], revision=revision)
    runtime.download = ("vlm", key)
    try:
        runtime._wait(cancel, lambda: downloads.DOWNLOADS.state_of("vlm", key), repo)
        if any(not (dest/n).is_file() or (dest/n).stat().st_size != s for n, s in files):
            raise ValueError(f"{repo} 下载文件长度不匹配")
    finally:
        if cancel.is_set():
            downloads.DOWNLOADS.cancel("vlm", key)
        runtime.download = None


def select_pair(files, precision):
    ggufs = [(n, s) for n, s in files if n.lower().endswith(".gguf")]
    token = TARGETS[precision] if precision != "f16" else r"F(?:P)?16"
    matching = [(n, s) for n, s in ggufs if "mmproj" not in n.lower() and
                re.search(rf"(?:^|[-_./]){token}(?:[-_.]|$)", n, re.I)]
    if not matching:
        return []
    projections = [(n, s) for n, s in ggufs if "mmproj" in n.lower()]
    siblings = [f for f in projections if Path(f[0]).parent == Path(matching[0][0]).parent]
    projections = siblings or projections
    f16 = [f for f in projections if re.search("f(p)?16", f[0], re.I)]
    projections = f16 or projections
    if len(matching) != 1 or len(projections) != 1 or re.search(r"-\d+-of-\d+", matching[0][0]):
        raise ValueError("所选仓库无法唯一匹配单文件权重与视觉投影，请选同模型的单文件仓库或原始仓库")
    return matching + projections


def prepare(row, item, engine, runtime, token, cancel):
    key, repo, precision = row["model"], row["repo"], row["precision"]
    canonical = repo == item["download_repo"]
    dest = downloads.MODELS_ROOT / "task-setup" / key / repo
    cache = dest / f".{precision}.json"
    binding = local_files(item, precision) if canonical else {}
    if not binding:
        saved = read_json(cache) or {}
        if saved and all(isinstance(saved.get(k), str) and (dest / saved[k]).resolve().is_relative_to(dest.resolve())
                         and (dest / saved[k]).is_file() for k in ("gguf", "mmproj")):
            binding = {k: str(dest / saved[k]) for k in ("gguf", "mmproj")}
    metadata = Path(item["local_abs"])
    resolved_token = resolve_hf_token(repo, token)
    if not binding:
        runtime.phase("checking_files", f"检查 {key} · {repo} · {precision.upper()}")
        torii = key == torii_service.KEY
        if torii and canonical:
            runtime._download("review", key, {"auto_download": True}, token, cancel)
            binding = local_files(torii_service.model_entry(), precision)
            if not binding:
                raise ValueError("Torii 权重或视觉投影未就绪，请检查模型目录")
        else:
            raw_manifest = dest / ".raw-files.json"
            manifest = read_json(raw_manifest)
            raw_dir = metadata if canonical else dest
            have_raw = (all((raw_dir / n).is_file() and (raw_dir / n).stat().st_size == size for n, size in manifest)
                        if manifest else canonical and item["raw_ready"])
            if have_raw and not canonical:
                metadata = dest
            files = [] if have_raw else downloads._list_files(repo, models.proxy_url(), resolved_token)
            pair = select_pair(files, precision)
            if torii and dict(pair) != review_models.TORII_FILES:
                raise ValueError("Torii 镜像应含与原包同名同大小的 Q6_K 和 FP16 视觉投影")
            if pair:
                fetch(repo, dest, pair, runtime, resolved_token, cancel)
                weight, projection = (dest / n for n, _ in pair)
            else:
                if files:
                    raw = [(n, s) for n, s in files if "/" not in n and n.endswith((".safetensors", ".json", ".txt", ".model", ".jinja", ".tiktoken"))]
                    if not any(n.endswith(".safetensors") for n, _ in raw):
                        raise ValueError(f"{repo} 缺少 {TARGETS[precision]} 成品和可转换的原始权重")
                    metadata = Path(item["local_abs"]) if canonical else dest
                    write_bytes(raw_manifest, json.dumps(raw).encode())
                    fetch(repo, metadata, raw, runtime, resolved_token, cancel)
                ensure_extra("convert", runtime, cancel)
                runtime.phase("quantizing", f"量化 {key} · {TARGETS[precision]}")
                converter = gguf_convert.CONVERTER
                target = TARGETS[precision].lower()
                converter.start(key, target, source=None if canonical else metadata)
                runtime.quantizer = converter
                try:
                    result = runtime._wait(cancel, converter.state, "本地量化")
                finally:
                    if cancel.is_set():
                        converter.cancel()
                        converter.wait_done()
                    runtime.quantizer = None
                if result["model"] != key or result["target"] != target:
                    raise ValueError("已有其他模型量化任务，请稍后重试")
                _, projection, weight = gguf_convert.default_outputs(metadata, key, target)
            if not weight.is_file() or not projection.is_file():
                raise ValueError("缺少量化产物或视觉投影")
            binding = dict(gguf=str(weight), mmproj=str(projection))
            if weight.is_relative_to(dest) and projection.is_relative_to(dest):
                write_bytes(cache, json.dumps({k: str(Path(v).relative_to(dest)) for k,v in binding.items()}).encode())
    if engine == "native" and key != torii_service.KEY:
        if (dest / "config.json").is_file() and (dest / "tokenizer.json").is_file():
            metadata = dest
        if not all((metadata / name).is_file() for name in ("config.json", "tokenizer.json", "preprocessor_config.json")):
            origin = item["download_repo"]
            if not origin:
                raise ValueError("native 所需模型配置与 tokenizer 未准备，请在模型管理中补全原始模型目录")
            auth = resolve_hf_token(origin, token)
            files = downloads._list_files(origin, models.proxy_url(), auth)
            fetch(origin, metadata, [(n,s) for n,s in files if "/" not in n and n.endswith((".json",".txt",".jinja",".model"))],
                  runtime, auth, cancel)
        binding["metadata"] = str(metadata)
    return {**row, **binding}
