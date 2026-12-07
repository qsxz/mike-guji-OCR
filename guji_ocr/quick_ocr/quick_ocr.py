"""V7.8 desktop OCR commands. Settings contain engine identifiers, never keys."""
from __future__ import annotations

import base64
import copy
import datetime as _datetime
import io
import json
import os
from pathlib import Path
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
import zipfile
from xml.sax.saxutils import escape

from ..services.windows_speech import WindowsSpeechApi
from . import quick_ocr_sound

EXTENSIONS = ('.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp')
FORMATS = ('txt', 'md', 'docx', 'pdf-s')
MENU_PREFIX = '米壳OCR'
REGISTRY_CLASSES = r'Software\Classes'
MENU_OWNER = 'MikeOCR.QuickOCR'
DEFAULT_HOTKEY = 'Alt+Z'
INITIAL_REQUESTS = []
_SERVICE = None
_IMAGE_EXPORT_MODULE = None


def _download_export_module():
    global _IMAGE_EXPORT_MODULE
    if _IMAGE_EXPORT_MODULE is None:
        import importlib.util
        path = Path(__file__).resolve().parents[1] / 'services' / 'ocr_server.py'
        spec = importlib.util.spec_from_file_location('_mike_preview_export', str(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _IMAGE_EXPORT_MODULE = module
    return _IMAGE_EXPORT_MODULE


def save_preview_image(data_url, filename):
    if not isinstance(data_url, str) or not data_url.startswith('data:image/png;base64,') or len(data_url) > 180000000:
        raise ValueError('图片数据不是有效的PNG文件或图片过大')
    content = base64.b64decode(data_url.partition(',')[2], validate=True)
    return _download_export_module()._mike_save_image_export(content, filename)


def settings_path():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'MikeOCR' / 'quick-ocr.json'


def default_documents_path():
    """Return the Windows shell's Documents folder, with a portable fallback."""
    try:
        import ctypes
        buffer = ctypes.create_unicode_buffer(520)
        result = ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer)  # CSIDL_PERSONAL
        if result == 0 and buffer.value:
            return Path(buffer.value)
    except (AttributeError, OSError):
        pass
    return Path.home() / 'Documents'


SCREENSHOT_HISTORY_LIMIT = 100


def screenshot_history_path():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'MikeOCR' / 'screenshot-ocr-history.json'


def _normalize_history(records):
    if not isinstance(records, list):
        return []
    result = []
    for raw in records[-SCREENSHOT_HISTORY_LIMIT:]:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get('text', ''))
        if not text.strip():
            continue
        created = str(raw.get('createdAt', '')).strip()
        if not created:
            created = _datetime.datetime.now().astimezone().isoformat(timespec='seconds')
        try:
            elapsed = round(float(raw.get('elapsed') or 0), 2)
        except (TypeError, ValueError):
            elapsed = 0.0
        result.append({
            'id': str(raw.get('id') or secrets.token_hex(8))[:64],
            'createdAt': created[:40],
            'engineName': str(raw.get('engineName') or '')[:200],
            'elapsed': elapsed,
            'warning': str(raw.get('warning') or '')[:500],
            'text': text[:4000000],
        })
    return result


def load_screenshot_history():
    try:
        return _normalize_history(json.loads(screenshot_history_path().read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return []


def save_screenshot_history(records):
    path = screenshot_history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f'.{os.getpid()}.{secrets.token_hex(4)}.tmp')
    temporary.write_text(json.dumps(_normalize_history(records), ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, path)


def defaults():
    return {'hotkey_defaults_version': 2, 'menus': [{'name': '米壳OCR', 'engine': '', 'formats': ['md'],
                       'subfolder': True, 'installed': False} for i in range(3)],
            'screenshot': {'enabled': False, 'hotkey': DEFAULT_HOTKEY, 'engine': '',
                           'sound_enabled': False, 'sound_effect': 'ding', 'sound_volume': 50,
                           'history_dir': str(default_documents_path()),
                           'result_window_width': 704, 'result_window_height': 540}}


def normalize_menu_name(name):
    name = str(name).strip()
    if name.startswith(MENU_PREFIX):
        name = name[len(MENU_PREFIX):].lstrip('· \t')
    return MENU_PREFIX + name


def validate_settings(value):
    if not isinstance(value, dict) or not isinstance(value.get('menus'), list) or len(value['menus']) != 3:
        raise ValueError('需要三组右键菜单设置（最多启用三组）')
    result = defaults()
    for index, menu in enumerate(value['menus']):
        if not isinstance(menu, dict):
            raise ValueError('菜单设置无效')
        name = str(menu.get('name', '')).strip()
        engine = str(menu.get('engine', ''))[:512]
        formats = list(dict.fromkeys(menu.get('formats', [])))
        name = normalize_menu_name(name)
        if len(name) > 50 or any(ord(c) < 32 for c in name):
            raise ValueError('菜单名称应为1至50个字符')
        if not formats or any(f not in FORMATS for f in formats):
            raise ValueError('请至少选择一种有效导出格式')
        installed = bool(menu.get('installed'))
        if installed and not engine:
            raise ValueError('启用菜单前请选择OCR引擎')
        result['menus'][index] = dict(name=name, engine=engine, formats=formats,
                                      installed=installed, subfolder=bool(menu.get('subfolder')))
    screenshot = value.get('screenshot', {})
    hotkey = str(screenshot.get('hotkey', DEFAULT_HOTKEY))
    parse_hotkey(hotkey)
    effect, volume = quick_ocr_sound.validate_options(screenshot.get('sound_effect', 'ding'), screenshot.get('sound_volume', 50))
    def result_dimension(name, default, minimum):
        try:
            value = int(float(screenshot.get(name, default)))
        except (TypeError, ValueError, OverflowError):
            value = default
        return max(minimum, min(4096, value))
    result['screenshot'] = dict(enabled=bool(screenshot.get('enabled')), hotkey=hotkey,
                                engine=str(screenshot.get('engine', ''))[:512],
                                sound_enabled=bool(screenshot.get('sound_enabled', False)), sound_effect=effect, sound_volume=volume,
                                history_dir=str(screenshot.get('history_dir') or default_documents_path())[:1024],
                                result_window_width=result_dimension('result_window_width', 704, 420),
                                result_window_height=result_dimension('result_window_height', 540, 280))
    if result['screenshot']['enabled'] and not result['screenshot']['engine']:
        raise ValueError('启用截图前请选择OCR引擎')
    return result


def parse_hotkey(text):
    parts = [p.strip().upper() for p in text.split('+')]
    modifiers = {'ALT': 1, 'CTRL': 2, 'SHIFT': 4, 'WIN': 8}
    if len(parts) < 2 or len(set(parts)) != len(parts) or any(p not in modifiers for p in parts[:-1]):
        raise ValueError('截图快捷键须至少包含Alt、Shift、Ctrl中的一种，例如Alt+Z、Shift+Z')
    if not any(p in ('ALT', 'CTRL', 'SHIFT') for p in parts[:-1]):
        raise ValueError('截图快捷键须至少包含Alt、Shift、Ctrl中的一种')
    key = parts[-1]
    if len(key) == 1 and key.isascii() and key.isalnum():
        vk = ord(key)
    elif re.fullmatch(r'F([1-9]|1[0-2])', key):
        vk = 111 + int(key[1:])
    else:
        raise ValueError('快捷键需使用字母、数字或F1至F12')
    return sum(modifiers[p] for p in parts[:-1]) | 0x4000, vk


def load_settings():
    try:
        value = json.loads(settings_path().read_text(encoding='utf-8'))
        if isinstance(value, dict) and value.get('hotkey_defaults_version') != 2:
            screenshot = value.get('screenshot')
            if isinstance(screenshot, dict):
                legacy_hotkey = str(screenshot.get('hotkey', '')).replace(' ', '').upper()
                if legacy_hotkey == 'CTRL+ALT+Q' or re.fullmatch(r'WIN\+(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))', legacy_hotkey):
                    # Windows-only legacy combinations no longer satisfy the
                    # modifier rule. Migrate just the key, keeping menu data.
                    screenshot['hotkey'] = DEFAULT_HOTKEY
        # Migrate pre-prefix custom labels without discarding long legacy names
        # or any other menu/screenshot preferences.
        if isinstance(value, dict) and isinstance(value.get('menus'), list):
            for menu in value['menus']:
                if isinstance(menu, dict):
                    menu['name'] = normalize_menu_name(menu.get('name', ''))[:50]
        return validate_settings(value)
    except (OSError, ValueError, TypeError, KeyError):
        return defaults()


def register_menus(settings, previous=None):
    import winreg
    launcher = [sys.executable]
    if not getattr(sys, 'frozen', False):
        launcher.append(str(Path(__file__).resolve().parents[2] / 'launcher' / 'mike_ocr_app_launcher.py'))
    for ext in EXTENSIONS:
        for index, menu in enumerate(settings['menus']):
            if previous and menu['installed'] and menu == previous['menus'][index]:
                continue
            key = 'Software\\Classes\\SystemFileAssociations\\' + ext + '\\shell\\MikeOCR76_' + str(index)
            if not menu['installed']:
                for suffix in ('\\command', ''):
                    try:
                        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key + suffix)
                    except FileNotFoundError:
                        pass
                continue
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
                winreg.SetValueEx(handle, '', 0, winreg.REG_SZ, normalize_menu_name(menu['name']))
                winreg.SetValueEx(handle, 'MultiSelectModel', 0, winreg.REG_SZ, 'Single')
                winreg.SetValueEx(handle, 'Icon', 0, winreg.REG_SZ, sys.executable)
                winreg.SetValueEx(handle, 'MikeOCR.Owner', 0, winreg.REG_SZ, MENU_OWNER)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + '\\command') as handle:
                command = subprocess.list2cmdline(launcher + ['--quick-ocr', str(index)]) + ' "%1"'
                winreg.SetValueEx(handle, '', 0, winreg.REG_SZ, command)
    notify_shell_menus_changed()


