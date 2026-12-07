# -*- coding: utf-8 -*-
import os
import json
import mimetypes
import multiprocessing
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
import re
from pathlib import Path
import http.server
import socketserver
import socket
import tempfile
import urllib.request
import urllib.error
from urllib.parse import parse_qs, quote, unquote, urlsplit

# A frozen portable runtime must not import arbitrary per-user Python packages.
# This is set before the launcher adds any bundled runtime paths and keeps
# machine-specific user-site contents out of both normal startup and workers.
os.environ.setdefault('PYTHONNOUSERSITE', '1')
# Frozen builds can use different PaddlePaddle versions depending on the package.
# Configure graph compatibility later from the actual bundled Paddle version.

def _valid_http_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def _http_port_config_path():
    configured = os.environ.get('MIKE_OCR_HTTP_PORT_CONFIG', '').strip()
    if configured:
        return Path(os.path.expandvars(configured)).expanduser()
    local_app_data = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
    return Path(local_app_data) / 'MikeOCR' / 'http-port.json'


def _load_preferred_http_port():
    configured = _valid_http_port(os.environ.get('MIKE_OCR_HTTP_PORT'))
    if configured:
        return configured
    try:
        saved = json.loads(_http_port_config_path().read_text(encoding='utf-8'))
        port = _valid_http_port(saved.get('port') if isinstance(saved, dict) else None)
        if port:
            return port
    except (OSError, ValueError, TypeError):
        pass
    return 18080


PORT_HTTP = _load_preferred_http_port()
PORT_UI = int(os.environ.get('MIKE_UI_PORT', '6790'))
PORT_PLO = int(os.environ.get('MIKE_PLO_OCR_PORT', '6793'))
PORT_OCR = int(os.environ.get('MIKE_OCR_PORT', '8082'))
ACCOUNT_BASE_INTEGRATION_DEFAULT = 'https://auth.mikeshuang.xyz/cloud-auth'


def _save_active_http_port(port):
    """Keep the loopback origin stable across launches and WebView storage."""
    global PORT_HTTP
    PORT_HTTP = int(port)
    os.environ['MIKE_OCR_HTTP_PORT'] = str(PORT_HTTP)
    try:
        path = _http_port_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.json.tmp')
        temporary.write_text(json.dumps({'port': PORT_HTTP}), encoding='utf-8')
        os.replace(str(temporary), str(path))
    except OSError as exc:
        log(f'[HTTP] could not persist selected port: {exc}')


def _bind_http_server(server_class, handler, preferred_port=None, on_bound=None):
    """Bind a preferred loopback port, then atomically fall back to an OS port."""
    preferred_port = _valid_http_port(preferred_port) or PORT_HTTP
    first_error = None
    try:
        server = server_class(('127.0.0.1', preferred_port), handler)
        selected_port = int(server.server_address[1])
        _save_active_http_port(selected_port)
        log(f'[HTTP] bound preferred port {selected_port}')
    except OSError as exc:
        first_error = exc
        log(f'[HTTP] preferred port {preferred_port} unavailable: {exc}; requesting an OS-assigned port')
        try:
            server = server_class(('127.0.0.1', 0), handler)
            selected_port = int(server.server_address[1])
            _save_active_http_port(selected_port)
            log(f'[HTTP] using OS-assigned port {selected_port}')
        except OSError as fallback_error:
            log(f'[HTTP] OS-assigned port bind failed: {fallback_error}')
            raise RuntimeError(
                f'HTTP bind failed on preferred port {preferred_port} ({first_error}) '
                f'and on an OS-assigned port ({fallback_error})'
            ) from fallback_error
    if callable(on_bound):
        on_bound(selected_port, None)
    return server


def configure_account_service_base():
    """未显式配置时使用已联通的账号服务入口，保留环境变量覆盖。"""
    configured = os.environ.get('MIKE_OCR_ACCOUNT_BASE', '').strip()
    if not configured:
        configured = ACCOUNT_BASE_INTEGRATION_DEFAULT
        os.environ['MIKE_OCR_ACCOUNT_BASE'] = configured
    return configured


def _capture_runtime_log_run_offsets():
    """Mark append-only log positions before this desktop run starts writing."""
    configured_project = os.environ.get('MIKE_OCR_PROJECT_DIR', '').strip()
    if configured_project:
        project_root = Path(configured_project).expanduser()
    elif getattr(sys, 'frozen', False):
        project_root = Path(sys.executable).resolve().parent
    else:
        project_root = Path(__file__).resolve().parents[1]
    external_log = os.environ.get('MIKE_OCR_EXTERNAL_RUNTIME_LOG', '').strip()
    if not external_log:
        external_log = str(Path(tempfile.gettempdir()) / 'mike_ocr_external_runtime.log')
    candidates = [
        Path(tempfile.gettempdir()) / 'mike_ocr.log',
        Path(tempfile.gettempdir()) / 'mike_ocr_runtime.log',
        Path(external_log),
        project_root / 'batch_ocr' / 'logs' / 'ocr_8082.log',
        project_root / 'batch_ocr' / 'logs' / 'http_18080.log',
        project_root / 'batch_ocr' / 'logs' / 'plocr_6793.log',
        project_root / 'batch_ocr' / 'logs' / 'plocr_server_runtime.log',
    ]
    offsets = {}
    for path in candidates:
        try:
            resolved = path.resolve(strict=False)
            offsets[os.path.normcase(str(resolved))] = path.stat().st_size if path.is_file() else 0
        except OSError:
            continue
    os.environ['MIKE_OCR_RUN_LOG_OFFSETS'] = json.dumps(offsets, ensure_ascii=False)
    os.environ['MIKE_OCR_RUN_STARTED_AT'] = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime())
MINIMAL_MODE = os.environ.get('MIKE_OCR_MINIMAL', '').strip() == '1'
NO_LOCAL_OCR = os.environ.get('MIKE_OCR_NO_LOCAL', '').strip() == '1'
SINGLE_DIR_NAME = 'guji_ocr'
MAIN_HTML = 'reader/米壳OCR古籍智能整理系统.html'
LOG_FILE = os.path.join(tempfile.gettempdir(), 'mike_ocr.log')
RUNTIME_STDIO_FILE = os.path.join(tempfile.gettempdir(), 'mike_ocr_runtime.log')
_RUNTIME_STDIO = None
_PROCESS_JOB_HANDLE = None
_EXTERNAL_DOCUMENT_LOCK = threading.RLock()
_EXTERNAL_DOCUMENT_QUEUE = []
_EXTERNAL_DOCUMENT_PATHS = {}
_READER_SESSION_LOCK = threading.RLock()
_READER_SESSIONS = set()
_READER_SESSION_STARTED = threading.Event()
_READER_SESSIONS_EMPTY = threading.Event()
_READER_SESSIONS_EMPTY.set()
_EXTERNAL_DOCUMENT_EXTENSIONS = {
    '.pdf', '.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff', '.webp'
}


def queue_external_document(raw_path):
    """Queue one supported local document for the reader page to open."""
    document, path = register_external_document(raw_path)
    with _EXTERNAL_DOCUMENT_LOCK:
        while len(_EXTERNAL_DOCUMENT_QUEUE) >= 16:
            old = _EXTERNAL_DOCUMENT_QUEUE.pop(0)
            _EXTERNAL_DOCUMENT_PATHS.pop(old['token'], None)
        _EXTERNAL_DOCUMENT_QUEUE.append(document)
    return document


def register_external_document(raw_path):
    """Register a one-use document ticket without exposing it to other pages."""
    path = os.path.realpath(os.path.expanduser(os.fspath(raw_path).strip().strip('"')))
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in _EXTERNAL_DOCUMENT_EXTENSIONS or not os.path.isfile(path):
        raise ValueError('只支持存在的 PDF 或图片文件')
    token = os.urandom(24).hex()
    document = {
        'token': token,
        'fileName': os.path.basename(path),
        'mimeType': mimetypes.guess_type(path)[0] or (
            'application/pdf' if suffix == '.pdf' else 'application/octet-stream'
        ),
    }
    with _EXTERNAL_DOCUMENT_LOCK:
        _EXTERNAL_DOCUMENT_PATHS[token] = path
    return document, path


