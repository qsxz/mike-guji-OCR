"""Restricted same-origin upstream relay for remotely hosted web editions."""

import ipaddress
import os
import socket
import ssl
import urllib.error
import urllib.request
from urllib.parse import urlsplit


MAX_REQUEST_BYTES = 128 * 1024 * 1024
MAX_RESPONSE_BYTES = 256 * 1024 * 1024
UPSTREAM_TIMEOUT_SECONDS = 120

_DEFAULT_ALLOWED_HOSTS = {
    'aip.baidubce.com',
    'api.anthropic.com',
    'api.deepseek.com',
    'api.hunyuan.cloud.tencent.com',
    'api.longcat.chat',
    'api.moonshot.ai',
    'api.moonshot.cn',
    'api.openai.com',
    'api.siliconflow.cn',
    'api.siliconflow.com',
    'ark.cn-beijing.volces.com',
    'ark.cn-guangzhou.volces.com',
    'ark.cn-shanghai.volces.com',
    'ark.volcengine.com',
    'dashscope.aliyuncs.com',
    'dashscope-intl.aliyuncs.com',
    'generativelanguage.googleapis.com',
    'kandianguji.com',
    'mineru.oss-cn-shanghai.aliyuncs.com',
    'ocr.ancientbooks.cn',
    'ocr.histchina.cn',
    'ocr.kandianguji.com',
    'open.bigmodel.cn',
    'paddleocr.aistudio-app.com',
    'tokenhub.tencentmaas.com',
}
_DEFAULT_ALLOWED_SUFFIXES = ('.aistudio-app.com', '.bj.bcebos.com')

_HOP_BY_HOP_REQUEST_HEADERS = {
    'connection', 'content-length', 'cookie', 'host', 'keep-alive', 'origin',
    'proxy-authenticate', 'proxy-authorization', 'referer', 'te', 'trailer',
    'transfer-encoding', 'upgrade',
}
_HOP_BY_HOP_RESPONSE_HEADERS = {
    'access-control-allow-credentials', 'access-control-allow-headers',
    'access-control-allow-methods', 'access-control-allow-origin',
    'access-control-expose-headers', 'connection', 'content-length',
    'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'set-cookie',
    'te', 'trailer', 'transfer-encoding', 'upgrade',
}


class RemoteProxyError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = int(status)


def _configured_allowlist():
    exact = set(_DEFAULT_ALLOWED_HOSTS)
    suffixes = list(_DEFAULT_ALLOWED_SUFFIXES)
    for raw_host in os.environ.get('MIKE_OCR_PROXY_ALLOWED_HOSTS', '').split(','):
        host = raw_host.strip().lower().rstrip('.')
        if not host:
            continue
        if host.startswith('*.'):
            suffixes.append('.' + host[2:])
        else:
            exact.add(host)
    return exact, tuple(suffixes)


def _validate_target(target):
    if not isinstance(target, str) or len(target) > 8192:
        raise RemoteProxyError(400, '上游地址无效')
    try:
        parsed = urlsplit(target)
        host = (parsed.hostname or '').encode('idna').decode('ascii').lower().rstrip('.')
        port = parsed.port or 443
    except (ValueError, UnicodeError):
        raise RemoteProxyError(400, '上游地址无效')
    if parsed.scheme.lower() != 'https' or not host or parsed.username or parsed.password:
        raise RemoteProxyError(400, '远程代理只允许 HTTPS 上游地址')

    exact_hosts, suffixes = _configured_allowlist()
    host_allowed = host in exact_hosts or any(host.endswith(suffix) for suffix in suffixes)
    if not host_allowed:
        raise RemoteProxyError(403, '该 API 域名未获服务器代理许可')

    # Reject allowlisted/custom names that resolve to local or private networks.
    try:
        try:
            addresses = {ipaddress.ip_address(host)}
        except ValueError:
            addresses = {
                ipaddress.ip_address(info[4][0].split('%', 1)[0])
                for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            }
    except (OSError, ValueError):
        raise RemoteProxyError(502, '无法解析上游 API 域名')
    if not addresses or any(not address.is_global for address in addresses):
        raise RemoteProxyError(403, '服务器代理拒绝访问非公网地址')
    return target


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_target(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_upstream_request(method, target, incoming_headers, body):
    """Open one approved upstream request and return its live response stream."""
    target = _validate_target(target)
    method = str(method or '').upper()
    if method not in {'GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'}:
        raise RemoteProxyError(405, '不支持的代理请求方法')
    if len(body or b'') > MAX_REQUEST_BYTES:
        raise RemoteProxyError(413, '请求文件超过服务器代理上限')

    headers = {}
    for name, value in incoming_headers.items():
        lowered = name.lower()
        if (lowered in _HOP_BY_HOP_REQUEST_HEADERS
                or lowered.startswith('sec-')
                or lowered.startswith('proxy-')
                or lowered == 'x-mike-upstream-url'):
            continue
        headers[name] = value
    parsed_target = urlsplit(target)
    if method == 'PUT' and (parsed_target.hostname or '').lower().endswith('.bj.bcebos.com'):
        # MinerU and Paddle signed object-store uploads require an empty MIME type.
        headers.setdefault('Content-Type', '')

    request = urllib.request.Request(
        target,
        data=(body or None) if method not in {'GET', 'HEAD'} else None,
        headers=headers,
        method=method,
    )
    opener = urllib.request.build_opener(_ValidatedRedirectHandler(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        response = opener.open(request, timeout=UPSTREAM_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as response:
        # HTTPError is also a readable response stream; relay provider error bodies.
        pass
    except RemoteProxyError:
        raise
    except Exception:
        raise RemoteProxyError(502, '上游 API 请求失败，请检查网络或服务商状态')

    status = getattr(response, 'status', None) or getattr(response, 'code', None) or 502
    response_headers = response.headers
    try:
        declared_length = int(response_headers.get('Content-Length', '0') or '0')
    except (TypeError, ValueError):
        declared_length = 0
    if declared_length > MAX_RESPONSE_BYTES:
        response.close()
        raise RemoteProxyError(502, '上游响应超过服务器代理上限')
    forwarded_headers = [
        (name, value)
        for name, value in response_headers.items()
        if name.lower() not in _HOP_BY_HOP_RESPONSE_HEADERS - {'content-length'}
        and name.lower() != 'location'
    ]
    return status, forwarded_headers, response