def notify_shell_menus_changed():
    try:
        import ctypes
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except (AttributeError, OSError):
        pass


def remove_all_registered_menus(classes_root=REGISTRY_CLASSES):
    """Remove our stable registry keys, independent of labels, paths and settings.

    Only HKCU is used, just as in register_menus. The optional root permits real
    registry integration tests inside an isolated, non-shell test namespace.
    """
    import winreg

    def children(path):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as handle:
                return [winreg.EnumKey(handle, i) for i in range(winreg.QueryInfoKey(handle)[0])]
        except FileNotFoundError:
            return []

    def owned(path, name):
        # All historical versions use stable keys even when the label changes.
        if re.fullmatch(r'MikeOCR(?:\d+)?_\d+', name, re.IGNORECASE):
            return True
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as handle:
                return winreg.QueryValueEx(handle, 'MikeOCR.Owner')[0] == MENU_OWNER
        except FileNotFoundError:
            return False

    def delete_tree(path):
        for name in children(path):
            delete_tree(path + '\\' + name)
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            pass

    associations = classes_root + r'\SystemFileAssociations'
    scopes = [associations + '\\' + ext for ext in sorted(set(EXTENSIONS) | set(children(associations)))]
    scopes += [classes_root + '\\' + scope for scope in ('*', 'AllFilesystemObjects')]
    removed = 0
    try:
        for scope in scopes:
            shell = scope + r'\shell'
            for name in children(shell):
                path = shell + '\\' + name
                if owned(path, name):
                    delete_tree(path)
                    removed += 1
    finally:
        notify_shell_menus_changed()
    return removed


def _sta(action):
    """Run WinForms UI/clipboard on a dedicated STA thread."""
    import clr
    clr.AddReference('System.Windows.Forms')
    clr.AddReference('System.Drawing')
    from System.Threading import Thread, ThreadStart, ApartmentState
    thread = Thread(ThreadStart(action))
    thread.SetApartmentState(ApartmentState.STA)
    thread.IsBackground = True
    thread.Start()
    return thread


def clipboard(text):
    outcome = []
    def write():
        try:
            from System.Windows.Forms import Clipboard
            Clipboard.SetText(str(text) or ' ')
            outcome.append(True)
        except Exception as exc:
            outcome.append(str(exc))
    thread = _sta(write)
    thread.Join(3000)
    if not outcome or outcome[0] is not True:
        raise RuntimeError('剪贴板暂不可用，请在结果窗口点击复制')


def clipboard_text():
    outcome = []
    def read():
        try:
            from System.Windows.Forms import Clipboard
            outcome.append((True, str(Clipboard.GetText())))
        except Exception as exc:
            outcome.append((False, str(exc)))
    thread = _sta(read)
    thread.Join(3000)
    if not outcome or not outcome[0][0]:
        raise RuntimeError('剪贴板暂不可用，请稍后重试')
    return outcome[0][1]