def _pop_external_document():
    with _EXTERNAL_DOCUMENT_LOCK:
        if not _EXTERNAL_DOCUMENT_QUEUE:
            return None
        return _EXTERNAL_DOCUMENT_QUEUE.pop(0)


def _get_external_document_path(token):
    with _EXTERNAL_DOCUMENT_LOCK:
        return _EXTERNAL_DOCUMENT_PATHS.get(token)


def _drop_external_document(token):
    with _EXTERNAL_DOCUMENT_LOCK:
        _EXTERNAL_DOCUMENT_PATHS.pop(token, None)


def _mike_config_export_directory():
    override = os.environ.get('MIKE_OCR_EXPORT_DIR', '').strip()
    if override:
        target = Path(os.path.expandvars(override)).expanduser()
    elif os.name == 'nt':
        try:
            import winreg
            key_path = r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _ = winreg.QueryValueEx(key, '{374DE290-123F-4565-9164-39C4925E467B}')
            target = Path(os.path.expandvars(str(value))).expanduser()
        except Exception:
            target = Path.home() / 'Downloads'
    else:
        target = Path.home() / 'Downloads'
    target.mkdir(parents=True, exist_ok=True)
    return target.resolve()


_MIKE_CONFIG_EXPORT_MAX_BYTES = 16 * 1024 * 1024


def _mike_save_config_export(payload):
    if not isinstance(payload, dict):
        raise ValueError('导出内容格式无效')
    content = payload.get('content')
    if not isinstance(content, str) or not content:
        raise ValueError('配置内容为空')
    if len(content.encode('utf-8')) > _MIKE_CONFIG_EXPORT_MAX_BYTES:
        raise ValueError('配置文件超过16MB，已取消导出')
    filename = Path(str(payload.get('fileName') or '米壳OCR_config.dat')).name
    filename = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', '_', filename).strip().rstrip('. ')
    if not filename:
        filename = '米壳OCR_config.dat'
    if not filename.lower().endswith('.dat'):
        filename += '.dat'
    stem = Path(filename).stem[:120].rstrip('. ') or '米壳OCR_config'
    if stem.upper() in {'CON', 'PRN', 'AUX', 'NUL'} or re.fullmatch(r'(?:COM|LPT)[1-9]', stem.upper()):
        stem = '_' + stem
    filename = stem + '.dat'

    directory = _mike_config_export_directory()
    target = None
    for counter in range(10000):
        candidate = directory / (filename if counter == 0 else f'{stem}_{counter}.dat')
        try:
            with candidate.open('xb'):
                pass
            target = candidate
            break
        except FileExistsError:
            continue
    if target is None:
        raise RuntimeError('下载文件夹中同名配置文件过多，请先整理后重试')
    temporary = directory / f'.{target.name}.{os.urandom(8).hex()}.tmp'
    committed = False
    try:
        temporary.write_text(content, encoding='utf-8')
        os.replace(temporary, target)
        committed = True
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        if not committed:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
    return {
        'saved': True,
        'fileName': target.name,
        'path': str(target),
        'folder': str(directory),
    }


_MIKE_EXPORT_FILE_MAX_BYTES = 128 * 1024 * 1024
_MIKE_EXPORT_FILE_EXTENSIONS = {'.txt', '.md', '.html', '.json', '.docx'}


def _mike_safe_export_filename(raw_name):
    filename = Path(str(raw_name or '')).name
    filename = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', '_', filename).strip().rstrip('. ')
    suffix = Path(filename).suffix.lower()
    if suffix not in _MIKE_EXPORT_FILE_EXTENSIONS:
        raise ValueError('只支持 TXT、MD、HTML、JSON、DOCX 导出')
    stem = Path(filename).stem[:160].strip().rstrip('. ') or 'OCR结果'
    if stem.upper() in {'CON', 'PRN', 'AUX', 'NUL'} or re.fullmatch(r'(?:COM|LPT)[1-9]', stem.upper()):
        stem = '_' + stem
    return stem + suffix


def _mike_save_export_stream(source, content_length, raw_name):
    content_length = int(content_length)
    if content_length <= 0:
        raise ValueError('导出内容为空')
    if content_length > _MIKE_EXPORT_FILE_MAX_BYTES:
        raise ValueError('单个导出文件不能超过128MB')
    filename = _mike_safe_export_filename(raw_name)
    directory = _mike_config_export_directory()
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    reserved_target = None
    for index in range(10000):
        candidate_name = filename if index == 0 else f'{stem} ({index}){suffix}'
        candidate = directory / candidate_name
        try:
            with candidate.open('xb'):
                pass
            reserved_target = candidate
            break
        except FileExistsError:
            continue
    if reserved_target is None:
        raise RuntimeError('下载文件夹中同名文件过多，请先整理后重试')

    temporary = directory / f'.{reserved_target.name}.{os.urandom(8).hex()}.tmp'
    committed = False
    try:
        remaining = content_length
        with temporary.open('xb') as output:
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise OSError('导出数据未完整接收')
                output.write(chunk)
                remaining -= len(chunk)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, reserved_target)
        committed = True
        return {
            'saved': True,
            'fileName': reserved_target.name,
            'path': str(reserved_target),
            'folder': str(directory),
            'sizeBytes': content_length,
        }
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        if not committed:
            try:
                reserved_target.unlink(missing_ok=True)
            except OSError:
                pass


def _mike_open_config_export_directory():
    directory = _mike_config_export_directory()
    if os.name == 'nt':
        os.startfile(str(directory))
    else:
        webbrowser.open(directory.as_uri())
    return directory


def register_reader_session(session_id):
    if not isinstance(session_id, str) or not (16 <= len(session_id) <= 128):
        raise ValueError('invalid reader session id')
    if not all(character.isalnum() or character in '-_' for character in session_id):
        raise ValueError('invalid reader session id')
    with _READER_SESSION_LOCK:
        _READER_SESSIONS.add(session_id)
        _READER_SESSION_STARTED.set()
        _READER_SESSIONS_EMPTY.clear()
        return len(_READER_SESSIONS)


def close_reader_session(session_id):
    if not isinstance(session_id, str):
        raise ValueError('invalid reader session id')
    with _READER_SESSION_LOCK:
        _READER_SESSIONS.discard(session_id)
        remaining = len(_READER_SESSIONS)
        if remaining == 0:
            _READER_SESSIONS_EMPTY.set()
        return remaining


def wait_for_reader_sessions_to_close(first_session_timeout=45.0, close_grace_seconds=3.0):
    """Wait for every reader page to send its pagehide notification."""
    if not _READER_SESSION_STARTED.wait(max(0.0, float(first_session_timeout))):
        return False
    while True:
        _READER_SESSIONS_EMPTY.wait()
        deadline = time.monotonic() + max(0.0, float(close_grace_seconds))
        while time.monotonic() < deadline:
            if not _READER_SESSIONS_EMPTY.wait(timeout=min(0.25, deadline - time.monotonic())):
                break
        with _READER_SESSION_LOCK:
            if not _READER_SESSIONS:
                return True


def bootstrap_runtime_stdio():
    """Give windowed PyInstaller builds valid stdout/stderr streams.

    BaseHTTPRequestHandler and Werkzeug write access/error logs to stderr while
    building a response.  In a console=False executable those streams are None,
    which otherwise closes the HTTP connection without sending any bytes.
    """
    global _RUNTIME_STDIO
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        _RUNTIME_STDIO = open(
            RUNTIME_STDIO_FILE, 'a', encoding='utf-8', errors='backslashreplace',
            buffering=1,
        )
    except Exception:
        _RUNTIME_STDIO = open(os.devnull, 'w', encoding='utf-8')
    if sys.stdout is None:
        sys.stdout = _RUNTIME_STDIO
    if sys.stderr is None:
        sys.stderr = _RUNTIME_STDIO


