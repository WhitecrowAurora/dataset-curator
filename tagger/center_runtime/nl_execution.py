"""逐租约准备本机 NL 服务，按语言顺序复用同一设备。"""
from __future__ import annotations

import os
from pathlib import Path

from .delivery_state import save
from .nl_language import ZH_MODEL, validate

ENV_CONFIG = "LULYNX_CENTER_LEASE_EXECUTION"
ENV_CLIENT = "LULYNX_CENTER_EXECUTION"
ENV_LANGUAGE = "LULYNX_CENTER_NL_LANGUAGE"
MODEL_REQUIRED = "本次任务需要 Qwen3-VL 参与，请下载并量化"


def supported(cfg):
    return (cfg.get("inference_source") == "local" and cfg.get("mode") != "tag"
            and not cfg.get("cmd_template")
            and (cfg.get("mode") != "both" or cfg.get("tag_backend") != "none"))


def client_settings(cfg):
    fields = ("mode", "tag_backend", "tag_device", "tag_precision", "tag_model_dir",
              "tag_model", "runtime_fingerprint")
    return {**{field: cfg.get(field) for field in fields},
            "caption_format": cfg.get("caption_format", ""),
            "url": cfg["tag_url"], "model_name": cfg["served_name"],
            "tag_batch": cfg["tag_batch"] or 1, "concurrency": cfg["concurrency"] or 2}


def ready_precision(model):
    from ..web import models, torii_service

    if model == torii_service.KEY:
        return "q6" if torii_service.model_entry()["ready"] else None
    item = models._entry("vlm", model)
    return next((tier for tier in ("q4", "q6", "q8")
                 if tier in item["gguf_ready"]), None)


def plan_for(lease, parts):
    plan = lease.get("nl_language_plan")
    if "nl" not in parts or not isinstance(plan, dict) or plan.get("version") != 2:
        return None
    return validate(plan, repo=lease["repo"], source_sha256=lease.get("sha256"))


def languages(plan):
    if plan["strategy"] == "package":
        return ("zh",) if plan["zh_ratio"] else ("en",)
    return "zh", "en"


def wait_models(plan, lease, out_dir, state, log):
    """等待期间保留原租约，由原有心跳线程续期。"""
    reported = None
    while not state.stop.is_set():
        models = dict.fromkeys(plan["models"][language] for language in languages(plan))
        precisions = {model: ready_precision(model) for model in models}
        if all(precisions.values()):
            if reported:
                log("[NL] 所需模型已就绪，继续当前任务")
            return precisions
        missing = [model for model, precision in precisions.items() if not precision]
        message = MODEL_REQUIRED if ZH_MODEL in missing else "本次任务需要的英文 NL 模型尚未就绪，请在模型管理中准备"
        if missing != reported:
            save(out_dir, lease, "waiting_model", error=message, report={"models": missing})
            log("[NL] " + message + "（" + "、".join(missing) + "）")
            with state.lock:
                state.phase = "waiting_model"
            reported = missing
        stop_file = os.environ.get("FOXLABEL_STOP_FILE")
        if stop_file and Path(stop_file).exists():
            raise KeyboardInterrupt
        state.stop.wait(5)
    return None


def execute(cfg, plan, precisions, parts, state, run, log):
    from ..web.center_runtime.inference import Cancelled, InferenceRuntime

    runtime = InferenceRuntime(log, lambda phase, message: log("[NL] " + message))
    token = os.environ.get("HF_TOKEN") or ""
    try:
        if plan is None:
            mode = parts[0] if len(parts) == 1 else cfg["mode"]
            resolved = runtime.prepare({**cfg, "mode": mode}, token, state.stop)
            return run(parts, resolved, "")
        routes = [("tag", "", "")] if "tag" in parts else []
        routes.extend(("nl", language, plan["models"][language]) for language in languages(plan))
        result = 0
        for part, language, model in routes:
            if state.stop.is_set():
                break
            options = {**cfg, "mode": part}
            if model:
                options.update(nl_model=model, nl_engine="llamacpp", nl_precision=precisions[model],
                               auto_download=False, auto_quantize=False, max_model_len=0, gpu_mem=0)
                log(f"[NL] {language} · {model} · {precisions[model]}")
            resolved = runtime.prepare(options, token, state.stop)
            code = run([part], resolved, language)
            if code:
                result = code
        return result
    except Cancelled:
        state.stop.set()
        return 1
    finally:
        runtime.stop(True)