def clipboard_content():
    """Read a clipboard image first, otherwise return available plain text."""
    outcome = []
    def read():
        try:
            from System.Windows.Forms import Clipboard
            if Clipboard.ContainsImage():
                from System.Drawing.Imaging import ImageFormat
                from System.IO import MemoryStream
                image = Clipboard.GetImage()
                stream = MemoryStream()
                try:
                    image.Save(stream, ImageFormat.Png)
                    raw = bytes(stream.ToArray())
                finally:
                    stream.Dispose()
                    image.Dispose()
                outcome.append((True, {'kind': 'image', 'dataUrl': 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')}))
            elif Clipboard.ContainsText():
                outcome.append((True, {'kind': 'text', 'text': str(Clipboard.GetText())}))
            else:
                outcome.append((True, None))
        except Exception as exc:
            outcome.append((False, str(exc)))
    thread = _sta(read)
    thread.Join(5000)
    if not outcome or not outcome[0][0]:
        raise RuntimeError('剪贴板内容暂不可用，请稍后重试')
    return outcome[0][1]


def reserve_file(directory, stem, suffix):
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(10000):
        path = directory / (stem + (f' ({index})' if index else '') + suffix)
        try:
            with path.open('xb'):
                pass
            return path
        except FileExistsError:
            continue
    raise ValueError('同名文件过多')


def docx_bytes(text):
    output = io.BytesIO()
    paragraphs = ''.join('<w:p><w:r><w:t xml:space="preserve">' + escape(line) + '</w:t></w:r></w:p>'
                         for line in re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text).split('\n'))
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr('_rels/.rels', '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr('word/document.xml', '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + paragraphs + '</w:body></w:document>')
    return output.getvalue()


def tray_menu_metrics(dpi=96):
    """Scale geometry once; WinForms converts the point font at device DPI."""
    scale = max(1.0, min(5.0, float(dpi) / 96.0))
    return dict(font_points=11.0, width=round(136 * scale),
                row_height=round(28 * scale), padding=round(8 * scale),
                vertical_padding=round(3 * scale),
                outer_padding=round(3 * scale))


def _tray_menu_dpi(menu):
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        # Unaware windows receive OS bitmap scaling. Leave their logical sizes
        # at 96 DPI to avoid applying the monitor scaling twice.
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.GetAwarenessFromDpiAwarenessContext(user32.GetThreadDpiAwarenessContext()) == 0:
            return 96
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        monitor = user32.MonitorFromPoint(point, 2)
        shcore = ctypes.WinDLL('shcore')
        shcore.GetScaleFactorForMonitor.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        percent = ctypes.c_int(100)
        if shcore.GetScaleFactorForMonitor(monitor, ctypes.byref(percent)) == 0:
            return round(96 * percent.value / 100)
    except (AttributeError, OSError):
        pass
    return int(getattr(menu, 'DeviceDpi', 96))


def apply_tray_menu_style(menu, dpi):
    from System.Drawing import Font, FontStyle, GraphicsUnit, Size, ContentAlignment, Color
    from System.Windows.Forms import Padding
    metrics = tray_menu_metrics(dpi)
    # Font(..., Pixel) is converted to points by WinForms. Scaling that input
    # again enlarged text twice at 150%/175%. Keep a fixed point size instead.
    font = Font('Microsoft YaHei UI', metrics['font_points'], FontStyle.Regular, GraphicsUnit.Point)
    menu.Font = font
    menu.BackColor = Color.FromArgb(255, 255, 255)
    menu.ForeColor = Color.FromArgb(32, 32, 32)
    menu.ShowImageMargin = False
    menu.ShowCheckMargin = False
    menu.Padding = Padding(metrics['outer_padding'])
    menu.MinimumSize = Size(metrics['width'] + 2 * metrics['outer_padding'], 0)
    for item in menu.Items:
        item.Font = font
        item.BackColor = menu.BackColor
        item.ForeColor = menu.ForeColor
        item.AutoSize = False
        item.Size = Size(metrics['width'], metrics['row_height'])
        item.Padding = Padding(metrics['padding'], metrics['vertical_padding'], metrics['padding'], metrics['vertical_padding'])
        item.TextAlign = ContentAlignment.MiddleLeft
    # The caller owns the font and retains it until the next resize/disposal.
    return font


def create_tray_menu_renderer():
    """Center text in our fixed-height rows; WinForms otherwise uses a cached
    preferred-height text rectangle even after the row itself was enlarged.
    """
    from System.Windows.Forms import ToolStripProfessionalRenderer
    from System.Drawing import Color, Rectangle, RectangleF, SolidBrush, StringFormat, StringAlignment
    renderer = ToolStripProfessionalRenderer()

    def paint_text(sender, event):
        item = event.Item
        background = Color.FromArgb(15, 108, 189) if item.Selected else Color.FromArgb(255, 255, 255)
        brush = SolidBrush(background)
        try:
            event.Graphics.FillRectangle(brush, Rectangle(0, 0, item.Width, item.Height))
        finally:
            brush.Dispose()
        brush, formatting = SolidBrush(Color.FromArgb(255, 255, 255) if item.Selected else Color.FromArgb(32, 32, 32)), StringFormat()
        try:
            formatting.Alignment = StringAlignment.Near
            formatting.LineAlignment = StringAlignment.Center
            bounds = RectangleF(float(item.Padding.Left), 0.0,
                                float(item.Width - item.Padding.Horizontal), float(item.Height))
            event.Graphics.DrawString(item.Text, item.Font, brush, bounds, formatting)
        finally:
            brush.Dispose()
            formatting.Dispose()

    renderer.RenderItemText += paint_text
    return renderer


class QuickService:
    def __init__(self, window, reader_url):
        from ..pdf_editor.pdf_page_editor import PdfEditors
        self.pdf_editors = PdfEditors()
        self.window = window
        self.reader_url = reader_url
        self.settings = load_settings()
        self.lock = threading.RLock()
        self.save_lock = threading.Lock()
        self.ai_lock = threading.Lock()
        self.pending = queue.Queue(maxsize=32)
        self.jobs = {}
        self.result_windows = {}
        self.result_window = None
        self.result_api = None
        self.history = load_screenshot_history()
        self.history_lock = threading.RLock()
        self.assistant_window = None
        self.assistant_lock = threading.Lock()
        self.assistant_ready = threading.Event()
        self.assistant_draft = None
        self.tool_window = None
        self.tool_ready = threading.Event()
        self.tool_lock = threading.Lock()
        self.hotkey_thread = None
        self.hotkey_tid = 0
        self.capture_lock = threading.Lock()
        self.tray = None
        self.exit_requested = False
        self.last_error = ''

    def add_history(self, text, elapsed, warning='', engine_name='', record_id=None):
        text = str(text or '')
        if not text.strip():
            return None
        record = {
            'id': str(record_id or secrets.token_hex(8)),
            'createdAt': _datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
            'engineName': str(engine_name or '')[:200],
            'elapsed': round(float(elapsed or 0), 2),
            'warning': str(warning or '')[:500],
            'text': text[:4000000],
        }
        with self.history_lock:
            if record_id:
                for index, previous in enumerate(self.history):
                    if previous.get('id') == str(record_id):
                        record['createdAt'] = previous.get('createdAt') or record['createdAt']
                        self.history[index] = record
                        try:
                            save_screenshot_history(self.history)
                        except OSError:
                            pass
                        return copy.deepcopy(record)
            self.history = [*self.history, record][-SCREENSHOT_HISTORY_LIMIT:]
            try:
                save_screenshot_history(self.history)
            except OSError:
                pass
        return copy.deepcopy(record)

    def history_data(self, query='', date=''):
        query = str(query or '').strip().casefold()
        date = str(date or '').strip()
        with self.history_lock:
            records = copy.deepcopy(self.history)
        selected = []
        for item in reversed(records):
            if date and not item['createdAt'].startswith(date):
                continue
            if query and query not in item['text'].casefold() and query not in item['engineName'].casefold():
                continue
            selected.append(item)
        return [{
            'id': item['id'], 'createdAt': item['createdAt'],
            'engineName': item['engineName'], 'elapsed': item['elapsed'],
            'warning': item['warning'], 'length': len(item['text']),
            'textPreview': item['text'][:500],
        } for item in selected]

    def history_item(self, record_id):
        with self.history_lock:
            for item in self.history:
                if item['id'] == str(record_id):
                    return copy.deepcopy(item)
        raise ValueError('历史记录不存在或已被清理')

    def history_export_dir(self):
        value = self.settings.get('screenshot', {}).get('history_dir') or str(default_documents_path())
        path = Path(value).expanduser()
        return path if path.is_absolute() else default_documents_path()

    def set_history_dir(self, value):
        path = Path(str(value or '')).expanduser()
        if not path.is_absolute():
            raise ValueError('保存位置必须是绝对路径')
        if not path.exists() or not path.is_dir():
            raise ValueError('请选择已存在的文件夹作为保存位置')
        proposed = copy.deepcopy(self.settings)
        proposed['screenshot']['history_dir'] = str(path.resolve())[:1024]
        proposed = validate_settings(proposed)
        with self.save_lock:
            settings_file = settings_path()
            settings_file.parent.mkdir(parents=True, exist_ok=True)
            temporary = settings_file.with_name('quick-ocr.' + secrets.token_hex(6) + '.tmp')
            temporary.write_text(json.dumps(proposed, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temporary, settings_file)
            self.settings = proposed
        return str(path.resolve())

    def set_result_window_size(self, width, height):
        def bounded(value, default, minimum):
            try:
                value = int(float(value))
            except (TypeError, ValueError, OverflowError):
                value = default
            return max(minimum, min(4096, value))
        with self.save_lock:
            proposed = copy.deepcopy(self.settings)
            proposed['screenshot']['result_window_width'] = bounded(width, 704, 420)
            proposed['screenshot']['result_window_height'] = bounded(height, 540, 280)
            proposed = validate_settings(proposed)
            settings_file = settings_path()
            settings_file.parent.mkdir(parents=True, exist_ok=True)
            temporary = settings_file.with_name('quick-ocr.' + secrets.token_hex(6) + '.tmp')
            temporary.write_text(json.dumps(proposed, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temporary, settings_file)
            self.settings = proposed
        return {'width': proposed['screenshot']['result_window_width'],
                'height': proposed['screenshot']['result_window_height']}

    def history_export(self, record_id=None, fmt='txt', window=None):
        if fmt not in ('txt', 'md', 'docx'):
            raise ValueError('导出格式无效')
        import webview
        if record_id:
            records = [self.history_item(record_id)]
            excerpt = ''.join(c for c in records[0]['text'] if c.isalnum())[:5] or '无文字'
            stamp = records[0]['createdAt'].replace(':', '').replace('-', '').replace('T', '_')[:15]
            filename = f'截图OCR-{stamp}_{excerpt}.{fmt}'
        else:
            with self.history_lock:
                records = copy.deepcopy(self.history)
            if not records:
                raise ValueError('暂无可导出的截图OCR历史记录')
            stamp = _datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
            filename = f'截图OCR历史记录_{stamp}.{fmt}'
        lines = []
        for item in records:
            lines.extend([
                f"时间：{item['createdAt']}",
                f"OCR引擎：{item['engineName'] or '未记录'}",
                f"耗时：{item['elapsed']}秒",
                '', item['text'], '', '--------------------', '',
            ])
        content = '\n'.join(lines)
        owner = window or self.window
        target_dir = self.history_export_dir()
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            target_dir = default_documents_path()
        chosen = owner.create_file_dialog(webview.SAVE_DIALOG, directory=str(target_dir), save_filename=filename,
                                          file_types=(fmt.upper() + ' (*.' + fmt + ')',))
        if not chosen:
            return ''
        path = Path(chosen if isinstance(chosen, str) else chosen[0])
        if path.suffix.lower() != '.' + fmt:
            path = path.with_suffix('.' + fmt)
        path.write_bytes(docx_bytes(content) if fmt == 'docx' else content.encode('utf-8-sig'))
        return str(path)

    def enqueue(self, slot, path):
        slot = int(slot)
        if slot not in range(3) or not self.settings['menus'][slot]['installed']:
            raise ValueError('指定菜单未启用或已卸载')
        source = Path(path).resolve(strict=True)
        if not source.is_file() or source.suffix.lower() not in EXTENSIONS:
            raise ValueError('请选择PDF或支持的图片文件')
        self._queue(dict(kind='file', path=str(source), menu=copy.deepcopy(self.settings['menus'][slot])))

    def _queue(self, job):
        with self.lock:
            if len(self.jobs) >= 32:
                raise ValueError('待处理任务过多，请等待完成后重试')
            job['id'] = secrets.token_hex(16)
            job['started'] = time.time()
            job['texts'] = []
            job['cancelled'] = False
            self.jobs[job['id']] = job
            try:
                self.pending.put_nowait(job['id'])
            except queue.Full:
                self.jobs.pop(job['id'], None)
                raise ValueError('任务队列已满')

    def enqueue_pasted_image(self, raw):
        engine = str(self.settings.get('screenshot', {}).get('engine') or '').strip()
        if not engine:
            raise ValueError('请先在截图OCR设置中选择并保存识别引擎')
        self._queue(dict(kind='screenshot', capture=raw,
                         menu=dict(engine=engine, formats=['txt'])))
        return True

    def next_job(self):
        try:
            identifier = self.pending.get_nowait()
        except queue.Empty:
            return None
        job = self.jobs[identifier]
        try:
            import fitz
            if job['kind'] == 'file':
                if Path(job['path']).suffix.lower() == '.pdf':
                    doc = fitz.open(job['path'])
                    if doc.needs_pass:
                        doc.close()
                        raise ValueError('此PDF已加密，请先解密')
                    job['document'] = doc
                    job['count'] = len(doc)
                else:
                    from PIL import Image
                    image = Image.open(job['path'])
                    job['image'] = image
                    job['count'] = getattr(image, 'n_frames', 1)
            else:
                job['count'] = 1
        except Exception:
            self.discard(identifier)
            raise
        if job['kind'] == 'screenshot':
            # Open the singleton result window before the remote OCR call. The
            # browser immediately renders a lightweight "正在OCR中…" state.
            self.prepare_result(identifier)
        return {'id': identifier, 'kind': job['kind'], 'name': Path(job.get('path', '截图')).name,
                'engine': job['menu']['engine'], 'formats': job['menu']['formats'], 'pages': job['count']}

    def page(self, identifier, index):
        job = self.jobs[identifier]
        index = int(index)
        if index < 0 or index >= job['count'] or job['cancelled']:
            raise ValueError('任务或页码无效')
        if 'document' in job:
            import fitz
            page = job['document'][index]
            scale = min(2.0, 3200 / max(page.rect.width, page.rect.height))
            raw = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes('png')
        elif 'image' in job:
            job['image'].seek(index)
            image = job['image'].convert('RGB')
            image.thumbnail((5000, 5000))
            stream = io.BytesIO()
            image.save(stream, format='PNG')
            raw = stream.getvalue()
        else:
            raw = job['capture']
        return 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')

    def add_page(self, identifier, index, text):
        job = self.jobs[identifier]
        if int(index) != len(job['texts']) or not isinstance(text, str) or len(text) > 4000000:
            raise ValueError('页序或识别结果无效')
        job['texts'].append(text)

    def _pdf(self, job, path):
        """Image PDF with explicitly approximate, line-aligned invisible text."""
        import fitz
        pdf = fitz.open()
        try:
            for index, text in enumerate(job['texts']):
                raw = base64.b64decode(self.page(job['id'], index).split(',', 1)[1])
                pix = fitz.Pixmap(raw)
                page = pdf.new_page(width=pix.width, height=pix.height)
                page.insert_image(page.rect, stream=raw)
                lines = text.splitlines() or ['']
                step = page.rect.height / (len(lines) + 1)
                for number, line in enumerate(lines):
                    if not line:
                        continue
                    size = max(0.5, min(14, step * 0.7, (page.rect.width - 12) / max(1, len(line))))
                    page.insert_text((6, (number + 1) * step), line, fontname='china-s', fontsize=size, render_mode=3)
            pdf.save(str(path), garbage=4, deflate=True)
        finally:
            pdf.close()

    def finish(self, identifier, engine_name=''):
        job = self.jobs[identifier]
        if len(job['texts']) != job['count']:
            raise ValueError('识别尚未完成，未导出不完整文件')
        text = '\n\n'.join(job['texts'])
        if not text.strip():
            raise ValueError('未识别到文字，请检查原图与OCR引擎设置')
        paths = []
        if job['kind'] == 'file':
            source = Path(job['path'])
            directory = source.parent / (source.stem + '_OCR') if job['menu']['subfolder'] else source.parent
            # Publish each completed file atomically; never replace an existing result.
            for fmt in job['menu']['formats']:
                target = reserve_file(directory, source.stem + '_OCR', '.pdf' if fmt == 'pdf-s' else '.' + fmt)
                temporary = target.with_name('.' + target.name + '.' + secrets.token_hex(8) + '.tmp')
                try:
                    if fmt == 'pdf-s':
                        self._pdf(job, temporary)
                    else:
                        temporary.write_bytes(docx_bytes(text) if fmt == 'docx' else text.encode('utf-8-sig'))
                    os.replace(temporary, target)
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
                finally:
                    temporary.unlink(missing_ok=True)
                paths.append(str(target))
        else:
            warning = ''
            try:
                clipboard(text)
            except Exception as exc:
                warning = str(exc)
            self.show_result(text, time.time() - job['started'], warning, job.get('capture'), engine_name)
            sound = self.settings['screenshot']
            if sound.get('sound_enabled'):
                try:
                    quick_ocr_sound.play(sound.get('sound_effect', 'ding'), sound.get('sound_volume', 50))
                except Exception:
                    pass  # An unavailable audio device must not affect recognition.
        self.discard(identifier)
        return paths

    def discard(self, identifier):
        job = self.jobs.pop(identifier, None)
        if job:
            for key in ('document', 'image'):
                if key in job:
                    job[key].close()

    def prepare_result(self, identifier, engine_name=''):
        job = self.jobs.get(identifier)
        if not job or job.get('kind') != 'screenshot':
            return False
        self.show_result('', 0, '', job.get('capture'), engine_name, pending=True)
        return True

    def fail_result(self, identifier, error):
        job = self.jobs.get(identifier)
        if job and job.get('kind') == 'screenshot':
            self.show_result('', 0, str(error), job.get('capture'), '', pending=False)
        return True

    def show_result(self, text, elapsed, warning='', screenshot=None, engine_name='', pending=False):
        import webview
        history_record = None if pending else self.add_history(text, elapsed, warning, engine_name)
        history_id = history_record.get('id') if history_record else None
        api = self.result_api
        popup = self.result_window
        if api is not None and popup is not None:
            try:
                api.update_result(text, elapsed, warning, screenshot, engine_name, pending, history_id)
                try:
                    popup.show()
                    popup.restore()
                except Exception:
                    pass
                try:
                    popup.evaluate_js('window.mikeQuickResultLoad && window.mikeQuickResultLoad()')
                except Exception:
                    pass  # The page may still be loading; its ready handler will fetch the new API state.
                return popup
            except Exception:
                self.result_window = self.result_api = None
        api = ResultApi(self, text, elapsed, warning, screenshot, engine_name, pending, history_id)
        # 静态根是 guji_ocr/，主页面在 /reader/ 子路径下；结果页必须用站点根 URL，
        # 否则会拼出 /reader/quick_ocr/... 而 404。
        from urllib.parse import urlsplit as _urlsplit
        _parts = _urlsplit(self.reader_url)
        result_url = f'{_parts.scheme}://{_parts.netloc}'
        screenshot_settings = self.settings.get('screenshot', {})
        result_width = int(screenshot_settings.get('result_window_width') or 704)
        result_height = int(screenshot_settings.get('result_window_height') or 540)
        popup = webview.create_window('米壳截图OCR结果', url=result_url + '/quick_ocr/quick_ocr_result.html',
                                     width=result_width, height=result_height, min_size=(420, 280),
                                     text_select=True, js_api=api, background_color='#ffffff',
                                     frameless=True, easy_drag=False)
        api._window = popup
        self.result_window, self.result_api = popup, api
        self.result_windows[popup.uid] = popup
        def release_result():
            self.persist_result_snapshot(api)
            try:
                self.set_result_window_size(popup.width, popup.height)
            except Exception:
                pass
            api._screenshot = None
            api.result_stop_reading()
            self.result_windows.pop(popup.uid, None)
            if self.result_window is popup:
                self.result_window = self.result_api = None
        popup.events.closed += release_result
        return popup

    def open_main_window(self):
        self.window.show()
        self.window.restore()
        self.window.maximize()

    def popup_url(self, mode):
        from urllib.parse import urlsplit, urlunsplit
        value = urlsplit(self.reader_url)
        return urlunsplit((value.scheme, value.netloc, value.path,
                           'safe=1&desktop=1&' + mode + '=1', ''))

    def open_ai_assistant(self, text=None):
        import webview
        with self.assistant_lock:
            if self.assistant_window is None:
                self.assistant_draft = text
                self.assistant_ready.clear()
                api = AssistantPopupApi(self)
                popup = webview.create_window('米壳AI助手', url=self.popup_url('quick_assistant'),
                                             js_api=api, width=700, height=650,
                                             min_size=(420, 320), hidden=True)
                api._window = popup
                self.assistant_window = popup
                def closed():
                    if self.assistant_window is popup:
                        self.assistant_window = None
                        self.assistant_ready.clear()
                        self.assistant_draft = None
                popup.events.closed += closed
                if not self.assistant_ready.wait(40):
                    popup.destroy()
                    raise RuntimeError('AI助手加载超时，请重试')
            else:
                popup = self.assistant_window
                self.window.hide()
                popup.show()
                popup.restore()
                helper = 'mikeQuickOpenAiAssistant(' + json.dumps(text, ensure_ascii=False) + ')' if text is not None else 'mikeQuickShowAiAssistant()'
                value = popup.evaluate_js('window.' + helper)
                if not isinstance(value, dict) or not value.get('ok'):
                    raise RuntimeError('未能打开AI助手')
        return True

    def run_original_tool(self, kind, text):
        if kind not in ('punct', 'poetry', 'check') or not isinstance(text, str) or not text.strip() or len(text) > 200000:
            raise ValueError('请选择有效文字与AI功能')
        if not self.tool_lock.acquire(blocking=False):
            raise ValueError('已有AI处理正在进行，请稍后重试')
        try:
            if self.tool_window is None:
                import webview
                self.tool_ready.clear()
                self.tool_window = webview.create_window('米壳AI处理', url=self.popup_url('quick_ai_tool'),
                                                        js_api=QuickApi(), hidden=True)
                self.tool_window.events.loaded += self.tool_ready.set
                if not self.tool_ready.wait(40):
                    self.tool_window.destroy()
                    self.tool_window = None
                    raise RuntimeError('AI功能加载超时，请重试')
            completed, results = threading.Event(), []
            def receive(value):
                results.append(value)
                completed.set()
            script = 'window.mikeQuickRunOriginalTool(' + json.dumps(kind) + ',' + json.dumps(text, ensure_ascii=False) + ')'
            self.tool_window.evaluate_js(script, callback=receive)
            if not completed.wait(300):
                self.tool_window.destroy()
                self.tool_window = None
                raise RuntimeError('AI处理超时，请重试')
            value = results[0]
            if not isinstance(value, dict) or not value.get('ok'):
                raise RuntimeError(value.get('error', 'AI处理未返回结果') if isinstance(value, dict) else 'AI处理未返回结果')
            return str(value.get('html', ''))
        finally:
            self.tool_lock.release()

    def save(self, value):
        with self.save_lock:
            return self._save(value)

    def _save(self, value):
        proposed = validate_settings(value)
        previous = copy.deepcopy(self.settings)
        for old, new in zip(previous['menus'], proposed['menus']):
            if old['installed'] and any(new[key] != old[key] for key in ('name', 'engine', 'formats', 'subfolder')):
                raise ValueError('已添加的右键菜单不能修改，请先卸载该右键菜单')
        try:
            self.configure_hotkey(proposed['screenshot'])
            register_menus(proposed, previous)
            path = settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name('quick-ocr.' + secrets.token_hex(6) + '.tmp')
            temp.write_text(json.dumps(proposed, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temp, path)
        except Exception:
            try:
                register_menus(previous)
            finally:
                self.configure_hotkey(previous['screenshot'])
            raise
        self.settings = proposed
        return copy.deepcopy(proposed)

    def uninstall_all_menus(self):
        with self.save_lock:
            removed = remove_all_registered_menus()
            proposed = copy.deepcopy(self.settings)
            for menu in proposed['menus']:
                menu['installed'] = False
            # Never call register_menus here: stale settings must not recreate
            # entries after bulk removal, even if persisting preferences fails.
            self.settings = proposed
            path = settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name('quick-ocr.' + secrets.token_hex(6) + '.tmp')
            temp.write_text(json.dumps(proposed, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temp, path)
            return {'settings': copy.deepcopy(proposed), 'removed': removed}

    def configure_hotkey(self, config):
        self.stop_hotkey()
        if not config['enabled']:
            return
        import ctypes
        from ctypes import wintypes
        ready = threading.Event()
        status = []
        modifiers, key = parse_hotkey(config['hotkey'])
        def listen():
            user32 = ctypes.windll.user32
            self.hotkey_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            message = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            ok = user32.RegisterHotKey(None, 7601, modifiers, key)
            status.append(bool(ok))
            ready.set()
            if not ok:
                self.hotkey_tid = 0
                return
            try:
                while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                    if message.message == 0x0312:
                        threading.Thread(target=self.capture, daemon=True).start()
            finally:
                user32.UnregisterHotKey(None, 7601)
                self.hotkey_tid = 0
        self.hotkey_thread = threading.Thread(target=listen, daemon=True, name='MikeOCR-hotkey')
        self.hotkey_thread.start()
        if not ready.wait(3) or not status or not status[0]:
            raise ValueError('截图快捷键 ' + config['hotkey'] + ' 已被占用或无法注册，请更换。推荐Alt+Z、Alt+A、Alt+Q、Alt+X、Shift+Z')

    def stop_hotkey(self):
        if self.hotkey_tid:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self.hotkey_tid, 0x0012, 0, 0)
        if self.hotkey_thread:
            self.hotkey_thread.join(3)
            if self.hotkey_thread.is_alive():
                raise RuntimeError('旧快捷键线程尚未结束，请稍后重试')
        self.hotkey_thread = None

    def capture(self):
        if not self.capture_lock.acquire(blocking=False):
            return
        config = copy.deepcopy(self.settings['screenshot'])
        if not config['engine']:
            self.capture_lock.release()
            raise ValueError('请先保存截图OCR引擎')
        def select():
            bitmap = None
            form = None
            cursor_hidden = False
            try:
                from System.Drawing import Bitmap, Graphics, Point, Rectangle, Pen, SolidBrush, Color, Size
                from System.Drawing.Imaging import ImageFormat
                from System.IO import MemoryStream
                from System import Boolean
                from System.Reflection import BindingFlags
                from System.Windows.Forms import Form, FormBorderStyle, FormStartPosition, AutoScaleMode, SystemInformation, Keys, Cursors, Cursor
                bounds = SystemInformation.VirtualScreen
                bitmap = Bitmap(bounds.Width, bounds.Height)
                graphics = Graphics.FromImage(bitmap)
                graphics.CopyFromScreen(bounds.Location, Point(0, 0), bounds.Size)
                graphics.Dispose()
                form = Form()
                form.ShowInTaskbar = False
                # Buffer both screenshot background and selection border into a
                # single paint operation; default Form invalidation flashes.
                buffering = form.GetType().GetProperty('DoubleBuffered', BindingFlags.Instance | BindingFlags.NonPublic)
                buffering.SetValue(form, Boolean(True), None)
                form.Text = '米壳OCR截图（Esc取消）'
                form.FormBorderStyle = getattr(FormBorderStyle, 'None')
                form.StartPosition = FormStartPosition.Manual
                form.AutoScaleMode = getattr(AutoScaleMode, 'None')
                form.Bounds = bounds
                form.BackgroundImage = bitmap
                form.TopMost = True
                form.KeyPreview = True
                # Hide the platform cursor and draw our own blue crosshair in
                # the overlay.  A native ``Cursors.Cross`` is rendered by
                # Windows in black/white and cannot be themed reliably; the
                # painted crosshair is still excluded from the captured
                # bitmap because the crop always comes from ``bitmap``.
                form.Cursor = Cursors.Cross
                Cursor.Hide()
                cursor_hidden = True
                state = {'start': None, 'rect': None, 'cursor': None}
                def crosshair_bounds(point):
                    if point is None:
                        return None
                    return Rectangle(point.X - 16, point.Y - 16, 33, 33)
                def invalidate_regions(*regions):
                    dirty = None
                    for region in regions:
                        if region is None:
                            continue
                        dirty = Rectangle.Union(dirty, region) if dirty is not None else region
                    if dirty is not None:
                        dirty.Inflate(3, 3)
                        form.Invalidate(dirty)
                def down(sender, event):
                    previous = crosshair_bounds(state['cursor'])
                    state['cursor'] = event.Location
                    state['start'] = event.Location
                    invalidate_regions(previous, crosshair_bounds(state['cursor']))
                def move(sender, event):
                    previous_cursor = crosshair_bounds(state['cursor'])
                    state['cursor'] = event.Location
                    start = state['start']
                    if start is not None:
                        previous = state['rect']
                        state['rect'] = Rectangle(min(start.X, event.X), min(start.Y, event.Y), abs(event.X-start.X), abs(event.Y-start.Y))
                        invalidate_regions(previous, state['rect'], previous_cursor, crosshair_bounds(state['cursor']))
                    else:
                        invalidate_regions(previous_cursor, crosshair_bounds(state['cursor']))
                def paint(sender, event):
                    if state['rect'] is not None:
                        pen = Pen(Color.FromArgb(255, 60, 150, 255), 2)
                        event.Graphics.DrawRectangle(pen, state['rect'])
                        pen.Dispose()
                    cursor = state['cursor']
                    if cursor is not None:
                        # Use a 2 px stroke so the blue crosshair remains clear
                        # on high-DPI displays while preserving the same color.
                        pen = Pen(Color.FromArgb(235, 30, 105, 235), 2)
                        event.Graphics.DrawLine(pen, cursor.X - 13, cursor.Y, cursor.X + 13, cursor.Y)
                        event.Graphics.DrawLine(pen, cursor.X, cursor.Y - 13, cursor.X, cursor.Y + 13)
                        pen.Dispose()
                        brush = SolidBrush(Color.FromArgb(235, 30, 105, 235))
                        event.Graphics.FillEllipse(brush, cursor.X - 2, cursor.Y - 2, 4, 4)
                        brush.Dispose()
                def up(sender, event):
                    move(sender, event)
                    rect = state['rect']
                    raw = None
                    if rect is not None and rect.Width >= 3 and rect.Height >= 3:
                        crop = bitmap.Clone(rect, bitmap.PixelFormat)
                        stream = MemoryStream()
                        crop.Save(stream, ImageFormat.Png)
                        raw = bytes(stream.ToArray())
                        stream.Dispose()
                        crop.Dispose()
                    form.Close()
                    if raw is not None:
                        self._queue(dict(kind='screenshot', capture=raw,
                                         menu=dict(engine=config['engine'], formats=['txt'])))
                def key(sender, event):
                    if event.KeyCode == Keys.Escape:
                        form.Close()
                form.MouseDown += down
                form.MouseMove += move
                form.MouseUp += up
                form.Paint += paint
                form.KeyDown += key
                form.ShowDialog()
            except Exception as exc:
                self.last_error = '截图失败：' + str(exc)
            finally:
                if cursor_hidden:
                    try:
                        Cursor.Show()
                    except Exception:
                        pass
                if form is not None:
                    form.Dispose()
                if bitmap is not None:
                    bitmap.Dispose()
                self.capture_lock.release()
        try:
            _sta(select)
        except Exception:
            self.capture_lock.release()
            raise
        return True

    def start_tray(self):
        def _tray_icon_candidates():
            """托盘图标候选路径：冻结包、源码运行、脚本所在目录都要能找到米壳图标。"""
            candidates = []
            meipass = getattr(sys, '_MEIPASS', '')
            if meipass:
                candidates.append(Path(meipass) / 'mike_logo.ico')
                candidates.append(Path(meipass) / 'launcher' / 'mike_logo.ico')
            here = Path(__file__).resolve()
            candidates.append(here.parents[2] / 'launcher' / 'mike_logo.ico')
            candidates.append(here.parents[1] / 'assets' / 'mike_logo.ico')
            try:
                candidates.append(Path(sys.argv[0]).resolve().parent / 'mike_logo.ico')
            except Exception:
                pass
            return candidates

        def _load_tray_icon(Icon):
            """依次尝试：磁盘上的多尺寸米壳 ico → 内嵌副本 → exe 自带图标 → 系统默认图标。"""
            for candidate in _tray_icon_candidates():
                try:
                    if candidate.is_file():
                        return Icon(str(candidate))
                except Exception:
                    continue
            try:
                from ..services.tray_icon import ico_bytes
                from System.IO import MemoryStream
                return Icon(MemoryStream(ico_bytes()))
            except Exception:
                pass
            if getattr(sys, 'frozen', False):
                try:
                    return Icon.ExtractAssociatedIcon(sys.executable)
                except Exception:
                    pass
            return None

        def tray_loop():
            from System.Windows.Forms import NotifyIcon, ContextMenuStrip, ToolStripMenuItem, Application, ApplicationContext
            from System.Drawing import SystemIcons, Icon
            context = ApplicationContext()
            tray = NotifyIcon()
            logo = _load_tray_icon(Icon)
            tray.Icon = logo if logo is not None else SystemIcons.Application
            tray.Text = '米壳OCR古籍智能整理系统 V7.9'
            menu = ContextMenuStrip()
            menu.Renderer = create_tray_menu_renderer()
            def restore(*args):
                self.open_main_window()
            def assistant(*args):
                def open_popup():
                    try:
                        self.open_ai_assistant()
                    except Exception as exc:
                        self.last_error = str(exc)
                threading.Thread(target=open_popup, daemon=True).start()
            def capture(*args):
                threading.Thread(target=self.capture, daemon=True).start()
            def exit_app(*args):
                self.exit_requested = True
                self.stop_hotkey()
                for popup in list(self.result_windows.values()):
                    popup.destroy()
                import webview
                for window in list(webview.windows):
                    window.destroy()
            for title, action in [('打开主窗口', restore), ('打开AI助手', assistant), ('截图OCR', capture), ('彻底退出', exit_app)]:
                item = ToolStripMenuItem(title)
                item.Click += action
                menu.Items.Add(item)
            style = {'font': apply_tray_menu_style(menu, 96)}
            def resize_menu(*args):
                previous = style['font']
                style['font'] = apply_tray_menu_style(menu, _tray_menu_dpi(menu))
                previous.Dispose()
            menu.Opening += resize_menu
            tray.ContextMenuStrip = menu
            tray.DoubleClick += restore
            tray.Visible = True
            self.tray = tray
            self._tray_context = context
            try:
                Application.Run(context)
            finally:
                tray.Dispose()
                if logo is not None:
                    logo.Dispose()
                style['font'].Dispose()
                menu.Dispose()
        _sta(tray_loop)

    def close(self):
        self.persist_result_snapshot(self.result_api)
        for job in list(self.jobs.values()):
            if job.get('kind') == 'screenshot' and job.get('texts'):
                self.add_history('\n\n'.join(job['texts']), time.time() - job.get('started', time.time()),
                                 '程序关闭前识别中断；已保存已完成文字。',
                                 (job.get('menu') or {}).get('engine', ''))
        self.pdf_editors.close()
        try:
            self.stop_hotkey()
        except Exception:
            # Process teardown must continue even if a native message loop has
            # already exited along with the last WebView window.
            pass
        if self.tray is not None:
            try:
                self.tray.Visible = False
            except Exception:
                pass  # WinForms may have disposed the icon before webview.start returns.
            try:
                self._tray_context.ExitThread()
            except Exception:
                pass
            self.tray = None
        for identifier in list(self.jobs):
            self.discard(identifier)
        # The hidden original-tool context must not keep the process alive after
        # the real main window has closed.
        auxiliary = list(self.result_windows.values()) + [self.assistant_window, self.tool_window]
        self.assistant_window = self.tool_window = None
        for popup in auxiliary:
            if popup is not None:
                try:
                    popup.destroy()
                except Exception:
                    pass

    def persist_result_snapshot(self, api):
        if api is None or api._pending:
            return False
        record = self.add_history(api._text, api._elapsed, api._warning, api._engine_name,
                                  record_id=api._history_id)
        if record:
            api._history_id = record['id']
            return True
        return False


class ResultApi:
    def __init__(self, service, text, elapsed, warning, screenshot=None, engine_name='', pending=False, history_id=None):
        self._service, self._text, self._elapsed, self._warning = service, text, elapsed, warning
        self._screenshot = screenshot
        self._engine_name = str(engine_name or '')[:200]
        self._pending = bool(pending)
        self._history_id = history_id
        self._speech = None
        self._result_reading_id = None
        self._window = None
        self._pinned = False
        self._maximized = False
        self._dialog = False

    def result_resize(self, width, height, commit=False):
        try:
            width = max(420, min(4096, int(float(width))))
            height = max(280, min(4096, int(float(height))))
            if self._window is not None:
                self._window.resize(width, height)
            if commit:
                self._service.set_result_window_size(width, height)
            return {'width': width, 'height': height}
        except Exception as error:
            raise RuntimeError('调整结果窗口大小失败：' + str(error))

    def update_result(self, text, elapsed, warning='', screenshot=None, engine_name='', pending=False, history_id=None):
        self._text = str(text or '')
        self._elapsed = float(elapsed or 0)
        self._warning = str(warning or '')
        self._screenshot = screenshot
        self._engine_name = str(engine_name or '')[:200]
        self._pending = bool(pending)
        self._history_id = history_id
        return True

    def result_data(self):
        theme = ''
        try:
            theme = self._service.window.evaluate_js("['theme-dark','theme-scholar','theme-print','theme-qingjian'].find(t=>document.body.classList.contains(t)||document.documentElement.classList.contains(t)) || ''")
        except Exception:
            pass
        return {'text': self._text, 'elapsed': round(self._elapsed, 2), 'warning': self._warning,
                'hasScreenshot': bool(self._screenshot), 'pending': self._pending,
                'pinned': self._pinned, 'maximized': self._maximized,
                'theme': theme if theme in ('theme-dark', 'theme-scholar', 'theme-qingjian') else '', 'engineName': self._engine_name}

    def result_screenshot(self):
        if not self._screenshot:
            return ''
        return 'data:image/png;base64,' + base64.b64encode(self._screenshot).decode('ascii')

    def result_copy(self, text):
        clipboard(str(text))
        return True

    def result_search(self, text):
        return self.result_lookup('baidu', text)

    def result_lookup(self, engine, text):
        from urllib.parse import quote
        import webbrowser
        text = str(text).strip()[:2000]
        if not text:
            raise ValueError('请先选择文字')
        encoded = quote(text, safe='')
        targets = {'baidu': 'https://www.baidu.com/s?wd=' + encoded,
                   'baidudict': 'https://dict.baidu.com/s?wd=' + encoded,
                   'zdic': 'https://www.zdic.net/hans/' + encoded,
                   'guoxue': ('https://www.gxdq.com/zidian/' + format(ord(text), 'x') + '.html'
                               if len(text) == 1 else 'https://www.gxdq.com/so.php?sokeytm=' + encoded + '&ka=100')}
        if engine not in targets:
            raise ValueError('查询站点无效')
        webbrowser.open(targets[engine])
        return True

    def result_paste(self):
        return clipboard_content()

    def result_recognize_image(self, data_url):
        if not isinstance(data_url, str) or len(data_url) > 70000000:
            raise ValueError('剪贴板图片过大或格式无效')
        header, separator, encoded = data_url.partition(',')
        if not separator or header.lower() != 'data:image/png;base64':
            raise ValueError('剪贴板图片格式无效')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise ValueError('剪贴板图片数据无效') from exc
        if not raw or len(raw) > 50 * 1024 * 1024:
            raise ValueError('剪贴板图片须小于50MB')
        self._screenshot = raw
        return self._service.enqueue_pasted_image(raw)

    def result_draft(self, text):
        if not isinstance(text, str) or len(text) > 4000000:
            raise ValueError('识别文字过长，未保存编辑内容')
        self._text = text
        return True

    def result_save_draft(self, text):
        self.result_draft(text)
        return self._service.persist_result_snapshot(self)

    def result_close(self, text=None):
        if isinstance(text, str):
            self._text = text[:4000000]
        self._service.persist_result_snapshot(self)
        closer = threading.Timer(0.15, self._window.destroy)
        closer.daemon = True
        closer.start()
        return True

    def result_send_to_assistant(self, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 200000:
            raise ValueError('请选中1至200000字发送至AI助手')
        return self._service.open_ai_assistant(text)

    def result_original_tool(self, kind, text):
        # Running the original OCR tools opens a hidden WebView.  On Windows
        # that WebView can briefly take focus, which used to be interpreted as
        # clicking outside the result window and minimized it.  Treat the
        # whole operation like a dialog until the hidden tool has returned.
        self._dialog = True
        try:
            return self._service.run_original_tool(kind, text)
        finally:
            self._dialog = False

    def result_read_aloud(self, text):
        if self._speech is None:
            self._speech = WindowsSpeechApi()
        run_id = 'quick-result-' + secrets.token_hex(8)
        result = self._speech.speak(run_id, str(text), '', 1.0)
        if result and result.get('ok'):
            self._result_reading_id = run_id
            result['runId'] = run_id
        else:
            self._result_reading_id = None
        return result

    def result_reading_events(self, run_id):
        if self._speech is None or str(run_id or '') != self._result_reading_id:
            return [{'type': 'cancelled'}]
        events = self._speech.get_events(run_id)
        if any(event.get('type') in ('end', 'cancelled', 'error') for event in events):
            self._result_reading_id = None
        return events

    def result_stop_reading(self):
        run_id = self._result_reading_id
        self._result_reading_id = None
        if self._speech is not None:
            try:
                self._speech.cancel(run_id)
            except Exception:
                pass
        return True

    def result_explain(self, text, context):
        text, context = str(text).strip(), str(context)[:2000]
        if not text or len(text) > 1200:
            raise ValueError('请选中1至1200字进行AI解释')
        prompt = '请结合语境解释选中文字的词义、用法，必要时说明典故。不虚构，言简意赅，控制在180个汉字以内。\n选中文字：' + text + '\n语境：' + context
        script = """(async () => { try {
            if (window.__mikeOcrStartInFlight || window.__mikeQuickOcrBusy) throw new Error('主程序正在识别，请稍后再解释');
            if (typeof requireLoginForProtectedAction === 'function' && !requireLoginForProtectedAction()) throw new Error('请先在主程序登录');
            const response = await callAI(PROMPT, null, false, null, {useOcrAi:true, taskType:'brief', max_tokens:512, disableThinking:true, streamResponse:false, throwOnError:true});
            return {ok:true, text:typeof response === 'string' ? response : String(response && (response.text || response.content) || '')};
        } catch(error) { return {ok:false, error:String(error.message || error)}; } })()""".replace('PROMPT', json.dumps(prompt, ensure_ascii=False))
        if not self._service.ai_lock.acquire(blocking=False):
            raise ValueError('已有AI解释正在执行，请稍后重试')
        try:
            completed, result = threading.Event(), []
            def receive(value):
                result.append(value)
                completed.set()
            # pywebview resolves JavaScript promises only through the callback;
            # a synchronous evaluate_js serializes the Promise itself as {}.
            self._service.window.evaluate_js(script, callback=receive)
            if not completed.wait(180):
                raise TimeoutError('AI解释超时，请稍后重试')
            value = result[0]
            if not isinstance(value, dict) or not value.get('ok'):
                raise RuntimeError(value.get('error', 'AI解释未返回有效结果') if isinstance(value, dict) else 'AI解释未返回有效结果')
            return str(value.get('text', ''))
        finally:
            self._service.ai_lock.release()

    def result_pin(self):
        previous = self._pinned
        self._pinned = not previous
        try:
            native = self._window.native
            def apply():
                self._window.on_top = self._pinned
            if getattr(native, 'InvokeRequired', False):
                from System import Action
                native.Invoke(Action(apply))
            else:
                apply()
        except Exception:
            self._pinned = previous
            raise
        return self._pinned

    def result_blur(self):
        if not self._pinned and not self._dialog:
            self._window.minimize()

    def result_minimize(self):
        self._window.minimize()

    def result_move(self, x, y):
        self._window.move(int(x), int(y))
        return True

    def result_toggle_maximize(self):
        self._maximized = not self._maximized
        if self._maximized:
            self._window.maximize()
        else:
            self._window.restore()
        return self._maximized

    def result_export(self, text, fmt):
        if fmt not in ('txt', 'md', 'docx'):
            raise ValueError('导出格式无效')
        import webview
        self._dialog = True
        try:
            excerpt = ''.join(character for character in str(text) if character.isalnum())[:5] or '无文字'
            chosen = self._window.create_file_dialog(webview.SAVE_DIALOG, save_filename='截图-' + excerpt + '_OCR.' + fmt,
                                                    file_types=(fmt.upper() + ' (*.' + fmt + ')',))
            if not chosen:
                return ''
            path = Path(chosen if isinstance(chosen, str) else chosen[0])
            if path.suffix.lower() != '.' + fmt:
                path = path.with_suffix('.' + fmt)
            path.write_bytes(docx_bytes(str(text)) if fmt == 'docx' else str(text).encode('utf-8-sig'))
            return str(path)
        finally:
            self._dialog = False

    # The result popup is a separate WebView, so expose the same screenshot
    # history API as QuickApi instead of opening a second main-window dialog.
    def quick_history(self, query='', date=''):
        return self._service.history_data(query, date)

    def quick_history_item(self, record_id):
        return self._service.history_item(record_id)

    def quick_history_dir(self):
        return str(self._service.history_export_dir())

    def quick_history_choose_dir(self):
        import webview
        owner = self._window or self._service.window
        current = self._service.history_export_dir()
        self._dialog = True
        try:
            chosen = owner.create_file_dialog(webview.FOLDER_DIALOG, directory=str(current))
            if not chosen:
                return ''
            path = chosen if isinstance(chosen, str) else chosen[0]
            return self._service.set_history_dir(path)
        finally:
            self._dialog = False

    def quick_history_export(self, record_id=None, fmt='txt'):
        return self._service.history_export(record_id, fmt, self._window or self._service.window)


def service():
    if _SERVICE is None:
        raise RuntimeError('桌面OCR服务尚未就绪')
    return _SERVICE


class QuickApi(WindowsSpeechApi):
    def __init__(self):
        super().__init__()
        self._quick_owner = False

    def quick_settings(self):
        return copy.deepcopy(service().settings)

    def quick_history(self, query='', date=''):
        return service().history_data(query, date)

    def quick_history_item(self, record_id):
        return service().history_item(record_id)

    def quick_history_dir(self):
        return str(service().history_export_dir())

    def quick_history_choose_dir(self):
        import webview
        owner = self._main_window or service().window
        current = service().history_export_dir()
        chosen = owner.create_file_dialog(webview.FOLDER_DIALOG, directory=str(current))
        if not chosen:
            return ''
        path = chosen if isinstance(chosen, str) else chosen[0]
        return service().set_history_dir(path)

    def quick_history_export(self, record_id=None, fmt='txt'):
        return service().history_export(record_id, fmt, self._main_window or service().window)

    def quick_prepare_result(self, identifier, engine_name=''):
        return service().prepare_result(identifier, engine_name)

    def quick_fail_result(self, identifier, error):
        return service().fail_result(identifier, error)

    def save_preview_image(self, data_url, filename):
        return save_preview_image(data_url, filename)

    def open_app_download(self, filename):
        return _download_export_module()._mike_open_app_download(filename)

    def get_desktop_update_notice(self):
        return _download_export_module()._mike_fetch_desktop_update_notice()

    def download_desktop_update(self, download_url, filename='', sha256=''):
        return _download_export_module()._mike_download_desktop_update(download_url, filename, sha256)

    def pdf_edit_begin(self, name, size):
        return service().pdf_editors.begin(name, size)

    def pdf_edit_append(self, token, offset, content):
        return service().pdf_editors.get(token).append(offset, content)

    def pdf_edit_ready(self, token, password=''):
        return service().pdf_editors.get(token).finish(password)

    def pdf_edit_read(self, token, revision, start, count):
        return service().pdf_editors.get(token).read(revision, start, count)

    def pdf_edit_preview(self, token, revision, page):
        return service().pdf_editors.get(token).preview(revision, page)

    def pdf_edit_apply(self, token, revision, request):
        manager = service().pdf_editors
        foreign = manager.get(request['source_id']) if request.get('source_id') else None
        return manager.get(token).apply(revision, request, foreign)

    def pdf_edit_rollback(self, token, revision):
        return service().pdf_editors.get(token).rollback(revision)

    def pdf_edit_release(self, token, revision):
        service().pdf_editors.get(token).release(revision)
        return True

    def pdf_edit_close(self, token):
        service().pdf_editors.close(token)
        return True

    def pdf_edit_export(self, token, revision, fragment=None):
        import webview
        session = service().pdf_editors.get(token)
        if session.revision != int(revision):
            raise ValueError('PDF版本已更新，请刷新后导出')
        if fragment is None and not session.info()['modified']:
            raise ValueError('PDF尚未修改')
        suffix = '_片段' if fragment is not None else '_new'
        name = Path(session.name).stem + suffix + '.pdf'
        window = self._main_window or service().window
        chosen = window.create_file_dialog(webview.SAVE_DIALOG, save_filename=name, file_types=('PDF文档 (*.pdf)',))
        if not chosen:
            return {'cancelled': True}
        path = chosen if isinstance(chosen, str) else chosen[0]
        result = session.export(path, fragment)
        result['info'] = session.info()
        return result

    def quick_save(self, value):
        return service().save(value)

    def quick_preview_sound(self, effect, volume):
        return quick_ocr_sound.play(effect, volume)

    def quick_uninstall_all_menus(self):
        return service().uninstall_all_menus()

    def quick_next(self):
        if not self._quick_owner:
            return None
        worker = service()
        if worker.last_error:
            error, worker.last_error = worker.last_error, ''
            raise RuntimeError(error)
        return worker.next_job()

    def quick_page(self, identifier, index):
        return service().page(identifier, index)

    def quick_page_done(self, identifier, index, text):
        return service().add_page(identifier, index, text)

    def quick_finish(self, identifier, engine_name=''):
        return service().finish(identifier, engine_name)

    def quick_cancel(self, identifier):
        service().discard(identifier)
        return True

    def quick_capture(self):
        return service().capture()

    def quick_open_result_window(self):
        worker = service()
        if worker.result_window is not None and worker.result_api is not None:
            # 已有结果窗口：仅唤起，不重置其中内容。
            try:
                worker.result_window.show()
                worker.result_window.restore()
            except Exception:
                pass
            return True
        worker.show_result('', 0, '', None, '', pending=True)
        api, popup = worker.result_api, worker.result_window
        if api is not None and popup is not None:
            api.update_result('', 0, '空白结果窗口，可直接粘贴或编辑文字。', None, '', False)
            try:
                popup.evaluate_js('window.mikeQuickResultLoad && window.mikeQuickResultLoad()')
            except Exception:
                pass
        return True


class AssistantPopupApi(QuickApi):
    def __init__(self, owner):
        super().__init__()
        self._owner = owner

    def assistant_data(self):
        theme = self._owner.window.evaluate_js("['theme-dark','theme-scholar','theme-print','theme-qingjian'].find(t=>document.body.classList.contains(t)||document.documentElement.classList.contains(t)) || ''")
        return {'draft': self._owner.assistant_draft, 'theme': theme}

    def assistant_ready(self):
        self._owner.window.hide()
        self._window.show()
        self._window.restore()
        self._owner.assistant_ready.set()
        return True

    def assistant_call_ai(self, prompt, system_msg, options):
        """Reuse the main reader's live configuration and request implementation."""
        if not isinstance(prompt, str) or len(prompt) > 1000000 or not isinstance(options, dict):
            raise ValueError('AI请求参数无效')
        # Keep the chat policy options when the standalone assistant delegates
        # the request back to the main reader.  Dropping disableThinking here
        # made the popup silently revert to the provider default and could
        # produce a reasoning-only response with finish_reason=length.
        allowed = ('history', 'imageData', 'imageMime', 'provider', 'model',
                   'disableThinking', 'max_tokens', 'temperature', 'taskType',
                   'inputLength')
        options = {key: options[key] for key in allowed if key in options}
        options.update(throwOnError=True, streamResponse=False)
        call = 'callAI(' + json.dumps(prompt, ensure_ascii=False) + ',' + json.dumps(system_msg, ensure_ascii=False) + ',true,null,' + json.dumps(options, ensure_ascii=False) + ')'
        script = """(async()=>{try{
          const response=await CALL;
          const text=typeof response==='string'?response:response&&response.text;
          if(!text)throw new Error('AI未返回文字，请检查所选模型与接口配置');
          return {ok:true,response:{text:text,tokens:response&&response.tokens||0}};
        }catch(e){return {ok:false,error:String(e.message||e)}}})()"""
        script = script.replace('CALL', call, 1)
        ready, values = threading.Event(), []
        def receive(value):
            values.append(value)
            ready.set()
        self._owner.window.evaluate_js(script, callback=receive)
        if not ready.wait(300):
            raise RuntimeError('AI回答超时，请稍后重试')
        value = values[0]
        if not isinstance(value, dict) or not value.get('ok'):
            raise RuntimeError(value.get('error', 'AI请求失败') if isinstance(value, dict) else 'AI请求失败')
        return value['response']


def initialize(window, reader_url):
    global _SERVICE
    _SERVICE = QuickService(window, reader_url)
    _SERVICE.start_tray()
    try:
        _SERVICE.configure_hotkey(_SERVICE.settings['screenshot'])
    except Exception as exc:
        _SERVICE.last_error = str(exc)
    for slot, path in INITIAL_REQUESTS:
        _SERVICE.enqueue(slot, path)
    INITIAL_REQUESTS.clear()
    return _SERVICE


def forward_request(slot, path):
    """Send authenticated command to an existing native host, or queue a cold start."""
    from mike_ocr_app_launcher import _reader_host_state_path
    state_path = _reader_host_state_path()
    import urllib.request
    import urllib.error
    try:
        state = json.loads(state_path.read_text(encoding='utf-8'))
        request = urllib.request.Request('http://127.0.0.1:' + str(int(state['port'])) + '/quick-ocr',
                    data=json.dumps(dict(token=state['token'], slot=int(slot), path=path)).encode('utf-8'),
                    headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read())
            if response.status != 202:
                raise RuntimeError(payload.get('message', '右键OCR任务未受理'))
        return True
    except urllib.error.HTTPError as exc:
        raise RuntimeError('当前运行的程序未受理右键OCR，请从托盘彻底退出旧版，再打开V7.9。') from exc
    except (OSError, ValueError, KeyError):
        return False