bootstrap_runtime_stdio()


def log(msg):
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
    except Exception:
        pass
    if os.environ.get('MIKE_OCR_VERBOSE_BOOTSTRAP') == '1':
        try:
            print(msg, flush=True)
        except Exception:
            pass


def configure_frozen_paddle_graph_compatibility():
    """Select native vs Paddle 3.0 model graphs from the bundled Paddle version."""
    if not getattr(sys, 'frozen', False):
        return
    if os.environ.get('PPOCR_V6_PADDLE30_COMPAT', '').strip():
        return
    version = ''
    try:
        from importlib.metadata import version as distribution_version
        for distribution in ('paddlepaddle-gpu', 'paddlepaddle'):
            try:
                version = distribution_version(distribution)
                if version:
                    break
            except Exception:
                continue
    except Exception:
        pass
    if version.startswith('3.0.'):
        os.environ['PPOCR_V6_PADDLE30_COMPAT'] = '1'
        log(f'[MODEL] Paddle {version}: using paddle30-compatible model cache')
    else:
        os.environ.pop('PPOCR_V6_PADDLE30_COMPAT', None)
        log(f'[MODEL] Paddle {version or "unknown"}: using native model cache')


def _source_base_dir():
    """Frozen builds use _MEIPASS; source runs live one level below the project root."""
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def add_runtime_paths(base):
    """Expose project, single OCR, PLO packages and optional local virtualenvs."""
    single_dir = os.path.join(base, SINGLE_DIR_NAME)
    batch_dir = os.path.join(base, 'batch_ocr')
    candidates = [
        base,
        single_dir,
        batch_dir,
        os.path.join(base, '.venv', 'Lib', 'site-packages'),
        os.path.join(batch_dir, '.venv', 'Lib', 'site-packages'),
        os.path.join(base, '.venv-plocr', 'Lib', 'site-packages'),
    ]
    for path in candidates:
        if os.path.isdir(path) and path not in sys.path:
            sys.path.insert(0, path)
    return batch_dir



def optional_module_capabilities(base=None):
    """Return availability of optional reader features without importing them."""
    base = base or _source_base_dir()
    eval_dir = os.path.join(base, 'ocr_eval')
    batch_dir = os.path.join(base, 'batch_ocr')
    eval_ready = (
        os.path.isfile(os.path.join(eval_dir, 'reader-ocr-eval.js'))
        and os.path.isfile(os.path.join(eval_dir, 'reader-ocr-eval.css'))
    )
    batch_ready = (
        os.path.isfile(os.path.join(batch_dir, 'worker', 'server.py'))
        and os.path.isfile(os.path.join(batch_dir, 'paddleocr_ui', 'server.py'))
    )
    return {'ocrEval': bool(eval_ready), 'plocr': bool(eval_ready and batch_ready)}


def optional_service_available(service, base=None):
    """Check the files needed by a background optional service."""
    return service in ('ui', 'worker', 'plocr') and optional_module_capabilities(base)['plocr']


def configure_packaged_model_root(base):
    """Use adjacent models when supplied, otherwise fall back to embedded models."""
    if os.environ.get('PPOCR_V6_MODEL_DIR') or os.environ.get('MIKE_OCR_MODEL_PACKAGES_DIR'):
        return
    required = (
        'PP-OCRv6_medium_det_infer', 'PP-OCRv6_medium_rec_infer',
        'PP-OCRv6_small_det_infer', 'PP-OCRv6_small_rec_infer',
    )

    def complete(root):
        return all(os.path.isfile(os.path.join(root, name, 'inference.yml')) for name in required)

    adjacent = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), 'model_packages', 'PP-OCRv6')
    embedded_packages = os.path.join(base, 'model_packages')
    embedded = os.path.join(embedded_packages, 'PP-OCRv6')
    if complete(adjacent):
        os.environ['MIKE_OCR_MODEL_PACKAGES_DIR'] = os.path.dirname(adjacent)
        log(f'[MODEL] using adjacent PP-OCRv6: {adjacent}')
    elif complete(embedded):
        os.environ['MIKE_OCR_MODEL_PACKAGES_DIR'] = embedded_packages
        log(f'[MODEL] using embedded PP-OCRv6: {embedded}')


def _hidden_process_options():
    """Run Windows process probes without a flashing console window."""
    if os.name != 'nt':
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        'creationflags': int(getattr(subprocess, 'CREATE_NO_WINDOW', 0)),
        'startupinfo': startupinfo,
    }


