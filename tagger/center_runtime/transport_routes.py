"""中心备用线路及跨进程状态，供心跳、回传和页面共用。"""
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import threading
import time
import urllib.error
from urllib.parse import urlsplit, urlunsplit

from ..storage.atomic import read_json, write_json
from ..storage.locking import FileLock

MANIFEST_PATH = "/api/v1/transports"
REFRESH_SECONDS = 3600
FAILURE_LIMIT = 3
SWITCH_CODES = frozenset((408, 502, 504, 520, 521, 522, 523, 524))
PRODUCTION_ORIGIN = "https://dataset.998915.xyz"
PRODUCTION_IP = "119.28.16.93"


@dataclass(frozen=True)
class Route:
    url: str
    connect_ip: str = ""
    label: str = "主线路"

    @property
    def key(self):
        return self.url + "|" + self.connect_ip

    def request_url(self, url):
        target, original = urlsplit(self.url), urlsplit(url)
        return urlunsplit((target.scheme, target.netloc, original.path, original.query, ""))


def parse_routes(manifest, origin):
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("备用线路列表版本不支持")
    items = manifest.get("routes")
    if not isinstance(items, list) or len(items) > 8:
        raise ValueError("备用线路列表格式错误")
    routes = [Route(origin)]
    for item in items:
        target = urlsplit(item["url"])
        port = target.port if target.port is not None else 443
        if (target.scheme != "https" or target.hostname != urlsplit(origin).hostname
                or target.username or target.password or target.path not in ("", "/")
                or target.query or target.fragment or not 0 < port < 65536):
            raise ValueError("备用线路必须沿用中心 HTTPS 域名")
        address = str(ipaddress.ip_address(item["connect_ip"])) if item.get("connect_ip") else ""
        route = Route(item["url"].rstrip("/"), address, str(item.get("label") or "备用线路")[:80])
        if route.key not in {r.key for r in routes}:
            routes.append(route)
    return routes


