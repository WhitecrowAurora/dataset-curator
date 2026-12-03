"""Private request/reply channel between the lease worker and its owning WebUI."""
import os
import time
from pathlib import Path
from uuid import uuid4

from ..storage.atomic import read_json, write_json

ENV = "LULYNX_NATIVE_SESSION_DIR"
WAKE = "[native-session] prepare"


class ResidentClient:
    def __init__(self, directory, cancel):
        self.directory = Path(directory)
        self.cancel = cancel
        self.ready = False

    def _call(self, action, options=None):
        from ..config import ConfigError
        from ..web.center_runtime.inference import Cancelled, ServiceStartError

        request_id = uuid4().hex
        reply = self.directory / "reply.json"
        write_json(self.directory / "request.json", {"id": request_id, "action": action, "options": options})
        print(WAKE, flush=True)
        stop_file = os.environ.get("FOXLABEL_STOP_FILE")
        started = time.monotonic()
        while not self.cancel.is_set() and not (stop_file and Path(stop_file).exists()):
            result = read_json(reply)
            if result and result.get("id") == request_id:
                if "error" in result:
                    exc = {"Cancelled": Cancelled, "ServiceStartError": ServiceStartError}.get(result["type"], ConfigError)
                    raise exc(result["error"])
                return result["value"]
            if not self.directory.exists() or os.getppid() == 1:
                raise Cancelled("托管会话已结束")
            self.cancel.wait(.1 if time.monotonic() - started < 2 else .3)
        raise Cancelled("已停止准备")

    def prepare(self, cfg, token, cancel):
        resolved = self._call("prepare", cfg)
        self.ready = True
        return resolved

    def healthy(self):
        return self.ready

    def stop(self, stop_service=True):
        self.ready = False
        self._call("release")