def kill_port(port):
    # Most launches have no stale server to clean up. Avoid starting netstat
    # (and its shell) for an unused port; on some Windows systems that call can
    # block for several seconds. If something is listening, retain the existing
    # process-identity check before terminating anything.
    try:
        with socket.create_connection(('127.0.0.1', int(port)), timeout=0.2):
            pass
    except OSError:
        return

    def process_command_line(pid):
        """Read a Windows process command line with Win10 and Win7 fallbacks."""
        try:
            cmd = subprocess.check_output(
                ['powershell', '-NoProfile', '-Command',
                 f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                text=True, timeout=5, stderr=subprocess.DEVNULL,
                **_hidden_process_options()
            ).strip()
            if cmd:
                return cmd.lower()
        except Exception:
            pass
        # Windows 7 commonly ships PowerShell 2, which has no Get-CimInstance.
        # WMIC is available on standard Win7 installations and is also supported
        # by the existing source-mode service manager.  Failure remains fail-safe:
        # we simply refuse to kill an unidentified process.
        try:
            raw = subprocess.check_output(
                ['wmic', 'process', 'where', f'processid={pid}', 'get', 'CommandLine', '/value'],
                timeout=5, stderr=subprocess.DEVNULL,
                **_hidden_process_options()
            )
            text = raw.decode('mbcs' if os.name == 'nt' else 'utf-8', errors='replace')
            for line in text.splitlines():
                if line.lower().startswith('commandline='):
                    return line.split('=', 1)[1].strip().lower()
        except Exception:
            pass
        return ''

    def is_own_process(pid):
        cmd = process_command_line(pid)
        base_file = sys.executable if getattr(sys, 'frozen', False) else __file__
        base = os.path.dirname(os.path.abspath(base_file)).lower()
        markers = [
            base, 'mike_ocr_launcher', 'guji_ocr', 'ocr_server.py', 'batch_ocr',
            'plocr_server.py', '米壳ocr古籍整理与测评系统'
        ]
        return bool(cmd and any(m.lower() in cmd for m in markers))

    try:
        out = subprocess.check_output(
            f'netstat -ano | findstr :{port}', shell=True, timeout=5,
            **_hidden_process_options()
        ).decode()
        for line in out.splitlines():
            if 'LISTENING' in line:
                pid = line.strip().split()[-1]
                if not is_own_process(pid):
                    log(f'[PORT] {port} 被非本软件进程 PID {pid} 占用，已跳过，不强杀')
                    continue
                log(f'[PORT] 清理本软件旧进程 PID {pid}')
                subprocess.run(
                    f'taskkill /F /PID {pid} 2>nul', shell=True, timeout=3,
                    **_hidden_process_options()
                )
                time.sleep(0.3)
    except Exception:
        pass


def start_http_server(on_bound=None):
    try:
        base = _source_base_dir()
        single_dir = os.path.join(base, SINGLE_DIR_NAME)
        log(f'[HTTP] root: {single_dir}')

        class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=single_dir, **kwargs)

            def translate_path(self, path):
                """Serve the root-level OCR evaluation module alongside guji_ocr."""
                route = unquote(urlsplit(path).path)
                prefix = '/ocr_eval/'
                if route.startswith(prefix):
                    module_root = (Path(single_dir).parent / 'ocr_eval').resolve()
                    relative = route[len(prefix):]
                    candidate = (module_root / relative).resolve()
                    if candidate == module_root or module_root in candidate.parents:
                        return str(candidate)
                    return str(module_root / '__invalid_path__')
                return super().translate_path(path)


            def _send_json(self, status, payload):
                body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def _redirect(self, location):
                self.send_response(302)
                self.send_header('Location', location)
                self.send_header('Content-Length', '0')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.close_connection = True

            def _handle_vl_char_align(self):
                """VL spotting 行级条目 → 逐字框细化（本地 paddle 优先，缺则远程 rec）。

                请求: {"image": dataURL|base64, "items": [{text, location}, ...], "token": "..."}
                响应: {"results": [字级/行级条目]}；功能不可用时 results 为 null。
                与 guji_ocr/services/server.py 的同名端点保持一致；本处理器才是
                18802 主页面的实际服务端（services/server.py 仅服务其他模式）。
                """
                try:
                    try:
                        import guji_ocr.services.char_align as _char_align_mod
                        from guji_ocr.services.char_align import enrich_spotting_items
                    except ImportError:
                        import char_align as _char_align_mod
                        from char_align import enrich_spotting_items
                    # 注入运行日志通道：源码模式 print 不进 mike_ocr.log，
                    # char_align 的逐行诊断必须走 launcher 的 log()。
                    try:
                        _char_align_mod._STATE['log_fn'] = log
                    except Exception:
                        pass
                    length = int(self.headers.get('Content-Length', '0') or 0)
                    if length <= 0 or length > 96 * 1024 * 1024:
                        raise ValueError('invalid request size')
                    payload = json.loads(self.rfile.read(length).decode('utf-8'))
                    image_data = str(payload.get('image') or '')
                    items = payload.get('items') or []
                    token = str(payload.get('token') or '')
                    if not image_data or not isinstance(items, list):
                        raise ValueError('image and items required')
                    import base64
                    raw = base64.b64decode(
                        image_data.split(',', 1)[1] if ',' in image_data else image_data
                    )
                    refined = enrich_spotting_items(raw, items, token=token)
                    try:
                        n_char = sum(1 for it in (refined or [])
                                     if (it.get('location') or {}).get('source') == 'paddle_vl_char')
                        log(f"[vl-char-align] 输入 {len(items)} 行 → 字级 {n_char} "
                            f"+ 行级回退 {len(refined or []) - n_char}")
                    except Exception:
                        pass
                    self._send_json(200, {'results': refined})
                except Exception as exc:
                    log(f'[vl-char-align] 逐字细化失败，保持行级坐标: {type(exc).__name__}: {exc}')
                    try:
                        self._send_json(200, {'results': None, 'error': f'{type(exc).__name__}: {exc}'})
                    except Exception:
                        pass

            def do_GET(self):
                route = urlsplit(self.path).path

                if route == '/api/optional-modules.js':
                    capabilities = optional_module_capabilities(base)
                    script = (
                        'window.__mikeOptionalModules = '
                        + json.dumps(capabilities, ensure_ascii=True)
                        + ';'
                    )
                    if not capabilities['ocrEval']:
                        script += (
                            "['ocrEvalShow','ocrEvalHide','ocrEvalCancel','ocrEvalSaveState',"
                            "'ocrEvalScheduleRenderAll','ocrEvalRenderCards','ocrEvalResetSummarySort',"
                            "'ocrEvalRenderSummary','ocrEvalRefreshDiffCache','plocrShow','plocrHide']"
                            ".forEach(function(n){if(typeof window[n]!=='function')window[n]=function(){};});"
                            "if(typeof window.ocrEvalComputeErrors!=='function')window.ocrEvalComputeErrors=function(){return [];};"
                        )
                    body = script.encode('ascii')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/javascript; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(body)
                    self.close_connection = True
                    return

                # The shared page references these optional assets unconditionally.
                # If evaluation is omitted, return empty successful responses to
                # keep a normal-reader startup quiet in Chromium.
                if route.startswith('/ocr_eval/') and not optional_module_capabilities(base)['ocrEval']:
                    self.send_response(200)
                    content_type = 'text/css; charset=utf-8' if route.lower().endswith('.css') else 'application/javascript; charset=utf-8'
                    self.send_header('Content-Type', content_type)
                    self.send_header('Content-Length', '0')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.close_connection = True
                    return

                if route == '/api/feedback/mine':
                    try:
                        from guji_ocr.services.desktop_feedback import fetch_feedback_history, read_local_auth_identity
                        identity = read_local_auth_identity(PORT_UI)
                        result, status = fetch_feedback_history(identity=identity)
                        self._send_json(status, result)
                    except Exception as exc:
                        log(f'[FEEDBACK] history unavailable: {type(exc).__name__}: {exc}')
                        self._send_json(200, {'ok': True, 'rows': [], 'available': False})
                    return

                if route == '/api/feedback/meta':
                    try:
                        from guji_ocr.services.desktop_feedback import feedback_meta, read_local_auth_identity
                        identity = read_local_auth_identity(PORT_UI)
                        self._send_json(200, feedback_meta('guji_ocr', identity=identity))
                    except Exception as exc:
                        log(f'[FEEDBACK] metadata unavailable: {type(exc).__name__}: {exc}')
                        self._send_json(200, feedback_meta('guji_ocr'))
                    return

                # 18080 静态服务只负责阅读器入口；登录表单由 6790 Flask 网关承载。
                if route == '/login':
                    try:
                        from guji_ocr.services.cloud_auth_webview import login_page_url
                        location = login_page_url(urlsplit(self.path).query)
                    except Exception:
                        location = f'http://127.0.0.1:{PORT_UI}/login'
                    self._redirect(location)
                    return

                # 桌面阅读器主页面可直接打开，账号状态由页面异步显示。
                if route == '/' + quote(MAIN_HTML):
                    reader_url = f'http://127.0.0.1:{PORT_HTTP}{self.path}'
                    try:
                        from guji_ocr.services.cloud_auth_webview import select_reader_entry_url
                        selected_url = select_reader_entry_url(reader_url)
                    except Exception as exc:
                        log(f'[AUTH] 18080 入口检查异常，继续打开阅读器：{type(exc).__name__}')
                        selected_url = reader_url
                    if selected_url != reader_url:
                        self._redirect(selected_url)
                        return

                if route == '/__mike/desktop-prefs':
                    # Reader page → shell bridge for the 关闭后最小化至托盘 option.
                    # WebView 的 pywebview API 未必在页面脚本前注入，改用同源 HTTP。
                    try:
                        from guji_ocr.services.windows_speech import load_close_to_tray
                        self._send_json(200, {'desktop': True, 'closeToTray': load_close_to_tray()})
                    except Exception as exc:
                        self._send_json(500, {'desktop': True, 'error': type(exc).__name__})
                    return

                if route == '/__mike/next-document':
                    document = _pop_external_document()
                    if document is None:
                        self.send_response(204)
                        self.send_header('Content-Length', '0')
                        self.send_header('Connection', 'close')
                        self.end_headers()
                        self.close_connection = True
                        return
                    self._send_json(200, document)
                    return

                prefix = '/__mike/open-document/'
                if route.startswith(prefix):
                    token = route[len(prefix):]
                    if not token or '/' in token:
                        self._send_json(404, {'error': 'document ticket not found'})
                        return
                    path = _get_external_document_path(token)
                    if not path or not os.path.isfile(path):
                        _drop_external_document(token)
                        self._send_json(404, {'error': 'document is unavailable'})
                        return
                    response_started = False
                    try:
                        size = os.path.getsize(path)
                        content_type = mimetypes.guess_type(path)[0] or 'application/octet-stream'
                        self.send_response(200)
                        self.send_header('Content-Type', content_type)
                        self.send_header('Content-Length', str(size))
                        self.send_header('Cache-Control', 'no-store')
                        self.send_header('Connection', 'close')
                        self.end_headers()
                        response_started = True
                        with open(path, 'rb') as source:
                            shutil.copyfileobj(source, self.wfile, length=1024 * 1024)
                    except OSError:
                        if not response_started:
                            self._send_json(404, {'error': 'document could not be read'})
                    finally:
                        _drop_external_document(token)
                    self.close_connection = True
                    return

                super().do_GET()

            def do_POST(self):
                route = urlsplit(self.path).path
                if route == '/api/frontend-log':
                    # 前端诊断信标：写入运行日志（[front] 行），用于定位 OCR 流程分支。
                    try:
                        length = int(self.headers.get('Content-Length', '0') or 0)
                        raw = self.rfile.read(length) if 0 < length <= 65536 else b''
                        msg = json.loads(raw.decode('utf-8') or '{}')
                        log('[front] ' + str(msg.get('m') or '')[:500])
                    except Exception as exc:
                        log('[front] 日志接收失败: ' + type(exc).__name__)
                    self._send_json(200, {'ok': True})
                    return
                if route == '/api/vl-char-align':
                    self._handle_vl_char_align()
                    return
                if route == '/api/feedback':
                    origin = self.headers.get('Origin', '')
                    allowed_origins = {
                        f'http://127.0.0.1:{PORT_HTTP}',
                        f'http://localhost:{PORT_HTTP}',
                    }
                    if origin and origin not in allowed_origins:
                        self._send_json(403, {'ok': False, 'error': '请求来源无效'})
                        return
                    if self.headers.get_content_type() != 'application/json':
                        self._send_json(415, {'ok': False, 'error': '请使用 JSON 格式提交'})
                        return
                    try:
                        length = int(self.headers.get('Content-Length', '0'))
                        if length <= 0 or length > 65536:
                            raise ValueError('反馈请求大小无效')
                        payload = json.loads(self.rfile.read(length).decode('utf-8'))
                        from guji_ocr.services.desktop_feedback import read_local_auth_identity, submit_feedback
                        result, status = submit_feedback(
                            payload,
                            module='guji_ocr',
                            identity=read_local_auth_identity(PORT_UI),
                        )
                        self._send_json(status, result)
                    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
                        self._send_json(400, {'ok': False, 'error': str(exc)[:200]})
                    except Exception as exc:
                        log(f'[FEEDBACK] submit failed: {type(exc).__name__}: {exc}')
                        self._send_json(502, {'ok': False, 'error': '反馈服务暂时不可用，请稍后重试'})
                    return
                allowed_routes = {
                    '/__mike/open-document',
                    '/__mike/register-document',
                    '/__mike/reader-session',
                    '/__mike/reader-closed',
                    '/__mike/export-config',
                    '/__mike/export-file',
                    '/__mike/open-config-folder',
                    '/__mike/open-export-folder',
                    '/__mike/desktop-prefs',
                }
                if route not in allowed_routes:
                    super().do_POST()
                    return
                origin = self.headers.get('Origin', '')
                allowed_origins = {
                    f'http://127.0.0.1:{PORT_HTTP}',
                    f'http://localhost:{PORT_HTTP}',
                }
                if route in {'/__mike/reader-session', '/__mike/reader-closed'}:
                    allowed_origins.update({'http://127.0.0.1:6790', 'http://localhost:6790'})
                if origin and origin not in allowed_origins:
                    self._send_json(403, {'error': 'origin not allowed'})
                    return
                if route == '/__mike/export-file':
                    if self.headers.get_content_type() not in {'application/octet-stream', 'text/plain'}:
                        self._send_json(415, {'error': 'application/octet-stream required'})
                        return
                    try:
                        length = int(self.headers.get('Content-Length', '0'))
                        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                        raw_name = query.get('name', [''])[0]
                        self._send_json(200, _mike_save_export_stream(self.rfile, length, raw_name))
                    except (OSError, ValueError, TypeError) as exc:
                        self._send_json(400, {'error': str(exc)[:200]})
                    return
                content_type = self.headers.get_content_type()
                lifecycle_route = route in {'/__mike/reader-session', '/__mike/reader-closed'}
                if content_type != 'application/json' and not (lifecycle_route and content_type == 'text/plain'):
                    self._send_json(415, {'error': 'application/json required'})
                    return
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    max_length = _MIKE_CONFIG_EXPORT_MAX_BYTES + 16384 if route == '/__mike/export-config' else 16384
                    if length <= 0 or length > max_length:
                        raise ValueError('invalid request size')
                    payload = json.loads(self.rfile.read(length).decode('utf-8'))
                    if not isinstance(payload, dict):
                        raise ValueError('JSON object required')
                    if route == '/__mike/export-config':
                        self._send_json(200, _mike_save_config_export(payload))
                    elif route == '/__mike/desktop-prefs':
                        from guji_ocr.services.windows_speech import save_close_to_tray
                        if 'closeToTray' not in payload:
                            raise ValueError('closeToTray required')
                        value = save_close_to_tray(bool(payload.get('closeToTray')))
                        self._send_json(200, {'ok': True, 'closeToTray': value})
                    elif route in {'/__mike/open-config-folder', '/__mike/open-export-folder'}:
                        directory = _mike_open_config_export_directory()
                        self._send_json(200, {'opened': True, 'folder': str(directory)})
                    elif route == '/__mike/open-document':
                        raw_path = payload.get('path')
                        if not isinstance(raw_path, str) or not raw_path.strip():
                            raise ValueError('path required')
                        queue_external_document(raw_path)
                        self._send_json(202, {'accepted': True})
                    elif route == '/__mike/register-document':
                        raw_path = payload.get('path')
                        if not isinstance(raw_path, str) or not raw_path.strip():
                            raise ValueError('path required')
                        document, _ = register_external_document(raw_path)
                        self._send_json(201, document)
                    else:
                        session_id = payload.get('id')
                        if route == '/__mike/reader-session':
                            count = register_reader_session(session_id)
                            self._send_json(200, {'registered': True, 'active': count})
                        else:
                            count = close_reader_session(session_id)
                            self._send_json(200, {'closed': True, 'active': count})
                except (OSError, ValueError, TypeError, RuntimeError, json.JSONDecodeError) as exc:
                    self._send_json(400, {'error': str(exc)[:160]})
                    return

            def handle(self):
                try:
                    super().handle()
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    # The embedded browser may cancel an obsolete page/resource request
                    # during reload. This is a normal client disconnect, not an app error.
                    self.close_connection = True

            def copyfile(self, source, outputfile):
                try:
                    super().copyfile(source, outputfile)
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    # WebView 切页会主动取消尚未写完的静态资源响应。
                    self.close_connection = True

            def finish(self):
                try:
                    super().finish()
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
                    self.close_connection = True

            def log_message(self, fmt, *args):
                log('[HTTP] ' + (fmt % args))

            def end_headers(self):
                self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
                self.send_header('Pragma', 'no-cache')
                self.send_header('Expires', '0')
                super().end_headers()

        class NoCacheServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

            def handle_error(self, request, client_address):
                # Chromium/WebView routinely cancels obsolete page or resource
                # requests while navigating.  WinError 10053/10054 is an
                # expected client disconnect, not an application failure.
                exc = sys.exc_info()[1]
                if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                    return
                if isinstance(exc, OSError) and getattr(exc, 'winerror', None) in (10053, 10054):
                    return
                super().handle_error(request, client_address)

        server = _bind_http_server(NoCacheServer, NoCacheHandler, PORT_HTTP, on_bound)
        try:
            log(f'[HTTP] OK port={PORT_HTTP}')
            server.serve_forever()
        finally:
            server.server_close()
    except Exception as e:
        if callable(on_bound):
            on_bound(None, e)
        log(f'[HTTP] ERR: {e}')


