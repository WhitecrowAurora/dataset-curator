"""调度中心对本机 Native Torii 运行时缓存的控制。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


router = APIRouter()


class NativeCacheSettings(BaseModel):
    input_cache_enabled: bool
    prefix_cache_enabled: bool


class NativeCacheUnavailable(RuntimeError):
    """本机 Native 服务当前没有监听缓存控制端点。"""


def supported(config: dict) -> bool:
    from ..torii_service import KEY

    models = {config.get("nl_model"), config.get("nl_zh_model"), config.get("nl_en_model")}
    return (config.get("mode") != "tag" and config.get("inference_source") == "local"
            and config.get("nl_engine") == "native" and KEY in models)


def current_preferences(config: dict) -> dict[str, bool]:
    values = {
        "input_cache_enabled": bool(config.get("input_cache_enabled", False)),
        "prefix_cache_enabled": bool(config.get("prefix_cache_enabled", False)),
    }
    config_path = os.environ.get("LULYNX_CENTER_DUTY_CONFIG")
    if not config_path:
        return values
    try:
        saved = json.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return values
    if not isinstance(saved, dict):
        return values
    for key in values:
        if type(saved.get(key)) is bool:
            values[key] = saved[key]
    return values


def runtime_url(tag_url: str) -> str:
    try:
        port = urlsplit(tag_url).port or 8000
    except ValueError as exc:
        raise ValueError("推理服务端口无效，无法切换 Native 缓存") from exc
    if not 1 <= port <= 65535:
        raise ValueError("推理服务端口无效，无法切换 Native 缓存")
    return f"http://127.0.0.1:{port}"


def apply(configured_url: str, settings: dict[str, bool]) -> dict:
    url = runtime_url(configured_url) + "/runtime/cache"
    try:
        response = httpx.put(url, json=settings, timeout=5, trust_env=False)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise NativeCacheUnavailable("本机 Native 服务当前未就绪") from exc
    if response.status_code == 404:
        raise NativeCacheUnavailable("当前端口没有可切换缓存的 Native 服务")
    if response.is_error:
        detail = response.text.strip() or f"HTTP {response.status_code}"
        raise RuntimeError(f"Native 服务拒绝缓存切换：{detail}")
    try:
        result = response.json()
    except ValueError as exc:
        raise RuntimeError("Native 服务返回了无效的缓存状态") from exc
    state = result.get("experimental_caches") if isinstance(result, dict) else None
    if not isinstance(state, dict):
        raise RuntimeError("Native 服务没有返回缓存状态")
    return state


@router.put("/api/center/native-cache")
def configure_native_cache(request: NativeCacheSettings) -> dict:
    from ..center import CENTER, CenterError

    try:
        return CENTER.configure_native_cache(**request.model_dump())
    except (CenterError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
