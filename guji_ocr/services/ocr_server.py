"""
PaddleOCR 本地后端服务 — 直连 API + CORS 代理
Run: python guji_ocr/services/ocr_server.py
Listens on http://localhost:8082

支持两种模式：
  1. CORS 代理模式 — 替换 proxy_server.py，前端无需改代码
  2. 直连 OCR 模式 — 最快，但需修改前端代码
"""
import http.server
import socketserver
import urllib.request
import urllib.error
import webbrowser
import json
import base64
import hashlib
import time
import re
import ssl
import os
import sys
import socket
import signal
import subprocess
import threading
import multiprocessing
import tempfile
import traceback
import uuid
from urllib.parse import parse_qs, unquote, urlsplit
from pathlib import Path

_SINGLE_OCR_DIR = Path(__file__).resolve().parents[1]
_PROJECT_ROOT = _SINGLE_OCR_DIR.parent
_BATCH_OCR_DIR = _PROJECT_ROOT / 'batch_ocr'


def _prefer_project_venv_for_direct_run():
    """Use the same preferred runtime as the service manager for direct runs."""
    if __name__ != '__main__' or getattr(sys, 'frozen', False):
        return

    candidates = (
        _PROJECT_ROOT / '.venv-gpu' / 'Scripts' / 'python.exe',
        _PROJECT_ROOT / '.venv' / 'Scripts' / 'python.exe',
        _PROJECT_ROOT / 'batch_ocr' / '.venv' / 'Scripts' / 'python.exe',
        _PROJECT_ROOT / '.venv-plocr' / 'Scripts' / 'python.exe',
    )
    runtime_paths = []
    for path in candidates:
        if not path.is_file():
            continue
        try:
            runtime_paths.append(path.resolve())
        except OSError:
            continue
    if not runtime_paths:
        return

    try:
        current = Path(sys.executable).resolve()
    except OSError:
        return
    project_runtimes = {os.path.normcase(str(path)) for path in runtime_paths}
    if os.path.normcase(str(current)) in project_runtimes:
        return
    expected = runtime_paths[0]
    os.environ['PYTHONNOUSERSITE'] = '1'
    os.execv(str(expected), [str(expected), str(Path(__file__).resolve()), *sys.argv[1:]])


_prefer_project_venv_for_direct_run()

_RUNTIME_LOG_MAX_BYTES_PER_FILE = 768 * 1024
_RUNTIME_LOG_MAX_CLIENT_BYTES = 512 * 1024
_RUNTIME_LOG_HISTORY_LOCK = threading.RLock()
_RUNTIME_LOG_SESSION = None
_RUNTIME_LOG_START_OFFSETS = None
_MIKE_APP_DOWNLOAD_HISTORY_LOCK = threading.RLock()

# Direct execution exposes ``guji_ocr`` but not its parent package root.
# Add the application root so ``batch_ocr.*`` imports work in source,
# installed and PyInstaller layouts.
if _PROJECT_ROOT.is_dir() and str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if _BATCH_OCR_DIR.is_dir() and str(_BATCH_OCR_DIR) not in sys.path:
    sys.path.insert(0, str(_BATCH_OCR_DIR))

def _get_ssl_context():
    """获取SSL上下文。默认验证证书；设置 MIKE_INSECURE_SSL=1 可关闭验证。"""
    ctx = ssl.create_default_context()
    if os.environ.get('MIKE_INSECURE_SSL') == '1':
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _detect_upload_image_format(raw, data_url=''):
    """Return a filename extension and MIME matching the actual image bytes."""
    declared = ''
    match = re.match(r'^data:([^;,]+)', str(data_url or ''), re.I)
    if match:
        declared = match.group(1).lower()
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png', 'image/png'
    if raw.startswith(b'\xff\xd8\xff'):
        return 'jpg', 'image/jpeg'
    if raw.startswith((b'GIF87a', b'GIF89a')):
        return 'gif', 'image/gif'
    if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
        return 'webp', 'image/webp'
    if raw.startswith(b'BM'):
        return 'bmp', 'image/bmp'
    if raw.startswith((b'II*\x00', b'MM\x00*')):
        return 'tiff', 'image/tiff'
    declared_map = {
        'image/png': ('png', 'image/png'), 'image/jpeg': ('jpg', 'image/jpeg'),
        'image/jpg': ('jpg', 'image/jpeg'), 'image/gif': ('gif', 'image/gif'),
        'image/webp': ('webp', 'image/webp'), 'image/bmp': ('bmp', 'image/bmp'),
        'image/tiff': ('tiff', 'image/tiff'),
    }
    return declared_map.get(declared, ('png', 'image/png'))

PORT = int(os.environ.get('OCR_PORT', os.environ.get('MIKE_OCR_PORT', '8082')))
NO_LOCAL_OCR = os.environ.get('MIKE_OCR_NO_LOCAL', '').strip() == '1'
_TRACE_ENABLED = os.environ.get('MIKE_OCR_TRACE', '').strip() == '1'
_MEDIUM_OCR_REQUEST_LOCK = threading.Lock()
_LOCAL_OCR_REQUEST_LOCKS = {
    'fast': threading.Lock(),
    # Balanced and Accurate are profile-affine processes but still share one lock so
    # a profile switch cannot overlap teardown/startup with another Medium request.
    'balanced': _MEDIUM_OCR_REQUEST_LOCK,
    'accurate': _MEDIUM_OCR_REQUEST_LOCK,
}
_LOCAL_OCR_LATEST_LOCK = threading.RLock()
_LOCAL_OCR_LATEST_REQUEST_ID = ''
_LOCAL_OCR_INFLIGHT_REQUEST_IDS = set()


def _local_ocr_diagnostic_hint():
    if getattr(sys, 'frozen', False) or os.environ.get('MIKE_OCR_NO_CONSOLE') == '1':
        temp_root = Path(tempfile.gettempdir())
        external_log = os.environ.get('MIKE_OCR_EXTERNAL_RUNTIME_LOG', '').strip()
        if not external_log:
            external_log = str(temp_root / 'mike_ocr_external_runtime.log')
        return (
            f'免安装/安装版请查看日志：{temp_root / "mike_ocr.log"}；'
            f'{temp_root / "mike_ocr_runtime.log"}；'
            f'{external_log}'
        )
    return '请复制CMD中的同一请求编号日志。'


def _runtime_project_directory():
    """Return the EXE directory, or the source project root during development."""
    configured = os.environ.get('MIKE_OCR_PROJECT_DIR', '').strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return _PROJECT_ROOT.resolve()


def _mike_pdf_temp_directory():
    """Find a writable temp parent for PDF-S even when Windows temp vars are unusable."""
    candidates = []
    configured = os.environ.get('MIKE_OCR_TEMP_DIR', '').strip()
    if configured:
        candidates.append(Path(os.path.expandvars(configured)).expanduser())

    # Keep the OS temp directory first when available, but do not let tempfile's
    # failure prevent trying an application-owned location.
    try:
        candidates.append(Path(tempfile.gettempdir()))
    except OSError:
        pass

    local_app_data = os.environ.get('LOCALAPPDATA', '').strip()
    if local_app_data:
        candidates.append(Path(os.path.expandvars(local_app_data)).expanduser() / 'MikeOCR' / 'Temp')
    else:
        candidates.append(Path.home() / 'AppData' / 'Local' / 'MikeOCR' / 'Temp')

    try:
        candidates.append(_runtime_project_directory() / 'batch_ocr' / 'temp' / 'pdf_export')
    except Exception:
        pass
    try:
        candidates.append(_pdfs_download_directory() / '.mike_pdf_temp')
    except Exception:
        pass

    failures = []
    seen = set()
    for candidate in candidates:
        try:
            candidate = candidate.resolve()
            key = os.path.normcase(str(candidate))
            if key in seen:
                continue
            seen.add(key)
            candidate.mkdir(parents=True, exist_ok=True)
            fd, probe_path = tempfile.mkstemp(prefix='.mike_pdf_temp_probe_', dir=str(candidate))
            os.close(fd)
            os.unlink(probe_path)
            return candidate
        except OSError as exc:
            failures.append(f'{candidate}: {exc}')

    detail = '；'.join(failures) if failures else '没有可用候选目录'
    raise OSError(f'双层PDF没有可用临时目录。请检查磁盘空间/目录权限，或设置 MIKE_OCR_TEMP_DIR。已尝试：{detail}')


def _local_ocr_runtime_capabilities():
    """Report the actual Paddle/CUDA runtime without loading OCR weights."""
    fallback = {
        'requested_device': os.environ.get('PPOCR_V6_DEVICE') or 'auto',
        'resolved_device': 'unavailable',
        'paddle_version': None,
        'compiled_with_cuda': False,
        'cuda_available': False,
        'gpu_count': 0,
        'gpu_name': None,
        'error': None,
    }
    try:
        from batch_ocr.ocr_master.engines.ppocr_v6_engine import get_ppocr_v6_runtime_info
        info = dict(get_ppocr_v6_runtime_info())
        fallback.update(info)
    except Exception as exc:
        fallback['error'] = f'{type(exc).__name__}: {exc}'
    return fallback


def _redact_runtime_log_text(value):
    """Keep diagnostics useful without exporting bearer tokens or API keys."""
    text = str(value or '')
    patterns = (
        (r'(?i)(authorization\s*[:=]\s*(?:bearer|token)\s+)len=\d+\s+[^\s,;"\']+', r'\1[REDACTED]'),
        (r'(?i)(authorization\s*[:=]\s*(?:bearer|token)\s+)[^\s,;"\']+', r'\1[REDACTED]'),
        (r'(?i)(["\']?(?:api[_ -]?key|access[_ -]?token|secret[_ -]?key|client[_ -]?(?:id|secret))["\']?\s*:\s*["\'])[^"\']*(["\'])', r'\1[REDACTED]\2'),
        (r'(?i)((?:api[_ -]?key|access[_ -]?token|secret[_ -]?key|client[_ -]?(?:id|secret))\s*[:=]\s*)[^\s,;"\']+', r'\1[REDACTED]'),
        (r'(?i)([?&](?:access_token|api_key|client_id|client_secret|authorization|signature|key|token)=)[^&\s"\']+', r'\1[REDACTED]'),
    )
    for pattern, replacement in patterns:
        text = re.sub(pattern, replacement, text)
    return text



_RUNTIME_LOG_ANSI_BYTES_RE = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')


def _decode_mixed_runtime_log_bytes(raw):
    """Decode logs that contain UTF-8 Python output and GBK/CP936 Windows output."""
    raw = bytes(raw or b'')
    if not raw:
        return ''
    raw = _RUNTIME_LOG_ANSI_BYTES_RE.sub(b'', raw)
    decoded = []
    for line in raw.splitlines(keepends=True):
        value = None
        for encoding in ('utf-8', 'gb18030'):
            try:
                value = line.decode(encoding, errors='strict')
                break
            except UnicodeDecodeError:
                continue
        if value is None:
            value = line.decode('utf-8', errors='replace')
        decoded.append(value)
    return ''.join(decoded).replace('\ufeff', '')


def _runtime_log_error_excerpt(text, context_lines=3):
    """Return error/warning-focused context without normal batch file inventory lines."""
    lines = str(text or '').splitlines()
    if not lines:
        return ''
    marker = re.compile(r'(?i)(traceback|exception|\berror\b|\bwarning\b|HTTP\s+[45]\d\d|失败|异常|超时|崩溃|不可用|broken file)')
    keep = set()
    for idx, line in enumerate(lines):
        if marker.search(line):
            start = max(0, idx - context_lines)
            end = min(len(lines), idx + context_lines + 1)
            keep.update(range(start, end))
    if not keep:
        return ''
    output = []
    previous = -2
    for idx in sorted(keep):
        line = lines[idx]
        # Batch progress inventories can contain arbitrary local filenames. They are not
        # errors and must never be surfaced by the global error-log panel, even when they
        # happen to sit next to a real warning/error in the same runtime file.
        if '[文字层]' in line or '[文字层提取]' in line:
            continue
        if idx > previous + 1 and output:
            output.append('…')
        output.append(line)
        previous = idx
    return '\n'.join(output)


def _read_runtime_log_tail(path, max_bytes=_RUNTIME_LOG_MAX_BYTES_PER_FILE, start_offset=0, end_offset=None):
    path = Path(path)
    try:
        file_size = path.stat().st_size
        requested_start = max(0, int(start_offset or 0))
        # 文件被截断或轮转后，旧偏移已失效；本次运行从空开始，绝不回读旧内容。
        start = min(requested_start, file_size)
        end = file_size if end_offset is None else max(0, min(int(end_offset), file_size))
        if end < start:
            # A source log was rotated or truncated after the run began.
            start, end = 0, file_size
        size = max(0, end - start)
        with path.open('rb') as stream:
            truncated = size > max_bytes
            if truncated:
                stream.seek(end - max_bytes, os.SEEK_SET)
            else:
                stream.seek(start, os.SEEK_SET)
            raw = stream.read(max_bytes if truncated else size)
        if truncated:
            first_newline = raw.find(b'\n')
            if first_newline >= 0:
                raw = raw[first_newline + 1:]
        text = _decode_mixed_runtime_log_bytes(raw)
        if truncated:
            text = f'[日志较大，仅显示末尾 {max_bytes} 字节]\n' + text
        return _redact_runtime_log_text(text), size
    except FileNotFoundError:
        return '', 0
    except Exception as exc:
        return f'[日志读取失败: {type(exc).__name__}: {exc}]', 0