def start_ocr():
    try:
        base = _source_base_dir()
        add_runtime_paths(base)
        from guji_ocr.services import ocr_server as ocr

        ocr.begin_runtime_log_session()
        server_cls = getattr(ocr, 'ThreadingOCRServer', socketserver.TCPServer)
        server_cls.allow_reuse_address = True
        with server_cls(('127.0.0.1', PORT_OCR), ocr.OCRServer) as server:
            log(f'[OCR] OK port={PORT_OCR}')
            server.serve_forever()
    except Exception as e:
        log(f'[OCR] ERR: {e}')
        import traceback
        log(traceback.format_exc())



def start_ui_gateway():
    base = _source_base_dir()
    if not optional_service_available('ui', base):
        return
    try:
        import runpy
        add_runtime_paths(base)
        configure_account_service_base()
        os.environ.setdefault('MIKE_PLO_OCR_URL', f'http://127.0.0.1:{PORT_PLO}')
        from paddleocr_ui import server as ui_server
        log(f'[UI] OK port={PORT_UI}, worker={os.environ.get("MIKE_PLO_OCR_URL")}')
        ui_server.run_server(host='127.0.0.1', port=PORT_UI, open_browser=False)
    except Exception as e:
        log(f'[UI] ERR: {e}')
        import traceback
        log(traceback.format_exc())

