"""复用模型管理与服务生命周期，为领片准备本机推理资源。"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from urllib.parse import urlsplit

from ...config import ConfigError, DEFAULT_TIERS, load_tier_table, resolve_profile
from ...hardware import free_vram_gb, visible_gpus
from ... import nl_engine
from .. import models, downloads
from ..gpu_start import GPU_START_LOCK
from ..vllm_service import VLLM


class Cancelled(RuntimeError):
    pass


class ServiceStartError(ConfigError):
    """模型服务已进入启动阶段，但没有成功就绪，可在中心切换流程中重试。"""


def resolve_nl_profile(cfg, gpus):
    engine = cfg["nl_engine"]
    overrides = dict(model_override=cfg["nl_model"] or None, precision_override=cfg["nl_precision"],
                     max_model_len_override=cfg.get("max_model_len") or None,
                     gpu_mem_override=cfg["gpu_mem"] or None)
    if engine in ("llamacpp", "native"):
        if engine == "native":
            from ...inference.qwen3vl.runtime import resolve_device_profile
        else:
            from ..service_start import resolve_device_profile
        profile, physical_index = resolve_device_profile(cfg["nl_device"], **overrides)
        idx = next((i for i, gpu in enumerate(gpus) if gpu.index == physical_index), 0)
        return profile, idx, gpus[idx] if gpus and profile.device_name != "CPU" else None
    if not gpus:
        raise ConfigError("没有可用的 NVIDIA 显卡")
    idx = 0 if cfg["nl_device"] == "auto" else int(cfg["nl_device"][5:])
    if idx >= len(gpus):
        raise ConfigError(f"设备 {cfg['nl_device']} 不存在")
    gpu = gpus[idx]
    return resolve_profile(load_tier_table(DEFAULT_TIERS), gpu, **overrides), idx, gpu


def options() -> dict:
    catalog = models.catalog()
    for item in catalog["vlm"]:
        item.update(models.weight_summary(item, Path(item["local_abs"])))
    catalog["vlm"].append(catalog["torii"])
    engine_status = {engine: dict(zip(("available", "reason"), VLLM.local_capability(engine)))
                     for engine in nl_engine.ENGINES}
    gpus = visible_gpus()
    if (not engine_status["vllm"]["available"] and sys.platform == "linux"
            and any(g.compute_cap and g.compute_cap >= (7, 5) for g in gpus)):
        from ...model_loader import check_environment
        try:
            check_environment(require_installed=False)
        except ConfigError as exc:
            engine_status["vllm"]["reason"] = str(exc)
        else:
            engine_status["vllm"]["installable"] = True
    return {"tag_models": catalog["tag"], "nl_models": catalog["vlm"],
            "devices": [{"value": f"cuda:{i}", "physical_index": g.index,
                         "name": g.name, "vram_gb": g.vram_gb,
                         "compute_cap": g.compute_cap}
                        for i, g in enumerate(gpus)],
            "engines": [engine for engine, status in engine_status.items() if status["available"]],
            "engine_status": engine_status}


class InferenceRuntime:
    def __init__(self, log, phase):
        self.log, self.phase = log, phase
        self.owned_started: float | None = None
        self.download: tuple[str, str] | None = None
        self.quantizer = None
        self.local_required = False
        self.service_started: float | None = None
        self.verify_only = False
        self.resident = False
        self.service_key = None

    def _wait(self, cancel, snapshot, label):
        while True:
            if cancel.is_set():
                raise Cancelled("已停止准备")
            state = snapshot() or {}
            status = state.get("status")
            if status in ("done", "ready"):
                return state
            if status in ("error", "failed", "canceled", "cancelled", "stopped"):
                error = f"{label}失败：{state.get('message') or state.get('error') or status}"
                if label == "NL 服务启动":
                    raise ServiceStartError(error)
                raise ConfigError(error)
            if cancel.wait(0.5):
                raise Cancelled("已停止准备")

    def _download(self, kind, key, cfg, token, cancel):
        if cancel.is_set():
            raise Cancelled("已停止准备")
        if not cfg["auto_download"]:
            raise ConfigError(f"{key} 缺少权重，请在模型管理中准备，或开启自动下载")
        existing = downloads.DOWNLOADS.state_of(kind, key)
        owned = not existing or existing["status"] not in ("queued", "running")
        self.phase("downloading", f"下载 {key}")
        if kind == "review":
            from ..review_models import start_download
            start_download(key, token=token or None)
        else:
            models.start_download(kind, key, token=token or None)
        self.download = (kind, key) if owned else None
        try:
            self._wait(cancel, lambda: downloads.DOWNLOADS.state_of(kind, key), "模型下载")
        finally:
            if cancel.is_set() and owned:
                downloads.DOWNLOADS.cancel(kind, key)
            self.download = None

    def prepare(self, cfg: dict, token: str, cancel) -> dict:
        cfg = dict(cfg)
        from ...text_encoding.tokenizer import require_training_text
        if cancel.is_set():
            raise Cancelled("已停止准备")
        from ...config import load_ops
        from ...runtime.disk_space import require_space
        require_space(load_ops(load_tier_table(DEFAULT_TIERS)).guard_policy(), cfg['out_dir'])
        require_training_text(cfg['mode'])
        from ..torii_service import KEY as TORII_KEY
        from ...inference.torii_caption import is_torii
        torii = cfg["nl_model"] == TORII_KEY if cfg["inference_source"] == "local" else is_torii(cfg["served_name"])
        cfg["caption_format"] = "torii" if torii else ""
        if torii and cfg["mode"] == "both" and cfg["tag_backend"] == "none":
            raise ConfigError("Torii 描述模式请配合 PixAI 等分类模型生成标签")
        automatic_tag = cfg["tag_device"] == "auto"
        self.local_required = cfg["mode"] != "tag" and cfg["inference_source"] == "local"
        if cancel.is_set():
            raise Cancelled("已停止准备")
        from ..jobs import MANAGER
        if MANAGER.running() is not None:
            raise ConfigError("已有本机打标任务正在运行，请先停止")
        if (self.owned_started is not None and cfg['inference_source'] == 'local'
                and (not self.resident or not self.local_required)):
            self.phase("unloading_service", "卸载上一分片的模型，释放显存")
            self.stop(True)
        if cancel.is_set():
            raise Cancelled("已停止准备")
        catalog = models.catalog()
        if cfg["mode"] != "nl" and cfg["tag_backend"] != "none":
            item = next((x for x in catalog["tag"] if x["backend"] == cfg["tag_backend"]), None)
            if item is None:
                raise ConfigError("所选 TAG 模型不在模型清单中")
            if not item["ready"]:
                self._download("tag", cfg["tag_backend"], cfg, token, cancel)
                item = models._entry("tag", cfg["tag_backend"])
            cfg["tag_model_dir"] = item["local_abs"]
            cfg["tag_model"] = item.get("repo")
        gpus = visible_gpus()
        gpu = None
        if self.local_required:
            index = int(cfg["nl_device"][5:]) if cfg["nl_device"].startswith("cuda:") else 0
            if cfg["nl_device"] != "cpu" and index < len(gpus):
                gpu = gpus[index]
                cfg["probe_gpu"] = (gpu.index, gpu.name, gpu.vram_gb)
        if cfg["tag_device"].startswith("cuda:") and int(cfg["tag_device"][5:]) >= len(gpus):
            raise ConfigError(f"设备 {cfg['tag_device']} 不存在")
        if cfg["mode"] == "tag" and cfg["tag_device"] == "auto":
            cfg["tag_device"] = "cuda:0" if gpus else "cpu"
        if self.local_required and torii:
            self._prepare_torii(cfg, token, cancel, gpus)
        elif self.local_required:
            profile, idx, gpu = resolve_nl_profile(cfg, gpus)
            cfg["nl_model"] = profile.model.key
            binding = cfg.get("weight_binding")
            if binding:
                profile = nl_engine.bound_profile(profile, binding)
                nl_engine.resolve_weights(profile)
            else:
                self._prepare_weights(cfg, profile, token, cancel)
                profile, idx, gpu = resolve_nl_profile(cfg, gpus)
            # 同卡为分类模型预留显存；只调整并发与资源，不改变精度。
            if cfg["tag_device"] == "auto" and cfg["mode"] == "both":
                other = next((i for i in range(len(gpus)) if i != idx), None)
                cfg["tag_device"] = f"cuda:{other if other is not None else idx}" if gpus else "cpu"
            same_card = gpu is not None and cfg["mode"] == "both" and cfg["tag_backend"] != "none" and cfg["tag_device"] == f"cuda:{idx}"
            seqs = cfg["concurrency"]
            auto_concurrency = cfg.get("auto_nl_concurrency", False)
            if auto_concurrency and gpu is None:
                seqs = 1
            elif cfg["nl_engine"] == "llamacpp" and (not seqs or auto_concurrency):
                budget = (gpu.vram_gb if gpu is not None else 0) * (cfg["gpu_mem"] or (0.8 if same_card else 0.9))
                if auto_concurrency:
                    free = free_vram_gb(gpu.index)
                    if free is not None:
                        budget = min(budget, free)
                automatic, ctx, kv_type = nl_engine.slot_plan(dataclasses.replace(profile, slots=0), budget)
                gguf, mmproj = nl_engine.resolve_weights(profile)
                weights_gb = (gguf.stat().st_size + (mmproj.stat().st_size if mmproj else 0)) / 1024**3
                per_slot_gb = nl_engine.kv_bytes_per_slot(profile, ctx, kv_type) / 1024**3
                fitting = int(max(0, budget - weights_gb - 1) / per_slot_gb)
                seqs = max(1, min(seqs or automatic, automatic, fitting))
            elif not seqs or auto_concurrency:
                seqs = 6 if auto_concurrency and cfg["nl_engine"] == "native" else min(64, seqs or profile.max_num_seqs)
            cfg["concurrency"] = seqs
            cfg["gpu_mem"] = cfg["gpu_mem"] or min(profile.gpu_memory_utilization, 0.8 if same_card else 0.9)
            if cfg["nl_engine"] == "native":
                cfg["gpu_mem"] = 0
            opts = {"engine": cfg["nl_engine"], "model": cfg["nl_model"],
                    "precision": cfg["nl_precision"], "served_name": cfg["served_name"],
                    # 执行配置用 0 表示自动／不适用；服务启动契约用 None。
                    "device_index": gpu.index if gpu is not None else None, "gpu_mem": cfg["gpu_mem"] or None,
                    "slots": seqs if cfg["nl_engine"] in ("llamacpp", "native") else None,
                    "max_num_seqs": seqs if cfg["nl_engine"] == "vllm" else None}
            if cfg["nl_engine"] in ("llamacpp", "native"):
                opts["device"] = cfg["nl_device"]
            if cfg.get('max_model_len'):
                opts['max_model_len'] = cfg['max_model_len']
            if binding:
                opts["gguf_files"] = {k: binding[k] for k in ("gguf", "mmproj")}
            if cfg["nl_engine"] in ("vllm", "native"):
                path = (profile.weights_path if cfg["nl_precision"] == "w4a16"
                        else models._entry("vlm", cfg["nl_model"])["local_abs"])
                local = Path(path)
                if binding and binding.get("metadata"):
                    local = Path(binding["metadata"])
                opts["model_path"] = str((local if local.is_absolute() else downloads.ROOT / local).resolve())
            self._start_service(cfg, opts, cancel)
        elif cfg["mode"] != "tag":
            self.phase("checking_service", "连接已有模型服务")
            for delay in (2, 5, 0):
                probe = VLLM.probe(cfg["tag_url"])
                if probe.get("ok"):
                    break
                error = probe.get("error") or "已有服务无法连接"
                if not delay or not probe.get("retryable"):
                    raise ConfigError(error)
                self.phase("checking_service", f"{error}，{delay} 秒后重试")
                if cancel.wait(delay):
                    raise Cancelled("已停止准备")
            cfg["concurrency"] = cfg["concurrency"] or 2
        else:
            cfg["concurrency"] = cfg["concurrency"] or max(2, cfg["tag_batch"] or 4)
        if cfg["tag_device"] == "auto":
            cfg["tag_device"] = "cuda:0" if gpus else "cpu"
        cfg["tag_batch"] = cfg["tag_batch"] or (4 if cfg["tag_device"].startswith("cuda:") else 1)
        if cfg["mode"] != "nl" and cfg["tag_backend"] != "none":
            from .classifier_check import check

            self.phase("loading_classifier", "检查 TAG 模型加载")
            try:
                check(cfg, token, cancel)
            except ConfigError as exc:
                from ...inference.devices import resource_failure
                if not automatic_tag or not cfg["tag_device"].startswith("cuda:") or not resource_failure(str(exc)):
                    raise
                self.log("TAG 模型无法在 GPU 加载，回退 CPU。")
                cfg["tag_device"] = "cpu"
                check(cfg, token, cancel)
        if (gpu is None and cfg["mode"] != "nl" and cfg["tag_backend"] != "none"
                and cfg["tag_device"].startswith("cuda:")):
            gpu = gpus[int(cfg["tag_device"][5:])]
        if gpu is not None:
            cfg.update(guard_gpu_index=gpu.index, guard_gpu_name=gpu.name)
        if cancel.is_set():
            raise Cancelled("已停止准备")
        return cfg

    def _prepare_torii(self, cfg, token, cancel, gpus):
        from .. import torii_service

        requested = cfg["concurrency"]
        if cfg.get("auto_nl_concurrency") and cfg["nl_engine"] == "native" and not requested:
            index = int(cfg["nl_device"][5:]) if cfg["nl_device"].startswith("cuda:") else 0
            requested = 1
            if cfg["nl_device"] != "cpu" and index < len(gpus):
                gpu = gpus[index]
                # Reuse the reservation of our warm Torii instance; its own weights
                # are already counted in current device usage.
                live = VLLM.snapshot() if self.resident and self.owned_started is not None else {}
                opts = live.get("overrides") or {}
                if (live.get("started") == self.owned_started and opts.get("model") == torii_service.KEY
                        and opts.get("device") == cfg["nl_device"]):
                    requested = min(6, opts.get("slots") or 2)
                else:
                    free = free_vram_gb(gpu.index)
                    requested = 6 if free is not None and free >= 14 else 4 if free is not None and free >= 11 else 2
        plan = torii_service.plan(cfg["nl_engine"], cfg["nl_precision"], requested)
        if not plan["ok"]:
            raise ConfigError(plan["error"])
        item = torii_service.model_entry()
        binding = cfg.get("weight_binding")
        if binding:
            item = {**item, "ready": True, "model_path": binding["gguf"]}
        if not item["ready"]:
            configured = Path(item["configured_path"])
            configured = configured if configured.is_absolute() else downloads.ROOT / configured
            standard = Path(item["local_abs"])
            if configured.exists() and configured.resolve() not in (standard.resolve(), Path(item["use_path"]).resolve()):
                raise ConfigError("所选 Torii 路径缺少 Q6_K 权重或 FP16 mmproj，请在模型管理中检查：" + str(configured))
            self._download("review", torii_service.KEY, cfg, token, cancel)
            item = torii_service.model_entry()
            if not item["ready"]:
                raise ConfigError("Torii 权重未完整下载，请在模型管理中检查")
        device = cfg["nl_device"]
        index = 0 if device in ("auto", "cpu") else int(device[5:])
        if device.startswith("cuda:") and index >= len(gpus):
            raise ConfigError(f"设备 {device} 不存在")
        if cfg["tag_device"] == "auto" and cfg["mode"] == "both":
            other = next((i for i in range(len(gpus)) if i != index), 0)
            cfg["tag_device"] = f"cuda:{other}" if gpus else "cpu"
        if cfg['concurrency'] > plan['slots']:
            self.log(f"[warn] Torii 请求并发 {cfg['concurrency']} 超出当前引擎能力，使用 {plan['slots']}，继续执行")
        cfg["concurrency"], cfg["gpu_mem"] = plan["slots"], 0
        self.log(f"ToriiGate-0.5 · {cfg['nl_engine']} · 并发 {cfg['concurrency']}")
        opts = {"engine": cfg["nl_engine"], "model": torii_service.KEY, "precision": "q6",
                "served_name": cfg["served_name"], "device": device, "slots": cfg["concurrency"],
                "model_path": item["model_path"], "gpu_mem": None}
        self._start_service(cfg, opts, cancel)

    def _start_service(self, cfg, opts, cancel):
        key = None
        if self.resident:
            from .resident import service_key
            key = service_key(cfg, opts)
            if self.owned_started is not None and self.service_key == key and self.healthy():
                state = VLLM.snapshot()
                cfg.update(runtime_fingerprint=state["fingerprint"], tag_url=state["url"],
                           concurrency=state["fingerprint"].get("slots") or cfg["concurrency"])
                self.log("[Native] 复用已预热的模型服务")
                return
            self.phase("starting_service", f"Native 服务启动中 · {opts['model']}")
        port = urlsplit(cfg["tag_url"]).port or 8000
        with GPU_START_LOCK:
            if cancel.is_set():
                raise Cancelled("已停止准备")
            from ..multi_gpu import MULTI
            from ..jobs import MANAGER
            if MANAGER.running() is not None or MULTI.status in ("starting", "ready", "partial", "stopping"):
                raise ConfigError("已有任务或多卡服务正在运行，请先停止后开工")
            state = VLLM.snapshot()
            while state["status"] == "stopping":
                if cancel.wait(0.25):
                    raise Cancelled("已停止准备")
                state = VLLM.snapshot()
            if state["status"] in ("starting", "ready"):
                matches = state["port"] == port and all(state["overrides"].get(k) == v for k, v in opts.items())
                if self.resident and self.owned_started != state["started"]:
                    raise ConfigError("本机已有独立模型服务，请先停止后再托管 Native")
                if self.verify_only and self.owned_started != state["started"]:
                    if matches and state["status"] == "ready":
                        return
                    raise ConfigError("已有独立 NL 服务，请先停止，再验证本次任务模型")
                if not matches and self.owned_started != state["started"]:
                    raise ConfigError("本机已有不同配置的模型服务，请先停止或选择使用已有服务")
                self.owned_started = state["started"]
                self.phase("unloading_service", "卸载已有 NL 模型，释放显存后重新加载")
                self.stop(True)
            if cancel.is_set():
                raise Cancelled("已停止准备")
            if not self.resident:
                self.phase("starting_service", "启动 NL 模型服务")
            state = VLLM.start(port=port, **opts)
            self.owned_started = state["started"]
            self.service_started = state["started"]
        try:
            ready = self._wait(cancel, VLLM.snapshot, "NL 服务启动")
        except ConfigError:
            state = VLLM.snapshot()
            self.log(f"[NL] {state.get('engine')} · 日志：{state.get('log_path')}")
            for line in state.get('log_tail', [])[-30:]:
                self.log('[NL] ' + line)
            raise
        if opts.get("engine") == "native":
            from ..torii_service import KEY as TORII_KEY
            if opts.get("model") == TORII_KEY:
                from .native_cache import apply, current_preferences
                preferences = current_preferences(cfg)
                try:
                    apply(cfg["tag_url"], preferences)
                except (RuntimeError, ValueError) as exc:
                    raise ConfigError(f"Native 缓存设置未能应用：{exc}") from exc
                self.log("[NL] Native 缓存设置已应用："
                         f"图像预处理 {'开' if preferences['input_cache_enabled'] else '关'}，"
                         f"前缀 KV {'开' if preferences['prefix_cache_enabled'] else '关'}")
        if cfg["nl_engine"] in ("llamacpp", "native"):
            cfg["concurrency"] = ready.get("fingerprint", {}).get("slots") or cfg["concurrency"]
        cfg["tag_url"] = f"http://127.0.0.1:{port}"
        cfg["runtime_fingerprint"] = ready.get("fingerprint") or {}
        if self.resident:
            from .resident import warmup
            self.phase("warming_service", f"Native 服务预热中 · {opts['model']}")
            warmup(cfg)
            self.service_key = key
            self.log("[Native] 预热完成，服务已常驻")

    def _prepare_weights(self, cfg, profile, token, cancel):
        key = cfg["nl_model"]
        gguf_route = cfg["nl_engine"] == "llamacpp" or (cfg["nl_engine"] == "native" and cfg["nl_precision"] in ("f16", "q4", "q5", "q6", "q8"))
        if gguf_route:
            try:
                nl_engine.resolve_weights(profile)
                return
            except ConfigError:
                if not cfg["auto_quantize"]:
                    raise ConfigError("所选 GGUF 精度文件尚未准备；请先本地量化或开启自动量化")
                if cfg["nl_precision"] == "q5":
                    raise ConfigError("Q5 目前需要提供已有 GGUF 文件；自动转换请选择 Q4 / Q6 / Q8")
        else:
            item = models._entry("vlm", key)
            weights = models.weight_summary(item, Path(item["local_abs"]))
            if cfg["nl_precision"] == "mxfp8" and not weights["mxfp8_ready"]:
                raise ConfigError("所选模型没有 MXFP8 1×32 safetensors 权重，请选择对应的 MXFP8 checkpoint")
            if cfg["nl_precision"] == "w4a16" and weights["quantized"]:
                return
            if cfg["nl_precision"] != "w4a16" and weights["raw_ready"]:
                return
            if cfg["nl_precision"] == "w4a16" and not cfg["auto_quantize"]:
                raise ConfigError("W4A16 权重不存在，请先量化或开启自动量化")
        if not models._entry("vlm", key)["raw_ready"]:
            self._download("vlm", key, cfg, token, cancel)
        if gguf_route or cfg["nl_precision"] == "w4a16":
            from ...gguf_convert import CONVERTER
            from ...quantize import QUANT
            manager = CONVERTER if gguf_route else QUANT
            state = manager.state() if manager is CONVERTER else manager.activity()
            if state and state["status"] == "running":
                raise ConfigError("已有量化任务正在运行，请完成后再开工")
            self.phase("quantizing", f"生成 {key} 的 {cfg['nl_precision']} 权重")
            if cancel.is_set():
                raise Cancelled("已停止准备")
            self.quantizer = manager
            if manager is CONVERTER:
                target = {"f16": "f16", "q4": "q4_k_m", "q6": "q6_k", "q8": "q8_0"}[cfg["nl_precision"]]
                manager.start(key, target)
                snapshot = manager.state
            else:
                manager.start(key)
                snapshot = manager.activity
            try:
                self._wait(cancel, snapshot, "本地量化")
            finally:
                if cancel.is_set():
                    manager.cancel()
                    if manager is CONVERTER:
                        manager.wait_done()
                self.quantizer = None

    def stop(self, stop_service=True):
        if self.download:
            downloads.DOWNLOADS.cancel(*self.download)
        if self.quantizer:
            self.quantizer.cancel()
        if self.owned_started is not None:
            if stop_service and VLLM.started == self.owned_started:
                VLLM.stop()
            if stop_service:
                self.owned_started = None

    def healthy(self) -> bool:
        if not self.local_required:
            return True
        VLLM._reap()
        return VLLM.status == "ready" and VLLM.started == self.service_started