def _runtime_log_candidates():
    temp_root = Path(tempfile.gettempdir())
    project_root = _runtime_project_directory()
    external_log = os.environ.get('MIKE_OCR_EXTERNAL_RUNTIME_LOG', '').strip()
    if not external_log:
        external_log = str(temp_root / 'mike_ocr_external_runtime.log')
    candidates = [
        ('启动日志', temp_root / 'mike_ocr.log'),
        ('运行时/错误日志', temp_root / 'mike_ocr_runtime.log'),
        ('外置OCR运行时', Path(external_log)),
        ('8082 OCR服务', project_root / 'batch_ocr' / 'logs' / 'ocr_8082.log'),
        ('18080 网页服务', project_root / 'batch_ocr' / 'logs' / 'http_18080.log'),
        ('6793 批量OCR服务', project_root / 'batch_ocr' / 'logs' / 'plocr_6793.log'),
        ('PLO运行时', project_root / 'batch_ocr' / 'logs' / 'plocr_server_runtime.log'),
    ]
    unique = []
    seen = set()
    for label, path in candidates:
        key = os.path.normcase(str(path.resolve(strict=False)))
        if key not in seen:
            seen.add(key)
            unique.append((label, path))
    return unique


def _build_runtime_log_text(client_log='', log_start_offsets=None, log_end_offsets=None, client_info_log=''):
    generated = time.strftime('%Y-%m-%d %H:%M:%S')
    project_root = _runtime_project_directory()
    if log_start_offsets is None:
        log_start_offsets = _RUNTIME_LOG_START_OFFSETS or {}
    sections = [
        '米壳OCR古籍智能整理系统 运行日志',
        f'生成时间：{generated}',
        f'软件目录：{project_root}',
        f'运行模式：{"EXE打包版" if getattr(sys, "frozen", False) else "源码版"}',
        f'Python：{sys.version.split()[0]}  系统：{sys.platform}',
    ]
    sources = []
    for label, path in _runtime_log_candidates():
        path_key = os.path.normcase(str(path.resolve(strict=False)))
        start_offset = (log_start_offsets or {}).get(path_key, 0)
        end_offset = (log_end_offsets or {}).get(path_key)
        content, size = _read_runtime_log_tail(path, start_offset=start_offset, end_offset=end_offset)
        if not content:
            continue
        # PLO runtime can contain thousands of normal local file names from batch text-layer
        # extraction. They are useful in its own task log but inappropriate in the global
        # error panel. Keep only actual error/warning context here.
        if label in ('PLO运行时', '外置OCR运行时'):
            content = _runtime_log_error_excerpt(content)
            if not content:
                continue
        sources.append({'label': label, 'path': str(path), 'sizeBytes': size})
        sections.extend(['', '=' * 22 + f' {label} ' + '=' * 22, f'文件：{path}', content.rstrip()])
    client_text = _redact_runtime_log_text(client_log)
    client_bytes = client_text.encode('utf-8', errors='replace')
    if len(client_bytes) > _RUNTIME_LOG_MAX_CLIENT_BYTES:
        client_text = client_bytes[-_RUNTIME_LOG_MAX_CLIENT_BYTES:].decode('utf-8', errors='replace')
        client_text = '[前端日志较大，仅保留末尾]\n' + client_text
    if client_text.strip():
        sections.extend(['', '=' * 22 + ' 浏览器端错误 ' + '=' * 22, client_text.rstrip()])
        sources.append({'label': '浏览器端错误', 'path': '当前界面内存', 'sizeBytes': len(client_bytes)})
    # 错误统计只看服务端日志 + 浏览器端错误段，不扫描诊断信息（耗时分解等 INFO）。
    error_text = '\n'.join(sections).rstrip()
    error_pattern = re.compile(r'(?im)(traceback|exception|error|\bHTTP\s+[45]\d\d\b|失败|异常|不可用|超时)')
    has_errors = bool(error_pattern.search(error_text))
    error_count = len(error_pattern.findall(error_text))
    # 诊断信息单独成段，放在错误段落之后；不参与 hasErrors/errorCount 计算。
    info_text = _redact_runtime_log_text(client_info_log)
    info_bytes = info_text.encode('utf-8', errors='replace')
    if len(info_bytes) > _RUNTIME_LOG_MAX_CLIENT_BYTES:
        info_text = info_bytes[-_RUNTIME_LOG_MAX_CLIENT_BYTES:].decode('utf-8', errors='replace')
        info_text = '[前端诊断信息较大，仅保留末尾]\n' + info_text
    if info_text.strip():
        sections.extend(['', '=' * 22 + ' 浏览器端诊断信息 ' + '=' * 22, info_text.rstrip()])
        sources.append({'label': '浏览器端诊断信息', 'path': '当前界面内存', 'sizeBytes': len(info_bytes)})
    text = '\n'.join(sections).rstrip() + '\n'
    return {
        'text': text, 'generatedAt': generated, 'projectDirectory': str(project_root),
        'sources': sources, 'hasErrors': has_errors, 'errorCount': error_count,
    }


def _runtime_log_history_directory():
    base = os.environ.get('LOCALAPPDATA', '').strip()
    if not base:
        base = str(Path.home() / 'AppData' / 'Local')
    return Path(base) / '米壳OCR古籍整理与测评系统' / 'runtime_logs'


def _runtime_log_session_path(session_id):
    session_id = str(session_id or '')
    if not re.fullmatch(r'[a-f0-9]{32}', session_id):
        raise ValueError('运行记录编号无效')
    return _runtime_log_history_directory() / (session_id + '.json')


def _runtime_log_session_meta_path(session_id):
    return _runtime_log_history_directory() / (str(session_id) + '.meta.json')


def _runtime_log_offsets_from_environment():
    raw = os.environ.get('MIKE_OCR_RUN_LOG_OFFSETS', '').strip()
    if raw:
        try:
            values = json.loads(raw)
            if isinstance(values, dict):
                return {
                    os.path.normcase(str(Path(path).resolve(strict=False))): max(0, int(size))
                    for path, size in values.items()
                }
        except Exception:
            pass
    offsets = {}
    for _, path in _runtime_log_candidates():
        try:
            offsets[os.path.normcase(str(path.resolve(strict=False)))] = path.stat().st_size
        except OSError:
            offsets[os.path.normcase(str(path.resolve(strict=False)))] = 0
    return offsets


def _capture_current_runtime_log_offsets():
    offsets = {}
    for _, path in _runtime_log_candidates():
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        offsets[os.path.normcase(str(path.resolve(strict=False)))] = size
    return offsets


def _save_runtime_log_session(session):
    session['text'] = _redact_runtime_log_text(session.get('text') or '')
    session['clientLog'] = _redact_runtime_log_text(session.get('clientLog') or '')
    root = _runtime_log_history_directory()
    root.mkdir(parents=True, exist_ok=True)
    target = _runtime_log_session_path(session.get('id'))
    summary = {
        key: session.get(key) for key in (
            'id', 'startedAt', 'endedAt', 'status', 'hasErrors', 'errorCount', 'updatedAt'
        )
    }
    for output, payload in ((target, session), (_runtime_log_session_meta_path(session.get('id')), summary)):
        temporary = output.with_name('.' + output.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            with temporary.open('w', encoding='utf-8', newline='') as stream:
                json.dump(payload, stream, ensure_ascii=False)
            os.replace(temporary, output)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _load_runtime_log_session(session_id):
    path = _runtime_log_session_path(session_id)
    with path.open('r', encoding='utf-8') as stream:
        session = json.load(stream)
    if not isinstance(session, dict) or session.get('id') != session_id:
        raise ValueError('运行记录格式无效')
    original_text = str(session.get('text') or '')
    safe_text = _redact_runtime_log_text(original_text)
    original_client_log = str(session.get('clientLog') or '')
    safe_client_log = _redact_runtime_log_text(original_client_log)
    if safe_text != original_text or safe_client_log != original_client_log:
        session['text'] = safe_text
        session['clientLog'] = safe_client_log
        _save_runtime_log_session(session)
    return session


def _delete_runtime_log_session(session_id):
    _runtime_log_session_path(session_id).unlink(missing_ok=True)
    _runtime_log_session_meta_path(session_id).unlink(missing_ok=True)


def _list_runtime_log_sessions(include_active=False, include_text=False):
    root = _runtime_log_history_directory()
    if not root.is_dir():
        return []
    sessions = []
    for path in root.glob('[a-f0-9]' * 32 + '.meta.json'):
        try:
            with path.open('r', encoding='utf-8') as stream:
                session = json.load(stream)
            if not isinstance(session, dict) or not re.fullmatch(r'[a-f0-9]{32}', str(session.get('id') or '')):
                continue
            if session.get('status') == 'active' and not include_active:
                continue
            if include_text:
                session = _load_runtime_log_session(session['id'])
            sessions.append(session)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    # Upgrade any history records written before the compact metadata index existed.
    for path in root.glob('[a-f0-9]' * 32 + '.json'):
        if path.name.endswith('.meta.json'):
            continue
        session_id = path.stem
        if not re.fullmatch(r'[a-f0-9]{32}', session_id) or _runtime_log_session_meta_path(session_id).exists():
            continue
        try:
            with path.open('r', encoding='utf-8') as stream:
                session = json.load(stream)
            if not isinstance(session, dict) or session.get('id') != session_id:
                continue
            _save_runtime_log_session(session)
            if session.get('status') == 'active' and not include_active:
                continue
            sessions.append(session if include_text else {
                key: session.get(key) for key in (
                    'id', 'startedAt', 'endedAt', 'status', 'hasErrors', 'errorCount', 'updatedAt'
                )
            })
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    sessions.sort(key=lambda item: str(item.get('startedAt') or ''), reverse=True)
    return sessions


def _runtime_log_session_summary(session):
    return {
        'id': session.get('id'), 'startedAt': session.get('startedAt'),
        'endedAt': session.get('endedAt'), 'status': session.get('status'),
        'hasErrors': bool(session.get('hasErrors')),
        'errorCount': int(session.get('errorCount') or 0),
    }


def _begin_runtime_log_session():
    """Start a session using launcher-captured byte offsets, preserving older runs."""
    global _RUNTIME_LOG_SESSION, _RUNTIME_LOG_START_OFFSETS
    with _RUNTIME_LOG_HISTORY_LOCK:
        current_offsets = _runtime_log_offsets_from_environment()
        previous_active = next((s for s in _list_runtime_log_sessions(include_active=True, include_text=True)
                                if s.get('status') == 'active'), None)
        if previous_active:
            previous_offsets = previous_active.get('logOffsets') or {}
            previous_client_log = str(previous_active.get('clientLog') or '')
            previous_client_info_log = str(previous_active.get('clientInfoLog') or '')
            previous_result = _build_runtime_log_text(
                previous_client_log, log_start_offsets=previous_offsets,
                log_end_offsets=current_offsets, client_info_log=previous_client_info_log,
            )
            previous_active.update({
                'status': 'completed', 'endedAt': time.strftime('%Y-%m-%dT%H:%M:%S'),
                'text': previous_result['text'], 'hasErrors': previous_result['hasErrors'],
                'errorCount': previous_result['errorCount'],
            })
            _save_runtime_log_session(previous_active)
        else:
            # On the first upgraded run, preserve any pre-existing append-only logs
            # as one legacy history entry, bounded at the start of this run.
            legacy_result = _build_runtime_log_text(log_end_offsets=current_offsets)
            if legacy_result['sources']:
                legacy_id = uuid.uuid4().hex
                legacy_time = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime())
                legacy = {
                    'id': legacy_id, 'startedAt': legacy_time, 'endedAt': legacy_time,
                    'status': 'completed', 'text': legacy_result['text'], 'clientLog': '',
                    'logOffsets': {}, 'hasErrors': legacy_result['hasErrors'],
                    'errorCount': legacy_result['errorCount'],
                }
                _save_runtime_log_session(legacy)

        _RUNTIME_LOG_START_OFFSETS = current_offsets
        started_at = os.environ.get('MIKE_OCR_RUN_STARTED_AT', '').strip()
        if not started_at:
            started_at = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime())
        session = {
            'id': uuid.uuid4().hex, 'startedAt': started_at, 'endedAt': None,
            'status': 'active', 'text': '', 'clientLog': '',
            'logOffsets': current_offsets, 'hasErrors': False, 'errorCount': 0,
        }
        _RUNTIME_LOG_SESSION = session
        _save_runtime_log_session(session)


