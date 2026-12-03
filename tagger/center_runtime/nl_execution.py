"""逐租约准备本机 NL 服务，按语言顺序复用同一设备。"""
from __future__ import annotations

import os
from pathlib import Path

from .delivery_state import save
from .nl_language import LEGACY_ZH_MODEL, ZH_MODEL, LanguageChoices, store_path, validate

ENV_CONFIG = "LULYNX_CENTER_LEASE_EXECUTION"
ENV_CLIENT = "LULYNX_CENTER_EXECUTION"
ENV_LANGUAGE = "LULYNX_CENTER_NL_LANGUAGE"
ZH_TIMEOUT_S = 600
MODEL_SWITCH_ATTEMPTS = 5
MODEL_SWITCH_RETRY_DELAY_S = 2
MODEL_REQUIRED = f"本次任务需要 Qwen3-VL 非审查版（{ZH_MODEL}），请下载并量化"
LEGACY_MODEL_REQUIRED = "本次任务需要 Qwen3-VL，请下载并量化"


def supported(cfg):
    return (cfg.get("inference_source") == "local" and (cfg.get("mode") != "tag" or cfg.get("follow_task_models"))
            and not cfg.get("cmd_template")
            and (cfg.get("mode") != "both" or cfg.get("tag_backend") != "none"))


def client_settings(cfg):
    fields = ("mode", "tag_backend", "tag_device", "tag_precision", "tag_model_dir",
              "tag_model", "runtime_fingerprint")
    return {**{field: cfg.get(field) for field in fields},
            "guard_gpu_index": cfg.get("guard_gpu_index"),
            "guard_gpu_name": cfg.get("guard_gpu_name"),
            **({"native_probe": cfg["native_probe"]} if cfg.get("native_probe") else {}),
            **({"timeout": cfg["timeout"]} if "timeout" in cfg else {}),
            "caption_format": cfg.get("caption_format", ""),
            "url": cfg["tag_url"], "model_name": cfg["served_name"],
            "tag_batch": cfg["tag_batch"] or 1, "concurrency": cfg["concurrency"] or 2}


def ready_precision(model, preferred="", *, cfg=None):
    from ..web import models, torii_service

    if model == torii_service.KEY:
        ready = torii_service.model_entry()["ready"]
        return "q6" if ready or cfg and cfg.get("auto_download") else None
    item = models._entry("vlm", model)
    if cfg and cfg.get("nl_engine") == "native" and preferred in ("fp16", "bf16", "fp8", "int8", "w4a16"):
        if preferred == "w4a16":
            can_prepare = item.get("raw_ready") or cfg.get("auto_download")
            return preferred if item.get("quantized") or cfg.get("auto_quantize") and can_prepare else None
        return preferred if item.get("raw_ready") or cfg.get("auto_download") else None
    if preferred == "f16":
        if "f16" in item["gguf_ready"]:
            return preferred
        return preferred if cfg and cfg.get("auto_quantize") and (
            item.get("raw_ready") or cfg.get("auto_download")) else None
    if preferred in ("q4", "q5", "q6", "q8"):
        if preferred in item["gguf_ready"]:
            return preferred
        can_prepare = item.get("raw_ready") or cfg and cfg.get("auto_download")
        can_quantize = cfg and cfg.get("auto_quantize") and preferred in ("q4", "q6", "q8")
        return preferred if can_prepare and can_quantize else None
    ready = next((tier for tier in ("q4", "q6", "q8") if tier in item["gguf_ready"]), None)
    if ready:
        return ready
    return "q6" if cfg and cfg.get("auto_quantize") and (
        item.get("raw_ready") or cfg.get("auto_download")) else None


def model_preferences(cfg):
    if cfg.get("follow_task_models"):
        return {"zh": "", "en": ""}
    return {language: cfg.get(f"nl_{language}_model", "") for language in ("zh", "en")}


def plan_for(lease, parts, cfg=None):
    plan = lease.get("nl_language_plan")
    if "nl" not in parts or not isinstance(plan, dict) or plan.get("version") not in (2, 3):
        return None
    plan = validate(plan, repo=lease["repo"], source_sha256=lease.get("sha256"))
    if not cfg and plan['strategy'] == 'package':
        return plan
    engine = (cfg or {}).get("nl_engine", "llamacpp")
    if engine not in ("llamacpp", "native"):
        raise ValueError("中心中英文自动切换支持 llama.cpp 或 native，请在托管设置中选择其中一种")
    return plan


