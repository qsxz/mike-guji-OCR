# -*- coding: utf-8 -*-
"""Launch the small main UI and an optional external local-OCR runtime.

The main executable deliberately does not import Paddle. It serves the
single-page UI and starts the optional PP-OCRv6 runtime from the per-user
``MikeOCR\\OCR_extension`` folder or a portable sidecar. This keeps the reader
small while preserving the existing localhost:8082 OCR contract.
"""

from __future__ import annotations

import atexit
import base64
import json
import http.server
import multiprocessing
import os
import re
import secrets
import socket
import subprocess
import socketserver
import sys
import tempfile
import threading
import time
import traceback
import hmac
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from pathlib import Path

# Source runs live in launcher/, so put the project root on sys.path first.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import mike_ocr_launcher as base_launcher
from guji_ocr.services.windows_speech import WindowsSpeechApi
from guji_ocr.quick_ocr import quick_ocr


PORT_HTTP = base_launcher.PORT_HTTP
PORT_OCR = int(os.environ.get("MIKE_OCR_PORT", "8082"))
MAIN_HTML = base_launcher.MAIN_HTML
RUNTIME_PROCESS = None
RUNTIME_LOG_HANDLE = None
_SINGLE_INSTANCE_MUTEX = None
_READER_HOST_MUTEX = None
MAX_READER_WINDOWS = 3
_WINDOW_COORDINATOR_STATE = None
_OPEN_DOCUMENT_EXTENSIONS = {
    ".pdf", ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"
}


