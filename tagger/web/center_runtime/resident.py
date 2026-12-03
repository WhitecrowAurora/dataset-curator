"""Own the local Native process for the lifetime of a managed session."""
from __future__ import annotations

import base64
import io
import threading
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ...storage.atomic import read_json, write_json
from .inference import Cancelled, InferenceRuntime


def service_key(cfg, opts):
    files = list((opts.get("gguf_files") or {}).values())
    path = Path(opts["model_path"])
    if path.is_file():
        files.extend([path, *path.parent.glob("*mmproj*.gguf")])
    files.extend(v for k, v in (cfg.get("weight_binding") or {}).items() if k in ("gguf", "mmproj"))
    stamps = []
    for file in sorted(set(map(Path, files))):
        stat = file.stat()
        stamps.append((file.resolve(), stat.st_size, stat.st_mtime_ns))
    return (opts.copy(), urlsplit(cfg["tag_url"]).port or 8000, stamps)


def warmup(cfg):
    from PIL import Image
    from ...inference.torii_caption import configure_payload

    buffer = io.BytesIO()
    Image.new("RGB", (448, 448), "gray").save(buffer, "JPEG")
    image = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    payload = {"model": cfg["served_name"], "max_tokens": 3, "temperature": .5, "top_p": .9, "seed": 42,
               "messages": [{"role": "system", "content": "Describe the image."},
                            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}},
                                                         {"type": "text", "text": ""}]}]}
    if cfg.get("caption_format") == "torii":
        configure_payload(payload, engine="native")
    response = httpx.post(cfg["tag_url"] + "/v1/chat/completions", json=payload,
                          timeout=180, trust_env=False)
    response.raise_for_status()


class ResidentSession:
    def __init__(self, center):
        self.center = center
        self.cancel = threading.Event()
        self.lock = threading.RLock()
        self.claimed = False
        self.runtime = InferenceRuntime(center._push, lambda _, msg: center._push("[NL] " + msg))
        self.runtime.resident = True

    def prepare(self, cfg):
        with self.lock:
            self.claimed = True
            if self.cancel.is_set():
                raise Cancelled("托管会话已停止")
            # Cache switches can change after the worker has inherited its settings.
            current = self.center.config()
            cfg = {**cfg, **{k: current.get(k, False) for k in ("input_cache_enabled", "prefix_cache_enabled")}}
            try:
                return self.runtime.prepare(cfg, self.center.credentials.effective_token(), self.cancel)
            except BaseException:
                self.runtime.stop(True)
                raise

    def anticipate(self, cfg):
        from ..torii_service import KEY, model_entry

        if cfg.get("task_setup") or cfg.get("nl_model") != KEY and cfg.get("nl_en_model") != KEY:
            return
        def run():
            try:
                # Only preload installed weights. The actual lease controls downloads and bindings.
                installed = model_entry()["ready"]
                with self.lock:
                    if not installed or self.claimed or self.cancel.is_set():
                        return
                    routed = cfg.get("nl_en_model") == KEY
                    self.prepare({**cfg, "mode": "nl", "nl_model": KEY, "nl_precision": "q6",
                                  "served_name": KEY if routed else cfg["served_name"],
                                  "concurrency": cfg.get("nl_en_concurrency", 0) if routed else cfg["concurrency"],
                                  "auto_nl_concurrency": routed and not cfg.get("nl_en_concurrency"),
                                  "auto_download": False, "auto_quantize": False})
            except Exception as exc:
                if not self.cancel.is_set():
                    self.center._push(f"[Native] 提前预热未完成，将按实际分片重新准备：{exc}")
        threading.Thread(target=run, name="center-native-warmup", daemon=True).start()

    def release(self):
        with self.lock:
            self.claimed = True
            self.runtime.stop(True)

    def close(self):
        self.cancel.set()
        self.release()

    def respond(self, directory):
        request = read_json(directory / "request.json")
        if not request:
            return
        (directory / "request.json").unlink()
        try:
            if request["action"] == "prepare":
                value = self.prepare(request["options"])
                if self.runtime.local_required and not self.runtime.healthy():
                    from .inference import ServiceStartError
                    raise ServiceStartError("预热完成后 Native 服务已退出")
            elif request["action"] == "release":
                value = self.release()
            else:
                raise ValueError("未知托管操作")
            reply = {"value": value}
        except Exception as exc:
            reply = {"type": type(exc).__name__, "error": str(exc)}
        write_json(directory / "reply.json", {**reply, "id": request["id"]})
