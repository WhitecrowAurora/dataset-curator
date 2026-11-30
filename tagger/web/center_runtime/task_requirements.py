"""从已领分片、已应用分派和仓库策略生成只读配置预览。"""
import hashlib
import json

from ...center_runtime.nl_execution import languages
from .. import models, torii_service
from .task_assets import TARGETS, local_files


def requirements(center, request, selected=""):
    identity = center.identity_key()
    if not all(identity):
        raise ValueError("请先在「连接与账号」连接调度中心")
    board = request(center, "status", {"task_requirements": True})
    policies = board.get("task_requirements", {})
    ws = board.get("workspace") or {}
    leases = [l for l in board.get("leases", []) if l["kind"] in ("active", "prelock")]
    leases.sort(key=lambda l: l["kind"] != "active")
    applied = center.dispatch_plans.snapshot()["applied"] or {}
    tasks = (applied.get("tasks", []) if applied.get("mode") == "online" and applied.get("user_id") == identity[1]
             and applied.get("server", identity[0]) == identity[0] else [])
    repos = list(dict.fromkeys([l["repo"] for l in leases] + list(ws.get("repos") or policies)))
    legacy = "task_requirements" not in board
    if legacy:
        page = request(center, "workspace", {"offset": 0})
        for item in page.get("items", []):
            policies[item["repo"]] = {"config": item.get("execution_config", {})}
        repos = list(dict.fromkeys(repos + list(policies)))
    if not repos:
        raise ValueError("中心尚未给本机分配可配置的数据仓库")
    repo = selected or repos[0]
    if repo not in repos:
        raise ValueError("本次任务仓库已发生变化，请刷新助手")
    lease = next((l for l in leases if l["repo"] == repo), {})
    assigned = [t for t in tasks if t["repo"] == repo and
                (not lease or t["package"] == lease["package"])]
    policy = policies.get(repo) or {}
    config = {**(assigned[0].get("config", {}) if assigned else {}), **policy.get("config", {})}
    plan = lease.get("nl_language_plan") or ({} if lease else policy)
    cfg = center.config()
    mode = cfg["mode"]
    parts = lease.get("missing_parts") if lease else None
    if parts is None:
        parts = [p for p in ("tag", "nl") if mode in (p, "both")
                 and (not assigned or any(t["part"] == p for t in assigned))]
    requested = {}
    if "tag" in parts and config.get("tag_backend", cfg["tag_backend"]) != "none":
        requested["tag"] = config.get("tag_backend", "")
    if "nl" in parts:
        if plan.get("models"):
            for role in languages(plan):
                requested[role] = plan["models"][role]
        else:
            requested["nl"] = config.get("nl_model", "")
    scope = dict(identity=identity, repo=repo, package=lease.get("package") or policy.get("package", ""))
    signature = hashlib.sha256(json.dumps([scope, requested, config, plan.get("policy_version")],
                                          ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    saved = cfg.get("task_setup") or {}
    previous = {r["role"]: r for r in saved.get("rows", [])} if saved.get("signature") == signature else {}
    prepared_assets = (saved.get("assets", []) if saved.get("signature") == signature
                      and saved.get("identity") == identity else [])
    catalog = models.catalog()
    nl = {m["key"]: m for m in [*catalog["vlm"], catalog["torii"]]}
    tag = {m["backend"]: m for m in catalog["tag"]}
    choices = {}
    for key, item in {**nl, **tag}.items():
        is_tag = key in tag
        precisions = [cfg["tag_precision"]] if is_tag else ["q6"] if key == torii_service.KEY else list(TARGETS)
        choices[key] = dict(repo=item.get("download_repo", ""), precisions=precisions, tag=is_tag,
                            ready=[p for p in precisions if (item["ready"] if is_tag else local_files(item, p))],
                            projection="" if is_tag else item.get("mmproj") or "ToriiGate-0.5-fp16.mmproj.gguf")
    rows = []
    for role, required in requested.items():
        old = previous.get(role, {})
        model = required or old.get("model") or (cfg["tag_backend"] if role == "tag" else cfg["nl_model"])
        if not model:
            model = next((k for k, v in nl.items() if v["gguf_ready"]), next(iter(nl), ""))
        choice = choices.get(model, {})
        constraint = config.get("tag_precision" if role == "tag" else "nl_precision", "")
        tier = constraint or old.get("precision") or (cfg["tag_precision"] if role == "tag" else
                "q6" if model == torii_service.KEY else cfg["nl_precision"] if cfg["nl_precision"] in TARGETS else "q6")
        rows.append(dict(role=role, model=model, precision=tier, repo=old.get("repo", choice.get("repo", "")),
                         required_model=required, required_precision=constraint,
                         current_model=cfg.get({"tag":"tag_backend","nl":"nl_model"}.get(role,f"nl_{role}_model")) or "自动",
                         locks=old.get("locks", [])))
    engine = config.get("nl_engine") or cfg["nl_engine"]
    return dict(**scope, repos=repos, signature=signature, rows=rows, choices=choices,
                previous_signature=saved.get("signature") if saved.get("identity") == identity and saved.get("rows") else "",
                assets=prepared_assets,
                engine=engine, required_engine=config.get("nl_engine", ""), source="已领分片" if lease else
                "已应用分派" if assigned else "仓库策略", config=config, legacy=legacy and not lease.get("nl_language_plan"),
                zh_ratio=plan.get("zh_ratio") if plan.get("models") else None)
