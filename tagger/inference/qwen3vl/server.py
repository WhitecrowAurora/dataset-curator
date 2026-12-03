"""Internal native worker, managed through the existing NL service lifecycle."""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request

from .runtime import VERSION, load_engine
from .service.batching import BatchScheduler
from .service.continuous import ContinuousScheduler
from .service.requests import caption_request


async def _wait_for_disconnect(request: Request):
    while (await request.receive())["type"] != "http.disconnect":
        pass


def create_app(spec, engine_factory=load_engine, *, request_factory=caption_request, version=VERSION):
    @asynccontextmanager
    async def lifespan(app):
        engine = await asyncio.to_thread(engine_factory, spec)
        app.state.engine = engine
        requested = spec["batch_size"]
        capacity = getattr(engine, "batch_capacity", None)
        batch_size = capacity(requested) if capacity else requested
        app.state.runtime_info = {**(getattr(engine, "runtime_info", None) or {}), "batch_size": batch_size}
        if batch_size < requested:
            print(f"[native] CUDA memory limits concurrent slots to {batch_size} (requested {requested})", flush=True)
        if spec.get("continuous_batching") and getattr(engine, "supports_continuous", True):
            scheduler = ContinuousScheduler(engine, batch_size,
                                             batch_window_s=spec.get("batch_window_s", 0.01))
            app.state.runtime_info["adaptive_scheduling"] = False
        else:
            scheduler = BatchScheduler(engine, batch_size,
                                       batch_window_s=spec.get("batch_window_s", 0.01))
        scheduler.start()
        app.state.scheduler = scheduler
        try:
            yield
        finally:
            await scheduler.close()
            app.state.engine = None

    app = FastAPI(lifespan=lifespan)

    @app.get("/health")
    def health():
        if app.state.scheduler.task.done():
            raise HTTPException(503, "本机推理调度已停止，请查看服务日志")
        return {"status": "ok"}

    @app.get("/version")
    def runtime_version():
        info = getattr(app.state, "runtime_info", None)
        return {"version": version, **({"runtime": info} if info else {})}

    @app.put("/runtime/cache")
    async def runtime_cache(request: Request):
        engine = getattr(app.state, "engine", None)
        configure = getattr(engine, "configure_cache", None)
        if not callable(configure):
            raise HTTPException(404, "当前推理引擎不支持运行时缓存切换")
        try:
            body = await request.json()
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, "缓存设置必须是 JSON 对象") from exc
        keys = {"input_cache_enabled", "prefix_cache_enabled"}
        if (not isinstance(body, dict) or set(body) != keys
                or any(type(body[key]) is not bool for key in keys)):
            raise HTTPException(422, "缓存设置必须包含两个布尔值：input_cache_enabled 和 prefix_cache_enabled")
        try:
            snapshot = configure(input_cache_enabled=body["input_cache_enabled"],
                                 prefix_cache_enabled=body["prefix_cache_enabled"])
        except (TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, f"Native 缓存切换失败：{exc}") from exc
        runtime_info = getattr(app.state, "runtime_info", None)
        if runtime_info is not None:
            runtime_info["experimental_caches"] = snapshot
        return {"experimental_caches": snapshot}

    @app.get("/v1/models")
    def models():
        return {"object": "list", "data": [{"id": spec["served_name"], "object": "model", "owned_by": "lulynx"}]}

    @app.post("/v1/chat/completions")
    async def completion(request: Request):
        try:
            body = await request.json()
            item = await asyncio.to_thread(request_factory, body, spec)
            job = asyncio.create_task(app.state.scheduler.submit(item))
            disconnected = asyncio.create_task(_wait_for_disconnect(request))
            try:
                await asyncio.wait((job, disconnected), return_when=asyncio.FIRST_COMPLETED)
                if not job.done():
                    await disconnected
                    raise HTTPException(499, "推理请求已断开")
                result = await job
            finally:
                job.cancel()
                disconnected.cancel()
                await asyncio.gather(job, disconnected, return_exceptions=True)
        except asyncio.QueueFull as exc:
            raise HTTPException(429, "推理队列已满，请稍后重试") from exc
        except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        count = len(result.token_ids)
        return {"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()),
                "model": spec["served_name"], "choices": [{"index": 0, "finish_reason": result.finish_reason,
                "message": {"role": "assistant", "content": result.text}}],
                "usage": {"prompt_tokens": result.prompt_tokens, "completion_tokens": count,
                          "total_tokens": result.prompt_tokens + count}}

    return app


def main():
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--runtime", required=True)
    args = parser.parse_args()
    uvicorn.run(create_app(json.loads(args.runtime)), host="127.0.0.1", port=args.port)