def _application_root() -> Path:
    configured = os.environ.get("MIKE_OCR_APP_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _requested_documents(argv: list[str]) -> list[str]:
    """Read document paths passed by Windows file associations or the CLI."""
    documents = []
    index = 0
    while index < len(argv):
        arg = str(argv[index])
        if arg in ("--open", "--open-file", "-o"):
            index += 1
            if index < len(argv):
                documents.append(argv[index])
        elif arg.startswith("--open="):
            documents.append(arg.split("=", 1)[1])
        elif not arg.startswith("-") and Path(arg).suffix.lower() in _OPEN_DOCUMENT_EXTENSIONS:
            documents.append(arg)
        index += 1
    return documents


def _acquire_single_instance() -> bool:
    """Keep a Windows mutex so file-open launches can reach the active reader."""
    global _SINGLE_INSTANCE_MUTEX
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        create_mutex.restype = ctypes.c_void_p
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int
        ctypes.set_last_error(0)
        # Packaging smoke checks can run beside an already-open desktop app.
        # Normal launches keep the shared mutex; the suffix is only supplied
        # by isolated validation commands.
        test_suffix = os.environ.get("MIKE_OCR_TEST_INSTANCE_SUFFIX", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", test_suffix):
            test_suffix = ""
        mutex_name = "Local\\MikeOCR_SmartReader" + (f"_{test_suffix}" if test_suffix else "")
        handle = create_mutex(None, 1, mutex_name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            close_handle(handle)
            return False
        _SINGLE_INSTANCE_MUTEX = handle
        return True
    except Exception as exc:
        base_launcher.log(f"[SINGLE-INSTANCE] mutex unavailable; startup will use safe handoff: {exc}")
        return False


def _forward_documents_to_running_reader(paths: list[str]) -> bool:
    """Forward documents to the loopback reader instead of starting a second UI."""
    for path in paths:
        deadline = time.monotonic() + 12.0
        payload = json.dumps({"path": path}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{PORT_HTTP}/__mike/open-document",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(request, timeout=0.8) as response:
                    if response.status != 202:
                        return False
                base_launcher.log(f"[OPEN] forwarded document to existing reader: {path}")
                break
            except urllib.error.HTTPError as exc:
                base_launcher.log(f"[OPEN] existing reader rejected document ({exc.code}): {path}")
                return False
            except (urllib.error.URLError, TimeoutError, OSError):
                time.sleep(0.25)
        else:
            base_launcher.log(f"[OPEN] timed out forwarding document to existing reader: {path}")
            return False
    return True


def _reader_host_state_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "MikeOCR" / "reader-host.json"


def _acquire_reader_host_mutex() -> tuple[bool, object | None]:
    """Reserve the one process that owns the native multi-window event loop."""
    if os.name != "nt":
        return True, None
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    create_mutex.restype = ctypes.c_void_p
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int
    ctypes.set_last_error(0)
    test_suffix = os.environ.get('MIKE_OCR_TEST_INSTANCE_SUFFIX', '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', test_suffix):
        test_suffix = ''
    mutex_name = "Local\\MikeOCR_ReaderWindowHost" + ('_' + test_suffix if test_suffix else '')
    handle = create_mutex(None, 1, mutex_name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        close_handle(handle)
        return False, None
    return True, handle


def _release_reader_host_mutex(handle) -> None:
    if os.name != "nt" or not handle:
        return
    try:
        import ctypes
        ctypes.windll.kernel32.ReleaseMutex(handle)
        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception as exc:
        base_launcher.log(f"[WINDOW] reader host mutex cleanup failed: {exc}")


def _valid_http_port(value) -> int | None:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if 1024 <= port <= 65535 else None


def _saved_http_port() -> int | None:
    """Read the most recently bound reader HTTP port for cross-launch handoff.

    A second launcher can start with a different ``MIKE_OCR_HTTP_PORT`` than
    the already-running WebView host (for example the source BAT uses 18080
    while a packaged host fell back to an OS-assigned port).  The coordinator
    state now carries the authoritative port; this file is the compatibility
    fallback for hosts created before that field was added.
    """
    try:
        path = base_launcher._http_port_config_path()
        payload = json.loads(path.read_text(encoding="utf-8"))
        return _valid_http_port(payload.get("port") if isinstance(payload, dict) else None)
    except (AttributeError, OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _url_for_http_port(url: str, port: int) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, f"{parts.hostname}:{port}", parts.path, parts.query, parts.fragment))


def _valid_reader_url(url: str, expected_port: int | None = None) -> bool:
    try:
        parts = urlsplit(str(url))
        expected_path = "/" + base_launcher.quote(MAIN_HTML)
        port = _valid_http_port(expected_port) or PORT_HTTP
        return (
            parts.scheme == "http"
            and parts.hostname == "127.0.0.1"
            and parts.port == port
            and parts.path == expected_path
        )
    except (TypeError, ValueError):
        return False


def _reader_base_url() -> str:
    return (
        f"http://127.0.0.1:{PORT_HTTP}/{base_launcher.quote(MAIN_HTML)}"
        f"?safe=1&desktop=1&t={int(time.time())}"
    )


def _register_document_for_window(path: str, http_port: int | None = None) -> dict:
    port = _valid_http_port(http_port) or PORT_HTTP
    payload = json.dumps({"path": path}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/__mike/register-document",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        if response.status != 201:
            raise RuntimeError(f"document ticket registration failed (HTTP {response.status})")
        ticket = json.loads(response.read().decode("utf-8"))
    if not isinstance(ticket, dict) or not ticket.get("token"):
        raise RuntimeError("document ticket registration returned an invalid response")
    return ticket


def _url_for_document(url: str, ticket: dict) -> str:
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if not key.startswith("mike_open_")]
    query.extend((
        ("mike_open_token", str(ticket["token"])),
        ("mike_open_name", str(ticket.get("fileName") or "document")),
        ("mike_open_mime", str(ticket.get("mimeType") or "application/octet-stream")),
    ))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _reader_http_alive() -> bool:
    """Quick liveness probe: does any known reader HTTP origin accept connections?"""
    candidates = []
    saved = _saved_http_port()
    if saved:
        candidates.append(saved)
    candidates.extend((base_launcher.PORT_HTTP, PORT_HTTP))
    seen = set()
    for port in candidates:
        try:
            port = int(port)
        except (TypeError, ValueError):
            continue
        if port in seen or not 1024 <= port <= 65535:
            continue
        seen.add(port)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                return True
        except OSError:
            continue
    return False


def _request_reader_window(url: str, paths: list[str] | None = None, timeout: float = 12.0) -> tuple[bool, str]:
    """Ask the active pywebview host to open another native reader window."""
    if not _valid_reader_url(url):
        return False, "阅读器窗口地址无效，请重新启动软件后再试。"
    deadline = time.monotonic() + 45.0
    state_path = _reader_host_state_path()
    state = None
    first_missing = time.monotonic()
    last_probe = 0.0
    while time.monotonic() < deadline:
        try:
            with state_path.open("r", encoding="utf-8") as source:
                candidate = json.load(source)
            if isinstance(candidate, dict) and candidate.get("port") and candidate.get("token"):
                state = candidate
                break
        except (OSError, ValueError, TypeError):
            pass
        now = time.monotonic()
        # A healthy reader binds its HTTP port long before publishing the
        # coordinator state. If neither appears shortly after the wait began,
        # the previous holder is shutting down; fail fast so the caller can
        # take over as the primary instance instead of stalling.
        if now - first_missing > 6.0 and now - last_probe >= 2.0:
            last_probe = now
            if not _reader_http_alive():
                return False, "阅读器已退出，正在重新启动，请稍后再试。"
        time.sleep(0.2)
    if state is None:
        return False, "阅读器正在启动或无法连接，请稍后再试。"

    # The caller may be a source BAT or older launcher using 18080 while the
    # active packaged WebView host owns a different persisted/fallback port.
    # Validate and register document tickets against the host's actual HTTP
    # origin, otherwise the coordinator rejects the URL as invalid.
    target_http_port = _valid_http_port(state.get("http_port")) or _saved_http_port() or PORT_HTTP
    target_url = _url_for_http_port(url, target_http_port)
    if not _valid_reader_url(target_url, target_http_port):
        return False, "阅读器窗口地址无效，请重新启动软件后再试。"

    path = paths[0] if paths else None
    if path:
        try:
            ticket = _register_document_for_window(path, target_http_port)
            target_url = _url_for_document(target_url, ticket)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
            return False, f"无法登记待打开文件，请稍后重试。\n{exc}"
    body = json.dumps(
        {"token": state["token"], "url": target_url, "path": None}, ensure_ascii=False
    ).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{int(state['port'])}/open",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8") or "{}")
            return bool(result.get("opened")), str(result.get("message") or "")
    except urllib.error.HTTPError as exc:
        try:
            result = json.loads(exc.read().decode("utf-8"))
        except Exception:
            result = {}
        message = result.get("message") or (
            "最多同时打开 3 个阅读窗口，请先关闭一个窗口。" if exc.code == 429
            else f"无法打开新阅读窗口（HTTP {exc.code}）。"
        )
        return False, str(message)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return False, f"无法连接现有阅读器窗口，请稍后重试。\n{exc}"


def _show_reader_notice(message: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "米壳OCR古籍智能整理系统", 0x40)
    except Exception:
        base_launcher.log(f"[WINDOW] {message}")


def _activate_existing_reader() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        handles = base_launcher.get_mikeocr_window_handles()
        for handle in handles:
            if user32.IsIconic(handle):
                user32.ShowWindow(handle, 9)  # SW_RESTORE
            user32.BringWindowToTop(handle)
            user32.SetForegroundWindow(handle)
    except Exception as exc:
        base_launcher.log(f"[OPEN] could not activate existing reader window: {exc}")


def _runtime_root() -> Path:
    configured = os.environ.get("MIKE_OCR_RUNTIME_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    app_root = _application_root()
    local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_appdata:
        local_appdata = str(Path.home() / "AppData" / "Local")
    external_root = Path(local_appdata) / "MikeOCR" / "OCR_extension"
    portable_candidates = (
        app_root / "OCR_extension",
        app_root / "本地OCR组件",
        app_root / "ocr_runtime",
        app_root / "OCR运行时",
        app_root / "本地OCR运行时",
    )

    def contains_runtime(candidate: Path) -> bool:
        if not candidate.is_dir():
            return False
        known_executables = (
            "mike_ocr_ocr_runtime.exe", "米壳OCR本地推理引擎.exe",
            "mike_ocr_ocr_runtime",
        )
        if any((candidate / name).is_file() for name in known_executables):
            return True
        runtime_dir = candidate / "runtime"
        if any((runtime_dir / name).is_file() for name in known_executables):
            return True
        try:
            return any(
                path.is_file()
                and ("ocr" in path.stem.casefold() or "文字识别" in path.stem.casefold())
                and any(word in path.stem.casefold() for word in (
                    "runtime", "运行", "组件", "引擎", "本地"
                ))
                for path in candidate.iterdir()
                if path.suffix.casefold() == ".exe"
            )
        except OSError:
            return False

    for candidate in portable_candidates:
        if candidate.name.casefold() == "ocr_extension" and contains_runtime(candidate):
            return candidate.resolve()

    # ZIP tools may add one outer folder around OCR_extension. Check the first
    # two directory levels under the executable directory, which covers that
    # layout without recursively walking the potentially large model package.
    if app_root.is_dir():
        try:
            for outer in sorted(app_root.iterdir(), key=lambda path: path.name.casefold()):
                if not outer.is_dir():
                    continue
                if contains_runtime(outer):
                    base_launcher.log(f"[OCR-RUNTIME] discovered portable sidecar: {outer}")
                    return outer.resolve()
                for candidate in sorted(outer.iterdir(), key=lambda path: path.name.casefold()):
                    if candidate.is_dir() and contains_runtime(candidate):
                        base_launcher.log(f"[OCR-RUNTIME] discovered portable sidecar: {candidate}")
                        return candidate.resolve()
        except OSError as exc:
            base_launcher.log(f"[OCR-RUNTIME] portable runtime discovery failed: {exc}")
    if contains_runtime(external_root):
        return external_root.resolve()
    for candidate in portable_candidates[1:]:
        if contains_runtime(candidate):
            return candidate.resolve()
    return external_root.resolve()


def _runtime_executable(runtime_root: Path) -> Path | None:
    configured = os.environ.get("MIKE_OCR_RUNTIME_EXE", "").strip()
    configured_dir = os.environ.get("MIKE_OCR_RUNTIME_DIR", "").strip()
    candidates = [Path(configured)] if configured else []
    candidates.extend([
        runtime_root / "mike_ocr_ocr_runtime.exe",
        runtime_root / "runtime" / "mike_ocr_ocr_runtime.exe",
        runtime_root / "米壳OCR本地推理引擎.exe",
        runtime_root / "mike_ocr_ocr_runtime",
    ])
    if not configured_dir:
        candidates.extend([
            _application_root() / "mike_ocr_ocr_runtime.exe",
            _application_root() / "米壳OCR本地推理引擎.exe",
        ])
    for candidate in candidates:
        if candidate and candidate.is_file():
            return candidate.resolve()
    # File names may be customized. Search the selected extension root and
    # common portable sidecar locations, without importing Paddle in the main app.
    search_roots = [runtime_root]
    if not configured_dir:
        search_roots.append(_application_root())
        try:
            search_roots.extend(path for path in _application_root().iterdir() if path.is_dir())
        except OSError:
            pass
    for root in search_roots:
        if not root.is_dir():
            continue
        for candidate in sorted(root.glob("*.exe")):
            name = candidate.stem.casefold()
            if "主程序" in name:
                continue
            if ("ocr" in name or "文字识别" in name) and any(
                word in name for word in ("runtime", "运行", "组件", "引擎", "本地")
            ):
                return candidate.resolve()
    return None


def _model_directory(runtime_root: Path) -> Path:
    configured = os.environ.get("PPOCR_V6_MODEL_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    candidates = [
        runtime_root / "model_packages" / "PP-OCRv6",
        runtime_root / "models" / "PP-OCRv6",
        _application_root() / "model_packages" / "PP-OCRv6",
        runtime_root / "PP-OCRv6",
        _application_root() / "PP-OCRv6",
    ]
    required = (
        "PP-OCRv6_medium_det_infer", "PP-OCRv6_medium_rec_infer",
        "PP-OCRv6_small_det_infer", "PP-OCRv6_small_rec_infer",
    )
    for candidate in candidates:
        if all((candidate / name / "inference.yml").is_file() for name in required):
            return candidate
    return candidates[0]


def _hidden_popen_kwargs(runtime_root: Path):
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": RUNTIME_LOG_HANDLE,
        "stderr": subprocess.STDOUT,
        "cwd": str(runtime_root),
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        kwargs["startupinfo"] = startupinfo
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _stop_runtime():
    global RUNTIME_PROCESS, RUNTIME_LOG_HANDLE
    process = RUNTIME_PROCESS
    RUNTIME_PROCESS = None
    if process is not None and process.poll() is None:
        try:
            if os.name == "nt":
                stop_kwargs = {
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                    "timeout": 8,
                    "check": False,
                }
                # taskkill is a console program. Without both Windows flags it
                # can briefly create a console window while the reader closes.
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE
                stop_kwargs["creationflags"] = int(
                    getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
                stop_kwargs["startupinfo"] = startupinfo
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                    **stop_kwargs,
                )
            else:
                process.terminate()
        except Exception as exc:
            base_launcher.log(f"[OCR-RUNTIME] stop failed: {exc}")
    if RUNTIME_LOG_HANDLE is not None:
        try:
            RUNTIME_LOG_HANDLE.close()
        except Exception:
            pass
        RUNTIME_LOG_HANDLE = None


def _start_external_runtime() -> bool:
    global RUNTIME_PROCESS, RUNTIME_LOG_HANDLE
    runtime_root = _runtime_root()
    executable = _runtime_executable(runtime_root)
    if executable is None:
        base_launcher.log(
            f"[OCR-RUNTIME] not found: {runtime_root}; local OCR is unavailable"
        )
        return False

    runtime_root = executable.parent

    runtime_root.mkdir(parents=True, exist_ok=True)
    model_dir = _model_directory(runtime_root)
    required = (
        "PP-OCRv6_medium_det_infer", "PP-OCRv6_medium_rec_infer",
        "PP-OCRv6_small_det_infer", "PP-OCRv6_small_rec_infer",
    )
    if not all((model_dir / name / "inference.yml").is_file() for name in required):
        base_launcher.log(f"[OCR-RUNTIME] model payload incomplete: {model_dir}")
        return False
    log_path = Path(os.environ.get(
        "MIKE_OCR_EXTERNAL_RUNTIME_LOG",
        str(Path(tempfile.gettempdir()) / "mike_ocr_external_runtime.log"),
    ))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME_LOG_HANDLE = log_path.open("ab", buffering=0)
    env = os.environ.copy()
    env.update({
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
        "MIKE_OCR_NO_BROWSER": "1",
        "MIKE_OCR_NO_LOCAL": "0",
        "MIKE_OCR_APP_ROOT": str(runtime_root),
        "MIKE_OCR_PROJECT_DIR": str(_application_root()),
        "MIKE_OCR_MODEL_PACKAGES_DIR": str(model_dir.parent),
        "PPOCR_V6_MODEL_DIR": str(model_dir),
        "MIKE_OCR_PORT": str(PORT_OCR),
        "OCR_PORT": str(PORT_OCR),
        "MIKE_OCR_HTTP_PORT": str(PORT_HTTP),
    })
    try:
        RUNTIME_PROCESS = subprocess.Popen(
            [str(executable)], env=env, **_hidden_popen_kwargs(runtime_root)
        )
        # A detected sidecar enables local OCR even when the parent environment
        # still carries an online-only flag from an older launch script.
        os.environ["MIKE_OCR_NO_LOCAL"] = "0"
        base_launcher.NO_LOCAL_OCR = False
        atexit.register(_stop_runtime)
        base_launcher.log(
            f"[OCR-RUNTIME] started pid={RUNTIME_PROCESS.pid} exe={executable} "
            f"model_dir={model_dir} log={log_path}"
        )
        return True
    except Exception as exc:
        base_launcher.log(f"[OCR-RUNTIME] start failed: {exc}")
        if RUNTIME_LOG_HANDLE is not None:
            RUNTIME_LOG_HANDLE.close()
            RUNTIME_LOG_HANDLE = None
        return False


def _wait_for_external_runtime_ready(timeout: float = 45.0) -> bool:
    """Only expose local OCR after the sidecar reports usable Paddle runtime."""
    deadline = time.monotonic() + max(1.0, timeout)
    last_detail = "runtime capability endpoint did not respond"
    next_probe = 0.0
    while time.monotonic() < deadline:
        process = RUNTIME_PROCESS
        if process is None:
            last_detail = "runtime process was not started"
            break
        return_code = process.poll()
        if return_code is not None:
            last_detail = f"runtime exited with code {return_code}"
            break
        now = time.monotonic()
        if now >= next_probe:
            next_probe = now + 1.0
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{PORT_OCR}/api/runtime-capabilities",
                    headers={"Accept": "application/json"},
                )
                with urllib.request.urlopen(request, timeout=2.0) as response:
                    capabilities = json.loads(response.read().decode("utf-8", "replace"))
                if capabilities.get("localOcrAvailable"):
                    runtime_error = capabilities.get("localOcrRuntimeError")
                    if not runtime_error:
                        base_launcher.log(
                            "[OCR-RUNTIME] sidecar ready: "
                            f"device={capabilities.get('localOcrDevice') or 'unknown'} "
                            f"paddle={capabilities.get('localOcrPaddleVersion') or 'unknown'}"
                        )
                        return True
                    last_detail = f"Paddle runtime initialization failed: {runtime_error}"
                    break
                else:
                    last_detail = "OCR endpoint is online-only"
            except Exception as exc:
                last_detail = f"capability probe failed: {exc}"
        time.sleep(0.25)

    base_launcher.log(f"[OCR-RUNTIME] sidecar did not become ready: {last_detail}")
    _stop_runtime()
    return False



_ONLINE_LOG_ANSI_BYTES_RE = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')


def _decode_online_log_bytes(raw):
    raw = _ONLINE_LOG_ANSI_BYTES_RE.sub(b'', bytes(raw or b''))
    chunks = []
    for line in raw.splitlines(keepends=True):
        try:
            chunks.append(line.decode('utf-8', errors='strict'))
            continue
        except UnicodeDecodeError:
            pass
        try:
            chunks.append(line.decode('gb18030', errors='strict'))
        except UnicodeDecodeError:
            chunks.append(line.decode('utf-8', errors='replace'))
    return ''.join(chunks).replace('\ufeff', '')


_ONLINE_LOG_SESSION_MODULE = None


def _runtime_log_session_api():
    """Lazily load the shared runtime-log session helpers from ocr_server.

    The online-only compatibility server must expose the same per-run session
    endpoints as the full OCR server, otherwise the reader sees append-only
    all-day logs and the history panel returns 400. Importing is deferred so a
    broken history store never prevents the reader from starting.
    """
    global _ONLINE_LOG_SESSION_MODULE
    if _ONLINE_LOG_SESSION_MODULE is None:
        try:
            from guji_ocr.services import ocr_server as _ocr
            _ONLINE_LOG_SESSION_MODULE = _ocr
        except Exception as exc:
            base_launcher.log(f"[运行日志] 会话模块加载失败：{type(exc).__name__}: {exc}")
            _ONLINE_LOG_SESSION_MODULE = False
    return _ONLINE_LOG_SESSION_MODULE or None


def _online_only_log_text(client_log: str = '') -> str:
    sections = []
    for label, raw_path in (
        ('启动日志', base_launcher.LOG_FILE),
        ('运行时日志', base_launcher.RUNTIME_STDIO_FILE),
    ):
        try:
            path = Path(raw_path)
            if path.is_file():
                raw = path.read_bytes()[-256 * 1024:]
                text = _decode_online_log_bytes(raw)
                if text.strip():
                    sections.append(f'[{label}]\n{text}')
        except Exception:
            pass
    if client_log.strip():
        sections.append('[浏览器日志]\n' + client_log[-128 * 1024:])
    if not sections:
        sections.append('[拆分版]\n未检测到本地 OCR 组件，当前为在线 OCR 模式。')
    return '\n\n'.join(sections)


class _OnlineOnlyOCRHandler(http.server.BaseHTTPRequestHandler):
    """Small 8082 compatibility endpoint used only without the OCR sidecar."""

    def log_message(self, fmt, *args):
        return

    def _send_cors_origin(self):
        origin = self.headers.get('Origin', '')
        if origin.startswith('http://127.0.0.1') or origin.startswith('http://localhost'):
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')

    def _cors(self):
        self._send_cors_origin()
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', '*')

    def _read_body(self):
        length = int(self.headers.get('Content-Length', '0') or 0)
        return self.rfile.read(length) if length > 0 else b''

    # Local-only endpoints that do not need the Paddle sidecar. Without this the
    # online-only service answered them with "proxy target must be an absolute
    # HTTP(S) URL", and a large request body (whole PDF) made the browser report
    # the useless "Failed to fetch".
    _LOCAL_ENDPOINTS = {
        ('POST', '/api/export-searchable-pdf'): '_handle_export_searchable_pdf',
        ('POST', '/api/open-export-file'): '_handle_open_export_file',
        ('POST', '/api/open-export-folder'): '_handle_open_export_folder',
        ('POST', '/api/save-image'): '_handle_save_image',
        ('POST', '/api/mike-app-downloads/v2'): '_handle_record_mike_app_download_v2',
        ('POST', '/api/mike-app-downloads/open'): '_handle_open_mike_app_download',
        ('GET', '/api/mike-app-downloads/v2'): '_handle_mike_app_downloads_v2',
        ('GET', '/api/list-export-files'): '_handle_list_export_files',
    }

    def _delegate_local_endpoint(self, route):
        """Run a reader endpoint that only needs PyMuPDF, reusing ocr_server."""
        method_name = self._LOCAL_ENDPOINTS.get((self.command, route))
        if not method_name:
            return False
        try:
            from guji_ocr.services.ocr_server import OCRServer as _LocalHandler
            handler = getattr(_LocalHandler, method_name)
        except Exception as exc:  # pragma: no cover - defensive
            self._send_json(500, {
                'error': f'本地导出组件不可用：{type(exc).__name__}: {exc}',
                'code': 'LOCAL_EXPORT_UNAVAILABLE',
            })
            return True
        try:
            handler(self)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception as exc:  # pragma: no cover - defensive
            base_launcher.log(f'[本地导出] {route} 执行失败：{type(exc).__name__}: {exc}')
            try:
                self._send_json(500, {'error': f'本地导出失败：{type(exc).__name__}: {exc}'})
            except Exception:
                pass
        return True

    def _send_bytes(self, status, payload, content_type='text/plain; charset=utf-8'):
        payload = payload if isinstance(payload, bytes) else str(payload).encode('utf-8')
        self.send_response(int(status))
        self._cors()
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True

    def _send_json(self, status, value):
        self._send_bytes(status, json.dumps(value, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_GET(self):
        route = self.path.split('?', 1)[0]
        if route in ('', '/', '/health'):
            self._send_bytes(200, 'OCR Server is running')
        elif route == '/api/runtime-capabilities':
            self._send_json(200, {'localOcrAvailable': False, 'edition': 'split-online-only'})
        elif route == '/api/runtime-logs':
            api = _runtime_log_session_api()
            if api is not None:
                try:
                    result = api._snapshot_runtime_log_session('')
                    session = api._RUNTIME_LOG_SESSION or {}
                    result['sessionId'] = session.get('id')
                    result['startedAt'] = session.get('startedAt')
                    self._send_json(200, result)
                    return
                except Exception as exc:
                    base_launcher.log(f"[运行日志] 本次会话读取失败：{type(exc).__name__}: {exc}")
            text = _online_only_log_text()
            self._send_json(200, {'text': text, 'hasErrors': False, 'errorCount': 0,
                                  'sources': ['split-main-online-only'],
                                  'projectDirectory': str(_application_root())})
        elif route == '/api/runtime-logs/history':
            self._online_runtime_log_history_index()
        elif route == '/api/runtime-logs/history/session':
            self._online_runtime_log_history_session()
        elif route == '/api/runtime-logs/history/day':
            self._online_runtime_log_history_day()
        elif self._delegate_local_endpoint(route):
            return
        else:
            self._proxy('GET')

    def _read_request_body(self, limit=200 * 1024 * 1024):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except (TypeError, ValueError):
            raise ValueError('invalid Content-Length')
        if length < 0 or length > limit:
            raise ValueError('request body is too large')
        return self.rfile.read(length) if length else b''

    def _send_proxy_response(self, status, payload, headers=None):
        payload = payload or b''
        self.send_response(int(status))
        self._cors()
        headers = headers or {}
        # Forward only end-to-end response headers. The local service owns CORS,
        # connection framing, and the final content length.
        blocked = {
            'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
            'te', 'trailer', 'transfer-encoding', 'upgrade', 'content-length',
            'access-control-allow-origin', 'access-control-allow-credentials',
            'access-control-allow-headers', 'access-control-allow-methods',
            'access-control-expose-headers', 'set-cookie',
        }
        for name, value in headers.items():
            if name.lower() not in blocked:
                self.send_header(name, value)
        if not any(name.lower() == 'content-type' for name in headers):
            self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD' and payload:
            self.wfile.write(payload)
        self.close_connection = True

    def _proxy(self, method):
        """Forward managed-header requests and the legacy /https://... proxy path."""
        # Current front-end code keeps upstream URLs out of the request path (and
        # therefore ordinary access logs) by sending them in this header. Older
        # callers still use /https://host/path, so retain that form as a fallback.
        target = (self.headers.get('X-Mike-Upstream-Url', '').strip()
                  or (self.path[1:] if self.path.startswith('/') else ''))
        parsed = urlsplit(target)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password:
            # Drain the body before closing: replying early on a multi-megabyte
            # upload makes the client see a reset ("Failed to fetch") instead of
            # the explanatory error.
            try:
                if int(self.headers.get('Content-Length', '0') or 0) > 0:
                    self._read_request_body()
            except Exception:
                pass
            self._send_json(400, {'error': 'proxy target must be an absolute HTTP(S) URL',
                                  'code': 'UNSUPPORTED_LOCAL_ENDPOINT'})
            return
        try:
            body = self._read_request_body()
        except ValueError as exc:
            self._send_json(413, {'error': str(exc)})
            return

        headers = {}
        hop_by_hop = {
            'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
            'te', 'trailer', 'transfer-encoding', 'upgrade', 'host', 'origin',
            'referer', 'content-length', 'accept-encoding', 'x-mike-upstream-url',
        }
        for name, value in self.headers.items():
            lowered = name.lower()
            if lowered in hop_by_hop or lowered.startswith('sec-'):
                continue
            headers[name] = value

        try:
            request = urllib.request.Request(
                target,
                data=body if method not in ('GET', 'HEAD') and body else None,
                headers=headers,
                method=method,
            )
            with urllib.request.urlopen(request, timeout=120) as response:
                self._send_proxy_response(response.status, response.read(), response.headers)
        except urllib.error.HTTPError as exc:
            self._send_proxy_response(exc.code, exc.read(), exc.headers)
        except Exception as exc:
            reason = getattr(exc, 'reason', None)
            detail = str(reason) if reason else type(exc).__name__
            self._send_json(502, {'error': f'upstream request failed: {detail[:240]}'})

    def _upload_mineru_file(self):
        """Upload a MinerU file to the short-lived signed OSS URL."""
        try:
            raw_body = self._read_request_body()
            payload = json.loads(raw_body.decode('utf-8'))
            upload_url = str(payload.get('url') or '')
            parsed = urlsplit(upload_url)
            if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password:
                raise ValueError('upload URL must be an absolute HTTPS URL')
            file_data = base64.b64decode(str(payload.get('data') or ''), validate=True)
            if not file_data:
                raise ValueError('upload data is empty')
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {'error': str(exc)[:240]})
            return

        request = urllib.request.Request(upload_url, data=file_data, method='PUT')
        # MinerU's signed URL requires a raw PUT without a Content-Type header.
        request.add_header('Content-Type', '')
        request.add_header('Content-Length', str(len(file_data)))
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                self._send_json(200, {'uploaded': True, 'status': response.status})
        except urllib.error.HTTPError as exc:
            detail = exc.read(512).decode('utf-8', errors='replace')
            self._send_json(exc.code, {'error': 'MinerU OSS upload failed', 'detail': detail})
        except Exception as exc:
            reason = getattr(exc, 'reason', None)
            detail = str(reason) if reason else type(exc).__name__
            self._send_json(502, {'error': f'MinerU OSS upload failed: {detail[:240]}'})

    def _online_runtime_log_history_index(self):
        api = _runtime_log_session_api()
        if api is None:
            self._send_json(200, {'previous': None, 'sessions': [], 'days': []})
            return
        try:
            self._send_json(200, api._runtime_log_history_index())
        except Exception as exc:
            self._send_json(500, {'error': f'无法读取运行日志历史：{type(exc).__name__}: {exc}'})

    def _online_runtime_log_history_session(self):
        api = _runtime_log_session_api()
        if api is None:
            self._send_json(404, {'error': '运行日志历史不可用'})
            return
        try:
            session_id = dict(parse_qsl(urlsplit(self.path).query)).get('id', '')
            session = api._load_runtime_log_session(session_id)
            if session.get('status') == 'active':
                self._send_json(409, {'error': '当前运行日志请从“本次运行”查看'})
                return
            self._send_json(200, {
                **api._runtime_log_session_summary(session),
                'text': str(session.get('text') or ''),
            })
        except FileNotFoundError:
            self._send_json(404, {'error': '未找到这次运行日志'})
        except Exception as exc:
            self._send_json(400, {'error': f'无法读取这次运行日志：{type(exc).__name__}: {exc}'})

    def _online_runtime_log_history_day(self):
        api = _runtime_log_session_api()
        if api is None:
            self._send_json(404, {'error': '这一天没有已保存的运行日志'})
            return
        try:
            day = dict(parse_qsl(urlsplit(self.path).query)).get('date', '')
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                raise ValueError('日期格式无效')
            sessions = [s for s in api._list_runtime_log_sessions(include_text=True)
                        if str(s.get('startedAt') or '')[:10] == day]
            if not sessions:
                self._send_json(404, {'error': '这一天没有已保存的运行日志'})
                return
            sections = []
            for session in reversed(sessions):
                sections.extend([
                    f"\n{'=' * 16} 运行于 {session.get('startedAt', '未知时间')} {'=' * 16}",
                    str(session.get('text') or ''),
                ])
            text = f'米壳OCR古籍智能整理系统 {day} 运行日志\n' + '\n'.join(sections).strip() + '\n'
            self._send_json(200, {
                'date': day, 'count': len(sessions), 'text': text,
                'hasErrors': any(bool(s.get('hasErrors')) for s in sessions),
                'errorCount': sum(int(s.get('errorCount') or 0) for s in sessions),
            })
        except Exception as exc:
            self._send_json(400, {'error': f'无法读取日期日志：{type(exc).__name__}: {exc}'})

    def do_POST(self):
        route = self.path.split('?', 1)[0]
        if route == '/api/runtime-logs/session-snapshot':
            api = _runtime_log_session_api()
            if api is None:
                self._send_json(200, {'saved': False, 'error': '会话不可用'})
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                body = self.rfile.read(length) if length else b'{}'
                data = json.loads(body.decode('utf-8')) if body else {}
                result = api._snapshot_runtime_log_session(
                    str(data.get('clientLog') or ''), str(data.get('clientInfoLog') or '')
                )
                self._send_json(200, {
                    'saved': True, 'sessionId': (api._RUNTIME_LOG_SESSION or {}).get('id'),
                    'updatedAt': result.get('generatedAt'),
                })
            except Exception as exc:
                self._send_json(500, {'saved': False, 'error': f'运行日志归档失败：{type(exc).__name__}: {exc}'})
            return
        if route == '/api/paddle-ocr':
            self._send_json(503, {'error': '此版本未包含本地OCR组件，请选择在线OCR模型',
                                  'code': 'LOCAL_OCR_UNAVAILABLE'})
            return
        if route == '/api/runtime-logs/export':
            try:
                length = int(self.headers.get('Content-Length', '0'))
                body = self.rfile.read(length) if length else b'{}'
                data = json.loads(body.decode('utf-8')) if body else {}
                client_log = str(data.get('clientLog') or '')
                client_info_log = str(data.get('clientInfoLog') or '')
            except Exception:
                client_log = ''
                client_info_log = ''
            output_dir = _application_root()
            stamp = time.strftime('%Y%m%d-%H%M%S')
            target = output_dir / f'米壳OCR运行日志_{stamp}.txt'
            counter = 1
            while target.exists():
                target = output_dir / f'米壳OCR运行日志_{stamp}_{counter}.txt'
                counter += 1
            api = _runtime_log_session_api()
            if api is not None:
                try:
                    export_text = api._snapshot_runtime_log_session(client_log, client_info_log).get('text') or ''
                except Exception:
                    export_text = _online_only_log_text(client_log)
            else:
                export_text = _online_only_log_text(client_log)
            target.write_text(export_text, encoding='utf-8-sig')
            self._send_json(200, {'exported': True, 'fileName': target.name, 'path': str(target)})
            return
        if route == '/upload':
            self._upload_mineru_file()
            return
        if self._delegate_local_endpoint(route):
            return
        self._proxy('POST')

    def do_PUT(self):
        self._proxy('PUT')

    def do_DELETE(self):
        route = self.path.split('?', 1)[0]
        api = _runtime_log_session_api()
        if route == '/api/runtime-logs/history/session':
            if api is None:
                self._send_json(400, {'error': '运行日志历史不可用'})
                return
            try:
                session_id = dict(parse_qsl(urlsplit(self.path).query)).get('id', '')
                if not re.fullmatch(r'[a-f0-9]{32}', session_id):
                    raise ValueError('运行记录编号无效')
                if session_id == str((api._RUNTIME_LOG_SESSION or {}).get('id') or ''):
                    self._send_json(409, {'error': '当前运行日志不能单独删除'})
                    return
                with api._RUNTIME_LOG_HISTORY_LOCK:
                    api._delete_runtime_log_session(session_id)
                self._send_json(200, {'deleted': 1, 'id': session_id})
            except Exception as exc:
                self._send_json(400, {'error': f'删除这次运行日志失败：{type(exc).__name__}: {exc}'})
            return
        if route == '/api/runtime-logs/history/day':
            if api is None:
                self._send_json(400, {'error': '运行日志历史不可用'})
                return
            try:
                day = dict(parse_qsl(urlsplit(self.path).query)).get('date', '')
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                    raise ValueError('日期格式无效')
                deleted = 0
                with api._RUNTIME_LOG_HISTORY_LOCK:
                    for session in api._list_runtime_log_sessions():
                        if str(session.get('startedAt') or '')[:10] != day:
                            continue
                        api._delete_runtime_log_session(session.get('id'))
                        deleted += 1
                self._send_json(200, {'deleted': deleted, 'date': day})
            except Exception as exc:
                self._send_json(400, {'error': f'删除日期日志失败：{type(exc).__name__}: {exc}'})
            return
        if route == '/api/runtime-logs/history/all':
            if api is None:
                self._send_json(400, {'error': '运行日志历史不可用'})
                return
            try:
                active = api._RUNTIME_LOG_SESSION
                active_id = (active or {}).get('id')
                deleted = 0
                with api._RUNTIME_LOG_HISTORY_LOCK:
                    for session in api._list_runtime_log_sessions(include_active=True):
                        if session.get('id') == active_id:
                            continue
                        api._delete_runtime_log_session(session.get('id'))
                        deleted += 1
                    offsets = api._capture_current_runtime_log_offsets()
                    if active:
                        api._RUNTIME_LOG_START_OFFSETS = offsets
                        active.update({'text': '', 'clientLog': '', 'logOffsets': offsets,
                                       'hasErrors': False, 'errorCount': 0})
                        api._save_runtime_log_session(active)
                self._send_json(200, {'deleted': deleted, 'currentCleared': bool(active_id)})
            except Exception as exc:
                self._send_json(500, {'error': f'清空历史运行日志失败：{type(exc).__name__}: {exc}'})
            return
        self._proxy('DELETE')

    def do_HEAD(self):
        self._proxy('HEAD')


class _OnlineOnlyOCRServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_online_only_ocr_service():
    """Keep the 8082 contract alive when the optional sidecar is absent.

    The split main executable still owns the runtime-log endpoint and the proxy
    health check.  Starting the normal OCR server in explicit online-only mode
    makes those endpoints available while every local OCR request is rejected
    and the UI greys out the local engine.  This is intentionally silent: a
    missing optional sidecar is a supported configuration, not a startup error.
    """
    os.environ['MIKE_OCR_NO_LOCAL'] = '1'
    base_launcher.NO_LOCAL_OCR = True
    import threading

    # Start a fresh per-run log session so the reader shows only this launch,
    # matching the full OCR server's behaviour. Offsets were captured in main()
    # before any logging began. This touches the runtime-log history store and
    # historically delayed the first window by seconds; run it in the
    # background so the reader window opens immediately.
    def _begin_log_session():
        session_api = _runtime_log_session_api()
        if session_api is not None:
            try:
                session_api.begin_runtime_log_session()
            except Exception as exc:
                base_launcher.log(f"[运行日志] 在线模式会话初始化失败：{type(exc).__name__}: {exc}")

    threading.Thread(target=_begin_log_session, daemon=True, name="mike-log-session").start()

    def run_server():
        try:
            with _OnlineOnlyOCRServer(('127.0.0.1', PORT_OCR), _OnlineOnlyOCRHandler) as server:
                base_launcher.log(f'[OCR-RUNTIME] online-only compatibility service listening on {PORT_OCR}')
                server.serve_forever()
        except Exception as exc:
            base_launcher.log(f'[OCR-RUNTIME] online-only compatibility service stopped: {exc}')

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    base_launcher.log(
        f'[OCR-RUNTIME] optional sidecar absent; online-only compatibility service '
        f'started on port {PORT_OCR}'
    )
    return thread


def _runtime_status() -> str:
    if RUNTIME_PROCESS is None:
        return "not-started"
    code = RUNTIME_PROCESS.poll()
    return "running" if code is None else f"exited:{code}"


def _handoff_to_existing_reader(paths: list[str]) -> bool:
    """Open one additional native reader window per document (or a blank one)."""
    url = _reader_base_url()
    requests = paths or [None]
    for path in requests:
        opened, message = _request_reader_window(
            url, paths=[path] if path else None
        )
        if not opened:
            if message == "阅读器已退出，正在重新启动，请稍后再试。":
                # The single-instance mutex can become visible before the
                # primary reader has bound its HTTP port. Treat this as a
                # startup/shutdown race and let the caller retry primary
                # acquisition instead of blocking launch with a dialog.
                base_launcher.log(
                    "[SINGLE-INSTANCE] reader HTTP endpoint is not ready; "
                    "retrying primary acquisition without a dialog"
                )
                return False
            _show_reader_notice(message or "无法打开新的阅读窗口。")
            return False
    return True


def _open_reader_window(url: str, on_loaded=None, host_mutex=None) -> None:
    """Run one pywebview event loop that owns up to three reader windows."""
    owns_host_mutex = True
    if host_mutex is None:
        acquired, host_mutex = _acquire_reader_host_mutex()
        if not acquired:
            opened, message = _request_reader_window(url)
            if not opened:
                _show_reader_notice(message or "无法打开新的阅读窗口。")
            if callable(on_loaded):
                on_loaded()
            return

    coordinator_server = None
    coordinator_state = None
    speech_apis = []
    try:
        _select_pythonnet_runtime()

        # Initialize Python.NET and the Windows backend explicitly before calling
        # webview.start(). pywebview otherwise reduces backend ImportError details
        # to the misleading message "You must have pythonnet installed".
        try:
            import clr  # noqa: F401
        except Exception as exc:
            base_launcher.log(
                f"[WINDOW] Python.NET initialization failed: {type(exc).__name__}: {exc}"
            )
            base_launcher.log(traceback.format_exc())
            raise RuntimeError(
                f"Python.NET 初始化失败（{type(exc).__name__}）：{exc}"
            ) from exc

        import webview

        try:
            import webview.platforms.edgechromium  # noqa: F401
        except Exception as exc:
            base_launcher.log(
                f"[WINDOW] WebView2 backend import failed: {type(exc).__name__}: {exc}"
            )
            base_launcher.log(traceback.format_exc())
            raise RuntimeError(
                f"WebView2 后端加载失败（{type(exc).__name__}）：{exc}"
            ) from exc

        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        storage_path = Path(local_app_data) / "MikeOCR" / "WebView2"
        storage_path.mkdir(parents=True, exist_ok=True)
        icon_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
        icon_path = icon_dir / "mike_logo.ico"
        icon = str(icon_path) if icon_path.is_file() else None

        def new_speech_api():
            api = quick_ocr.QuickApi()
            speech_apis.append(api)
            return api

        def create_native_window(target_url, speech_api):
            return webview.create_window(
                "米壳OCR古籍智能整理系统",
                url=target_url,
                width=1360,
                height=900,
                min_size=(960, 640),
                maximized=True,
                resizable=True,
                text_select=True,
                confirm_close=False,
                background_color="#FAF3E3",
                js_api=speech_api,
            )

        main_speech = new_speech_api()
        main_window = create_native_window(url, main_speech)
        main_speech._main_window = main_window
        main_speech._quick_owner = True
        quick_service = quick_ocr.initialize(main_window, url)
        main_window_id = "main"
        manager = {
            "lock": threading.RLock(),
            "windows": {
                main_window_id: {"window": main_window, "speech": main_speech}
            },
            "stopping": False,
        }

        def close_window(window_id, *args):
            with manager["lock"]:
                entry = manager["windows"].pop(window_id, None)
                if not manager["windows"]:
                    manager["stopping"] = True
            if entry and entry.get("speech"):
                try:
                    entry["speech"].cancel()
                except Exception:
                    pass
                try:
                    speech_apis.remove(entry["speech"])
                except ValueError:
                    pass

        main_window.events.closed += lambda *args: close_window(main_window_id, *args)
        main_window.events.closed += lambda *args: quick_service.close()

        def confirm_close_if_ocr_results_exist(*_args):
            if quick_service.exit_requested:
                return True
            # 截图OCR启用时始终最小化至托盘（用户可在系统配置里取消“关闭后最小化至托盘”，
            # 但该设置对截图OCR常驻场景不生效）。
            if quick_service.settings['screenshot']['enabled']:
                main_window.hide()
                return False
            # 系统配置里勾选“关闭后最小化至托盘”（默认勾选）：关闭按钮只隐藏窗口。
            if main_speech.close_to_tray_enabled:
                main_window.hide()
                return False
            # 取消勾选时彻底退出；但正在跑的任务/已打开的结果窗口仍需常驻，
            # 否则识别结果会随进程一起丢失。
            if quick_service.jobs or quick_service.result_windows or quick_service.assistant_window:
                main_window.hide()
                return False
            if main_speech._main_close_approved:
                return True
            if not main_speech._main_close_pending:
                main_speech._main_close_pending = True

                def request_confirmation():
                    try:
                        handled = main_window.evaluate_js(
                            "Boolean(window.mikeOcrHandleNativeCloseRequest && window.mikeOcrHandleNativeCloseRequest())"
                        )
                        if not handled:
                            main_speech.confirm_main_window_close()
                    except Exception:
                        main_speech.confirm_main_window_close()

                # The closing event runs on the WebView UI thread. Dispatch from
                # a worker so evaluate_js can marshal back without deadlocking it.
                threading.Thread(target=request_confirmation, daemon=True).start()
            return False

        main_window.events.closing += confirm_close_if_ocr_results_exist

        def open_child_window(target_url, document_path=None):
            if not _valid_reader_url(target_url):
                return False, 400, "阅读器窗口地址无效。"
            window_id = "child-" + secrets.token_hex(8)
            with manager["lock"]:
                if manager["stopping"]:
                    return False, 503, "阅读器正在关闭，请重新启动后再试。"
                if len(manager["windows"]) >= MAX_READER_WINDOWS:
                    return False, 429, "最多同时打开 3 个阅读窗口，请先关闭一个窗口。"
                manager["windows"][window_id] = {"window": None, "speech": None}

            child_speech = None
            try:
                child_url = target_url
                if document_path:
                    raw_path = str(document_path).strip().strip('"')
                    resolved_path = os.path.realpath(os.path.expanduser(raw_path))
                    if (
                        Path(resolved_path).suffix.lower() not in _OPEN_DOCUMENT_EXTENSIONS
                        or not os.path.isfile(resolved_path)
                    ):
                        raise ValueError("待打开文件不存在或格式不受支持。")
                    child_url = _url_for_document(
                        child_url, _register_document_for_window(resolved_path)
                    )

                child_speech = new_speech_api()
                child_window = create_native_window(child_url, child_speech)
                with manager["lock"]:
                    manager["windows"][window_id] = {
                        "window": child_window,
                        "speech": child_speech,
                    }
                child_window.events.closed += lambda *args: close_window(window_id, *args)
                return True, 200, "已打开新阅读窗口。"
            except Exception as exc:
                with manager["lock"]:
                    manager["windows"].pop(window_id, None)
                    if not manager["windows"]:
                        manager["stopping"] = True
                if child_speech:
                    try:
                        child_speech.cancel()
                    except Exception:
                        pass
                    try:
                        speech_apis.remove(child_speech)
                    except ValueError:
                        pass
                base_launcher.log(f"[WINDOW] could not create child window: {exc}")
                return False, 500, f"新阅读窗口创建失败：{exc}"

        token = secrets.token_urlsafe(32)

        class WindowCoordinatorHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                base_launcher.log("[WINDOW-COORDINATOR] " + (format % args))

            def _reply(self, status, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def do_POST(self):
                route = urlsplit(self.path).path
                if route not in ("/open", "/quick-ocr"):
                    self._reply(404, {"opened": False, "message": "未知的窗口命令。"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > 65536:
                        raise ValueError("窗口请求内容无效。")
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(payload, dict) or not hmac.compare_digest(
                        str(payload.get("token", "")), token
                    ):
                        self._reply(403, {"opened": False, "message": "窗口请求验证失败。"})
                        return
                    if route == '/quick-ocr':
                        quick_service.enqueue(payload.get('slot'), payload.get('path'))
                        self._reply(202, {'opened': True, 'message': '已加入OCR队列'})
                        return
                    target_url = payload.get("url")
                    if not isinstance(target_url, str) or not _valid_reader_url(target_url):
                        self._reply(400, {"opened": False, "message": "阅读器窗口地址无效。"})
                        return
                    opened, status, message = open_child_window(
                        target_url, payload.get("path")
                    )
                    self._reply(status, {"opened": opened, "message": message})
                except (ValueError, TypeError, json.JSONDecodeError) as exc:
                    self._reply(400, {"opened": False, "message": str(exc)[:180]})
                except Exception as exc:
                    base_launcher.log(f"[WINDOW-COORDINATOR] request failed: {exc}")
                    self._reply(500, {"opened": False, "message": "阅读器无法创建新窗口。"})

        coordinator_server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), WindowCoordinatorHandler
        )
        coordinator_server.daemon_threads = True
        coordinator_port = int(coordinator_server.server_address[1])
        coordinator_thread = threading.Thread(
            target=coordinator_server.serve_forever,
            name="mike-reader-window-coordinator",
            daemon=True,
        )
        coordinator_thread.start()

        def publish_state():
            nonlocal coordinator_state
            state_path = _reader_host_state_path()
            coordinator_state = {
                "pid": os.getpid(),
                "port": coordinator_port,
                "token": token,
                "http_port": int(base_launcher.PORT_HTTP),
            }
            try:
                state_path.parent.mkdir(parents=True, exist_ok=True)
                temp_path = state_path.with_name(
                    state_path.name + f".{os.getpid()}.{secrets.token_hex(4)}.tmp"
                )
                temp_path.write_text(
                    json.dumps(coordinator_state), encoding="utf-8"
                )
                os.replace(temp_path, state_path)
                base_launcher.log(
                    f"[WINDOW] multi-window coordinator ready on 127.0.0.1:{coordinator_port}"
                )
            except OSError as exc:
                base_launcher.log(f"[WINDOW] could not publish window coordinator: {exc}")

        def publish_coordinator_state(*args):
            publish_state()
            if callable(on_loaded):
                try:
                    on_loaded()
                except Exception as exc:
                    base_launcher.log(f"[WINDOW] loaded callback failed: {exc}")


        # Publish before webview.start: the coordinator HTTP server is already
        # listening, so a second launch can hand off immediately during cold
        # starts. pywebview queues create_window() calls made before start(),
        # so a /open arriving now still opens its window once the GUI loop
        # begins instead of failing with "reader is starting".
        publish_state()

        main_window.events.loaded += publish_coordinator_state

        # pywebview is embedded in native windows. Each window has an isolated
        # speech bridge while all of them share this process and local services.
        try:
            webview.start(
                gui="edgechromium",
                debug=False,
                private_mode=False,
                storage_path=str(storage_path),
                icon=icon,
            )
        finally:
            quick_service.close()
            try:
                coordinator_server.shutdown()
                coordinator_server.server_close()
            except Exception:
                pass
            if coordinator_state:
                state_path = _reader_host_state_path()
                try:
                    current = json.loads(state_path.read_text(encoding="utf-8"))
                    if current.get("token") == coordinator_state.get("token"):
                        state_path.unlink(missing_ok=True)
                except (OSError, ValueError, TypeError):
                    pass
    finally:
        for api in speech_apis:
            try:
                api.cancel()
            except Exception:
                pass
        if owns_host_mutex:
            _release_reader_host_mutex(host_mutex)


def _select_pythonnet_runtime() -> None:
    """Select .NET Framework before pywebview imports its WinForms backend.

    The bundled WebView2 WinForms interop references the legacy
    System.Windows.Forms.ContextMenu API, which is absent from newer CoreCLR
    WinForms assemblies. The .NET Framework implementation remains compatible.
    """
    if os.name != "nt":
        return

    import winreg

    release = 0
    for access in (winreg.KEY_READ | winreg.KEY_WOW64_64KEY, winreg.KEY_READ):
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full",
                0,
                access,
            ) as key:
                release = int(winreg.QueryValueEx(key, "Release")[0])
                break
        except (OSError, TypeError, ValueError):
            continue

    if release < 528040:
        raise RuntimeError(
            "此版本的独立阅读窗口需要 .NET Framework 4.8 或更新版本。"
            "请安装 .NET Framework 4.8+ 后重新启动；仅安装 .NET Desktop Runtime 不足以提供所需的兼容 WinForms 类型。"
        )

    # Choose this explicitly before the first `import clr`, so pywebview does
    # not initialize CoreCLR and bind its legacy WebView2 interop to the wrong
    # System.Windows.Forms assembly.
    os.environ["PYTHONNET_RUNTIME"] = "netfx"
    os.environ.pop("PYTHONNET_CORECLR_RUNTIME_CONFIG", None)
    base_launcher.log(f"[WINDOW] Python.NET runtime selected: netfx (.NET Framework Release {release})")


def main() -> int:
    global PORT_HTTP, PORT_OCR
    multiprocessing.freeze_support()
    # Capture append-only log byte offsets before bootstrap writes anything.
    # Both the full OCR server and the online-only compatibility service use
    # these to scope the current run's log to this launch only.
    try:
        base_launcher._capture_runtime_log_run_offsets()
    except Exception as exc:
        base_launcher.log(f"[运行日志] 捕获日志起点失败：{type(exc).__name__}: {exc}")
    base_launcher.bootstrap_runtime_stdio()
    base_launcher.install_process_tree_cleanup_job()

    if os.name == "nt" and os.environ.get("MIKE_OCR_VERBOSE_BOOTSTRAP") != "1":
        try:
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass

    base = sys._MEIPASS if getattr(sys, "frozen", False) else str(_application_root())
    single_root = Path(base) / base_launcher.SINGLE_DIR_NAME
    if not single_root.is_dir() or not (single_root / MAIN_HTML).is_file():
        base_launcher.log(f"[FATAL] main UI files missing under {single_root}")
        return 1

    if '--quick-ocr' in sys.argv:
        try:
            index = sys.argv.index('--quick-ocr')
            slot, path = int(sys.argv[index + 1]), sys.argv[index + 2]
            if quick_ocr.forward_request(slot, path):
                return 0
            quick_ocr.INITIAL_REQUESTS.append((slot, path))
            sys.argv = sys.argv[:index] + sys.argv[index + 3:]
        except (ValueError, IndexError, OSError, RuntimeError) as exc:
            _show_reader_notice('右键OCR启动失败：' + str(exc))
            return 3

    documents = []
    for raw_path in _requested_documents(sys.argv[1:]):
        path = os.path.realpath(os.path.expanduser(str(raw_path).strip().strip('"')))
        if Path(path).suffix.lower() not in _OPEN_DOCUMENT_EXTENSIONS or not os.path.isfile(path):
            base_launcher.log(f"[OPEN] unsupported or missing document: {path}")
            return 3
        documents.append(path)

    if not _acquire_single_instance():
        if quick_ocr.INITIAL_REQUESTS:
            for _ in range(30):
                try:
                    if all(quick_ocr.forward_request(slot, path) for slot, path in quick_ocr.INITIAL_REQUESTS):
                        return 0
                except RuntimeError as exc:
                    _show_reader_notice(str(exc))
                    return 4
                time.sleep(0.5)
            _show_reader_notice('右键OCR未能连接主程序，请彻底退出旧版后再试。')
            return 4
        base_launcher.log(
            f"[SINGLE-INSTANCE] opening {len(documents) or 'a blank'} additional reader window(s)"
        )
        if _handoff_to_existing_reader(documents):
            return 0
        # The previous holder may be shutting down right now: its coordinator
        # state file is already gone while the mutex lingers until process
        # exit. Wait briefly for the mutex to be released, then start as the
        # primary instance instead of showing an error dialog.
        base_launcher.log("[SINGLE-INSTANCE] handoff failed; retrying primary acquisition")
        retry_deadline = time.monotonic() + 20.0
        acquired = False
        while time.monotonic() < retry_deadline:
            if _acquire_single_instance():
                acquired = True
                break
            time.sleep(0.5)
        if not acquired:
            _show_reader_notice("无法确认阅读器窗口状态，请稍后重新打开。")
            return 4

    # Reserve the native window host before touching shared service ports. A
    # later launch must hand off to this process instead of restarting services
    # underneath already-open windows.
    reader_host_mutex = None
    if os.environ.get("MIKE_OCR_NO_WINDOW") != "1":
        try:
            host_acquired, reader_host_mutex = _acquire_reader_host_mutex()
        except Exception as exc:
            base_launcher.log(f"[WINDOW] could not reserve reader host: {exc}")
            _show_reader_notice("无法确认阅读器窗口状态，请稍后重新打开。")
            return 4
        if not host_acquired:
            base_launcher.log("[WINDOW] an existing native window host owns the reader")
            return 0 if _handoff_to_existing_reader(documents) else 4

    for path in documents:
        try:
            base_launcher.queue_external_document(path)
        except (OSError, ValueError, TypeError) as exc:
            base_launcher.log(f"[OPEN] could not queue document: {exc}")
            _release_reader_host_mutex(reader_host_mutex)
            return 3

    base_launcher.kill_port(PORT_OCR)
    # Bind the reader endpoint before starting worker processes. If the
    # preferred port is excluded by Windows, the shared launcher atomically
    # binds an OS-assigned loopback port and persists that origin for WebView.
    http_bound = threading.Event()
    http_result = {}

    def on_http_bound(port, error):
        http_result.update(port=port, error=error)
        http_bound.set()

    http_thread = threading.Thread(
        target=base_launcher.start_http_server,
        kwargs={"on_bound": on_http_bound},
        daemon=True,
    )
    http_thread.start()
    if not http_bound.wait(8) or not http_result.get("port"):
        detail = http_result.get("error") or "本地网页服务未能在 8 秒内绑定端口"
        base_launcher.log(f"[FATAL] main HTTP bind failed: {detail}")
        _show_reader_notice(f"本地网页服务启动失败。\n\n详情：{detail}\n\n日志：{base_launcher.LOG_FILE}")
        _release_reader_host_mutex(reader_host_mutex)
        return 2
    PORT_HTTP = int(http_result["port"])
    base_launcher.PORT_HTTP = PORT_HTTP
    # PLO is an optional sidecar. A source-only reader remains fully usable if
    # its module directory is not distributed with this copy.
    plo_available = base_launcher.optional_service_available("plocr", base_launcher._source_base_dir())
    if plo_available:
        for service_name, service_target in (("PLO UI", base_launcher.start_ui_gateway), ("PLO worker", base_launcher.start_plocr)):
            threading.Thread(target=service_target, name="mike-" + service_name.lower().replace(" ", "-"), daemon=True).start()
    # Open the reader as soon as its lightweight HTTP page is available. The
    # optional Paddle sidecar can take tens of seconds to import models; warm
    # it in the background so online OCR and document reading are usable first.
    runtime_started = _start_external_runtime()
    if runtime_started:
        def monitor_external_runtime():
            try:
                if not _wait_for_external_runtime_ready():
                    _start_online_only_ocr_service()
            except Exception as exc:
                base_launcher.log(f"[OCR-RUNTIME] background warmup failed: {exc}")
                _stop_runtime()
                _start_online_only_ocr_service()

        threading.Thread(target=monitor_external_runtime, daemon=True).start()
    else:
        _start_online_only_ocr_service()

    url = (
        f"http://127.0.0.1:{PORT_HTTP}/"
        f"{base_launcher.quote(MAIN_HTML)}?safe=1&desktop=1&t={int(time.time())}"
        f"{'&no_local_ocr=1' if not runtime_started else ''}"
    )
    http_ready, http_status, http_detail = base_launcher.wait_for_http(url, timeout=8)
    base_launcher.log(
        f"[READY] main={http_ready}/{http_status} "
        f"ocr=warming batch={'starting' if plo_available else 'disabled'} runtime={_runtime_status()}"
    )
    if not http_ready:
        base_launcher.log(f"[FATAL] main HTTP failed: {http_detail}")
        _release_reader_host_mutex(reader_host_mutex)
        return 2

    # Probe the optional OCR sidecar without holding up the visible window.
    def monitor_auxiliary_services():
        ocr_ready, ocr_status, ocr_detail = base_launcher.wait_for_http(
            f"http://127.0.0.1:{PORT_OCR}/", timeout=35
        )
        base_launcher.log(
            f"[READY] auxiliary ocr={ocr_ready}/{ocr_status} "
            f"batch={'starting' if plo_available else 'disabled'} runtime={_runtime_status()}"
        )
        if not ocr_ready:
            base_launcher.log(f"[WARN] external OCR HTTP failed: {ocr_detail}")

    threading.Thread(target=monitor_auxiliary_services, daemon=True).start()

    try:
        if os.environ.get("MIKE_OCR_NO_WINDOW") == "1":
            base_launcher.log("[WINDOW] skipped for headless runtime verification")
            while True:
                time.sleep(1)
        else:
            base_launcher.log("[WINDOW] opening embedded WebView2 reader window")
            _open_reader_window(url, host_mutex=reader_host_mutex)
            base_launcher.log("[SHUTDOWN] reader window closed")
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        base_launcher.log(f"[WINDOW] embedded reader failed: {exc}")
        base_launcher.log(traceback.format_exc())
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                "阅读器独立窗口无法启动。请确认 Microsoft Edge WebView2 Runtime 已安装；"
                "还需要 .NET Framework 4.8 或更新版本。\n\n"
                f"详细信息：{exc}",
                "米壳OCR古籍智能整理系统",
                0x10,
            )
        except Exception:
            pass
    _stop_runtime()
    os._exit(0)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        base_launcher.log(f"[FATAL] external-app launcher failed: {exc}")
        base_launcher.log(traceback.format_exc())
        raise
