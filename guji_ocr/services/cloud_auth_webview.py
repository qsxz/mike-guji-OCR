# -*- coding: utf-8 -*-
"""将桌面 WebView 主页面接入本地 Flask 账号网关。"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, unquote, urlencode, urlsplit, urlunsplit

MAIN_HTML = "reader/米壳OCR古籍智能整理系统.html"
try:
    HTTP_PORT = int(os.environ.get("MIKE_OCR_HTTP_PORT", "18080"))
except (TypeError, ValueError):
    HTTP_PORT = 18080
UI_PORT = 6790

_GATEWAY_LOCK = threading.Lock()
_GATEWAY_THREAD = None
_WEBVIEW_PATCHED = False


def _local_url(path: str) -> str:
    return f"http://127.0.0.1:{UI_PORT}{path}"


def _read_local_session():
    """读取本地 Flask 的会话探测结果；不接触或记录 sid。"""
    url = _local_url("/api/cloud/session")
    for attempt in range(10):
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        )
        try:
            with urllib.request.urlopen(request, timeout=0.5) as response:
                payload = json.loads(response.read(65536).decode("utf-8", "replace"))
                if isinstance(payload, dict):
                    return payload, int(response.status)
                return None, 502
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read(65536).decode("utf-8", "replace"))
            except Exception:
                payload = None
            if isinstance(payload, dict):
                return payload, int(exc.code)
            return None, int(exc.code)
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            if attempt < 9:
                time.sleep(0.2)
    return None, None


def _is_reader_url(url: str) -> bool:
    try:
        parts = urlsplit(str(url))
        return (
            parts.scheme == "http"
            and parts.hostname == "127.0.0.1"
            and parts.port == HTTP_PORT
            and unquote(parts.path) == "/" + MAIN_HTML
        )
    except (TypeError, ValueError):
        return False


def _login_url(return_to: str) -> str:
    query = {
        "next": "reader",
        "return_to": return_to,
    }
    return urlunsplit((
        "http",
        f"127.0.0.1:{UI_PORT}",
        "/login",
        urlencode(query),
        "",
    ))


def _offline_url(return_to: str) -> str:
    parts = urlsplit(return_to)
    query = parse_qs(parts.query, keep_blank_values=True)
    query["offline"] = ["1"]
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        parts.path,
        urlencode(query, doseq=True),
        "",
    ))


def _select_reader_url(url: str) -> str:
    # 桌面阅读器始终先显示主界面；页面内的账号状态栏异步检查会话。
    return url


def select_reader_entry_url(url: str) -> str:
    """供 18080 HTTP 入口使用：无论登录状态都直接打开阅读器。"""
    if not _is_reader_url(url):
        return url
    return _select_reader_url(url)


def login_page_url(query: str = "") -> str:
    """将阅读器 HTTP 入口的 /login 转发到承载登录页的本地 Flask 服务。"""
    params = parse_qs(query, keep_blank_values=True)
    # /login may be opened directly, without a return_to URL. Tell the login
    # page which local reader origin forwarded the request; the HTTP listener
    # can use a dynamic port when 18080 is already occupied.
    params["reader_origin"] = [f"http://127.0.0.1:{HTTP_PORT}"]
    suffix = f"?{urlencode(params, doseq=True)}" if params else ""
    return f"http://127.0.0.1:{UI_PORT}/login{suffix}"


def _api_ready() -> bool:
    request = urllib.request.Request(
        _local_url("/api/health"),
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(request, timeout=0.35) as response:
            payload = json.loads(response.read(16384).decode("utf-8", "replace"))
            return isinstance(payload, dict) and payload.get("ok") is True
    except Exception:
        return False


def start_auth_gateway() -> None:
    """在拆分版阅读器进程中启动 6790 Flask 网关。"""
    global _GATEWAY_THREAD
    with _GATEWAY_LOCK:
        if _GATEWAY_THREAD and _GATEWAY_THREAD.is_alive():
            return

        def run_gateway():
            try:
                import mike_ocr_launcher as launcher

                # The desktop launcher/service manager owns the 6790 server.
                # This WebView hook only waits for it; starting or killing a
                # second server here can race the owner's startup and break login.
                # 网关由桌面启动器统一管理；离线/单进程模式下它可能根本不会启动，
                # 这属于正常情况。只短暂探测，不再等待 35 秒，也不向运行日志写入超时报错。
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if _api_ready():
                        return
                    time.sleep(0.20)
                return
            except Exception as exc:
                try:
                    import mike_ocr_launcher as launcher
                    launcher.log(f"[AUTH] 本地账号网关启动失败：{type(exc).__name__}")
                except Exception:
                    pass

        _GATEWAY_THREAD = threading.Thread(
            target=run_gateway,
            name="MikeOCR-CloudAuth-Gateway",
            daemon=True,
        )
        _GATEWAY_THREAD.start()


def install_webview_auth_gate() -> None:
    """在桌面阅读器页面加载后注入账号状态脚本。"""
    global _WEBVIEW_PATCHED
    webview = sys.modules.get("webview")
    if webview is None or _WEBVIEW_PATCHED:
        return

    original_create_window = getattr(webview, "create_window", None)
    if not callable(original_create_window):
        return

    def create_window_with_auth(*args, **kwargs):
        call_args = list(args)
        target_url = kwargs.get("url")
        url_index = None
        if target_url is None and len(call_args) > 1:
            target_url = call_args[1]
            url_index = 1

        is_reader = _is_reader_url(str(target_url or ""))
        selected_url = _select_reader_url(str(target_url)) if is_reader else target_url
        if is_reader:
            if "url" in kwargs:
                kwargs["url"] = selected_url
            elif url_index is not None:
                call_args[url_index] = selected_url

        window = original_create_window(*call_args, **kwargs)
        if is_reader:
            def inject_auth_status():
                try:
                    current_url = window.get_current_url()
                except Exception:
                    current_url = selected_url
                if not _is_reader_url(str(current_url or "")):
                    return
                script = (
                    "(function(){"
                    "if(window.__mikeCloudAuthLoading||window.__mikeCloudAuthLoaded)return;"
                    "window.__mikeCloudAuthLoading=true;"
                    "var tries=0;"
                    "function load(){"
                    "var s=document.createElement('script');"
                    "s.src='http://127.0.0.1:6790/static/cloud_auth.js?v='+Date.now();"
                    "s.async=true;"
                    "s.onload=function(){window.__mikeCloudAuthLoaded=true;window.__mikeCloudAuthLoading=false;};"
                    "s.onerror=function(){s.remove();window.__mikeCloudAuthLoading=false;if(tries++<30){window.setTimeout(load,1000);}};"
                    "document.head.appendChild(s);"
                    "}load();"
                    "})();"
                )
                try:
                    window.evaluate_js(script)
                except Exception:
                    pass

            try:
                window.events.loaded += inject_auth_status
            except Exception:
                pass
        return window

    webview.create_window = create_window_with_auth
    _WEBVIEW_PATCHED = True
