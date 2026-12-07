# -*- coding: utf-8 -*-
import base64
import http.server
import json
import mimetypes
import os
import re
import secrets
import socket
import signal
import subprocess
import socketserver
import sys
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit
from pathlib import Path

try:
    from .remote_proxy import MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, RemoteProxyError, open_upstream_request
except ImportError:
    from remote_proxy import MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, RemoteProxyError, open_upstream_request

PORT = int(os.environ.get('MIKE_OCR_HTTP_PORT', '18080'))
STATIC_ROOT = Path(__file__).resolve().parents[1]

_EXTERNAL_DOCUMENT_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff', '.webp'}
_EXTERNAL_DOCUMENT_LOCK = threading.RLock()
_EXTERNAL_DOCUMENT_QUEUE = []
_EXTERNAL_DOCUMENT_PATHS = {}
_READER_SESSION_LOCK = threading.RLock()
_READER_SESSIONS = set()
_READER_CLOSED_SESSIONS = {}
_READER_SHUTDOWN_TIMER = None
_READER_SHUTDOWN_DELAY_SECONDS = 2.0


def _hidden_process_options():
    """Keep Windows process probes from opening transient console windows."""
    if os.name != 'nt':
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        'creationflags': int(getattr(subprocess, 'CREATE_NO_WINDOW', 0)),
        'startupinfo': startupinfo,
    }


def _purge_closed_reader_sessions_locked(now=None):
    now = time.monotonic() if now is None else now
    expired = [session_id for session_id, expires_at in _READER_CLOSED_SESSIONS.items() if expires_at <= now]
    for session_id in expired:
        _READER_CLOSED_SESSIONS.pop(session_id, None)


