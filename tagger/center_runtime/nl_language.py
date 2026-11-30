"""中心租约的 NL 语言计划与逐图首次选择；重试不重新抽取语言。"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import unicodedata

ENV_PLAN = "FOXLABEL_NL_LANGUAGE_PLAN"
ENV_STORE = "FOXLABEL_NL_LANGUAGE_STORE"
FIELDS = {"version", "repo", "source_sha256", "policy_version", "zh_ratio", "seed"}
ZH_MODEL = "qwen3vl-8b-abliterated"
LEGACY_ZH_MODEL = "qwen3vl-8b"
EN_MODELS = ("torii-gate-0.5", LEGACY_ZH_MODEL, ZH_MODEL)
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")
QUOTES = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"')


def matches_caption(caption, language):
    body = QUOTES.sub("", caption)
    letters = [char for char in body if char.isalpha()]
    if len(letters) < 10:
        return False
    count = (len(HAN.findall(body)) if language == "zh"
             else sum(char.isascii() or "LATIN" in unicodedata.name(char, "") for char in letters))
    return count * 5 >= len(letters) * 4


def validate(value, *, repo, source_sha256):
    if not isinstance(value, dict):
        raise ValueError("中心 NL 语言计划字段不完整或不受支持")
    version = value.get("version")
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("中心 NL 语言计划版本不受支持")
    if set(value) != (FIELDS | {"models", "strategy"} if version in (2, 3) else FIELDS):
        raise ValueError("中心 NL 语言计划字段不完整或不受支持")
    if version in (2, 3):
        models = value["models"]
        expected_zh_model = LEGACY_ZH_MODEL if version == 2 else ZH_MODEL
        if (not isinstance(models, dict) or set(models) != {"zh", "en"}
                or models["zh"] != expected_zh_model or models["en"] not in EN_MODELS):
            raise ValueError("中心 NL 语言计划指定的模型不受支持")
    if (not isinstance(value["repo"], str) or not value["repo"]
            or value["repo"] != repo
            or not isinstance(value["source_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["source_sha256"])
            or value["source_sha256"] != source_sha256):
        raise ValueError("中心 NL 语言计划与当前仓库或源分片不匹配")
    if type(value["policy_version"]) is not int or value["policy_version"] < 1:
        raise ValueError("中心 NL 语言计划缺少有效策略版本")
    ratio = value["zh_ratio"]
    if type(ratio) not in (int, float) or not math.isfinite(ratio) or not 0 <= ratio <= 1:
        raise ValueError("中心 NL 中文比例必须为 0 到 1 之间的有限数值")
    if version in (2, 3) and (value["strategy"] not in ("image", "package")
                              or value["strategy"] == "package" and ratio not in (0, 1)):
        raise ValueError("中心 NL 语言分配方式无效")
    if not isinstance(value["seed"], str) or not value["seed"] or len(value["seed"]) > 256:
        raise ValueError("中心 NL 语言计划缺少有效种子")
    return dict(value)


def store_path(root):
    return Path(root).resolve() / ".nl-language.sqlite3"


def environment(lease, root):
    value = lease.get("nl_language_plan")
    store = str(store_path(root))
    if value is None:
        # 新图恢复本地规则，已选语言的失败图片仍能从同源账本续做。
        return {ENV_PLAN: "", ENV_STORE: store, "FOXLABEL_NL_LANGUAGE": "", "FOXLABEL_NL_MODEL": ""}
    plan = validate(value, repo=lease.get("repo"), source_sha256=lease.get("sha256"))
    language = ('zh' if plan['zh_ratio'] else 'en') if plan.get('strategy') == 'package' else ''
    return {ENV_PLAN: json.dumps(plan, ensure_ascii=False), ENV_STORE: store,
            'FOXLABEL_NL_LANGUAGE': language,
            'FOXLABEL_NL_MODEL': plan['models'][language] if language else ''}


def supported_config(config, resolved=None):
    from ..inference.torii_caption import is_torii
    resolved = resolved or {}
    if config.get("mode") == "tag" or resolved.get("caption_format") == "torii":
        return False
    local = config.get("inference_source", "local") == "local"
    model = (config.get("nl_model") or resolved.get("nl_model")) if local else config.get("served_name")
    # 自动档尚未解析和匿名外部服务不宣称可控中英；解析后下一次轮询再上报。
    return bool(model and model != "tagger" and not is_torii(model))


def from_environment():
    raw = os.environ.get(ENV_PLAN, "")
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("中心 NL 语言计划不是有效 JSON") from exc
    return validate(value, repo=os.environ.get("FOXLABEL_REPO"),
                    source_sha256=os.environ.get("FOXLABEL_SOURCE_SHA256"))


class LanguageChoices:
    def __init__(self, plan, output, *, scope=None, store=None):
        self.plan = dict(plan) if plan is not None else None
        self.fixed = ("zh" if plan["zh_ratio"] else "en") if plan and plan.get("strategy") == "package" else ""
        if self.fixed:
            return
        self.scope = (plan["repo"], plan["source_sha256"]) if plan is not None else scope
        self.path = Path(store or os.environ.get(ENV_STORE) or store_path(output))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        query = "SELECT image_id, language FROM choices WHERE repo=? AND source_sha256=?"
        params = self.scope
        if plan is not None:
            query += " AND policy_version=?"
            params = (*params, plan["policy_version"])
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS choices (
                repo TEXT NOT NULL, source_sha256 TEXT NOT NULL, image_id TEXT NOT NULL,
                language TEXT NOT NULL, policy_version INTEGER NOT NULL,
                PRIMARY KEY (repo, source_sha256, image_id))""")
            self.saved = dict(db.execute(query, params))

    def _draw(self, image_id):
        if self.plan is None:
            return None
        raw = json.dumps([*self.scope, str(image_id), self.plan["seed"]], ensure_ascii=False)
        roll = int.from_bytes(hashlib.sha256(raw.encode("utf-8")).digest()[:8], "big")
        return "zh" if roll < self.plan["zh_ratio"] * (1 << 64) else "en"

    def language(self, image_id):
        """只读；TAG 元数据与跳过检查不能替尚未提交的 NL 创建选择。"""
        if self.fixed:
            return self.fixed
        key = str(image_id)
        with self.lock:
            return self.saved.get(key) or self._draw(key)

    def choose(self, image_id):
        """在构造首条 NL 请求前提交；同图跨线程、进程及新租约都取原选择。"""
        if self.fixed:
            return self.fixed
        key = str(image_id)
        with self.lock:
            if key in self.saved:
                return self.saved[key]
            if self.plan is None:
                return None
            with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
                db.execute("""INSERT INTO choices VALUES (?, ?, ?, ?, ?)
                           ON CONFLICT(repo, source_sha256, image_id) DO UPDATE SET
                           language=excluded.language, policy_version=excluded.policy_version""",
                           (*self.scope, key, self._draw(key), self.plan["policy_version"]))
                language = db.execute(
                    "SELECT language FROM choices WHERE repo=? AND source_sha256=? AND image_id=?",
                    (*self.scope, key)).fetchone()[0]
            self.saved[key] = language
            return language


def choices_for_run(plan, output):
    if plan is not None:
        return LanguageChoices(plan, output)
    repo, source = os.environ.get("FOXLABEL_REPO"), os.environ.get("FOXLABEL_SOURCE_SHA256", "")
    store = os.environ.get(ENV_STORE, "")
    if repo and re.fullmatch(r"[0-9a-f]{64}", source) and store and Path(store).is_file():
        return LanguageChoices(None, output, scope=(repo, source))
    return None