def start_plocr():
    base = _source_base_dir()
    if not optional_service_available('worker', base):
        return
    try:
        import runpy
        base = _source_base_dir()
        os.environ['MIKE_PLO_EMBEDDED'] = '1'
        os.environ['MIKE_PLO_OCR_PORT'] = str(PORT_PLO)
        batch_dir = add_runtime_paths(base)
        server_path = os.path.join(batch_dir, 'worker', 'server.py')
        log(f'[PLO] CWD: {batch_dir}')
        runpy.run_path(server_path, run_name='__main__')
    except Exception as e:
        log(f'[PLO] ERR: {e}')
        import traceback
        log(traceback.format_exc())

def _windows_local_appdata():
    configured = os.environ.get('LOCALAPPDATA')
    if configured:
        return configured
    return os.path.join(os.path.expanduser('~'), 'AppData', 'Local')


def install_process_tree_cleanup_job():
    """Put this runtime and all descendants in a kill-on-close Windows job."""
    global _PROCESS_JOB_HANDLE
    if os.name != 'nt' or _PROCESS_JOB_HANDLE:
        return bool(_PROCESS_JOB_HANDLE)
    try:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ('ReadOperationCount', ctypes.c_ulonglong),
                ('WriteOperationCount', ctypes.c_ulonglong),
                ('OtherOperationCount', ctypes.c_ulonglong),
                ('ReadTransferCount', ctypes.c_ulonglong),
                ('WriteTransferCount', ctypes.c_ulonglong),
                ('OtherTransferCount', ctypes.c_ulonglong),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ('PerProcessUserTimeLimit', ctypes.c_longlong),
                ('PerJobUserTimeLimit', ctypes.c_longlong),
                ('LimitFlags', wintypes.DWORD),
                ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t),
                ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t),
                ('PriorityClass', wintypes.DWORD),
                ('SchedulingClass', wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ('BasicLimitInformation', JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ('IoInfo', IO_COUNTERS),
                ('ProcessMemoryLimit', ctypes.c_size_t),
                ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t),
                ('PeakJobMemoryUsed', ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
        _PROCESS_JOB_HANDLE = job
        log('[PROCESS] kill-on-close job installed')
        return True
    except Exception as exc:
        log(f'[PROCESS] failed to install cleanup job: {exc}')
        return False


def get_mikeocr_window_handles():
    """Return visible top-level handles belonging to MikeOCR app windows."""
    if os.name != 'nt':
        return set()
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        title_markers = ('米壳OCR古籍智能整理系统', '米壳OCR古籍整理与测评系统', '米壳OCR古籍整理系统', '米壳OCR智能阅读器')
        handles = set()

        @enum_proc_type
        def callback(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buffer, len(buffer))
                    if any(marker in buffer.value for marker in title_markers):
                        handles.add(int(hwnd))
            return True

        user32.EnumWindows(callback, 0)
        return handles
    except Exception as exc:
        log(f'[BROWSER] window enumeration failed: {exc}')
        return set()


def wait_for_new_mikeocr_windows(previous_handles, timeout=12.0):
    deadline = time.monotonic() + max(0.0, float(timeout))
    previous = set(previous_handles or ())
    while time.monotonic() < deadline:
        new_handles = get_mikeocr_window_handles() - previous
        if new_handles:
            return new_handles
        time.sleep(0.2)
    return set()


def wait_until_windows_closed(handles, grace_seconds=1.5):
    """Block until all tracked UI windows are gone for a short stable period."""
    if os.name != 'nt' or not handles:
        return False
    import ctypes
    user32 = ctypes.windll.user32
    gone_since = None
    while True:
        alive = any(user32.IsWindow(int(hwnd)) and user32.IsWindowVisible(int(hwnd)) for hwnd in handles)
        if alive:
            gone_since = None
        elif gone_since is None:
            gone_since = time.monotonic()
        elif time.monotonic() - gone_since >= grace_seconds:
            return True
        time.sleep(0.3)


def _browser_executables():
    """Yield installed Chromium browsers in deterministic priority order."""
    candidates = []
    for command in ('msedge.exe', 'chrome.exe', 'msedge', 'google-chrome', 'chromium'):
        resolved = shutil.which(command)
        if resolved:
            candidates.append(resolved)

    home_drive = os.path.splitdrive(os.path.expanduser('~'))[0] or 'C:'
    local_appdata = _windows_local_appdata()
    program_files = os.environ.get('PROGRAMFILES') or os.path.join(home_drive + os.sep, 'Program Files')
    program_files_x86 = os.environ.get('PROGRAMFILES(X86)') or os.path.join(home_drive + os.sep, 'Program Files (x86)')
    candidates.extend([
        os.path.join(program_files_x86, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        os.path.join(program_files, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        os.path.join(local_appdata, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        os.path.join(program_files, 'Google', 'Chrome', 'Application', 'chrome.exe'),
        os.path.join(program_files_x86, 'Google', 'Chrome', 'Application', 'chrome.exe'),
        os.path.join(local_appdata, 'Google', 'Chrome', 'Application', 'chrome.exe'),
    ])

    if os.name == 'nt':
        try:
            import winreg
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for executable in ('msedge.exe', 'chrome.exe'):
                    key_path = rf'Software\Microsoft\Windows\CurrentVersion\App Paths\{executable}'
                    try:
                        with winreg.OpenKey(root, key_path) as key:
                            value, _ = winreg.QueryValueEx(key, None)
                            if value:
                                candidates.append(value)
                    except OSError:
                        pass
        except Exception:
            pass

    seen = set()
    for candidate in candidates:
        if not candidate:
            continue
        normalized = os.path.normcase(os.path.abspath(candidate))
        if normalized in seen or not os.path.isfile(candidate):
            continue
        seen.add(normalized)
        yield candidate


def _chromium_window_map():
    """Visible Chromium windows as ``{hwnd: title}`` (app windows and tabs)."""
    if os.name != 'nt':
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found = {}

        @enum_proc_type
        def callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                class_name = ctypes.create_unicode_buffer(256)
                if not user32.GetClassNameW(hwnd, class_name, 256):
                    return True
                if not class_name.value.startswith('Chrome_WidgetWin'):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buffer, len(buffer))
                found[int(hwnd)] = buffer.value
            except Exception:
                pass
            return True

        user32.EnumWindows(callback, 0)
        return found
    except Exception:
        return {}


def _close_unrendered_app_windows(before_handles):
    """Close app windows that only display the page address instead of the UI.

    Edge/Chrome ``--app=`` windows sometimes fetch the page yet never render it;
    the window then keeps the raw (percent-encoded) address as its title and
    stays blank. Leaving it open is what makes a launch look "opened but empty".
    """
    if os.name != 'nt':
        return 0
    marker = quote(MAIN_HTML)[:12].lower()
    if not marker:
        return 0
    import ctypes

    user32 = ctypes.windll.user32
    previous = set(before_handles or ())
    closed = 0
    for hwnd, title in _chromium_window_map().items():
        if hwnd in previous:
            continue
        if marker in title.lower():
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            closed += 1
    if closed:
        log(f'[BROWSER] closed {closed} unrendered app window(s)')
    return closed


def _browser_command(browser, url, app_mode=True):
    """Build a browser command without invoking the default-browser shell."""
    command = [
        browser,
        '--no-first-run',
        '--disable-session-crashed-bubble',
        '--start-maximized',
    ]
    if app_mode:
        # ``--new-window`` together with ``--app`` confuses Chromium's app-window
        # launch (the window can stay blank), and ``--app`` already implies a new
        # window, so it is only used for the normal-window fallback.
        command.append(f'--app={url}')
    else:
        command.extend(['--new-window', url])
    # An explicit profile is supported for deployments that require full
    # isolation, but the default keeps the user's existing local login/config.
    profile_dir = os.environ.get('MIKE_OCR_BROWSER_PROFILE_DIR', '').strip()
    if profile_dir:
        os.makedirs(profile_dir, exist_ok=True)
        command.insert(1, f'--user-data-dir={profile_dir}')
    return command


def _maximize_mikeocr_windows(timeout=12.0):
    """Maximize visible MikeOCR Chromium app windows through Win32.

    Chromium may ignore ``--start-maximized`` when Edge/Chrome hands the launch
    request to an already-running browser process.  Enumerating top-level windows
    after launch makes maximization deterministic for source and packaged modes.
    """
    if os.name != 'nt':
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        sw_maximize = 3
        title_markers = ('米壳OCR古籍智能整理系统', '米壳OCR古籍整理与测评系统', '米壳OCR古籍整理系统', '米壳OCR智能阅读器')

        def is_browser_window(hwnd):
            """Only Chromium windows count.

            Explorer folder windows are also titled with the project folder name,
            so matching the title alone reports a browser window that was never
            opened and hides a failed launch.
            """
            class_name = ctypes.create_unicode_buffer(256)
            if not user32.GetClassNameW(hwnd, class_name, 256):
                return False
            return class_name.value.startswith('Chrome_WidgetWin')

        def maximize_once():
            matched = []

            @enum_proc_type
            def callback(hwnd, _lparam):
                try:
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    if not is_browser_window(hwnd):
                        return True
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length <= 0:
                        return True
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buffer, len(buffer))
                    title = buffer.value
                    if any(marker in title for marker in title_markers):
                        user32.ShowWindow(hwnd, sw_maximize)
                        matched.append(int(hwnd))
                except Exception:
                    pass
                return True

            user32.EnumWindows(callback, 0)
            return matched

        deadline = time.monotonic() + max(0.0, float(timeout))
        settle_seconds = 2.0
        seen = set()
        last_new_at = None
        while True:
            now = time.monotonic()
            handles = maximize_once()
            new_handles = set(handles) - seen
            if new_handles:
                seen.update(new_handles)
                last_new_at = now
            if seen and last_new_at is not None and now - last_new_at >= settle_seconds:
                log(f'[BROWSER] maximized MikeOCR window(s): {len(seen)}')
                return set(seen)
            if now >= deadline:
                if seen:
                    log(f'[BROWSER] maximized MikeOCR window(s): {len(seen)}')
                    return set(seen)
                log('[BROWSER] maximize timeout: MikeOCR window not found')
                return set()
            time.sleep(0.15)
    except Exception as exc:
        log(f'[BROWSER] Win32 maximize failed: {exc}')
        return set()


def _normalize_loopback_url(url):
    """Keep a local app URL unambiguous by giving it an explicit port.

    Chromium canonicalises ``http://127.0.0.1:/path`` (empty port) to port 80.
    Another local service listening there (file search, IIS, a dev server)
    then answers with its own — often blank — page, which looks like the app
    failed to open. Re-add the app port instead of trusting the caller.
    """
    if not url:
        return url
    try:
        from urllib.parse import urlsplit, urlunsplit
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.scheme not in ('http', 'https'):
        return url
    if (parts.hostname or '').lower() not in ('127.0.0.1', 'localhost', '::1'):
        return url
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        return url
    netloc = f'{parts.hostname}:{PORT_HTTP}'
    fixed = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    log(f'[BROWSER] url had no port, normalized: {fixed}')
    return fixed


def _open_with_system_browser(url):
    """Open the page with the OS default browser (the path that always works)."""
    try:
        if os.name == 'nt':
            os.startfile(url)  # noqa: S606 - opening the app page is the intent
            return True
        return bool(webbrowser.open_new(url))
    except Exception as exc:
        log(f'[BROWSER] system browser open failed: {exc}')
        return False


def _open_chromium_app_window(url):
    """Chromium app-window launch, used only when no system browser handled it."""
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    before = set(_chromium_window_map())
    for browser in _browser_executables():
        try:
            subprocess.Popen(
                _browser_command(browser, url),
                close_fds=True,
                creationflags=creationflags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            log(f'[BROWSER] isolated app window: {browser} url={url}')
            handles = _maximize_mikeocr_windows(timeout=5.0) - before
            if handles:
                return handles
            # App mode can fetch the page yet stay blank: drop that dead window
            # and retry as a normal browser window.
            _close_unrendered_app_windows(before)
            subprocess.Popen(
                _browser_command(browser, url, app_mode=False),
                close_fds=True,
                creationflags=creationflags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            log('[BROWSER] app window did not render; opened a normal browser window instead')
            handles = _maximize_mikeocr_windows(timeout=10.0) - before
            if handles:
                return handles
        except Exception as exc:
            log(f'[BROWSER] failed {browser}: {exc}')
    return set()


_BROWSER_OPENED = False


def browser_opened_ok():
    """True once the app page was handed to a browser during this run."""
    return _BROWSER_OPENED


def open_browser(url):
    """Open the main UI and return the app-window handles observed during launch.

    The system default browser comes first: it is fast, it is what users expect,
    and on machines where Chromium's ``--app=`` window renders blank it is the
    only path that shows the UI. Once that open succeeds no additional browser
    is launched, so no extra blank or Edge window appears. Chromium app windows
    remain the fallback for environments without a usable default browser.
    """
    global _BROWSER_OPENED
    url = _normalize_loopback_url(url)
    if _open_with_system_browser(url):
        _BROWSER_OPENED = True
        log(f'[BROWSER] opened with system default browser url={url}')
        # A default browser normally adds the page as a tab to a window that
        # already exists, so requiring a brand-new window would misfire and
        # launch a second browser. Match by window title only.
        handles = _maximize_mikeocr_windows(timeout=15.0)
        if not handles:
            log('[BROWSER] app window not identified; page is open in the default browser')
        return handles

    handles = _open_chromium_app_window(url)
    if handles:
        _BROWSER_OPENED = True
        return handles

    try:
        opened = bool(webbrowser.open_new(url))
        _BROWSER_OPENED = _BROWSER_OPENED or opened
        handles = set()
        if opened:
            handles = _maximize_mikeocr_windows()
        log('[BROWSER] browser-specific launch unavailable; used open_new fallback')
        return handles
    except Exception as exc:
        log(f'[BROWSER] fallback failed: {exc}')
        return set()


def run_local_runtime_self_test():
    """Validate the packaged Paddle runtime against an external model directory."""
    try:
        log('[SELFTEST] begin')
        base = _source_base_dir()
        add_runtime_paths(base)
        configure_frozen_paddle_graph_compatibility()
        configure_packaged_model_root(base)
        log(f'[SELFTEST] runtime paths added base={base}')
        import paddle  # noqa: F401
        log(f'[SELFTEST] paddle imported version={getattr(paddle, "__version__", "?")}')
        try:
            from batch_ocr.ocr_master.engines.ppocr_v6_engine import get_ppocr_v6_runtime_info
            runtime_info = get_ppocr_v6_runtime_info()
            log(
                '[SELFTEST] local OCR device='
                f'{runtime_info.get("resolved_device")} '
                f'requested={runtime_info.get("requested_device")} '
                f'cuda_compiled={runtime_info.get("compiled_with_cuda")} '
                f'gpu={runtime_info.get("gpu_name") or "-"}'
            )
        except Exception as exc:
            log(f'[SELFTEST] local OCR device probe failed: {exc}')
        import paddleocr  # noqa: F401
        log(f'[SELFTEST] paddleocr imported version={getattr(paddleocr, "__version__", "?")}')
        import paddlex  # noqa: F401
        log(f'[SELFTEST] paddlex imported version={getattr(paddlex, "__version__", "?")}')
        from batch_ocr.ocr_master.engines.ppocr_v6_engine import _load_ocr
        log('[SELFTEST] engine imported; constructing fast OCR')
        _load_ocr('fast')
        log('[SELFTEST] packaged local Paddle runtime OK')
        return 0
    except Exception as exc:
        log(f'[SELFTEST] packaged local Paddle runtime failed: {exc}')
        import traceback
        log(traceback.format_exc())
        return 1


def wait_for_http(url, timeout=30.0, accepted_statuses=(200,)):
    """Wait for a complete HTTP response, not merely an accepting TCP socket."""
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            request = urllib.request.Request(url, headers={'User-Agent': 'MiKeOCR-StartupCheck/1.0'})
            with urllib.request.urlopen(request, timeout=2.0) as response:
                status = int(getattr(response, 'status', response.getcode()))
                body = response.read(256)
                if status in accepted_statuses and body:
                    return True, status, body
                last_error = RuntimeError(f'HTTP {status}, body={len(body)}')
        except urllib.error.HTTPError as exc:
            last_error = exc
        except Exception as exc:
            last_error = exc
        time.sleep(0.25)
    return False, None, last_error


def wait_for_port(host, port, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.25)
    return False


if __name__ == '__main__':
    # PyInstaller's spawned Paddle workers re-enter this executable on Windows.
    # Handle the multiprocessing child command line before the main launcher
    # starts HTTP services or opens a browser window.
    multiprocessing.freeze_support()

    if '--local-runtime-self-test' in sys.argv:
        raise SystemExit(run_local_runtime_self_test())

    install_process_tree_cleanup_job()

    _capture_runtime_log_run_offsets()

    try:
        import ctypes
        ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)
    except Exception:
        pass

    log('=== START ===')

    # 启动前自检
    base = _source_base_dir()
    add_runtime_paths(base)
    configure_frozen_paddle_graph_compatibility()
    configure_packaged_model_root(base)
    checks = []
    # 检查单项 OCR 主程序
    checks.append(('guji_ocr目录', os.path.isdir(os.path.join(base, SINGLE_DIR_NAME))))
    checks.append(('主HTML', os.path.isfile(os.path.join(base, SINGLE_DIR_NAME, MAIN_HTML))))
    checks.append(('单项OCR后端', os.path.isfile(os.path.join(base, SINGLE_DIR_NAME, 'services', 'ocr_server.py'))))
    if not MINIMAL_MODE:
        # 检查 PLO 后端
        checks.append(('PLO后端', os.path.isfile(os.path.join(base, 'batch_ocr', 'worker', 'server.py'))))
        # 检查静态资源
        checks.append(('静态资源', os.path.isdir(os.path.join(base, 'batch_ocr', 'paddleocr_ui', 'static'))))
    # 检查不依赖 Tcl/Tk（通过检查 tkinter 导入是否失败来验证不必要）
    try:
        import tkinter
        checks.append(('Tcl/Tk检查', True))
    except ImportError:
        checks.append(('Tcl/Tk检查(无Tcl/Tk，符合预期)', True))
    # 检查关键依赖
    for mod in ['flask', 'PIL', 'fitz', 'requests']:
        try:
            __import__(mod)
            checks.append((f'依赖:{mod}', True))
        except ImportError:
            checks.append((f'依赖:{mod}', False))
    failed = [name for name, ok in checks if not ok]
    if failed:
        log(f'[FATAL] 缺少: {", ".join(failed)}')
        # 弹窗提示
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, f'启动失败，缺少关键文件/依赖:\n{chr(10).join(failed)}', '米壳OCR古籍智能整理系统', 0x10)
        except: pass
        os._exit(1)
    log(f'[CHECK] 所有 {len(checks)} 项检查通过')

    kill_port(PORT_OCR)
    if not MINIMAL_MODE:
        kill_port(PORT_UI)
    time.sleep(0.3)
    log('Ports cleared')

    http_bound = threading.Event()
    http_result = {}

    def on_http_bound(port, error):
        http_result.update(port=port, error=error)
        http_bound.set()

    http_thread = threading.Thread(
        target=start_http_server, kwargs={'on_bound': on_http_bound}, daemon=True
    )
    http_thread.start()
    if not http_bound.wait(8) or not http_result.get('port'):
        detail = http_result.get('error') or '本地网页服务未能在 8 秒内绑定端口'
        message = f'''启动失败：本地网页服务无法绑定端口。

详情：{detail}

日志：{LOG_FILE}
{RUNTIME_STDIO_FILE}'''
        log('[FATAL] ' + message.replace(chr(10), ' | '))
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, '米壳OCR古籍智能整理系统启动失败', 0x10)
        except Exception:
            pass
        os._exit(2)
    PORT_HTTP = int(http_result['port'])
    os.environ['MIKE_OCR_HTTP_PORT'] = str(PORT_HTTP)

    ocr_thread = threading.Thread(target=start_ocr, daemon=True)
    ocr_thread.start()
    if not MINIMAL_MODE:
        # Batch OCR and its account UI are intentionally not started here.
        log('[PLO] excluded from this build')
    log('Threads started')

    html_name = quote(MAIN_HTML)
    edition_query = '&no_local_ocr=1' if NO_LOCAL_OCR else ''
    url = f'http://127.0.0.1:{PORT_HTTP}/{html_name}?safe=1&desktop=1&t={int(time.time())}{edition_query}'
    http_ready, http_status, http_detail = wait_for_http(url, timeout=8)
    log(f'[READY] main={http_ready}/{http_status}')

    if not http_ready:
        message = f'''启动失败：本地网页服务未能返回首页。

地址：{url}
详情：{http_detail}

日志：{LOG_FILE}
{RUNTIME_STDIO_FILE}'''
        log('[FATAL] ' + message.replace(chr(10), ' | '))
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, '米壳OCR古籍智能整理系统启动失败', 0x10)
        except Exception:
            pass
        os._exit(2)
    def log_secondary_service_readiness(name, service_url):
        ready, status, detail = wait_for_http(service_url, timeout=35)
        if ready:
            log(f'[READY] {name}={status}')
        else:
            log(f'[WARN] {name} HTTP check failed: {detail}')

    # The reader only depends on HTTP. Let OCR and batch services finish their
    # startup checks in the background so model loading does not delay the UI.
    threading.Thread(
        target=log_secondary_service_readiness,
        args=('ocr', f'http://127.0.0.1:{PORT_OCR}/'),
        daemon=True,
    ).start()
    if not MINIMAL_MODE:
        threading.Thread(
            target=log_secondary_service_readiness,
            args=('batch', f'http://127.0.0.1:{PORT_UI}/'),
            daemon=True,
        ).start()

    browser_opened = os.environ.get('MIKE_OCR_NO_BROWSER') != '1'
    if browser_opened:
        open_browser(url)
        log(f'Browser opened: {url}')
    else:
        log(f'[BROWSER] skipped by MIKE_OCR_NO_BROWSER=1: {url}')

    try:
        if browser_opened:
            if wait_for_reader_sessions_to_close(first_session_timeout=45.0):
                log('[SHUTDOWN] all reader sessions closed; exiting runtime and child-process job')
            else:
                # A browser tab may not own its top-level window, so keep the
                # services available if the page never registered its lifecycle.
                log('[WARN] no reader session registered; runtime remains available')
                while True:
                    time.sleep(1)
        else:
            while True:
                time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        log('[SHUTDOWN] interrupted; exiting runtime')
    except Exception as exc:
        log(f'[SHUTDOWN] monitor failed: {exc}')
    # Flask/PLO may create non-daemon helper threads. A normal fall-through can
    # therefore keep the frozen EXE alive after its window is gone. Exiting the
    # runtime explicitly also closes the kill-on-close job, which terminates all
    # OCR workers and service descendants in the same operation.
    os._exit(0)