def _stop_services_if_no_reader_pages():
    global _READER_SHUTDOWN_TIMER
    with _READER_SESSION_LOCK:
        _READER_SHUTDOWN_TIMER = None
        if _READER_SESSIONS:
            return

    manager = Path(__file__).resolve().parents[1] / 'service_manager.py'
    command = [sys.executable, str(manager), 'stop', '--quiet']
    options = {
        'cwd': str(Path(__file__).resolve().parents[2]),
        'stdin': subprocess.DEVNULL,
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
        'close_fds': True,
    }
    if os.name == 'nt':
        options['creationflags'] = int(getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        subprocess.Popen(command, **options)
    except OSError as exc:
        print(f'[生命周期] 最后一个阅读页面已关闭，但后台服务停止请求失败：{exc}', flush=True)


def _schedule_reader_shutdown():
    global _READER_SHUTDOWN_TIMER
    with _READER_SESSION_LOCK:
        if _READER_SESSIONS:
            return
        if _READER_SHUTDOWN_TIMER is not None:
            _READER_SHUTDOWN_TIMER.cancel()
        timer = threading.Timer(_READER_SHUTDOWN_DELAY_SECONDS, _stop_services_if_no_reader_pages)
        timer.daemon = True
        _READER_SHUTDOWN_TIMER = timer
        timer.start()


def _queue_external_document(raw_path):
    document = _register_external_document(raw_path)
    with _EXTERNAL_DOCUMENT_LOCK:
        while len(_EXTERNAL_DOCUMENT_QUEUE) >= 16:
            old = _EXTERNAL_DOCUMENT_QUEUE.pop(0)
            _EXTERNAL_DOCUMENT_PATHS.pop(old['token'], None)
        _EXTERNAL_DOCUMENT_QUEUE.append(document)
    return document


def _register_external_document(raw_path):
    """Register a one-use ticket for a specific reader window."""
    path = os.path.realpath(os.path.expanduser(os.fspath(raw_path).strip().strip('"')))
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in _EXTERNAL_DOCUMENT_EXTENSIONS or not os.path.isfile(path):
        raise ValueError('只支持存在的 PDF 或图片文件')
    token = secrets.token_urlsafe(24)
    document = {
        'token': token,
        'fileName': os.path.basename(path),
        'mimeType': mimetypes.guess_type(path)[0] or 'application/octet-stream',
    }
    with _EXTERNAL_DOCUMENT_LOCK:
        _EXTERNAL_DOCUMENT_PATHS[token] = path
    return document


def _pop_external_document():
    with _EXTERNAL_DOCUMENT_LOCK:
        return _EXTERNAL_DOCUMENT_QUEUE.pop(0) if _EXTERNAL_DOCUMENT_QUEUE else None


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
    temporary = directory / f'.{target.name}.{secrets.token_hex(8)}.tmp'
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

    temporary = directory / f'.{reserved_target.name}.{secrets.token_hex(8)}.tmp'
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
        opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.Popen([opener, str(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return directory

def _kill_old_process_on_port(port):
    """只清理本软件旧进程；未知进程占用端口时不再强杀。"""
    def _is_own_process(pid):
        try:
            cmd = subprocess.check_output(
                ['powershell', '-NoProfile', '-Command',
                 f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                text=True, timeout=5, stderr=subprocess.DEVNULL,
                **_hidden_process_options()
            ).strip().lower()
        except Exception:
            cmd = ''
        base = os.path.dirname(os.path.abspath(__file__)).lower()
        markers = [base, 'mike_ocr_launcher', '米壳ocr古籍整理与测评系统']
        return bool(cmd and any(m.lower() in cmd for m in markers))
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex(('127.0.0.1', port)) == 0:
                print(f"[端口冲突] 端口 {port} 已被占用，正在查找并终止旧进程...")
                try:
                    out = subprocess.check_output(
                        f'netstat -ano | findstr ":{port} " | findstr "LISTENING"',
                        shell=True, text=True, timeout=5,
                        **_hidden_process_options()
                    )
                    for line in out.strip().splitlines():
                        parts = line.strip().split()
                        pid = int(parts[-1])
                        if pid != os.getpid():
                            if not _is_own_process(pid):
                                print(f"[端口冲突] PID {pid} 不是本软件进程，已跳过，不强杀。")
                                continue
                            print(f"[端口冲突] 清理本软件旧进程 PID {pid}")
                            try:
                                os.kill(pid, signal.SIGTERM)
                            except OSError:
                                subprocess.call(['taskkill', '/PID', str(pid), '/F'],
                                               timeout=5, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL,
                                               **_hidden_process_options())
                            import time; time.sleep(0.5)
                except (subprocess.TimeoutExpired, subprocess.CalledProcessError, ValueError):
                    pass
    except OSError:
        pass

_kill_old_process_on_port(PORT)

class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_ROOT), **kwargs)

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _handle_vl_char_align(self):
        """VL spotting 行级条目 → 逐字框细化（本地 paddle 优先，缺则远程 rec）。

        请求: {"image": dataURL|base64, "items": [{text, location}, ...], "token": "..."}
        响应: {"results": [字级/行级条目]}；功能不可用时 results 为 null。
        """
        try:
            try:
                from .char_align import enrich_spotting_items
            except ImportError:
                from char_align import enrich_spotting_items
            length = int(self.headers.get('Content-Length', '0') or 0)
            if length <= 0 or length > 96 * 1024 * 1024:
                raise ValueError('invalid request size')
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
            image_data = str(payload.get('image') or '')
            items = payload.get('items') or []
            token = str(payload.get('token') or '')
            if not image_data or not isinstance(items, list):
                raise ValueError('image and items required')
            raw = base64.b64decode(
                image_data.split(',', 1)[1] if ',' in image_data else image_data
            )
            refined = enrich_spotting_items(raw, items, token=token)
            self._send_json(200, {'results': refined})
        except Exception as exc:
            print(f'[vl-char-align] 逐字细化失败，保持行级坐标: {type(exc).__name__}: {exc}', flush=True)
            try:
                self._send_json(200, {'results': None, 'error': f'{type(exc).__name__}: {exc}'})
            except Exception:
                pass

    def do_GET(self):
        route = urlsplit(self.path).path
        if route == '/api/feedback/mine':
            try:
                try:
                    from .desktop_feedback import fetch_feedback_history, read_local_auth_identity
                except ImportError:
                    from desktop_feedback import fetch_feedback_history, read_local_auth_identity
                identity = read_local_auth_identity(int(os.environ.get('MIKE_UI_PORT', '6790')))
                result, status = fetch_feedback_history(identity=identity)
                self._send_json(status, result)
            except Exception as exc:
                print(f'[意见反馈] 历史读取失败：{type(exc).__name__}: {exc}', flush=True)
                self._send_json(200, {'ok': True, 'rows': [], 'available': False})
            return
        if route == '/api/feedback/meta':
            try:
                try:
                    from .desktop_feedback import feedback_meta, read_local_auth_identity
                except ImportError:
                    from desktop_feedback import feedback_meta, read_local_auth_identity
                identity = read_local_auth_identity(int(os.environ.get('MIKE_UI_PORT', '6790')))
                self._send_json(200, feedback_meta('guji_ocr', identity=identity))
            except Exception as exc:
                print(f'[意见反馈] 元数据生成失败：{type(exc).__name__}: {exc}', flush=True)
                self._send_json(200, feedback_meta('guji_ocr'))
            return
        if route == '/api/remote-proxy':
            self._handle_remote_proxy()
            return
        if route == '/favicon.ico':
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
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
            token = unquote(route[len(prefix):])
            if not token or '/' in token or '\\' in token:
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
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except OSError:
                if not response_started:
                    self._send_json(404, {'error': 'document could not be read'})
            finally:
                _drop_external_document(token)
            self.close_connection = True
            return

        super().do_GET()

    def do_POST(self):
        global _READER_SHUTDOWN_TIMER
        route = urlsplit(self.path).path
        if route == '/api/feedback':
            origin = self.headers.get('Origin', '')
            allowed_origins = {f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}'}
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
                try:
                    from .desktop_feedback import read_local_auth_identity, submit_feedback
                except ImportError:
                    from desktop_feedback import read_local_auth_identity, submit_feedback
                result, status = submit_feedback(
                    payload,
                    module='guji_ocr',
                    identity=read_local_auth_identity(int(os.environ.get('MIKE_UI_PORT', '6790'))),
                )
                self._send_json(status, result)
            except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
                self._send_json(400, {'ok': False, 'error': str(exc)[:200]})
            except Exception as exc:
                print(f'[意见反馈] 提交失败：{type(exc).__name__}: {exc}', flush=True)
                self._send_json(502, {'ok': False, 'error': '反馈服务暂时不可用，请稍后重试'})
            return
        if route == '/api/remote-proxy':
            self._handle_remote_proxy()
            return
        if route == '/api/vl-char-align':
            self._handle_vl_char_align()
            return
        if route == '/api/frontend-log':
            try:
                length = int(self.headers.get('Content-Length', '0') or 0)
                raw = self.rfile.read(length) if length > 0 else b''
                msg = json.loads(raw.decode('utf-8') or '{}')
                text = str(msg.get('m') or '')[:500]
                print(f'[front] {text}', flush=True)
            except Exception as exc:
                print(f'[front] 日志接收失败: {exc}', flush=True)
            self._send_json(200, {'ok': True})
            return
        allowed_routes = {
            '/__mike/open-document', '/__mike/register-document',
            '/__mike/reader-session', '/__mike/reader-closed',
            '/__mike/export-config', '/__mike/export-file',
            '/__mike/open-config-folder', '/__mike/open-export-folder',
        }
        if route not in allowed_routes:
            self._send_json(404, {'error': 'route not found'})
            return
        origin = self.headers.get('Origin', '')
        allowed_origins = {f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}'}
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
                result = _mike_save_export_stream(self.rfile, length, raw_name)
                self._send_json(200, result)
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
                return
            if route in {'/__mike/open-config-folder', '/__mike/open-export-folder'}:
                directory = _mike_open_config_export_directory()
                self._send_json(200, {'opened': True, 'folder': str(directory)})
                return
            if route == '/__mike/open-document':
                raw_path = payload.get('path')
                if not isinstance(raw_path, str) or not raw_path.strip():
                    raise ValueError('path required')
                _queue_external_document(raw_path)
                self._send_json(202, {'accepted': True})
                return
            if route == '/__mike/register-document':
                raw_path = payload.get('path')
                if not isinstance(raw_path, str) or not raw_path.strip():
                    raise ValueError('path required')
                self._send_json(201, _register_external_document(raw_path))
                return

            session_id = payload.get('id')
            if not isinstance(session_id, str) or not (16 <= len(session_id) <= 128):
                raise ValueError('invalid reader session id')
            if not all(character.isalnum() or character in '-_' for character in session_id):
                raise ValueError('invalid reader session id')
            if route == '/__mike/reader-session':
                with _READER_SESSION_LOCK:
                    _purge_closed_reader_sessions_locked()
                    accepted = session_id not in _READER_CLOSED_SESSIONS
                    if accepted:
                        _READER_SESSIONS.add(session_id)
                    # A late registration for a page that already sent its
                    # close beacon must not cancel the pending shutdown.
                    if accepted and _READER_SHUTDOWN_TIMER is not None:
                        _READER_SHUTDOWN_TIMER.cancel()
                        _READER_SHUTDOWN_TIMER = None
                    active = len(_READER_SESSIONS)
                self._send_json(200, {'registered': accepted, 'active': active})
                return

            with _READER_SESSION_LOCK:
                now = time.monotonic()
                _purge_closed_reader_sessions_locked(now)
                _READER_SESSIONS.discard(session_id)
                # A close beacon can overtake the initial registration request
                # during a very fast close/refresh. Keep a short tombstone so
                # that late registration cannot leave a phantom reader session.
                _READER_CLOSED_SESSIONS[session_id] = now + 120.0
                active = len(_READER_SESSIONS)
            self._send_json(200, {'closed': True, 'active': active})
            if active == 0:
                _schedule_reader_shutdown()
        except (OSError, ValueError, TypeError, RuntimeError, json.JSONDecodeError) as exc:
            self._send_json(400, {'error': str(exc)[:160]})

    def do_PUT(self):
        if urlsplit(self.path).path == '/api/remote-proxy':
            self._handle_remote_proxy()
            return
        self._send_json(404, {'error': 'route not found'})

    def do_PATCH(self):
        if urlsplit(self.path).path == '/api/remote-proxy':
            self._handle_remote_proxy()
            return
        self._send_json(404, {'error': 'route not found'})

    def do_DELETE(self):
        if urlsplit(self.path).path == '/api/remote-proxy':
            self._handle_remote_proxy()
            return
        self._send_json(404, {'error': 'route not found'})

    def do_HEAD(self):
        if urlsplit(self.path).path == '/api/remote-proxy':
            self._handle_remote_proxy()
            return
        self.send_response(404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_OPTIONS(self):
        if urlsplit(self.path).path == '/api/remote-proxy':
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_response(404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _handle_remote_proxy(self):
        target = self.headers.get('X-Mike-Upstream-Url', '')
        upstream = None
        response_started = False
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length < 0 or length > MAX_REQUEST_BYTES:
                raise RemoteProxyError(413, '请求文件超过服务器代理上限')
            body = self.rfile.read(length) if length else b''
            status, headers, upstream = open_upstream_request(self.command, target, self.headers, body)
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            response_started = True
            if self.command != 'HEAD':
                total = 0
                read_chunk = getattr(upstream, 'read1', upstream.read)
                while True:
                    chunk = read_chunk(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        raise RemoteProxyError(502, '上游响应超过服务器代理上限')
                    self.wfile.write(chunk)
                    self.wfile.flush()
            self.close_connection = True
        except RemoteProxyError as exc:
            if response_started:
                self.close_connection = True
            else:
                self._send_json(exc.status, {'error': str(exc)})
        except (OSError, TypeError, ValueError) as exc:
            if response_started:
                self.close_connection = True
            else:
                self._send_json(400, {'error': str(exc)[:200]})
        except Exception:
            if response_started:
                self.close_connection = True
            else:
                self._send_json(502, {'error': '上游 API 请求失败，请稍后重试'})
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except Exception:
                    pass

    def log_message(self, fmt, *args):
        # The UI polls the external-document inbox while open; do not turn its
        # normal idle 204 responses into continuous CMD/console output.
        request = args[0] if args else ''
        status = str(args[1]) if len(args) > 1 else ''
        if status == '204' and ('/__mike/next-document' in request or '/favicon.ico' in request):
            return
        super().log_message(fmt, *args)

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    def finish(self):
        try:
            super().finish()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            self.close_connection = True

    def end_headers(self):
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        super().end_headers()

socketserver.ThreadingTCPServer.allow_reuse_address = True
with socketserver.ThreadingTCPServer(('127.0.0.1', PORT), NoCacheHandler) as httpd:
    print(f'HTTP server on port {PORT} (no-cache)')
    httpd.serve_forever()
