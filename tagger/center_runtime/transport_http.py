"""备用线路的 HTTP 适配，直连时仍使用中心域名校验证书。"""
from contextlib import contextmanager
import http.client
import json as json_codec
import socket
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .transport_routes import MANIFEST_PATH, SWITCH_CODES, pool


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, connect_ip, server_hostname, **kwargs):
        super().__init__(host, **kwargs)
        self.connect_ip = connect_ip
        self.server_hostname = server_hostname

    def connect(self):
        tunnel_host = self._tunnel_host
        if tunnel_host:
            self._tunnel_host = self.connect_ip
        else:
            self._create_connection = lambda address, *args, **kwargs: socket.create_connection(
                (self.connect_ip, address[1]), *args, **kwargs)
        try:
            http.client.HTTPConnection.connect(self)
        finally:
            self._tunnel_host = tunnel_host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.server_hostname)


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, connect_ip, hostname):
        super().__init__()
        self.connect_ip, self.hostname = connect_ip, hostname

    def https_open(self, req):
        def connection(host, **kwargs):
            return PinnedHTTPSConnection(host, connect_ip=self.connect_ip,
                                         server_hostname=self.hostname, **kwargs)
        return self.do_open(connection, req, context=self._context)


def route_opener(routes, route):
    from .network import _opener
    return _opener(*routes.policy, False, route.connect_ip, urlsplit(route.url).hostname)


def refresh(routes):
    def fetch(route):
        request = urllib.request.Request(route.url + MANIFEST_PATH)
        with route_opener(routes, route).open(request, timeout=5) as response:
            return json_codec.loads(response.read(64 * 1024))
    routes.refresh(fetch)


class RoutedOpener:
    def __init__(self, routes):
        self.routes = routes

    @contextmanager
    def open(self, request, timeout=15):
        if isinstance(request, str):
            request = urllib.request.Request(request)
        refresh(self.routes)
        selection = self.routes.select()
        route, _ = selection
        scope = urlsplit(request.full_url).path
        request = urllib.request.Request(route.request_url(request.full_url), data=request.data,
                                         headers=dict(request.header_items()), method=request.get_method())
        try:
            with route_opener(self.routes, route).open(request, timeout=timeout) as response:
                yield response
        except urllib.error.HTTPError as exc:
            self.routes.result(selection, scope, failed=exc.code in SWITCH_CODES, reason=f"HTTP {exc.code}")
            raise
        except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
            self.routes.result(selection, scope, failed=True, reason=type(exc).__name__)
            raise
        else:
            self.routes.result(selection, scope)


def _pinned_post(routes, route, url, body, timeout):
    import httpx

    target = route.request_url(url)
    request = urllib.request.Request(target, data=json_codec.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    source = httpx.Request("POST", target)
    seconds = timeout.read if isinstance(timeout, httpx.Timeout) else timeout
    try:
        try:
            response = route_opener(routes, route).open(request, timeout=seconds)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return httpx.Response(response.code, headers=list(response.headers.items()),
                                  content=response.read(), request=source)
    except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        raise httpx.ConnectError(str(exc), request=source) from exc


def post(url, *, values=None, json=None, timeout=15):
    import httpx
    from .network import httpx_options

    routes = pool(url, values)
    if routes:
        refresh(routes)
        selection = routes.select()
        route, _ = selection
        target = route.request_url(url)
    else:
        target = url
    scope = urlsplit(url).path
    try:
        if routes and route.connect_ip:
            response = _pinned_post(routes, route, url, json, timeout)
        else:
            policy = {"proxy_mode": routes.policy[0], "proxy_url": routes.policy[1]} if routes else values
            with httpx.Client(timeout=timeout, follow_redirects=False, **httpx_options(target, policy)) as client:
                response = client.post(target, json=json)
    except httpx.TransportError as exc:
        if routes:
            routes.result(selection, scope, failed=True, reason=type(exc).__name__)
        raise
    if routes:
        routes.result(selection, scope, failed=response.status_code in SWITCH_CODES,
                      reason=f"HTTP {response.status_code}")
    return response