def begin_runtime_log_session():
    """Public launcher hook; safe to call once immediately before HTTP serving."""
    global _RUNTIME_LOG_START_OFFSETS
    if _RUNTIME_LOG_SESSION is None:
        try:
            _begin_runtime_log_session()
        except Exception as exc:
            # History storage is optional; a protected/full profile directory must
            # never prevent the OCR server from starting or showing current logs.
            _RUNTIME_LOG_START_OFFSETS = _runtime_log_offsets_from_environment()
            try:
                print(f'[运行日志] 历史归档不可用，仅保留本次实时查看：{type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
            except Exception:
                pass
    return _RUNTIME_LOG_SESSION


def _snapshot_runtime_log_session(client_log='', client_info_log=''):
    with _RUNTIME_LOG_HISTORY_LOCK:
        session = _RUNTIME_LOG_SESSION
        if not session:
            return _build_runtime_log_text(client_log, client_info_log=client_info_log)
        result = _build_runtime_log_text(
            client_log, log_start_offsets=session.get('logOffsets') or {},
            client_info_log=client_info_log,
        )
        session.update({
            'text': result['text'], 'clientLog': _redact_runtime_log_text(client_log),
            'clientInfoLog': _redact_runtime_log_text(client_info_log),
            'hasErrors': result['hasErrors'], 'errorCount': result['errorCount'],
            'updatedAt': result['generatedAt'],
        })
        try:
            _save_runtime_log_session(session)
        except Exception as exc:
            try:
                print(f'[运行日志] 当前会话快照保存失败：{type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
            except Exception:
                pass
        return result


def _runtime_log_history_index():
    sessions = _list_runtime_log_sessions()
    return {
        'previous': _runtime_log_session_summary(sessions[0]) if sessions else None,
        'sessions': [_runtime_log_session_summary(session) for session in sessions],
        'days': [],
    }


def _register_latest_local_ocr_request(request_id):
    global _LOCAL_OCR_LATEST_REQUEST_ID
    request_id = str(request_id or '')
    with _LOCAL_OCR_LATEST_LOCK:
        previous = (
            _LOCAL_OCR_LATEST_REQUEST_ID
            if _LOCAL_OCR_LATEST_REQUEST_ID in _LOCAL_OCR_INFLIGHT_REQUEST_IDS
            else ''
        )
        _LOCAL_OCR_LATEST_REQUEST_ID = request_id
        _LOCAL_OCR_INFLIGHT_REQUEST_IDS.add(request_id)
    return previous


def _finish_local_ocr_request(request_id):
    global _LOCAL_OCR_LATEST_REQUEST_ID
    request_id = str(request_id or '')
    with _LOCAL_OCR_LATEST_LOCK:
        _LOCAL_OCR_INFLIGHT_REQUEST_IDS.discard(request_id)
        if _LOCAL_OCR_LATEST_REQUEST_ID == request_id:
            _LOCAL_OCR_LATEST_REQUEST_ID = ''


def _is_latest_local_ocr_request(request_id):
    with _LOCAL_OCR_LATEST_LOCK:
        request_id = str(request_id or '')
        return (
            request_id == _LOCAL_OCR_LATEST_REQUEST_ID
            and request_id in _LOCAL_OCR_INFLIGHT_REQUEST_IDS
        )


def _pdfs_download_directory():
    """Return the user's real Downloads folder, including Windows redirection."""
    override = os.environ.get('MIKE_OCR_EXPORT_DIR', '').strip()
    if override:
        target = Path(os.path.expandvars(override)).expanduser()
    elif os.name == 'nt':
        target = None
        try:
            import winreg
            key_path = r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
            folder_id = '{374DE290-123F-4565-9164-39C4925E467B}'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _ = winreg.QueryValueEx(key, folder_id)
            target = Path(os.path.expandvars(str(value))).expanduser()
        except Exception:
            target = Path.home() / 'Downloads'
    else:
        target = Path.home() / 'Downloads'
    target.mkdir(parents=True, exist_ok=True)
    return target.resolve()


_MIKE_DESKTOP_UPDATE_NOTICE_URL = 'https://gujimi.cn/api/announcement'
_MIKE_UPDATE_MAX_PACKAGE_BYTES = 2 * 1024 * 1024 * 1024


def _mike_update_host_allowed(host):
    host = str(host or '').lower().rstrip('.')
    return (
        host == 'gujimi.cn' or host.endswith('.gujimi.cn')
        or host == 'github.com' or host.endswith('.github.com')
        or host == 'githubusercontent.com' or host.endswith('.githubusercontent.com')
        or host == 'aliyuncs.com' or host.endswith('.aliyuncs.com')
        or host == 'gitee.com' or host.endswith('.gitee.com')
        or host == 'lanzoum.com' or host.endswith('.lanzoum.com')
    )

def _mike_is_lanzoum_share_host(host):
    host = str(host or '').lower().rstrip('.')
    return host == 'lanzoum.com' or host.endswith('.lanzoum.com')


def _mike_fetch_desktop_update_notice():
    """Read the public, agent-managed update notice; never sends local settings."""
    separator = '&' if '?' in _MIKE_DESKTOP_UPDATE_NOTICE_URL else '?'
    url = _MIKE_DESKTOP_UPDATE_NOTICE_URL + separator + '_=' + str(int(time.time() * 1000))
    request = urllib.request.Request(url, headers={
        'Accept': 'application/json',
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache',
        'User-Agent': 'MikeOCR-Desktop-Update/1.0',
    })
    with urllib.request.urlopen(request, timeout=6) as response:
        final = urlsplit(response.geturl())
        if final.scheme.lower() != 'https' or final.hostname != 'gujimi.cn':
            raise ValueError('更新公告地址重定向到非官方站点')
        payload = response.read(64 * 1024 + 1)
    if len(payload) > 64 * 1024:
        raise ValueError('更新公告文件过大')
    notice = json.loads(payload.decode('utf-8-sig'))
    if not isinstance(notice, dict) or notice.get('enabled') is not True:
        return {'enabled': False}
    content = str(notice.get('content') or '').strip()[:5000]
    published_at = str(notice.get('published_at') or '').strip()[:32]
    push_version = str(notice.get('push_version') or '').strip()[:64]
    download_url = str(notice.get('download_url') or '').strip()[:2048]
    filename = str(notice.get('file_name') or '').strip()[:180]
    sha256 = str(notice.get('sha256') or '').strip().lower()
    if not content:
        raise ValueError('更新公告缺少公告内容')
    if download_url:
        parsed_download = urlsplit(download_url)
        if (parsed_download.scheme.lower() != 'https'
                or not _mike_update_host_allowed(parsed_download.hostname)
                or parsed_download.username or parsed_download.password):
            raise ValueError('更新公告中的官方下载地址无效')
    if sha256 and not re.fullmatch(r'[0-9a-f]{64}', sha256):
        raise ValueError('更新公告中的 SHA-256 格式无效')
    return {
        'enabled': True,
        'content': content,
        'publishedAt': published_at,
        'pushVersion': push_version,
        'downloadUrl': download_url,
        'fileName': filename,
        'sha256': sha256,
    }


def _mike_update_download_directory():
    """Return the Windows Downloads known folder, including user redirection."""
    if os.name == 'nt':
        try:
            import winreg
            key_path = r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
            folder_id = '{374DE290-123F-4565-9164-39C4925E467B}'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _ = winreg.QueryValueEx(key, folder_id)
            directory = Path(os.path.expandvars(str(value))).expanduser()
        except Exception:
            directory = Path.home() / 'Downloads'
    else:
        directory = Path.home() / 'Downloads'
    directory.mkdir(parents=True, exist_ok=True)
    return directory.resolve()


def _mike_download_desktop_update(download_url, filename='', expected_sha256=''):
    """Download an agent-published package to Downloads and open that folder."""
    parsed = urlsplit(str(download_url or '').strip())
    if (parsed.scheme.lower() != 'https' or not _mike_update_host_allowed(parsed.hostname)
            or parsed.username or parsed.password):
        raise ValueError('仅允许从 HTTPS 官方更新地址下载软件包')
    if _mike_is_lanzoum_share_host(parsed.hostname):
        try:
            opened = webbrowser.open(str(download_url).strip(), new=2)
        except Exception as exc:
            raise ValueError('无法打开蓝奏云分享页，请复制链接到浏览器下载') from exc
        if not opened:
            raise ValueError('无法打开蓝奏云分享页，请复制链接到浏览器下载')
        return {'ok': True, 'openedInBrowser': True}
    raw_name = str(filename or '').strip()
    if not raw_name:
        raw_name = unquote(parsed.path.rsplit('/', 1)[-1])
    raw_name = Path(raw_name.replace('\\', '/')).name
    raw_name = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', '_', raw_name).strip().rstrip('. ')
    if not raw_name or raw_name in ('.', '..') or len(raw_name) > 180:
        raise ValueError('更新包文件名无效')
    allowed_extensions = ('.exe', '.msi', '.zip', '.7z', '.rar')
    extension = Path(raw_name).suffix.lower()
    if extension not in allowed_extensions:
        url_filename = unquote(parsed.path.rsplit('/', 1)[-1])
        url_extension = Path(url_filename).suffix.lower()
        if url_extension in allowed_extensions:
            raw_name += url_extension
            extension = url_extension
        else:
            raise ValueError('更新包格式仅支持 EXE、MSI、ZIP、7Z 或 RAR')
    expected = str(expected_sha256 or '').strip().lower()
    if expected and not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('更新包 SHA-256 格式无效')

    directory = _mike_update_download_directory()
    stem = Path(raw_name).stem
    target = directory / raw_name
    counter = 1
    while target.exists():
        target = directory / f'{stem}_{counter}{extension}'
        counter += 1
    temporary = directory / f'.{target.name}.{uuid.uuid4().hex}.download'
    request = urllib.request.Request(str(download_url).strip(), headers={
        'Accept': 'application/octet-stream,application/zip,*/*',
        'User-Agent': 'MikeOCR-Desktop-Update/1.0',
    })
    digest = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            final = urlsplit(response.geturl())
            if final.scheme.lower() != 'https' or not _mike_update_host_allowed(final.hostname):
                raise ValueError('下载被重定向到未验证的站点')
            content_type = str(response.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
            if content_type in ('text/html', 'application/json', 'text/plain'):
                raise ValueError('官方下载地址返回的不是软件包文件')
            try:
                content_length = int(response.headers.get('Content-Length') or 0)
            except (TypeError, ValueError):
                content_length = 0
            if content_length > _MIKE_UPDATE_MAX_PACKAGE_BYTES:
                raise ValueError('软件包超过 2 GB，已取消下载')
            with temporary.open('xb') as output:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > _MIKE_UPDATE_MAX_PACKAGE_BYTES:
                        raise ValueError('软件包超过 2 GB，已取消下载')
                    digest.update(block)
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
        if total == 0:
            raise ValueError('下载文件为空')
        actual_sha256 = digest.hexdigest()
        if expected and actual_sha256 != expected:
            raise ValueError('软件包 SHA-256 校验不匹配，已取消保存')
        os.replace(temporary, target)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    _record_mike_app_download(target.name)
    folder_opened = False
    try:
        if os.name == 'nt':
            os.startfile(str(directory))
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', str(directory)])
        else:
            subprocess.Popen(['xdg-open', str(directory)])
        folder_opened = True
    except Exception:
        pass
    return {
        'ok': True,
        'name': target.name,
        'directory': str(directory),
        'sizeBytes': total,
        'sha256': actual_sha256,
        'folderOpened': folder_opened,
    }


def _mike_app_download_history_path():
    """Keep an app-owned download ledger separate from browser history."""
    root = Path(os.environ.get('LOCALAPPDATA') or (Path.home() / 'AppData' / 'Local'))
    directory = root / 'MikeOCR'
    directory.mkdir(parents=True, exist_ok=True)
    return directory / 'download_history_v2.json'


def _read_mike_app_download_history():
    try:
        payload = json.loads(_mike_app_download_history_path().read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return []
    entries = payload.get('downloads', []) if isinstance(payload, dict) else []
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries[-2000:] if isinstance(entry, dict)]


def _record_mike_app_download(value):
    """Record a download only when the MikeOCR UI explicitly initiates it."""
    name = str(value or '').replace('\\', '/').rsplit('/', 1)[-1].strip()
    if not name or name.startswith('.') or name in ('.', '..'):
        raise ValueError('无效的下载文件名')
    timestamp = int(time.time() * 1000)
    with _MIKE_APP_DOWNLOAD_HISTORY_LOCK:
        entries = _read_mike_app_download_history()
        is_duplicate = False
        for entry in entries:
            try:
                entry_time = int(entry.get('time') or 0)
            except (TypeError, ValueError):
                continue
            if str(entry.get('name') or '').casefold() == name.casefold() and abs(entry_time - timestamp) < 3000:
                is_duplicate = True
                break
        if not is_duplicate:
            entries.append({'name': name, 'time': timestamp})
        path = _mike_app_download_history_path()
        temporary = path.with_suffix('.tmp')
        temporary.write_text(
            json.dumps({'version': 2, 'downloads': entries[-2000:]}, ensure_ascii=False),
            encoding='utf-8',
        )
        os.replace(temporary, path)
    return name, timestamp


def _mike_open_app_download(value):
    """Open a file only after validating the app ledger and download root."""
    name = str(value or '').strip()
    if not name or name in ('.', '..') or Path(name).name != name or '/' in name or '\\' in name:
        raise ValueError('无效的下载文件名')

    export_root = _pdfs_download_directory().resolve()
    candidate = (export_root / name).resolve(strict=True)
    if candidate.parent != export_root or not candidate.is_file() or candidate.name.startswith('.'):
        raise ValueError('只能打开下载中心登记的下载目录文件')

    recorded_ms = 0
    with _MIKE_APP_DOWNLOAD_HISTORY_LOCK:
        history = _read_mike_app_download_history()
    for entry in history:
        try:
            entry_time = int(entry.get('time') or 0)
        except (TypeError, ValueError):
            continue
        if str(entry.get('name') or '').casefold() == candidate.name.casefold():
            recorded_ms = max(recorded_ms, entry_time)
    if not recorded_ms:
        raise ValueError('该文件没有下载中心登记记录，请刷新列表后重试')
    modified_ms = int(candidate.stat().st_mtime * 1000)
    if abs(modified_ms - recorded_ms) > 10 * 60 * 1000:
        raise ValueError('文件已变化或下载记录已过期，请刷新列表后重试')

    if os.name == 'nt':
        os.startfile(str(candidate))
    else:
        opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.Popen([opener, str(candidate)])
    return {'opened': True, 'name': candidate.name, 'path': str(candidate)}


_MIKE_IMAGE_EXPORT_MAX_BYTES = 128 * 1024 * 1024


def _mike_save_image_export(content, raw_name):
    """Save one PNG explicitly exported by the MikeOCR UI."""
    content = bytes(content or b'')
    if not content or len(content) > _MIKE_IMAGE_EXPORT_MAX_BYTES:
        raise ValueError('图片为空或超过128MB，已取消保存')
    if not content.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('图片数据不是有效的PNG文件')

    filename = Path(str(raw_name or 'ocr_image.png')).name
    filename = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', '_', filename).strip().rstrip('. ')
    if not filename:
        filename = 'ocr_image.png'
    stem = Path(filename).stem[:120].rstrip('. ') or 'ocr_image'
    if stem.upper() in {'CON', 'PRN', 'AUX', 'NUL'} or re.fullmatch(r'(?:COM|LPT)[1-9]', stem.upper()):
        stem = '_' + stem
    directory = _pdfs_download_directory()
    for counter in range(10000):
        candidate = directory / (f'{stem}.png' if counter == 0 else f'{stem}_{counter}.png')
        try:
            with candidate.open('xb') as stream:
                stream.write(content)
            _record_mike_app_download(candidate.name)
            return {
                'saved': True,
                'fileName': candidate.name,
                'path': str(candidate),
                'folder': str(directory),
            }
        except FileExistsError:
            continue
    raise RuntimeError('下载文件夹中同名图片过多，请先整理后重试')


def _pdfs_safe_output_name(value):
    """Convert a browser-supplied display name into one safe PDF filename."""
    name = Path(str(value or '')).name.strip().rstrip('. ')
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', '_', name).strip().rstrip('. ')
    if not name:
        name = '米壳OCR_双层.pdf'
    if not name.lower().endswith('.pdf'):
        name += '.pdf'
    stem = Path(name).stem[:160].strip().rstrip('. ') or '米壳OCR_双层'
    if stem.upper() in {'CON', 'PRN', 'AUX', 'NUL'} or re.fullmatch(r'(?:COM|LPT)[1-9]', stem.upper()):
        stem = '_' + stem
    return stem + '.pdf'


def _pdfs_unique_output_path(directory, filename):
    target = directory / filename
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    for index in range(1, 10000):
        candidate = directory / f'{stem} ({index}){suffix}'
        if not candidate.exists():
            return candidate
    raise RuntimeError('下载文件夹中同名PDF过多，请先整理后重试')


def _local_ocr_profile_key(profile):
    value = str(profile or 'accurate').strip().lower()
    if value in {'fast', '极速'}:
        return 'fast'
    if value in {'balanced', '均衡'}:
        return 'balanced'
    return 'accurate'


def _json_bool(value, default=False):
    """Parse a browser JSON boolean without treating the string 'false' as true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {'1', 'true', 'yes', 'on'}:
            return True
        if normalized in {'0', 'false', 'no', 'off', ''}:
            return False
    return bool(default)


def _trace(request_id, stage, started_at=None, **fields):
    if not _TRACE_ENABLED:
        return
    parts = [f'[OCR-TRACE {request_id}]', stage]
    if started_at is not None:
        parts.append(f'+{time.perf_counter() - started_at:.3f}s')
    for key, value in fields.items():
        parts.append(f'{key}={value}')
    print(' '.join(parts), flush=True)


# PaddleOCR API 端点
PADDLE_V2_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
# VL1.6 / VL1.8 统一走 Spotting 任务，直接返回文本行四点坐标。
# 提交给官方 API 时仍使用真实模型名；不再保留 -Spotting 别名。
PADDLE_V1_URLS = {
    'PP-OCRv5':        'https://c3r4i3u4t7z5ker2.aistudio-app.com/ocr',
    'PaddleOCR-VL-1.5': 'https://s7ve14o0obv1g0k0.aistudio-app.com/layout-parsing',
    'PaddleOCR-VL':     'https://af8e1ch6y9vbe2db.aistudio-app.com/layout-parsing',
}

HOP_BY_HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
              'te', 'trailers', 'transfer-encoding', 'upgrade', 'host',
              'origin', 'referer', 'sec-fetch-*', 'x-mike-upstream-url'}
PROXY_DEFAULT_UPSTREAM_TIMEOUT_SECONDS = 60
HUNYUAN_PROXY_UPSTREAM_TIMEOUT_SECONDS = 180
HUNYUAN_PROXY_HOSTS = frozenset({
    'api.hunyuan.cloud.tencent.com',
    'tokenhub.tencentmaas.com',
})


def _should_forward_response_header(name):
    """Return False for headers that the local proxy must own itself."""
    n = (name or '').lower()
    if n in HOP_BY_HOP:
        return False
    if n.startswith('access-control-'):
        return False
    return True


class OCRServer(http.server.BaseHTTPRequestHandler):
    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # Browser navigation/abort can close localhost while a response is being
            # written. Treat this expected disconnect as noise, not a server failure.
            self.close_connection = True

    def log_message(self, fmt, *args):
        """Never let a missing console stream abort an HTTP response."""
        try:
            if sys.stderr is not None:
                print(
                    _redact_runtime_log_text('%s - - [%s] %s' % (
                        self.client_address[0], self.log_date_time_string(), fmt % args
                    )),
                    file=sys.stderr,
                    flush=True,
                )
        except Exception:
            pass

    # ----- CORS -----
    def do_OPTIONS(self):
        self.send_response(200)
        self._cors()
        self.end_headers()

    # ----- 通用代理（兼容 proxy_server.py） -----
    def do_GET(self):
        route = urlsplit(self.path).path
        if route == '/api/runtime-capabilities':
            runtime = _local_ocr_runtime_capabilities()
            self._send_json(200, {
                'localOcrAvailable': not NO_LOCAL_OCR,
                'edition': 'online-only' if NO_LOCAL_OCR else 'full',
                'localOcrRequestedDevice': runtime.get('requested_device'),
                'localOcrDevice': runtime.get('resolved_device'),
                'localOcrPaddleVersion': runtime.get('paddle_version'),
                'localOcrCompiledWithCuda': bool(runtime.get('compiled_with_cuda')),
                'localOcrCudaAvailable': bool(runtime.get('cuda_available')),
                'localOcrGpuCount': int(runtime.get('gpu_count') or 0),
                'localOcrGpuName': runtime.get('gpu_name'),
                'localOcrRuntimeError': runtime.get('error'),
            })
        elif route == '/api/runtime-logs':
            self._handle_runtime_logs()
        elif route == '/api/runtime-logs/history':
            self._handle_runtime_log_history_index()
        elif route == '/api/runtime-logs/history/session':
            self._handle_runtime_log_history_session()
        elif route == '/api/runtime-logs/history/day':
            self._handle_runtime_log_history_day()
        elif route == '/api/mike-app-downloads/v2':
            self._handle_mike_app_downloads_v2()
        else:
            self._proxy('GET')

    def do_POST(self):
        route = urlsplit(self.path).path
        if route == '/api/paddle-ocr':
            self._handle_ocr_direct()
        elif route == '/api/export-searchable-pdf':
            self._handle_export_searchable_pdf()
        elif route == '/api/open-export-folder':
            self._handle_open_export_folder()
        elif route == '/api/open-export-file':
            self._handle_open_export_file()
        elif route == '/api/list-export-files':
            self._handle_list_export_files()
        elif route == '/api/mike-app-downloads/v2':
            self._handle_record_mike_app_download_v2()
        elif route == '/api/mike-app-downloads/open':
            self._handle_open_mike_app_download()
        elif route == '/api/save-image':
            self._handle_save_image()
        elif route == '/api/runtime-logs/export':
            self._handle_export_runtime_logs()
        elif route == '/api/runtime-logs/session-snapshot':
            self._handle_runtime_log_snapshot()
        elif route == '/api/firered-ocr':
            self._handle_firered_ocr()
        elif route.startswith('/upload'):
            self._store_image()
        else:
            self._proxy('POST')

    def do_DELETE(self):
        route = urlsplit(self.path).path
        if route == '/api/runtime-logs/history/session':
            self._delete_runtime_log_history_session()
        elif route == '/api/runtime-logs/history/day':
            self._delete_runtime_log_history_day()
        elif route == '/api/runtime-logs/history/all':
            self._delete_runtime_log_history_all()
        else:
            self._proxy('DELETE')

    def do_PUT(self):
        self._proxy('PUT')

    # ----- 工具方法 -----
    def _send_cors_origin(self):
        origin = self.headers.get('Origin', '')
        if origin == 'null' or origin.startswith('http://127.0.0.1') or origin.startswith('http://localhost'):
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')

    def _cors(self):
        self._send_cors_origin()
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.send_header('Access-Control-Max-Age', '86400')

    def _send_json(self, code, obj):
        if int(code) >= 400:
            try:
                diagnostic = _redact_runtime_log_text(json.dumps(obj, ensure_ascii=False))
                print(f'[HTTP-ERROR] {self.command} {self.path} status={code} payload={diagnostic}', file=sys.stderr, flush=True)
            except Exception:
                pass
        payload = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self._send_cors_origin()
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Connection', 'close')
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Browser probes/cancelled fetches may close the socket before the small
            # JSON response is written. This is not a server failure and should not
            # flood the runtime log with socketserver tracebacks.
            pass
        finally:
            self.close_connection = True

    def _read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        return self.rfile.read(length) if length > 0 else b''

    def _handle_runtime_logs(self):
        """Return aggregated startup, backend and packaged-runtime diagnostics."""
        try:
            session = _RUNTIME_LOG_SESSION or {}
            result = _snapshot_runtime_log_session(
                str(session.get('clientLog') or ''), str(session.get('clientInfoLog') or '')
            )
            session = _RUNTIME_LOG_SESSION or {}
            result['sessionId'] = session.get('id')
            result['startedAt'] = session.get('startedAt')
            self._send_json(200, result)
        except Exception as exc:
            traceback.print_exc()
            self._send_json(500, {'error': f'无法读取运行日志：{type(exc).__name__}: {exc}'})

    def _handle_runtime_log_snapshot(self):
        try:
            body = self._read_body()
            data = json.loads(body.decode('utf-8')) if body else {}
            result = _snapshot_runtime_log_session(
                str(data.get('clientLog') or ''), str(data.get('clientInfoLog') or '')
            )
            self._send_json(200, {
                'saved': True, 'sessionId': (_RUNTIME_LOG_SESSION or {}).get('id'),
                'updatedAt': result.get('generatedAt'),
            })
        except Exception as exc:
            self._send_json(500, {'saved': False, 'error': f'运行日志归档失败：{type(exc).__name__}: {exc}'})

    def _handle_runtime_log_history_index(self):
        try:
            self._send_json(200, _runtime_log_history_index())
        except Exception as exc:
            self._send_json(500, {'error': f'无法读取运行日志历史：{type(exc).__name__}: {exc}'})

    def _handle_runtime_log_history_session(self):
        try:
            session_id = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
            session = _load_runtime_log_session(session_id)
            if session.get('status') == 'active':
                self._send_json(409, {'error': '当前运行日志请从“本次运行”查看'})
                return
            self._send_json(200, {
                **_runtime_log_session_summary(session), 'text': str(session.get('text') or ''),
            })
        except FileNotFoundError:
            self._send_json(404, {'error': '未找到这次运行日志'})
        except Exception as exc:
            self._send_json(400, {'error': f'无法读取这次运行日志：{type(exc).__name__}: {exc}'})

    def _handle_runtime_log_history_day(self):
        try:
            day = parse_qs(urlsplit(self.path).query).get('date', [''])[0]
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                raise ValueError('日期格式无效')
            sessions = [s for s in _list_runtime_log_sessions(include_text=True)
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

    def _delete_runtime_log_history_session(self):
        try:
            session_id = parse_qs(urlsplit(self.path).query).get('id', [''])[0]
            if not re.fullmatch(r'[a-f0-9]{32}', session_id):
                raise ValueError('运行记录编号无效')
            if session_id == str((_RUNTIME_LOG_SESSION or {}).get('id') or ''):
                self._send_json(409, {'error': '当前运行日志不能单独删除'})
                return
            with _RUNTIME_LOG_HISTORY_LOCK:
                _delete_runtime_log_session(session_id)
            self._send_json(200, {'deleted': 1, 'id': session_id})
        except Exception as exc:
            self._send_json(400, {'error': f'删除这次运行日志失败：{type(exc).__name__}: {exc}'})

    def _delete_runtime_log_history_day(self):
        try:
            day = parse_qs(urlsplit(self.path).query).get('date', [''])[0]
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                raise ValueError('日期格式无效')
            deleted = 0
            with _RUNTIME_LOG_HISTORY_LOCK:
                for session in _list_runtime_log_sessions():
                    if str(session.get('startedAt') or '')[:10] != day:
                        continue
                    _delete_runtime_log_session(session.get('id'))
                    deleted += 1
            self._send_json(200, {'deleted': deleted, 'date': day})
        except Exception as exc:
            self._send_json(400, {'error': f'删除日期日志失败：{type(exc).__name__}: {exc}'})

    def _delete_runtime_log_history_all(self):
        try:
            global _RUNTIME_LOG_START_OFFSETS
            active = _RUNTIME_LOG_SESSION
            active_id = (active or {}).get('id')
            deleted = 0
            with _RUNTIME_LOG_HISTORY_LOCK:
                for session in _list_runtime_log_sessions(include_active=True):
                    if session.get('id') == active_id:
                        continue
                    _delete_runtime_log_session(session.get('id'))
                    deleted += 1
                current_offsets = _capture_current_runtime_log_offsets()
                if active:
                    _RUNTIME_LOG_START_OFFSETS = current_offsets
                    active.update({
                        'text': '', 'clientLog': '', 'logOffsets': current_offsets,
                        'hasErrors': False, 'errorCount': 0,
                    })
                    _save_runtime_log_session(active)
            self._send_json(200, {'deleted': deleted, 'currentCleared': bool(active_id)})
        except Exception as exc:
            self._send_json(500, {'error': f'清空历史运行日志失败：{type(exc).__name__}: {exc}'})

    def _handle_export_runtime_logs(self):
        """Write one timestamped TXT beside the EXE/source project."""
        try:
            body = self._read_body()
            data = json.loads(body.decode('utf-8')) if body else {}
            requested_text = str(data.get('text') or '')
            if requested_text:
                safe_text = _redact_runtime_log_text(requested_text)
                error_pattern = re.compile(r'(?im)(traceback|exception|error|\bHTTP\s+[45]\d\d\b|失败|异常|不可用|超时)')
                result = {
                    'text': safe_text,
                    'hasErrors': bool(error_pattern.search(safe_text)),
                    'errorCount': len(error_pattern.findall(safe_text)),
                }
            else:
                result = _build_runtime_log_text(
                    str(data.get('clientLog') or ''), client_info_log=str(data.get('clientInfoLog') or '')
                )
            output_dir = _runtime_project_directory()
            output_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime('%Y%m%d-%H%M%S')
            target = output_dir / f'米壳OCR运行日志_{stamp}.txt'
            counter = 1
            while target.exists():
                target = output_dir / f'米壳OCR运行日志_{stamp}_{counter}.txt'
                counter += 1
            temporary = target.with_name(f'.{target.name}.{uuid.uuid4().hex}.tmp')
            try:
                with temporary.open('w', encoding='utf-8-sig', newline='') as stream:
                    stream.write(result['text'])
                os.replace(temporary, target)
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            self._send_json(200, {
                'exported': True, 'path': str(target), 'fileName': target.name,
                'hasErrors': result['hasErrors'], 'errorCount': result['errorCount'],
            })
        except Exception as exc:
            traceback.print_exc()
            self._send_json(500, {'exported': False, 'error': f'日志导出失败：{type(exc).__name__}: {exc}'})

    def _handle_open_export_folder(self):
        """Open the completed export's folder, restricted to MikeOCR's export root."""
        try:
            body = self._read_body()
            data = json.loads(body.decode('utf-8')) if body else {}
            requested = str(data.get('path') or '').strip()
            export_root = _pdfs_download_directory().resolve()
            target = export_root
            if requested:
                candidate = Path(os.path.expandvars(requested)).expanduser()
                if not candidate.is_absolute():
                    candidate = export_root / candidate.name
                candidate = candidate.resolve(strict=False)
                if candidate == export_root or export_root in candidate.parents:
                    if candidate.exists() and candidate.is_dir():
                        target = candidate
                    else:
                        target = candidate.parent
            target = target.resolve()
            dry_run = bool(data.get('dryRun'))
            if not dry_run:
                if os.name == 'nt':
                    os.startfile(str(target))
                else:
                    opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
                    subprocess.Popen([opener, str(target)])
            self._send_json(200, {
                'opened': not dry_run,
                'dryRun': dry_run,
                'folder': str(target),
            })
        except Exception as exc:
            self._send_json(500, {'opened': False, 'error': f'无法打开导出文件夹：{exc}'})

    def _handle_open_export_file(self):
        """Open a completed PDF export, restricted to MikeOCR's export root."""
        try:
            body = self._read_body()
            data = json.loads(body.decode('utf-8')) if body else {}
            requested = str(data.get('path') or '').strip()
            if not requested:
                raise ValueError('缺少导出文件路径')
            export_root = _pdfs_download_directory().resolve()
            candidate = Path(os.path.expandvars(requested)).expanduser()
            if not candidate.is_absolute():
                candidate = export_root / candidate.name
            target = candidate.resolve(strict=True)
            if export_root not in target.parents or not target.is_file() or target.suffix.lower() != '.pdf':
                raise ValueError('只能打开导出目录中的PDF文件')
            if os.name == 'nt':
                os.startfile(str(target))
            else:
                opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
                subprocess.Popen([opener, str(target)])
            self._send_json(200, {'opened': True, 'path': str(target)})
        except Exception as exc:
            self._send_json(500, {'opened': False, 'error': f'无法自动打开导出PDF：{exc}'})

    def _handle_list_export_files(self):
        """Reject the legacy directory-enumeration API; never expose folder contents."""
        self._send_json(410, {
            'error': '旧版下载列表接口已停用，请刷新软件后使用本软件下载记录接口。',
            'files': [],
            'total': 0,
        })

    def _handle_record_mike_app_download_v2(self):
        """Record one explicit download event initiated by the MikeOCR UI."""
        try:
            body = self._read_body()
            data = json.loads(body.decode('utf-8')) if body else {}
            if not isinstance(data, dict):
                raise ValueError('下载记录格式无效')
            name, timestamp = _record_mike_app_download(data.get('name'))
            self._send_json(200, {'recorded': True, 'name': name, 'time': timestamp})
        except Exception as exc:
            self._send_json(400, {'recorded': False, 'error': str(exc)})

    def _handle_save_image(self):
        try:
            try:
                length = int(self.headers.get('Content-Length', 0))
            except (TypeError, ValueError):
                raise ValueError('图片数据长度无效')
            if length <= 0 or length > _MIKE_IMAGE_EXPORT_MAX_BYTES:
                raise ValueError('图片为空或超过128MB，已取消保存')
            content_type = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
            if content_type != 'image/png':
                raise ValueError('仅支持保存PNG图片')
            content = self._read_body()
            if len(content) != length:
                raise ValueError('图片数据未完整接收')
            filename = unquote(self.headers.get('X-Mike-Image-Name', 'ocr_image.png'))
            self._send_json(200, _mike_save_image_export(content, filename))
        except Exception as exc:
            self._send_json(400, {'saved': False, 'error': str(exc)})

    def _handle_mike_app_downloads_v2(self):
        """Return only files whose names and times are in MikeOCR's own ledger."""
        try:
            query = parse_qs(urlsplit(self.path).query)
            try:
                limit = int((query.get('limit') or ['80'])[0])
            except (TypeError, ValueError):
                limit = 80
            limit = max(1, min(limit, 100))
            export_root = _pdfs_download_directory().resolve()
            with _MIKE_APP_DOWNLOAD_HISTORY_LOCK:
                history = _read_mike_app_download_history()
            recorded = []
            for entry in history:
                name = str(entry.get('name') or '').replace('\\', '/').rsplit('/', 1)[-1].strip()
                try:
                    timestamp = int(entry.get('time') or 0)
                except (TypeError, ValueError):
                    continue
                if name and timestamp > 0:
                    recorded.append((name, timestamp))
            files_by_name = {}
            for name, recorded_ms in recorded:
                candidate = (export_root / name).resolve(strict=False)
                if candidate.parent != export_root:
                    continue
                try:
                    stat = candidate.stat()
                    if not candidate.is_file() or candidate.name.startswith('.'):
                        continue
                except OSError:
                    continue
                modified_ms = int(stat.st_mtime * 1000)
                if abs(modified_ms - recorded_ms) > 10 * 60 * 1000:
                    continue
                files_by_name[candidate.name.casefold()] = {
                    'name': candidate.name,
                    'extension': candidate.suffix.lower(),
                    'sizeBytes': int(stat.st_size),
                    'modifiedMs': modified_ms,
                }
            files = list(files_by_name.values())
            files.sort(key=lambda item: (item['modifiedMs'], item['name'].lower()), reverse=True)
            self._send_json(200, {
                'folder': str(export_root),
                'files': files[:limit],
                'shown': min(len(files), limit),
                'total': len(files),
                'truncated': len(files) > limit,
            })
        except Exception as exc:
            self._send_json(500, {'error': f'无法读取下载列表：{exc}'})

    def _handle_open_mike_app_download(self):
        """Open one currently listed file, restricted to the app ledger and download root."""
        try:
            body = self._read_body()
            data = json.loads(body.decode('utf-8')) if body else {}
            if not isinstance(data, dict):
                raise ValueError('下载文件请求格式无效')
            self._send_json(200, _mike_open_app_download(data.get('name')))
        except Exception as exc:
            self._send_json(400, {'opened': False, 'error': f'无法打开下载文件：{exc}'})

    def _handle_export_searchable_pdf(self):
        """Build a verified local PDF-S from the original file and real OCR boxes."""
        try:
            content_length = int(self.headers.get('Content-Length', 0) or 0)
            if content_length > 512 * 1024 * 1024:
                self._send_json(413, {'error': 'PDF-S 导出数据超过512MB，请分批导出'})
                return
            body = self.rfile.read(content_length) if content_length > 0 else b''
            data = json.loads(body.decode('utf-8'))
            source_data = str(data.get('sourceData') or '')
            if ',' in source_data and source_data.lstrip().startswith('data:'):
                source_data = source_data.split(',', 1)[1]
            if not source_data:
                raise ValueError('缺少原始PDF或图像数据')
            raw = base64.b64decode(source_data, validate=False)
            if not raw:
                raise ValueError('原始文件数据为空')

            source_type = str(data.get('sourceType') or '').lower()
            source_name = str(data.get('sourceName') or 'source')
            save_to_downloads = bool(data.get('saveToDownloads'))
            output_name = _pdfs_safe_output_name(data.get('outputName'))
            pages = data.get('pages') or []
            if not isinstance(pages, list) or not pages:
                raise ValueError('没有可写入的真实OCR坐标页')

            page_blocks = {}
            page_texts = {}
            approximate_coordinate_pages = set()
            for entry in pages:
                try:
                    page_num = int(entry.get('page'))
                except Exception:
                    continue
                blocks = []
                engine = str(entry.get('engine') or 'ppocr_v6_local')
                approximate_coordinates = bool(entry.get('approximateCoordinates'))
                for block in entry.get('blocks') or []:
                    text = str(block.get('text') or '')
                    loc = block.get('location') or {}
                    block_source = str(loc.get('source') or block.get('source') or 'ocr')
                    is_mock = block_source.lower() == 'mockocr' or bool(block.get('mock')) or str(block.get('coordMode') or '').lower() == 'mock'
                    if is_mock and not approximate_coordinates:
                        raise ValueError(f'第{page_num}页使用了模拟坐标，但未声明为近似坐标导出')
                    try:
                        left = float(loc.get('left', 0))
                        top = float(loc.get('top', 0))
                        width = float(loc.get('width', 0))
                        height = float(loc.get('height', 0))
                    except Exception:
                        continue
                    if not text.strip() or width <= 0 or height <= 0:
                        continue
                    blocks.append({
                        'text': text,
                        'location': {
                            'left': left,
                            'top': top,
                            'width': width,
                            'height': height,
                            'normalized': bool(loc.get('normalized')),
                            'normBase': loc.get('normBase'),
                            'source': block_source,
                        },
                    })
                image_size = entry.get('imageSize') or entry.get('image_size') or []
                try:
                    image_size = (float(image_size[0]), float(image_size[1]))
                except Exception:
                    image_size = None
                intentional_blank = entry.get('blankAfterEdit') is True and not blocks
                if page_num > 0 and (blocks or intentional_blank) and image_size and image_size[0] > 0 and image_size[1] > 0:
                    page_blocks[page_num] = {
                        'blocks': blocks,
                        'image_size': image_size,
                        'engine': engine,
                        'text_orientation': entry.get('textOrientation') or entry.get('text_orientation') or '',
                        'approximate_coordinates': approximate_coordinates,
                    }
                    page_texts[page_num] = str(entry.get('text') or '')
                    if blocks and approximate_coordinates:
                        approximate_coordinate_pages.add(page_num)
            if not any(page.get('blocks') for page in page_blocks.values()):
                raise ValueError('OCR坐标无效，已拒绝生成伪双层PDF')

            with tempfile.TemporaryDirectory(prefix='mike_pdfs_', dir=str(_mike_pdf_temp_directory())) as temp_dir:
                temp_root = Path(temp_dir)
                source_pdf = temp_root / 'source.pdf'
                output_pdf = temp_root / 'verified_searchable.pdf'
                is_pdf = source_type == 'pdf' or source_name.lower().endswith('.pdf')
                if is_pdf:
                    source_pdf.write_bytes(raw)
                else:
                    import io
                    import fitz
                    from PIL import Image
                    with Image.open(io.BytesIO(raw)) as image:
                        width_px, height_px = image.size
                    image_doc = fitz.open()
                    page = image_doc.new_page(
                        width=max(72.0, width_px * 72.0 / 96.0),
                        height=max(72.0, height_px * 72.0 / 96.0),
                    )
                    page.insert_image(page.rect, stream=raw)
                    image_doc.save(str(source_pdf), garbage=4, deflate=True)
                    image_doc.close()

                # PDF·S 文字层只依赖 PyMuPDF，走独立模块后在线模式（无本地 OCR
                # 组件、无 batch_ocr 目录）也能导出，不用再拉整个 batch_processor。
                from guji_ocr.services.dual_pdf import _generate_dual_pdf
                pdfs_error = {}
                if not _generate_dual_pdf(
                    str(source_pdf),
                    page_texts,
                    page_blocks,
                    output_path=str(output_pdf),
                    error_detail=pdfs_error,
                ):
                    detail = str(pdfs_error.get('error') or '').strip()
                    raise RuntimeError(detail or '双层PDF文字层校验失败，未生成文件')
                payload = output_pdf.read_bytes()

            if save_to_downloads:
                export_dir = _pdfs_download_directory()
                saved_path = _pdfs_unique_output_path(export_dir, output_name)
                temp_path = saved_path.with_name(f'.{saved_path.name}.{uuid.uuid4().hex}.tmp')
                try:
                    temp_path.write_bytes(payload)
                    os.replace(temp_path, saved_path)
                finally:
                    try:
                        temp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                try:
                    _record_mike_app_download(saved_path.name)
                except Exception as record_error:
                    print(f'[下载中心] PDF·S 已保存但无法写入本软件下载清单：{record_error}', file=sys.stderr)
                self._send_json(200, {
                    'validated': True,
                    'savedPath': str(saved_path),
                    'fileName': saved_path.name,
                    'pages': len(page_blocks),
                    'textLayerPages': sum(1 for info in page_blocks.values() if info.get('blocks')),
                    'approximateCoordinatePages': len(approximate_coordinate_pages),
                    'sizeBytes': len(payload),
                })
                return

            self.send_response(200)
            self._send_cors_origin()
            self.send_header('Content-Type', 'application/pdf')
            self.send_header('Content-Disposition', 'attachment; filename="verified_searchable.pdf"')
            self.send_header('X-Mike-PdfS-Validated', '1')
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(payload)
            self.close_connection = True
        except Exception as exc:
            self._send_json(422, {'error': str(exc), 'message': '双层PDF生成失败，未输出不准确的文字层'})

    # ----- 通用代理转发 -----
    def _proxy(self, method):
        # Keep API keys and signed URLs out of access-log paths for new clients.
        # Retain the path form for compatibility with older desktop pages.
        target = self.headers.get('X-Mike-Upstream-Url', '').strip() or self.path.lstrip('/')
        if not target.startswith('http'):
            # 根路径与 /health 返回短连接 200，避免健康检查占住单线程连接。
            if self.path.split('?', 1)[0] in ('/', '', '/health'):
                payload = b'OCR Server is running'
                self.send_response(200)
                self._send_cors_origin()
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.send_header('Content-Length', str(len(payload)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(payload)
                self.close_connection = True
            else:
                self._send_json(400, {'error': 'target must start with http'})
            return

        body = self._read_body()
        try:
            req = urllib.request.Request(target, data=body or None, method=method)
            for h, v in self.headers.items():
                hl = h.lower()
                if not any(hl.startswith(p) for p in ('sec-',)) and hl not in HOP_BY_HOP:
                    req.add_header(h, v)
            upstream_host = (urlsplit(target).hostname or '').lower()
            upstream_timeout = (
                HUNYUAN_PROXY_UPSTREAM_TIMEOUT_SECONDS
                if upstream_host in HUNYUAN_PROXY_HOSTS
                else PROXY_DEFAULT_UPSTREAM_TIMEOUT_SECONDS
            )
            with urllib.request.urlopen(req, timeout=upstream_timeout, context=_get_ssl_context()) as resp:
                self.send_response(resp.status)
                self._cors()
                for k, v in resp.getheaders():
                    if _should_forward_response_header(k):
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(resp.read())
        except urllib.error.HTTPError as e:
            self.send_response(e.code)
            self._cors()
            for k, v in e.headers.items():
                if _should_forward_response_header(k):
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(e.read())
        except Exception as e:
            self._send_json(502, {'error': str(e)})

    # ----- 存储图片（供前端上传到 OSS） -----
    def _store_image(self):
        body = self._read_body()
        try:
            data = json.loads(body.decode('utf-8'))
            upload_url = data.get('url', '')
            file_data = data.get('data', '')
            raw = base64.b64decode(file_data)
            try:
                upload_host = urlsplit(upload_url).hostname or '<unknown>'
            except Exception:
                upload_host = '<unknown>'
            print('[MinerU_upload] 上传目标主机:', upload_host)
            print('[MinerU_upload] data_size:', len(raw))
            # OSS签名通常不含Content-Type，发送空Content-Type以匹配签名
            req = urllib.request.Request(upload_url, data=raw, method='PUT')
            req.add_header('Content-Type', '')
            req.add_header('Content-Length', str(len(raw)))
            print('[MinerU_upload] 发送PUT请求到OSS...')
            with urllib.request.urlopen(req, timeout=120, context=_get_ssl_context()) as resp:
                print('[MinerU_upload] 成功, status:', resp.status)
                self.send_response(resp.status)
                self._cors()
                for k in ('content-type', 'content-length', 'etag'):
                    if k in resp.headers:
                        self.send_header(k, resp.headers[k])
                self.end_headers()
                self.wfile.write(resp.read())
        except urllib.error.HTTPError as e:
            err_body = e.read() if hasattr(e, 'read') else b''
            err_body_str = err_body.decode('utf-8', errors='replace')[:500] if err_body else ''
            print('[MinerU_upload] OSS HTTP错误:', e.code, str(e)[:200])
            print('[MinerU_upload] OSS响应体:', err_body_str)
            self._send_json(502, {'error': 'OSS HTTP ' + str(e.code), 'detail': err_body_str})
        except Exception as e:
            print('[MinerU_upload] 异常:', str(e)[:300])
            self._send_json(502, {'error': str(e)})

    # ========== 直连 PaddleOCR ==========
    def _handle_ocr_direct(self):
        """前端直连接口 — 输出可关联的端到端阶段耗时。"""
        request_started = time.perf_counter()
        received_at_ms = int(time.time() * 1000)
        request_id = uuid.uuid4().hex[:10]
        _trace(request_id, '请求到达', request_started, content_length=self.headers.get('Content-Length', '0'))
        body = self._read_body()
        body_ready = time.perf_counter()
        _trace(request_id, '请求体读取完成', request_started, bytes=len(body), duration=f'{body_ready - request_started:.3f}s')
        local_request_registered = False
        try:
            data = json.loads(body.decode('utf-8'))
            request_id = str(data.get('clientRequestId') or request_id)[:96]
            client_started_at = data.get('clientStartedAt')
            client_fetch_started_at = data.get('clientFetchStartedAt')
            click_delay = received_at_ms - int(client_started_at) if isinstance(client_started_at, (int, float)) else '-'
            fetch_delay = received_at_ms - int(client_fetch_started_at) if isinstance(client_fetch_started_at, (int, float)) else '-'
            image_data = data.get('image', '')
            model = data.get('model', 'PP-OCRv5')
            token = data.get('token', '')
            profile = data.get('profile')
            # New UI clients always send an explicit boolean. Keep omitted fields
            # as None for compatibility with older batch/direct clients, whose
            # historical Medium default still performs interlinear review.
            interlinear_refine = (
                _json_bool(data.get('interlinearRefine'), False)
                if 'interlinearRefine' in data
                else None
            )
            _trace(
                request_id,
                'JSON解析完成',
                request_started,
                model=model,
                profile=profile,
                interlinear_refine=interlinear_refine,
                click_to_server_ms=click_delay,
                fetch_to_server_ms=fetch_delay,
            )
            if ',' in image_data:
                base64_str = image_data.split(',', 1)[1]
            else:
                base64_str = image_data

            if model == 'PP-OCRv6 (本地)':
                if NO_LOCAL_OCR:
                    self._send_json(503, {
                        'error': '此版本未包含本地OCR组件，请选择在线OCR模型',
                        'code': 'LOCAL_OCR_UNAVAILABLE',
                    })
                    return
                decode_started = time.perf_counter()
                raw = base64.b64decode(base64_str)
                decoded_at = time.perf_counter()
                _trace(request_id, 'Base64解码完成', request_started, image_bytes=len(raw), duration=f'{decoded_at - decode_started:.3f}s')
                from batch_ocr.runtime_coordination import interactive_local_ocr
                from guji_ocr.services.ppocr_worker_pool import (
                    PPOCRWorkerCancelled,
                    PPOCRWorkerRemoteError,
                    PPOCRWorkerTimeout,
                    PPOCRWorkerUnavailable,
                    get_ppocr_worker_pool,
                )
                engine_started = time.perf_counter()
                profile_key = _local_ocr_profile_key(profile)
                profile_lock = _LOCAL_OCR_REQUEST_LOCKS[profile_key]
                pool = get_ppocr_worker_pool(start=False)
                previous_request_id = _register_latest_local_ocr_request(request_id)
                local_request_registered = True
                if previous_request_id and previous_request_id != request_id:
                    interrupted = pool.cancel_request(previous_request_id)
                    _trace(
                        request_id,
                        '新请求淘汰旧本地OCR请求',
                        request_started,
                        previous_request_id=previous_request_id,
                        worker_interrupted=interrupted,
                    )
                _trace(request_id, '等待PP-OCRv6档位推理锁', request_started, profile_lock=profile_key)
                worker_result = None
                try:
                    with profile_lock:
                        lock_acquired = time.perf_counter()
                        if not _is_latest_local_ocr_request(request_id):
                            pool.cancel_request(request_id)
                            raise PPOCRWorkerCancelled(
                                f'request {request_id} was superseded while waiting for the inference lock'
                            )
                        _trace(
                            request_id,
                            '进入隔离PP-OCRv6工作进程',
                            request_started,
                            profile_lock=profile_key,
                            queue=f'{lock_acquired - engine_started:.3f}s',
                        )
                        with interactive_local_ocr():
                            # Startup warmup now runs in the background. Do not call
                            # pool.start() here: recognize() lazily starts only the
                            # selected worker if warmup has not completed yet.
                            worker_result = pool.recognize(
                                raw,
                                profile,
                                request_id,
                                interlinear_refine=interlinear_refine,
                            )
                            meta = worker_result.meta
                except PPOCRWorkerCancelled as exc:
                    _trace(request_id, '本地OCR请求已被新请求淘汰', request_started, detail=str(exc))
                    self._send_json(409, {
                        'requestId': request_id,
                        'error': '本地OCR请求已被更新的识别任务取消。',
                        'cancelled': True,
                        'superseded': True,
                    })
                    return
                except PPOCRWorkerRemoteError as exc:
                    _trace(
                        request_id,
                        'PP-OCRv6工作进程返回错误',
                        request_started,
                        error_type=exc.error_type,
                        detail=str(exc),
                    )
                    if exc.payload:
                        payload = dict(exc.payload)
                        payload.setdefault('requestId', request_id)
                        self._send_json(409, payload)
                    else:
                        self._send_json(500, {'requestId': request_id, 'error': str(exc)})
                    return
                except (PPOCRWorkerTimeout, PPOCRWorkerUnavailable) as exc:
                    _trace(request_id, 'PP-OCRv6工作进程异常，本次请求已终止', request_started, detail=str(exc))
                    if '模型未安装' in str(exc) or 'LOCAL_MODEL_UNAVAILABLE' in str(exc):
                        message = str(exc)
                        if '其他功能不受影响' not in message:
                            message += '；软件的其他功能不受影响。'
                        self._send_json(409, {
                            'requestId': request_id,
                            'error': str(exc),
                            'message': message,
                            'code': 'LOCAL_MODEL_UNAVAILABLE',
                            'other_features_available': True,
                            'freshWorkerOnNextRequest': False,
                        })
                        return
                    self._send_json(504, {
                        'requestId': request_id,
                        'error': '本地OCR本次推理异常，已停止异常工作进程以避免继续等待。请再次识别；下一次将自动启动全新进程。若仍发生，' + _local_ocr_diagnostic_hint(),
                        'detail': str(exc),
                        'workerRestarted': False,
                        'freshWorkerOnNextRequest': True,
                    })
                    return
                engine_finished = time.perf_counter()
                blocks = meta.get('blocks') or []
                position_blocks = meta.get('position_blocks') or meta.get('word_blocks') or blocks
                _trace(
                    request_id,
                    'PP-OCRv6引擎完成',
                    request_started,
                    engine=f'{engine_finished - engine_started:.3f}s',
                    engine_total=meta.get('total_elapsed_seconds'),
                    predict=meta.get('elapsed_seconds'),
                    variant=meta.get('model_variant'),
                    boxes=len(blocks),
                    worker_role=worker_result.role if worker_result else '-',
                    worker_pid=worker_result.pid if worker_result else '-',
                    worker_generation=worker_result.generation if worker_result else '-',
                    worker_retried=worker_result.retried if worker_result else False,
                    worker_elapsed=f'{worker_result.worker_elapsed:.3f}s' if worker_result else '-',
                    worker_soft_extended=(
                        worker_result.soft_timeout_extended if worker_result else False
                    ),
                    worker_soft_limit=(
                        worker_result.soft_timeout_seconds if worker_result else None
                    ),
                    worker_hard_limit=(
                        worker_result.hard_timeout_seconds if worker_result else None
                    ),
                    worker_cpu_threads=worker_result.cpu_threads if worker_result else None,
                    worker_native_threads=worker_result.native_threads if worker_result else None,
                    worker_safe_mode=worker_result.safe_mode if worker_result else False,
                    timings=json.dumps(meta.get('timings') or {}, ensure_ascii=False),
                )
                payload = {
                    'requestId': request_id,
                    'text': meta.get('text') or '未识别到文字',
                    'results': position_blocks,
                    'rawResults': blocks,
                    'coordMode': 'adjusted' if position_blocks else 'mock',
                    'imageSize': meta.get('image_size'),
                    'inferenceImageSize': meta.get('inference_image_size'),
                    'inputResized': bool(meta.get('input_resized')),
                    'inputMaxSideLen': meta.get('input_max_side_len'),
                    'inputMaxWidth': meta.get('input_max_width'),
                    'profile': meta.get('profile'),
                    'profileLabel': meta.get('profile_label'),
                    'modelVariant': meta.get('model_variant'),
                    'modelName': meta.get('model_name'),
                    'detLimitSideLen': meta.get('det_limit_side_len'),
                    'interlinearRefine': bool(meta.get('interlinear_refine_enabled')),
                    'elapsedSeconds': meta.get('elapsed_seconds'),
                    'totalElapsedSeconds': meta.get('total_elapsed_seconds'),
                    'engineTimings': meta.get('timings'),
                    'layoutUpgraded': meta.get('layout_upgraded'),
                    'interlinearRefined': meta.get('interlinear_refined'),
                    'interlinearRefinements': meta.get('interlinear_refinements'),
                    'workerRole': worker_result.role if worker_result else None,
                    'workerPid': worker_result.pid if worker_result else None,
                    'workerGeneration': worker_result.generation if worker_result else None,
                    'workerElapsedSeconds': (
                        round(worker_result.worker_elapsed, 3) if worker_result else None
                    ),
                    'workerRetried': worker_result.retried if worker_result else False,
                    'workerSoftTimeoutExtended': (
                        worker_result.soft_timeout_extended if worker_result else False
                    ),
                    'workerSoftTimeoutSeconds': (
                        worker_result.soft_timeout_seconds if worker_result else None
                    ),
                    'workerHardTimeoutSeconds': (
                        worker_result.hard_timeout_seconds if worker_result else None
                    ),
                    'workerCpuThreads': worker_result.cpu_threads if worker_result else None,
                    'workerNativeThreads': worker_result.native_threads if worker_result else None,
                    'workerSafeMode': worker_result.safe_mode if worker_result else False,
                }
                response_started = time.perf_counter()
                payload['serverTimings'] = {
                    'bodyReadSeconds': round(body_ready - request_started, 3),
                    'decodeSeconds': round(decoded_at - decode_started, 3),
                    'queueSeconds': round(lock_acquired - engine_started, 3),
                    'workerSeconds': (
                        round(worker_result.worker_elapsed, 3) if worker_result else None
                    ),
                    'engineSeconds': round(engine_finished - engine_started, 3),
                    'beforeResponseSeconds': round(response_started - request_started, 3),
                }
                self._send_json(200, payload)
                response_finished = time.perf_counter()
                _trace(request_id, '响应写回完成', request_started, write=f'{response_finished - response_started:.3f}s', total=f'{response_finished - request_started:.3f}s')
                return
            if model in ('PaddleOCR-VL-1.6', 'PaddleOCR-VL-1.8'):
                # VL 默认走 Spotting，返回行级四点坐标。
                result = self._ocr_v2(base64_str, token, model, spotting=True)
            elif model in ('PP-StructureV3', 'PP-OCRv6'):
                result = self._ocr_v2(base64_str, token, model)
            else:
                url = PADDLE_V1_URLS.get(model, list(PADDLE_V1_URLS.values())[0])
                result = self._ocr_v1(base64_str, token, model, url)

            self._send_json(200, result)
        except Exception as e:
            _trace(request_id, '请求失败', request_started, error=repr(e))
            self._send_json(500, {'requestId': request_id, 'error': str(e)})
        finally:
            if local_request_registered:
                _finish_local_ocr_request(request_id)

    # ========== FireRed-OCR ==========
    def _guess_image_suffix_mime(self, image_bytes, data_url=''):
        hint = (data_url or '').split(';', 1)[0].lower()
        if 'image/png' in hint or image_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
            return '.png', 'image/png'
        if 'image/jpeg' in hint or 'image/jpg' in hint or image_bytes.startswith(b'\xff\xd8\xff'):
            return '.jpg', 'image/jpeg'
        return '.jpg', 'image/jpeg'

    def _firered_upload_file(self, file_path):
        """Upload a local file to the Gradio 5 file endpoint and return its remote temp path."""
        boundary = '----MikeFireRed' + str(int(time.time() * 1000))
        filename = os.path.basename(file_path)
        with open(file_path, 'rb') as f:
            file_bytes = f.read()
        _, mime_type = self._guess_image_suffix_mime(file_bytes, '')
        body = (
            f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'
            f'Content-Type: {mime_type}\r\n\r\n'
        ).encode('utf-8') + file_bytes + f'\r\n--{boundary}--\r\n'.encode('utf-8')
        req = urllib.request.Request(
            'https://dotsocr.xiaohongshu.com/gradio_api/upload',
            data=body,
            headers={'Content-Type': f'multipart/form-data; boundary={boundary}'},
            method='POST'
        )
        with urllib.request.urlopen(req, timeout=60, context=_get_ssl_context()) as resp:
            uploaded = json.loads(resp.read().decode('utf-8'))
        if not uploaded:
            raise Exception('FireRed 上传图片失败：远端未返回临时文件路径')
        return uploaded[0], len(file_bytes), filename, mime_type

    def _firered_call(self, api_name, payload, timeout=180):
        """Call a queued Gradio 5 endpoint; dotsOCR does not expose /info for gradio_client."""
        session_hash = uuid.uuid4().hex[:12]
        req = urllib.request.Request(
            'https://dotsocr.xiaohongshu.com/gradio_api/queue/join',
            data=json.dumps({
                'data': payload,
                'event_data': None,
                'fn_index': 6 if api_name.lstrip('/') == '_run_inference_and_unlock' else None,
                'trigger_id': None,
                'session_hash': session_hash
            }, ensure_ascii=False).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST'
        )
        with urllib.request.urlopen(req, timeout=60, context=_get_ssl_context()) as resp:
            event_id = json.loads(resp.read().decode('utf-8')).get('event_id')
        if not event_id:
            raise Exception('FireRed 提交任务失败：未返回 event_id')

        result_data = None
        event_url = f'https://dotsocr.xiaohongshu.com/gradio_api/queue/data?session_hash={session_hash}'
        deadline = time.time() + timeout
        req = urllib.request.Request(event_url, method='GET')
        with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
            while time.time() < deadline:
                raw_line = resp.readline()
                if not raw_line:
                    break
                line = raw_line.decode('utf-8', 'replace').strip()
                if not line:
                    continue
                if not line.startswith('data:'):
                    continue
                text = line.split(':', 1)[1].strip()
                if not text:
                    continue
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue
                msg = data.get('msg')
                if msg == 'process_completed':
                    if not data.get('success', False):
                        raise Exception('FireRed 远端任务失败')
                    result_data = data.get('output', {}).get('data')
                    break
                if msg == 'process_generating':
                    maybe_data = data.get('output', {}).get('data')
                    if maybe_data:
                        result_data = maybe_data
        return result_data

    def _handle_firered_ocr(self):
        """FireRed-OCR（小红书 dotsOCR）：直接调用 Gradio 5 REST API。"""
        body = self._read_body()
        try:
            data = json.loads(body.decode('utf-8'))
            image_data = data.get('image', '')
            if ',' in image_data:
                base64_str = image_data.split(',')[1]
            else:
                base64_str = image_data

            import tempfile, base64 as b64mod, os as osmod
            img_bytes = b64mod.b64decode(base64_str)
            suffix, mime_type = self._guess_image_suffix_mime(img_bytes, image_data)
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
            tmp.write(img_bytes)
            tmp.close()

            try:
                firered_model = data.get('model', 'dots.mocr')
                print(f'[FireRed] 使用模型: {firered_model}', flush=True)
                print('[FireRed] 上传图片到 dotsOCR...', flush=True)
                remote_path, file_size, filename, remote_mime = self._firered_upload_file(tmp.name)
                file_obj = {
                    'path': remote_path,
                    'orig_name': filename,
                    'size': file_size,
                    'mime_type': remote_mime or mime_type,
                    'meta': {'_type': 'gradio.FileData'}
                }
                state = {
                    'processing_results': {
                        'original_image': None, 'processed_image': None, 'layout_result': None,
                        'markdown_content': None, 'cells_data': None, 'temp_dir': None,
                        'session_id': None, 'result_paths': None, 'pdf_results': None
                    },
                    'pdf_cache': {
                        'images': [], 'current_page': 0, 'total_pages': 0,
                        'file_type': None, 'is_parsed': False, 'results': []
                    },
                    'auto_custom_prompt': None
                }
                print('[FireRed] 已上传，提交推理任务...', flush=True)
                result = self._firered_call('/_run_inference_and_unlock', [
                    state,
                    '',  # 示例图片下拉（留空）
                    file_obj,
                    'prompt_layout_all_en',
                    firered_model,
                    3136,
                    4194304,
                    True,
                    'Please output the text content from the image.'
                ])
                if isinstance(result, dict) and 'data' in result:
                    result = result.get('data')
                if result is None:
                    raise Exception('FireRed 远端没有返回识别结果')
                print(f'[FireRed] 推理完成，返回类型={type(result).__name__} 长={len(result) if hasattr(result, "__len__") else "?"}', flush=True)
                # 输出所有索引的前200字以便定位
                for _ri in range(min(len(result), 9)):
                    _rv = str(result[_ri]) if result[_ri] is not None else ''
                    print(f'[FireRed]  result[{_ri}] len={len(_rv)} 前200字={_rv[:200]}', flush=True)
                # 尝试多个可能的输出索引
                raw = ''
                def _is_useful_firered_text(value):
                    text = str(value or '').strip()
                    if len(text) <= 10:
                        return False
                    bad_markers = [
                        "'__type__': 'update'", '"__type__": "update"',
                        "'meta': {'_type': 'gradio.FileData'}", '"_type": "gradio.FileData"',
                        'data:image/png;base64', 'data:image/jpeg;base64',
                        '**Image Information:**'
                    ]
                    return not any(marker in text for marker in bad_markers)
                for _ri in [3, 6, 2, 1, 4, 0]:
                    if _ri < len(result) and result[_ri]:
                        _v = str(result[_ri])
                        if _is_useful_firered_text(_v):
                            raw = _v
                            print(f'[FireRed] 选用 result[{_ri}] 作为原始数据', flush=True)
                            break
                import re as _re
                coords = []
                display_text = raw
                info_text = str(result[1]) if isinstance(result, list) and len(result) > 1 else ''
                original_size = None
                model_size = None
                m_orig = _re.search(r'Original Size:\s*(\d+)\s*x\s*(\d+)', info_text, _re.I)
                m_model = _re.search(r'Model Input Size:\s*(\d+)\s*x\s*(\d+)', info_text, _re.I)
                if m_orig:
                    original_size = {'width': int(m_orig.group(1)), 'height': int(m_orig.group(2))}
                if m_model:
                    model_size = {'width': int(m_model.group(1)), 'height': int(m_model.group(2))}
                sx = sy = 1.0
                if original_size and model_size and model_size.get('width') and model_size.get('height'):
                    sx = original_size['width'] / model_size['width']
                    sy = original_size['height'] / model_size['height']
                # JSON模式：解析bbox坐标（dots.mocr-svg 已移除，速度太慢）
                json_match = _re.search(r'(\[[\s\S]*\]|\{[\s\S]*\})', raw)
                if json_match:
                    try:
                        parsed = json.loads(json_match.group(1))
                        items = parsed if isinstance(parsed, list) else (parsed.get('elements') or parsed.get('items') or parsed.get('results') or [])
                        if not isinstance(items, list):
                            items = [items]
                        # 调试：检查前几个坐标判断是否为归一化值
                        for _di in range(min(3, len(items))):
                            _bbox = items[_di].get('bbox') or items[_di].get('location') or items[_di].get('box') or []
                            if _bbox:
                                print(f'[FireRed] 坐标样例{_di}: {_bbox}', flush=True)
                        text_parts = []
                        for it in items:
                            txt = it.get('text') or it.get('content') or ''
                            bbox = it.get('bbox') or it.get('location') or it.get('box') or []
                            if bbox and len(bbox) >= 4:
                                x1, y1, x2, y2 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
                                coords.append({'text': txt, 'location': {
                                    'left': x1 * sx,
                                    'top': y1 * sy,
                                    'width': (x2 - x1) * sx,
                                    'height': (y2 - y1) * sy,
                                    'normalized': False,
                                    'source': 'firered-adjusted'
                                }})
                            if txt:
                                text_parts.append(txt)
                        if text_parts:
                            display_text = '\n'.join(text_parts)
                    except Exception:
                        pass
                coord_mode = 'adjusted' if coords else 'mock'
                self._send_json(200, {
                    'text': display_text,
                    'results': coords,
                    'rawResults': coords,
                    'coordMode': coord_mode,
                    'originalSize': original_size,
                    'modelInputSize': model_size
                })
            finally:
                osmod.unlink(tmp.name)
        except Exception as e:
            self._send_json(500, {'error': str(e)})

    def _ocr_v1(self, base64_str, token, model, url):
        """V1 同步 — 一次请求得结果（最快！）"""
        body = json.dumps({
            "file": base64_str, "fileType": 1,
            "useDocOrientationClassify": True,
            "useDocUnwarping": True,
            "useChartRecognition": False,
            "useTextlineOrientation": True,
            "textDetLimitType": "min",
            "textDetLimitSideLen": 64,
            "textDetThresh": 0.3,
            "textDetBoxThresh": 0.6,
            "textDetUnclipRatio": 1.5,
            "textRecScoreThresh": 0,
            "parseLanguage": "default"
        }).encode()
        headers = {'Authorization': f'token {token}', 'Content-Type': 'application/json'}
        req = urllib.request.Request(url, data=body, headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=60, context=_get_ssl_context()) as resp:
            data = json.loads(resp.read())

        text, results = '', []
        # collect ocrResults with coordinates
        ocr_items = []
        for ocr in data.get('result', {}).get('ocrResults', []):
            p = ocr.get('prunedResult', {})
            if p.get('rec_texts'):
                texts = p['rec_texts']
                boxes = (p.get('rec_boxes') or p.get('rec_polys') or p.get('dt_polys') or
                         ocr.get('boxes') or ocr.get('location') or [])
                for k, t in enumerate(texts):
                    if not t: continue
                    loc = None
                    if k < len(boxes) and boxes[k]:
                        box = boxes[k]
                        try:
                            if isinstance(box, (list, tuple)) and len(box) >= 2:
                                if isinstance(box[0], (list, tuple)):
                                    xs = [pt[0] for pt in box if isinstance(pt, (list, tuple))]
                                    ys = [pt[1] for pt in box if isinstance(pt, (list, tuple))]
                                    if xs and ys:
                                        loc = {'left': min(xs), 'top': min(ys), 'width': max(xs)-min(xs), 'height': max(ys)-min(ys)}
                                else:
                                    loc = {'left': box[0], 'top': box[1]}
                                    if len(box) >= 4:
                                        loc['width'] = box[2]
                                        loc['height'] = box[3]
                        except:
                            pass
                    ocr_items.append({'text': t.strip().rstrip(','), 'location': loc})
        # sort: top-to-bottom with Y clustering, left-to-right within same cluster
        if ocr_items:
            has_loc = sum(1 for it in ocr_items if it['location'] and it['location'].get('top') is not None)
            if has_loc > 1:
                avg_h = sum(it['location']['height'] for it in ocr_items if it['location'] and it['location'].get('height')) / max(has_loc, 1)
                y_step = max(avg_h * 0.6, 5)
                ocr_items.sort(key=lambda it: (int((it['location']['top'] if it['location'] else 0) / y_step),
                                                it['location']['left'] if it['location'] else 0))
        for it in ocr_items:
            text += ('\n' if text else '') + it['text']
            results.append({'text': it['text'], 'location': it['location']})
        # layoutParsingResults（VL-1.5等模型返回markdown文本）
        for lr in data.get('result', {}).get('layoutParsingResults', []):
            t = lr.get('markdown', {}).get('text', '')
            if t:
                # VL1.5 逐字识别可能带逗号分隔，去除
                t = t.replace(',', '')
                text += ('\n\n' if text else '') + t
        # words_result
        for wr in data.get('words_result', []):
            text += ('\n' if text else '') + wr['words']
            results.append({'text': wr['words'], 'location': wr.get('location')})
        if not text:
            text = data.get('text', '') or data.get('result', {}).get('text', '')
        return {'text': text or '未识别到文字', 'results': results}

    def _ocr_v2(self, base64_str, token, model, spotting=False):
        """V2 异步 — 提交任务轮询。spotting=True 时请求 VL 行级四点坐标。"""
        raw = base64.b64decode(base64_str)
        extension, mime_type = _detect_upload_image_format(raw)
        boundary = f'----Boundary{int(time.time() * 1000)}'
        optional_payload = {
            'useDocOrientationClassify': False,
            'useDocUnwarping': False,
            'useChartRecognition': False,
        }
        if spotting:
            # promptLabel 仅在 useLayoutDetection=False 时生效；此时 markdown 为空，
            # 文本需从 spotting_res.rec_texts 组装。
            optional_payload.update({
                'useLayoutDetection': False,
                'promptLabel': 'spotting',
                'temperature': 0,
            })
        optional_json = json.dumps(optional_payload, separators=(',', ':'))
        # model 即真实模型名（VL1.6 / VL1.8），直接提交。
        request_model = model
        parts = (
            f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="file"; filename="image.{extension}"\r\n'
            f'Content-Type: {mime_type}\r\n\r\n'
        ).encode() + raw + (
            f'\r\n--{boundary}\r\n'
            f'Content-Disposition: form-data; name="model"\r\n\r\n'
            f'{request_model}\r\n'
            f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="optionalPayload"\r\n\r\n'
            f'{optional_json}\r\n'
            f'--{boundary}--\r\n'
        ).encode()

        clean_token = token.strip().strip('"\'')
        for prefix in ('Bearer ', 'bearer ', 'token ', 'Token '):
            if clean_token.startswith(prefix):
                clean_token = clean_token[len(prefix):].strip()
        headers = {
            'Authorization': f'Bearer {clean_token}',
            'Content-Type': f'multipart/form-data; boundary={boundary}',
        }
        req = urllib.request.Request(PADDLE_V2_URL, data=parts, headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=60, context=_get_ssl_context()) as resp:
            jd = json.loads(resp.read())
        job_id = jd['data']['jobId']

        for _ in range(60):
            time.sleep(2)
            pr = urllib.request.Request(f'{PADDLE_V2_URL}/{job_id}',
                                         headers={'Authorization': f'Bearer {clean_token}'})
            with urllib.request.urlopen(pr, timeout=30, context=_get_ssl_context()) as prr:
                pd = json.loads(prr.read())
            s = pd['data']['state']
            if s == 'done':
                jl_url = pd['data']['resultUrl']['jsonUrl']
                print(f'[ocr_server] V2 done, jsonl_url: {jl_url[:100]}...', flush=True)
                with urllib.request.urlopen(jl_url, timeout=30, context=_get_ssl_context()) as jlr:
                    jl = jlr.read().decode('utf-8')
                print(f'[ocr_server] V2 jsonl 行数: {len(jl.strip().splitlines())}, 总长: {len(jl)}', flush=True)
                layout_text_parts = []
                layout_results = []
                fine_items = []

                def _bbox_to_location(box, source='paddle_v2_rec'):
                    if not isinstance(box, (list, tuple)) or len(box) < 2:
                        return None
                    try:
                        if isinstance(box[0], (list, tuple)):
                            xs = [float(pt[0]) for pt in box if isinstance(pt, (list, tuple)) and len(pt) >= 2]
                            ys = [float(pt[1]) for pt in box if isinstance(pt, (list, tuple)) and len(pt) >= 2]
                            if not xs or not ys:
                                return None
                            left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
                        elif len(box) >= 4:
                            # Paddle V2 rec_boxes is [x1, y1, x2, y2], not [x, y, w, h].
                            left, top, right, bottom = map(float, box[:4])
                        else:
                            return None
                        if right <= left or bottom <= top:
                            return None
                        return {
                            'left': left, 'top': top,
                            'width': right - left, 'height': bottom - top,
                            'normalized': False, 'source': source
                        }
                    except Exception:
                        return None

                for line in jl.strip().split('\n'):
                    if not line.strip():
                        continue
                    parsed = json.loads(line)
                    result_obj = parsed.get('result', {})
                    print(f'[ocr_server] V2 jsonl 行 keys: {list(parsed.keys())}', flush=True)
                    if result_obj:
                        print(f'[ocr_server] result keys: {list(result_obj.keys())}', flush=True)

                    # Spotting opt-in: VL 原生文本行四点坐标。markdown/parsing_res_list
                    # 在该模式下为空，文本必须从 spotting_res.rec_texts 组装。
                    if spotting:
                        for r in result_obj.get('layoutParsingResults', []):
                            pruned = r.get('prunedResult', {}) or {}
                            sp = pruned.get('spotting_res') or r.get('spotting_res') or {}
                            texts = sp.get('rec_texts') or []
                            polys = sp.get('rec_polys') or []
                            for idx, raw_text in enumerate(texts):
                                txt = str(raw_text or '').strip()
                                poly = polys[idx] if idx < len(polys) else None
                                loc = _bbox_to_location(poly, source='paddle_v2_spotting')
                                if not txt or not loc:
                                    continue
                                item = {'text': txt, 'location': loc}
                                if (isinstance(poly, (list, tuple)) and poly
                                        and isinstance(poly[0], (list, tuple))):
                                    item['polygon'] = [
                                        [float(pt[0]), float(pt[1])]
                                        for pt in poly
                                        if isinstance(pt, (list, tuple)) and len(pt) >= 2
                                    ]
                                fine_items.append(item)

                    # Fine OCR coordinates: this is the verified PP-OCRv6 text-layer source.
                    for ocr in result_obj.get('ocrResults', []):
                        pruned = ocr.get('prunedResult', {}) or {}
                        texts = pruned.get('rec_texts') or []
                        boxes = (
                            pruned.get('dt_polys') or pruned.get('rec_polys') or pruned.get('rec_boxes') or
                            ocr.get('dt_polys') or ocr.get('rec_polys') or ocr.get('rec_boxes') or ocr.get('boxes') or []
                        )
                        for idx, raw_text in enumerate(texts):
                            txt = str(raw_text or '').strip().rstrip(',')
                            if not txt:
                                continue
                            loc = _bbox_to_location(boxes[idx]) if idx < len(boxes) else None
                            if loc:
                                fine_items.append({'text': txt, 'location': loc})

                    # Keep layout parsing only as a fallback when PP-OCRv6 has no fine boxes,
                    # and as the normal path for the other V2 document parsers.
                    for r in result_obj.get('layoutParsingResults', []):
                        pruned = r.get('prunedResult', {}) or {}
                        blocks = list(pruned.get('parsing_res_list') or [])
                        if blocks:
                            blocks.sort(key=lambda b: -(b['block_bbox'][0] + b['block_bbox'][2]) / 2 if b.get('block_bbox') else 0)
                            block_texts = []
                            for b in blocks:
                                bc = (b.get('block_content', '') or '').rstrip('\n')
                                if not bc:
                                    continue
                                block_texts.append(bc)
                                bb = b.get('block_bbox')
                                if bb and len(bb) >= 4:
                                    layout_results.append({'text': bc, 'location': {
                                        'left': bb[0], 'top': bb[1],
                                        'width': bb[2] - bb[0], 'height': bb[3] - bb[1],
                                        'normalized': False, 'source': 'paddle_v2_layout'
                                    }})
                            if block_texts:
                                layout_text_parts.append('\n'.join(block_texts))
                        else:
                            mt = r.get('markdown', {}).get('text', '')
                            if mt:
                                layout_text_parts.append(mt)

                if (spotting or model == 'PP-OCRv6') and fine_items:
                    tall_count = sum(1 for it in fine_items if it['location']['height'] > it['location']['width'] * 1.2)
                    is_vertical = tall_count >= max(1, int(len(fine_items) * 0.45 + 0.999))
                    if is_vertical:
                        fine_items.sort(key=lambda it: (-(it['location']['left'] + it['location']['width'] / 2.0), it['location']['top']))
                    else:
                        fine_items.sort(key=lambda it: (it['location']['top'] + it['location']['height'] / 2.0, it['location']['left']))
                    text = '\n'.join(it['text'] for it in fine_items)
                    results = fine_items
                    label = 'Spotting 行坐标' if spotting else 'PP-OCRv6 精细坐标'
                    print(f'[ocr_server] {label}: {len(results)} 项, vertical={is_vertical}', flush=True)
                else:
                    text = '\n\n'.join(part for part in layout_text_parts if part)
                    results = layout_results

                print(f'[ocr_server] V2 最终 text 长度: {len(text)}, results 数量: {len(results)}', flush=True)
                if not text:
                    # 打印前200字用于调试
                    for line in jl.strip().split('\n')[:2]:
                        print(f'[ocr_server] jsonl样例: {line[:300]}', flush=True)
                payload = {'text': text or '未识别到文字', 'results': results}
                if spotting and results is not fine_items and fine_items:
                    # 保留行级 spotting 结果供前端需要行结构的流程使用
                    payload['rawResults'] = fine_items
                return payload
            elif s in ('failed', 'fail', 'error'):
                raise Exception(pd['data'].get('errorMsg', '任务失败'))
        raise Exception('任务超时')


def _kill_old_process_on_port(port):
    """只清理本软件旧进程；未知进程占用端口时不再强杀。"""
    def _hidden_process_options():
        if os.name != 'nt':
            return {}
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        return {
            'creationflags': int(getattr(subprocess, 'CREATE_NO_WINDOW', 0)),
            'startupinfo': startupinfo,
        }

    def _is_own_process(pid):
        try:
            cmd = subprocess.check_output(
                ['powershell', '-NoProfile', '-Command',
                 f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                text=True, timeout=5, stderr=subprocess.DEVNULL,
                **_hidden_process_options()
            ).strip()
        except Exception:
            cmd = ''
        cmd_lower = cmd.lower()
        base_lower = os.path.dirname(os.path.abspath(__file__)).lower()
        markers = [base_lower, 'services/ocr_server.py', 'mike_ocr_launcher', '米壳ocr古籍整理与测评系统']
        return bool(cmd_lower and any(m.lower() in cmd_lower for m in markers))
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
                            time.sleep(0.5)
                except (subprocess.TimeoutExpired, subprocess.CalledProcessError, ValueError):
                    pass
    except OSError:
        pass


class ThreadingOCRServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """Concurrent HTTP intake with serialized local Paddle inference."""

    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def handle_error(self, request, client_address):
        """Suppress expected client disconnects from cancelled health checks."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


def _start_isolated_local_ocr_workers():
    """Warm Fast plus the default Accurate-affine Medium worker."""
    from guji_ocr.services.ppocr_worker_pool import get_ppocr_worker_pool

    print(
        '[PP-OCRv6] Background warmup: Fast worker + one profile-affine Medium worker '
        '(default Accurate; profile switches restart Medium before inference)...',
        flush=True,
    )
    # Medium requests already share this lock. Holding it during background warmup
    # prevents an immediate Balanced/Accurate click from racing the startup profile.
    with _MEDIUM_OCR_REQUEST_LOCK:
        status = get_ppocr_worker_pool(start=True).status()
    active_role = status.get('active_medium_role') or 'accurate'
    active_status = status[active_role]
    inactive_role = 'accurate' if active_role == 'medium' else 'medium'
    print(
        '[PP-OCRv6] Background warmup ready: '
        f"fast_pid={status['fast']['pid']} generation={status['fast']['generation']}; "
        f"active_medium_role={active_role} pid={active_status['pid']} "
        f"generation={active_status['generation']}; inactive_profile={inactive_role}",
        flush=True,
    )
    return status


def _start_local_ocr_warmup_thread():
    """Let port 8082 become usable immediately while models warm in the background."""
    def _warm():
        try:
            _start_isolated_local_ocr_workers()
        except Exception as exc:
            # Keep HTTP alive: selected workers can still start lazily on the first OCR
            # request, so a warmup failure must not delay or abort the application UI.
            print(f'[PP-OCRv6] Background warmup deferred after error: {exc}', flush=True)

    thread = threading.Thread(target=_warm, name='MikeOCR-PP-OCRv6-Warmup', daemon=True)
    thread.start()
    return thread


if __name__ == '__main__':
    multiprocessing.freeze_support()
    from guji_ocr.services.ppocr_worker_pool import shutdown_ppocr_worker_pool

    _kill_old_process_on_port(PORT)
    begin_runtime_log_session()
    # Bind/listen before model warmup. The launcher can open the main UI as soon as
    # port 8082 is reachable, while Fast / Accurate models continue warming in parallel.
    server = ThreadingOCRServer(('127.0.0.1', PORT), OCRServer)
    print(f'OCR Server running on http://localhost:{PORT} (models warming in background)')
    print(f'  模式1 (代理): http://localhost:{PORT}/https://target-url  — 代替 proxy_server.py')
    print(f'  模式2 (直连): POST /api/paddle-ocr — 隔离工作进程模式')
    print()
    print('使用方式: 在软件设置中将 CORS 代理设为 http://localhost:8082/')
    print('          直连接口: POST JSON {"image":"data:...","model":"PP-OCRv5","token":"..."}')
    _start_local_ocr_warmup_thread()
    try:
        server.serve_forever()
    finally:
        server.server_close()
        shutdown_ppocr_worker_pool()