def check_preferences(plan, routes, cfg):
    preferences = model_preferences(cfg)
    for language in routes:
        selected = preferences[language]
        if selected and selected != plan["models"][language]:
            label = "中文" if language == "zh" else "英文"
            raise ValueError(f"{label} NL 模型选择 {selected} 与中心任务要求 {plan['models'][language]} 不匹配；请退出托管后选择跟随中心下发或相同模型")


def languages(plan):
    if plan["zh_ratio"] in (0, 1):
        return ("zh",) if plan["zh_ratio"] else ("en",)
    return "en", "zh"


def lease_routes(plan, root, output, package, image_ids):
    """只为仍有未完成 NL 图片的语言准备模型。"""
    image_ids = [str(image_id) for image_id in image_ids]
    choices = LanguageChoices(plan, output, store=store_path(root))
    by_language = {"en": [], "zh": []}
    for image_id in image_ids:
        by_language[choices.language(image_id)].append(image_id)
    if not image_ids:
        return {}, 0

    from ..inference.part_artifacts import completed_part
    from ..verification.local import paths
    from .snapshot import exists, state

    completed = completed_part(output, "nl", image_ids=set(image_ids),
                               paths=paths(output, package, isolated=exists(output)),
                               resolutions=state(output).get("resolutions", []),
                               include_excluded=True)
    routes, skipped = {}, 0
    try:
        for language in ("en", "zh"):
            assigned = by_language[language]
            if not assigned:
                continue
            if any(image_id not in completed for image_id in assigned):
                # 客户端会逐图跳过已有结果；保留该语言全量分配数给进度统计。
                routes[language] = len(assigned)
            else:
                skipped += len(assigned)
    finally:
        completed.close()
    return routes, skipped


def route_summary(plan, routes, skipped=0):
    labels = {"en": "英文", "zh": "中文"}
    rows = []
    for language in ("en", "zh"):
        model = plan["models"].get(language, "未配置")
        count = int(routes.get(language, 0))
        rows.append(f"{labels[language]} {count} 张 → {model}" if count else
                    f"{labels[language]} 0 张，本片不调用 {model}")
    if skipped:
        rows.append(f"历史已完成跳过 {skipped} 张")
    return "[NL路由] 本片分配：" + "；".join(rows)


def fingerprint_matches_model(resolved, model):
    fingerprint = resolved.get("runtime_fingerprint") or {}
    actual = str(fingerprint.get("model_id") or "")
    return actual == model or actual.startswith(model + "@")


class ModelRouteError(RuntimeError):
    """启动后的服务模型与中心计划不符，重启目标模型后可再次核验。"""


def task_config(cfg, lease):
    """只将已验证的本机文件交给匹配的仓库和任务。"""
    cfg = dict(cfg)
    overrides = lease.get("task_models") or {}
    if overrides:
        if not cfg.get("follow_task_models") or not supported(cfg):
            raise ValueError("本租约指定了模型或精度，请开启跟随派单后续做")
        if not isinstance(overrides, dict) or set(overrides) - {"tag_backend", "tag_precision", "nl_model", "nl_precision"}:
            raise ValueError("租约模型字段无效")
        from ..web.center_runtime.config import execution_config
        cfg.update(overrides)
        execution_config(cfg)
    setup = cfg.pop("task_setup", {})
    if (setup.get("repo") != lease.get("repo") or not setup
            or setup.get("package") and setup["package"] != lease.get("package")):
        return cfg
    plan = lease.get("nl_language_plan") or {}
    entries = setup["rows"]
    if plan.get("models"):
        if not cfg.get("follow_task_models") and any(row["role"] in ("zh", "en") and plan["models"].get(row["role"]) != row["model"]
               for row in entries):
            return cfg
        cfg["task_weights"] = {row["role"]: row for row in entries if row["role"] in ("zh", "en")
                               and plan["models"].get(row["role"]) == row["model"]
                               and (not overrides.get("nl_precision") or overrides["nl_precision"] == row["precision"])
                               and (cfg.get("follow_task_models") or cfg.get(f"nl_{row['role']}_model") in ("", row["model"]))}
    for row in entries:
        if row["role"] == "nl" and not plan.get("models") and cfg.get("nl_model") == row["model"]:
            if cfg.get("nl_precision") == row["precision"]:
                cfg["weight_binding"] = row
            elif "repo" in row["locks"] and not cfg.get("follow_task_models"):
                raise ValueError("精度已手动修改，请在任务快速配置助手中验证锁定仓库的对应权重")
    return cfg