class Routes:
    def __init__(self, origin, policy, directory):
        self.origin, self.policy = origin, policy
        key = hashlib.sha256(json.dumps([origin, policy]).encode()).hexdigest()[:24]
        self.path = Path(directory) / (key + ".json")
        self.lock = threading.RLock()
        self.memory = {}
        self.persistent = True

    @contextmanager
    def state(self):
        with self.lock:
            lock = FileLock(self.path.with_suffix(".lock"))
            if self.persistent:
                try:
                    lock.acquire()
                except OSError:
                    self.persistent = False
            try:
                saved = read_json(self.path) if self.persistent else self.memory
                state = saved if isinstance(saved, dict) and saved.get("origin") == self.origin else {"origin": self.origin}
                before = json.dumps(state, sort_keys=True)
                yield state
                self.memory = state
                if self.persistent and json.dumps(state, sort_keys=True) != before:
                    try:
                        write_json(self.path, state)
                    except OSError:
                        self.persistent = False
            finally:
                lock.close()

    def available(self, state):
        manifest = state.get("manifest")
        if manifest is None and self.origin == PRODUCTION_ORIGIN:
            # 首次连接就遇到 CF 故障时也能启动；成功取回中心列表后以中心为准。
            manifest = {"version": 1, "routes": [
                {"url": PRODUCTION_ORIGIN, "connect_ip": PRODUCTION_IP, "label": "直连 HTTPS 443"},
                {"url": PRODUCTION_ORIGIN + ":8443", "connect_ip": PRODUCTION_IP, "label": "直连 HTTPS 8443"},
            ]}
        try:
            return parse_routes(manifest, self.origin)
        except (ValueError, TypeError, KeyError, AttributeError):
            return [Route(self.origin)]

    def select(self):
        with self.state() as state:
            routes = self.available(state)
            route = next((r for r in routes if r.key == state.get("active")), routes[0])
            return route, state.get("generation", 0)

    def refresh(self, fetch):
        # 各进程共同领取刷新机会，网络请求期间不持有文件锁。
        now = time.time()
        with self.state() as state:
            if now < state.get("refresh_at", 0):
                return
            state["refresh_at"] = now + 60
        thread = threading.Thread(target=self._refresh, args=(fetch, now),
                                  name="center-transports", daemon=True)
        thread.start()
        return thread

    def _refresh(self, fetch, now):
        route, _ = self.select()
        try:
            manifest = fetch(route)
            parse_routes(manifest, self.origin)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 405, 501):
                with self.state() as state:
                    state["refresh_at"] = now + REFRESH_SECONDS
            return
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError):
            return
        with self.state() as state:
            state.update(manifest=manifest, refreshed_at=now, refresh_at=now + REFRESH_SECONDS)
            available = self.available(state)
            if state.get("active") and state["active"] not in {r.key for r in available}:
                state.update(active=available[0].key, generation=state.get("generation", 0) + 1,
                             failures={}, notice="中心已更新备用线路，已恢复主线路", switched_at=now)

    def result(self, selection, scope, *, failed=False, reason=""):
        route, generation = selection
        notice = ""
        with self.state() as state:
            if generation != state.get("generation", 0):
                return
            failures = state.setdefault("failures", {})
            if not failed:
                failures.pop(scope, None)
                if state.pop("unavailable", False):
                    state["notice"] = f"连接已恢复，当前使用{route.label}"
                return
            failures[scope] = failures.get(scope, 0) + 1
            if failures[scope] < FAILURE_LIMIT:
                return
            routes = self.available(state)
            if len(routes) < 2:
                failures[scope] = FAILURE_LIMIT
                return
            cooldown = state.setdefault("cooldown", {})
            cooldown[route.key] = time.time() + 60
            index = next((i for i, r in enumerate(routes) if r.key == route.key), 0)
            ordered = routes[index + 1:] + routes[:index]
            next_route = next((r for r in ordered if cooldown.get(r.key, 0) <= time.time()), None)
            if next_route is None:
                notice = "各条线路暂时均不可用，保留本地产物并等待自动重试"
                state.update(notice=notice, switched_at=time.time(), unavailable=True)
                failures[scope] = 0
            else:
                notice = f"{route.label}连续 {FAILURE_LIMIT} 次请求失败（{reason}），已切换至{next_route.label}"
                state.update(active=next_route.key, generation=generation + 1, failures={},
                             notice=notice, switched_at=time.time(), unavailable=False)
        if notice:
            print(f"[线路] {notice}", flush=True)

    def snapshot(self):
        with self.state() as state:
            routes = self.available(state)
            route = next((r for r in routes if r.key == state.get("active")), routes[0])
            return {"label": route.label, "url": route.url, "direct": bool(route.connect_ip),
                    "notice": state.get("notice", ""), "switched_at": state.get("switched_at"),
                    "refreshed_at": state.get("refreshed_at"), "route_count": len(routes)}


@lru_cache(maxsize=32)
def _pool(origin, policy, directory):
    return Routes(origin, policy, directory)


def pool(url, values=None):
    from .network import _policy
    parsed = urlsplit(url)
    policy = _policy(url, values)
    if (parsed.hostname in ("dataset.998915.xyz", PRODUCTION_IP)
            and ((parsed.scheme == "http" and parsed.port in (None, 80))
                 or (parsed.scheme == "https" and parsed.port in (None, 443)))
            and not parsed.username and not parsed.password):
        parsed = urlsplit(PRODUCTION_ORIGIN)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
    directory = os.environ.get("LULYNX_CENTER_TRANSPORT_DIR") or str(Path.home() / ".cache/lulynx/center-transports")
    return _pool(origin, policy, directory)


def snapshot(url, values=None):
    routes = pool(url, values)
    return routes.snapshot() if routes else None


class RetryAttempts:
    """沿用调用方重试预算，仅在已经切到新线路时补足该线路的尝试机会。"""
    def __init__(self, url, values, attempts):
        self.routes = pool(url, values)
        self.limit = attempts
        self.count = 0
        self.remaining = attempts
        self.visited = set()

    def __iter__(self):
        while self.remaining > 0:
            if self.routes:
                self.visited.add(self.routes.select()[0].key)
            self.remaining -= 1
            self.count += 1
            yield self.count - 1

    def can_retry(self):
        if self.routes and self.limit > 1:
            route, _ = self.routes.select()
            if route.key not in self.visited:
                self.remaining = max(self.remaining, FAILURE_LIMIT)
        return self.remaining > 0
