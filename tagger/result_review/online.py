"""本机管理员 MCP 连接；密钥只驻留内存，不借用成员凭据。"""
import json
import re
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

CONNECTIONS = {}
LOCK = threading.Lock()
TOOLS = dict(sources='center_image_review_sources', packages='center_image_review_packages',
             sample='center_image_review_sample', image='center_image_review_image', configure='center_image_review_configure')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('管理员 MCP 地址发生重定向，请填写最终 /mcp 地址')


def rpc(connection, method, params):
    message = dict(jsonrpc='2.0', id=uuid4().hex, method=method, params=params)
    headers = {'Authorization': 'Bearer ' + connection['key'], 'Content-Type': 'application/json',
               'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-06-18',
               'User-Agent': 'lulynx-tagger/0.1'}
    request = Request(connection['url'], data=json.dumps(message).encode(), headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=180) as response:
            raw = response.read(48 * 1024 * 1024 + 1)
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError('管理员 MCP 密钥无效、已撤销或权限不足') from None
        raise ValueError(f'管理员 MCP 返回 HTTP {exc.code}') from None
    except (URLError, OSError):
        raise ValueError('管理员 MCP 连接失败，请检查地址和网络') from None
    if len(raw) > 48 * 1024 * 1024:
        raise ValueError('MCP 响应超过单张图片大小上限')
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ValueError('服务器没有返回预期的 MCP JSON 响应') from None
    if payload.get('error'):
        raise ValueError('MCP 协议请求失败')
    result = payload.get('result') or {}
    if result.get('isError'):
        message = next((c.get('text') for c in result.get('content', []) if c.get('type') == 'text'), '图片抽查失败')
        raise ValueError(message)
    return result


def connect(address, key):
    if not isinstance(address, str) or not isinstance(key, str) or not re.fullmatch(r'lxm_[A-Za-z0-9_-]{48}', key.strip()):
        raise ValueError('请填写网页「AI 接口」签发的管理员 MCP 密钥，不是成员密钥')
    parts = urlsplit(address.strip())
    if parts.scheme not in ('http', 'https') or not parts.netloc or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError('请填写有效的管理员 MCP HTTP 地址')
    path = parts.path.rstrip('/')
    if not path:
        path = '/mcp'
    if path != '/mcp':
        raise ValueError('请填写调度中心 /mcp 地址')
    connection = dict(url=urlunsplit((parts.scheme, parts.netloc, path, '', '')), key=key.strip())
    rpc(connection, 'initialize', dict(protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='lulynx-review', version='0.1.0')))
    available = {t['name'] for t in rpc(connection, 'tools/list', {}).get('tools', [])}
    if not set(TOOLS.values()) - {TOOLS['configure']} <= available:
        raise ValueError('此调度中心尚未提供图片抽查 MCP 工具，请先更新服务端')
    connection['can_configure'] = TOOLS['configure'] in available
    sid = uuid4().hex
    with LOCK:
        CONNECTIONS[sid] = connection
    return dict(ok=True, id=sid, url=connection['url'], can_configure=connection['can_configure'])


def disconnect(sid):
    with LOCK:
        CONNECTIONS.pop(sid, None)
    return dict(ok=True)


def call(sid, operation, args):
    if operation not in TOOLS:
        raise ValueError('不支持的图片抽查操作')
    with LOCK:
        connection = CONNECTIONS.get(sid)
    if not connection:
        raise ValueError('请先连接管理员 MCP')
    if operation == 'configure' and not connection['can_configure']:
        raise ValueError('此管理员 MCP 密钥只有查询权限')
    result = rpc(connection, 'tools/call', dict(name=TOOLS[operation], arguments=args))
    data = result.get('structuredContent')
    if not isinstance(data, dict):
        raise ValueError('图片抽查 MCP 响应缺少结构化结果')
    if operation == 'image':
        image = next((c for c in result.get('content', []) if c.get('type') == 'image'), None)
        if not image:
            raise ValueError('MCP 没有返回图片内容')
        data['image'] = dict(mimeType=image['mimeType'], data=image['data'])
    return data