def wait_models(plan, lease, out_dir, state, log, cfg, routes):
    """等待期间保留原租约，由原有心跳线程续期。"""
    reported = None
    check_preferences(plan, routes, cfg)
    models = {language: plan["models"][language] for language in routes}
    bindings = cfg.get("task_weights", {})
    preferred = cfg.get("nl_precision", "")
    while not state.stop.is_set():
        precisions = {}
        for language, model in models.items():
            row = bindings.get(language)
            if row:
                precisions[language] = row["precision"] if all(Path(row[k]).is_file() for k in ("gguf", "mmproj")) else None
            else:
                precisions[language] = ready_precision(model, preferred, cfg=cfg)
        if all(precisions.values()):
            if reported:
                log("[NL] 所需模型已就绪，继续当前任务")
            return precisions
        missing = [(language, model, bindings.get(language, {}).get("precision") or
                    ("q6" if model == "torii-gate-0.5" else preferred))
                   for language, model in models.items() if not precisions[language]]
        if missing != reported:
            message = (MODEL_REQUIRED if any(language == "zh" and model == ZH_MODEL for language, model, _ in missing)
                       else LEGACY_MODEL_REQUIRED if any(language == "zh" for language, _, _ in missing)
                       else "本次任务需要的英文 NL 模型尚未就绪，请在模型管理中准备")
            details = "、".join(f"{model} {precision.upper()}".strip() for _, model, precision in missing)
            message += f"（{details}）"
            save(out_dir, lease, "waiting_model", error=message, report={"models": list(dict.fromkeys(model for _, model, _ in missing))})
            log("[NL] " + message)
            with state.lock:
                state.phase = "waiting_model"
            reported = missing
        stop_file = os.environ.get("FOXLABEL_STOP_FILE")
        if stop_file and Path(stop_file).exists():
            raise KeyboardInterrupt
        state.stop.wait(5)
    return None


