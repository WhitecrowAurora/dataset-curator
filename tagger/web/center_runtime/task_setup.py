"""调度中心的任务配置、加载验证和本机锁定。"""
import re
import threading
from fastapi import HTTPException

from .. import downloads, models, torii_service
from ...config import ConfigError
from . import task_assets as assets
from .config import execution_config
from .inference import InferenceRuntime
from .task_requirements import requirements

FIELDS = ("model", "precision", "repo")


def model_fields(rows):
    fields = {}
    for row in rows:
        role = row["role"]
        if role == "tag":
            fields.update(tag_backend=row, tag_precision=row)
        elif role == "nl":
            fields.update(nl_model=row, nl_precision=row)
        else:
            fields[f"nl_{role}_model"] = row
            fields.setdefault("nl_model", row)
            fields.setdefault("nl_precision", row)
    return {key: row for key, row in fields.items()
            if ("precision" if key.endswith("precision") else "model") in row["locks"]}


class TaskSetup:
    def __init__(self, center, request):
        self.center, self.request = center, request
        self.lock = center.runtime.lock
        self.job = {"status": "idle", "message": ""}
        self.runtime = None
        self.cancel = threading.Event()

    @property
    def running(self):
        return self.job["status"] == "running"

    def idle(self):
        c = self.center
        if c.runtime.active or c.runtime.working or c.offline.running or c.leases.running:
            raise ValueError("请先退出托管并等待当前任务结束，再应用配置")

    def snapshot(self):
        with self.lock:
            job = dict(self.job)
            rt = self.runtime
            if rt and rt.download:
                state = downloads.DOWNLOADS.state_of(*rt.download) or {}
                job.update(progress=state.get("percent"), detail=state.get("current"))
            elif rt and rt.quantizer:
                state = rt.quantizer.state() or {}
                job.update(progress=state.get("percent"), detail=state.get("stage"))
            return job

    def preview(self, repo=""):
        return requirements(self.center, self.request, repo)

    def phase(self, step, text):
        with self.lock:
            self.job.update(step=step, message=text)

    def unlock(self, body):
        with self.lock:
            self.idle()
            setup = self.center.config()["task_setup"]
            if not setup or setup.get("signature") != body.get("signature") or setup.get("identity") != self.center.identity_key():
                raise ValueError("任务配置已更新，请刷新")
            if body.get("field") == "all":
                self.center.save_config(task_setup={})
                return {"ok": True}
            row = next((r for r in setup["rows"] if r["role"] == body.get("role")), None)
            if not row or body.get("field") not in FIELDS:
                raise ValueError("锁定字段无效")
            row["locks"] = [k for k in row["locks"] if k != body["field"]]
            if not row["locks"]:
                setup["rows"].remove(row)
            self.center.save_config(task_setup=setup)
        return {"ok": True}

    def start(self, body):
        plan = self.preview(body.get("repo", ""))
        with self.lock:
            self.idle()
            if not plan["rows"] or plan["signature"] != body.get("signature"):
                raise ValueError("本次任务要求已更新，请重新打开助手")
            engine = body.get("engine")
            has_nl = any(row["role"] != "tag" for row in plan["rows"])
            if has_nl and (engine not in ("llamacpp", "native") or plan["required_engine"] not in ("",engine)
                           or plan["config"].get("inference_source", "local") != "local"):
                raise ValueError("此任务需要兼容的本机引擎，当前助手支持 llama.cpp 和 native")
            rows = []
            supplied = {r["role"]: r for r in body["rows"]}
            for expected in plan["rows"]:
                role = expected["role"]
                row = {k: supplied[role][k] for k in FIELDS}
                for field in FIELDS:
                    required = expected.get("required_" + field)
                    if (required and row[field] != required or
                            field in expected["locks"] and row[field] != expected[field]):
                        raise ValueError(f"{role} 的 {field} 与任务要求或锁定值不符")
                choice = plan["choices"].get(row["model"])
                if not choice or choice["tag"] != (role == "tag"):
                    raise ValueError("请选择清单中的任务模型")
                if not re.fullmatch(r"[\w-]+/[\w.-]+", row["repo"], re.ASCII) or ".." in row["repo"] or row["repo"].endswith("."):
                    raise ValueError("Hugging Face 模型仓库 ID 应为组织名/仓库名")
                if role == "tag":
                    if row["repo"] != choice["repo"] or row["precision"] not in ("tf32","fp32","bf16","fp16"):
                        raise ValueError("TAG 模型需使用清单指定的分类器仓库和支持的精度")
                elif row["precision"] not in choice["precisions"]:
                    raise ValueError("该模型不支持所选 GGUF 精度")
                if any(r["model"] == row["model"] and any(r[k] != row[k] for k in FIELDS) for r in rows):
                    raise ValueError("同一模型用于中英文时请选择相同的精度和来源")
                rows.append(dict(**row, role=role, locks=list(FIELDS)))
            supplied_weights = body.get("weights", [])
            if not isinstance(supplied_weights, list):
                raise ValueError("自然语言权重选择无效")
            weights = []
            selected_weights = set()
            required_weights = {(row["model"], row["precision"]) for row in rows if row["role"] != "tag"}
            for selected in supplied_weights:
                if not isinstance(selected, dict):
                    raise ValueError("自然语言权重选择无效")
                model, precision = selected.get("model"), selected.get("precision")
                choice = plan["choices"].get(model)
                if not choice or choice["tag"] or precision not in choice["precisions"]:
                    raise ValueError("请选择清单中支持的自然语言模型和量化等级")
                key = model, precision
                if key in selected_weights or key in required_weights:
                    raise ValueError("自然语言模型和量化等级不能重复选择")
                selected_weights.add(key)
                weights.append(dict(model=model, precision=precision, repo=choice["repo"]))
            if weights and not has_nl:
                raise ValueError("当前任务不需要自然语言权重")
            changed = {}
            if has_nl:
                default = next(r for r in rows if r["role"] != "tag")
                changed.update(inference_source="local", nl_engine=engine,
                               nl_model=plan["config"].get("nl_model") or default["model"],
                               nl_precision=plan["config"].get("nl_precision") or default["precision"])
            for r in rows:
                if r["role"] in ("zh","en"):
                    changed["nl_" + r["role"] + "_model"] = r["model"]
                if r["role"] == "tag":
                    changed.update(tag_backend=r["model"], tag_precision=r["precision"])
            if any(r["role"] in ("zh", "en") for r in rows):
                for role in ("zh", "en"):
                    changed.setdefault(f"nl_{role}_model", "")
            cfg = {**self.center.config(), **changed}
            execution_config(cfg)
            self.cancel = threading.Event()
            self.job = dict(status="running", step="checking", message="检查本机依赖", signature=plan["signature"])
            threading.Thread(target=self.run, args=(plan, rows, weights, cfg, changed, body.get("accel") is True),
                             name="center-task-setup", daemon=True).start()
            return self.snapshot()

    def run(self, plan, rows, weights, cfg, changed, accel):
        runtime = InferenceRuntime(self.center._push, self.phase)
        runtime.verify_only = True
        self.runtime = runtime
        try:
            token = self.center.credentials.effective_token() or ""
            nl = [r for r in rows if r["role"] != "tag"]
            all_nl = [*nl, *weights]
            if len(nl) < len(rows):
                assets.ensure_extra("tag", runtime, self.cancel)
            if all_nl and cfg["nl_engine"] == "native":
                assets.ensure_extra("native-nl", runtime, self.cancel)
                if accel:
                    for group in dict.fromkeys("torii-accel" if r["model"] == torii_service.KEY else "native-triton" for r in all_nl):
                        assets.ensure_extra(group, runtime, self.cancel)
            elif all_nl:
                assets.ensure_llama(runtime, self.cancel)
            if all_nl:
                from ...text_encoding.settings import load
                from ...text_encoding.download import prepare as prepare_tokenizer
                if not all((load().path / n).is_file() for n in ("tokenizer.json", "tokenizer_config.json")):
                    self.phase("downloading", "准备训练 tokenizer")
                    prepare_tokenizer(proxy=models.proxy_url(), base=models.endpoint_url())
            verified = {}
            for row in rows:
                options = {**cfg, "auto_download": True, "auto_quantize": True}
                if row["role"] == "tag":
                    options.update(mode="tag", tag_backend=row["model"], tag_precision=row["precision"])
                else:
                    key = row["model"], row["repo"], row["precision"]
                    if key in verified:
                        row.update(verified[key])
                        continue
                    item = torii_service.model_entry() if row["model"] == torii_service.KEY else models._entry("vlm", row["model"])
                    result = assets.prepare(row, item, cfg["nl_engine"], runtime, token, self.cancel)
                    row.update({k:result[k] for k in ("metadata","gguf","mmproj") if k in result})
                    options.update(mode="nl", nl_model=row["model"], nl_precision=row["precision"], weight_binding=row)
                self.phase("loading", f"验证加载 {row['model']}")
                runtime.prepare(options, token, self.cancel)
                runtime.stop(True)
                if row["role"] != "tag":
                    verified[key] = {k:row[k] for k in ("metadata","gguf","mmproj") if k in row}
            for weight in weights:
                key = weight["model"], weight["repo"], weight["precision"]
                if key in verified:
                    continue
                row = dict(weight)
                item = torii_service.model_entry() if row["model"] == torii_service.KEY else models._entry("vlm", row["model"])
                result = assets.prepare(row, item, cfg["nl_engine"], runtime, token, self.cancel)
                row.update({k:result[k] for k in ("metadata","gguf","mmproj") if k in result})
                options = {**cfg, "auto_download": True, "auto_quantize": True,
                           "mode": "nl", "nl_model": row["model"], "nl_precision": row["precision"],
                           "weight_binding": row}
                self.phase("loading", f"验证加载 {row['model']} {row['precision'].upper()}")
                runtime.prepare(options, token, self.cancel)
                runtime.stop(True)
                verified[key] = {k:row[k] for k in ("metadata","gguf","mmproj") if k in row}
            latest = self.preview(plan["repo"])
            with self.lock:
                if latest["signature"] != plan["signature"] or self.cancel.is_set():
                    raise ValueError("任务或身份已变化，请重新同步")
                setup = {k:plan[k] for k in ("repo","identity","package","signature")}
                self.center.save_config(**changed, task_setup={**setup,"rows":rows,"assets":weights})
                self.job.update(status="done", message="加载检查通过，任务配置已锁定", changed=changed)
        except Exception as exc:
            with self.lock:
                self.job.update(status="error", message=self.center.credentials.redact(f"{self.job['message']}：{exc}"))
        finally:
            runtime.stop(True)
            with self.lock:
                if self.runtime is runtime:
                    self.runtime = None


def mount(routes, center, request):
    setup = center.task_setup = TaskSetup(center, request)
    def call(fn, *args):
        try:
            return fn(*args)
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, ConfigError) as exc:
            raise HTTPException(400, center.credentials.redact(str(exc))) from exc
    @routes.get("/task-setup")
    def preview(repo: str = ""):
        return call(setup.preview, repo)
    @routes.get("/task-setup/job")
    def job():
        return setup.snapshot()
    @routes.post("/task-setup", status_code=202)
    def start(body: dict):
        return call(setup.start, body)
    @routes.post("/task-setup/unlock")
    def unlock(body: dict):
        return call(setup.unlock, body)