def execute(cfg, plan, precisions, parts, state, run, log, *, zh_runtime=None, on_stage=None):
    from ..web.center_runtime.inference import Cancelled, InferenceRuntime, ServiceStartError

    from .resident_client import ENV, ResidentClient
    channel = os.environ.get(ENV)
    runtime = (ResidentClient(channel, state.stop) if channel else
               InferenceRuntime(log, lambda phase, message: log("[NL] " + message)))
    token = os.environ.get("HF_TOKEN") or ""
    try:
        if plan is None:
            mode = parts[0] if len(parts) == 1 else cfg["mode"]
            if "nl" in parts:
                log(f"[NL路由] 租约没有中心语言计划，使用本地默认 NL 模型 {cfg.get('nl_model') or '未指定'}")
            resolved = runtime.prepare({**cfg, "mode": mode}, token, state.stop)
            result = run(parts, resolved, "")
            return 1 if state.stop.is_set() else result
        routes = [("tag", "", "")] if "tag" in parts else []
        routes.extend(("nl", language, plan["models"][language])
                      for language in ("en", "zh") if language in precisions)
        if not routes and on_stage:
            on_stage("nl", "")
        result = 0
        current_model = ""
        for part, language, model in routes:
            if state.stop.is_set():
                raise Cancelled("租约已停止")
            if on_stage:
                on_stage(part, language)
            options = {**cfg, "mode": part}
            if model:
                concurrency = cfg.get(f"nl_{language}_concurrency", cfg.get("concurrency", 0))
                options.update(nl_model=model, nl_precision=precisions[language],
                               weight_binding=cfg.get("task_weights", {}).get(language),
                               concurrency=concurrency,
                               max_model_len=0, gpu_mem=0)
                if cfg.get("inference_source") == "local":
                    # 服务别名也参与客户端的 Torii 识别，不能沿用默认模型的别名。
                    options["served_name"] = model
                log(f"[NL] {language} · {model} · {cfg['nl_engine']} · {precisions[language]} · "
                    f"并发{'自动' if not concurrency else concurrency}")
            if language == "zh":
                policy = zh_runtime if isinstance(zh_runtime, dict) else {}
                timeout = policy.get("timeout_s")
                options["timeout"] = (timeout if type(timeout) is int and 1 <= timeout <= ZH_TIMEOUT_S
                                      else ZH_TIMEOUT_S)
                options["auto_nl_concurrency"] = (
                    not options["concurrency"] and policy.get("auto_concurrency") is not False
                )
            elif language:
                options["auto_nl_concurrency"] = not options["concurrency"]
            label = "中文" if language == "zh" else "英文" if language else ""
            if language and current_model and current_model != model:
                log(f"[NL切换] {current_model} → {model}；先停止前一模型服务")
                runtime.stop(True)
            attempts = MODEL_SWITCH_ATTEMPTS if language and cfg.get("inference_source") == "local" else 1
            for attempt in range(attempts):
                try:
                    resolved = runtime.prepare(options, token, state.stop)
                    if language and cfg.get("inference_source") == "local":
                        actual_model = resolved.get("nl_model")
                        fingerprint_model = (resolved.get("runtime_fingerprint") or {}).get("model_id")
                        healthy = runtime.healthy()
                        if (actual_model != model or not fingerprint_matches_model(resolved, model) or not healthy):
                            raise ModelRouteError(
                                f"{label}路由要求 {model}，但模型解析为 {actual_model or '未知'}，"
                                f"服务指纹为 {fingerprint_model or '未知'}，服务实例就绪={healthy}"
                            )
                    break
                except Cancelled:
                    raise
                except Exception as exc:
                    runtime.stop(True)
                    if not isinstance(exc, (ServiceStartError, ModelRouteError)):
                        log(f"[NL切换] {label or part}模型 {model} 准备失败，属于配置、权重或服务占用问题，"
                            f"不再重试：{exc}；本片产物保留，未继续生成或回传")
                        raise
                    if attempt + 1 == attempts:
                        log(f"[NL重试] {label or part}模型 {model} 连续 {attempts} 次启动/核验失败：{exc}；"
                            "本片产物保留，未继续生成或回传")
                        raise
                    log(f"[NL重试] {label}模型 {model} 第 {attempt + 1}/{attempts} 次启动/核验失败：{exc}；"
                        f"已停止异常服务，{MODEL_SWITCH_RETRY_DELAY_S} 秒后重新启动目标模型")
                    if state.stop.wait(MODEL_SWITCH_RETRY_DELAY_S):
                        raise Cancelled("已停止准备")
            if language:
                if (options.get("auto_nl_concurrency") and cfg["nl_engine"] == "native"
                        and cfg.get("inference_source") == "local"):
                    fp = resolved.get("runtime_fingerprint") or {}
                    resolved["native_probe"] = dict(language=language, model=model,
                        precision=precisions[language], device=fp.get("device"), gpu=resolved.get("probe_gpu"),
                        path=fp.get("model_path"), binding=options.get("weight_binding"),
                        revision=fp.get("model_revision"), context=fp.get("max_model_len"),
                        pixels=fp.get("max_pixels"), input_cache=resolved.get("input_cache_enabled"),
                        prefix_cache=resolved.get("prefix_cache_enabled"))
                actual_model = resolved.get("nl_model")
                fingerprint_model = (resolved.get("runtime_fingerprint") or {}).get("model_id")
                current_model = actual_model or model
                log(f"[NL就绪] {label}路由模型 {current_model}；服务模型名 {resolved['served_name']}；"
                    f"服务指纹 {fingerprint_model or '未知'}")
                timeout = resolved.get("timeout")
                timeout_text = f"{timeout} 秒" if isinstance(timeout, (int, float)) and timeout > 0 else "客户端默认"
                metric = "服务槽位上限" if resolved.get("native_probe") else "实际并发"
                log(f"[NL] {label}请求超时 {timeout_text} · {metric} {resolved.get('concurrency', '未知')}")
                log(f"[NL执行] 开始调用{label}模型 {model}")
            code = run([part], resolved, language)
            if language:
                log(f"[NL执行] {label}模型执行结束，退出码 {code}")
            if code:
                result = code
        return 1 if state.stop.is_set() else result
    except Cancelled:
        state.stop.set()
        return 1
    finally:
        if not channel:
            runtime.stop(True)
