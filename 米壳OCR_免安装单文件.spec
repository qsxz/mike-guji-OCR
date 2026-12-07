# -*- mode: python ; coding: utf-8 -*-
"""米壳OCR V7.9 Win10 x64 免安装单文件打包配置。

frozen 时入口通过 sys._MEIPASS/guji_ocr 找主界面（base_launcher.SINGLE_DIR_NAME='guji_ocr'），
onefile 下所有 datas 解到临时 _MEIPASS，保留 guji_ocr 目录结构即可。
不含 Paddle / 本地模型，保持单文件体积精简。
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve()
ICON = ROOT / "launcher" / "mike_logo.ico"

BLOCK_DIRS = {"__pycache__", ".git", ".venv", "logs", "tmp", "temp", "tests", "test"}
BLOCK_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp", ".bak"}


def collect_tree(source_root: Path, dest_root: str):
    entries = []
    for path in source_root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(source_root)
        if any(part in BLOCK_DIRS for part in rel.parts):
            continue
        if path.suffix.lower() in BLOCK_SUFFIXES:
            continue
        entries.append((str(path), str(Path(dest_root) / rel.parent)))
    return entries


datas = collect_tree(ROOT / "guji_ocr", "guji_ocr")
HAS_OCR_EVAL = (ROOT / "ocr_eval" / "reader-ocr-eval.js").is_file() and (ROOT / "ocr_eval" / "reader-ocr-eval.css").is_file()
HAS_BATCH_OCR = (
    (ROOT / "batch_ocr" / "worker" / "server.py").is_file()
    and (ROOT / "batch_ocr" / "paddleocr_ui" / "server.py").is_file()
)
if (ROOT / "ocr_eval").is_dir():
    datas += collect_tree(ROOT / "ocr_eval", "ocr_eval")
if (ROOT / "batch_ocr").is_dir():
    datas += collect_tree(ROOT / "batch_ocr", "batch_ocr")
for pkg in ("pypdfium2", "pypdfium2_raw"):
    try:
        datas += collect_data_files(pkg, include_py_files=False)
    except Exception:
        pass

# 托盘图标：冻结后也必须能在 _MEIPASS 里找到，否则托盘会退化成系统默认图标。
LAUNCHER_ICON = ROOT / "launcher" / "mike_logo.ico"
if LAUNCHER_ICON.is_file():
    datas += [(str(LAUNCHER_ICON), "."), (str(LAUNCHER_ICON), "launcher")]

hiddenimports = {
    "mike_ocr_launcher",
    "flask", "werkzeug", "jinja2", "markupsafe", "itsdangerous", "blinker", "click",
    "requests", "urllib3", "certifi", "charset_normalizer", "idna",
    "webview", "webview.platforms.edgechromium",
    "PIL", "PIL.Image", "fitz", "pymupdf",
    "clr", "pythonnet",
    "guji_ocr", "guji_ocr.services", "guji_ocr.services.ocr_server",
    "guji_ocr.services.char_align",
    "guji_ocr.services.windows_speech", "guji_ocr.services.desktop_feedback",
    "guji_ocr.quick_ocr", "guji_ocr.quick_ocr.quick_ocr",
    "guji_ocr.pdf_editor", "guji_ocr.pdf_editor.pdf_page_editor",
}
if HAS_BATCH_OCR and HAS_OCR_EVAL:
    hiddenimports.update({
        "flask", "werkzeug", "jinja2", "markupsafe", "itsdangerous", "blinker", "click",
        "paddleocr_ui", "paddleocr_ui.server",
    })
try:
    hiddenimports.update(collect_submodules("webview.platforms"))
except Exception:
    pass

a = Analysis(
    [str(ROOT / "launcher" / "mike_ocr_app_launcher.py")],
    pathex=[str(ROOT), str(ROOT / "launcher")] + ([str(ROOT / "batch_ocr")] if HAS_BATCH_OCR else []),
    binaries=[],
    datas=datas,
    hiddenimports=sorted(hiddenimports),
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=[
        "paddle", "paddleocr", "paddlex", "modelscope",
        "pandas", "numpy", "matplotlib", "tensorflow", "torch",
        "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6",
        "pytest", "IPython", "notebook", "jupyter",
        # 本地 PP-OCRv6 引擎在独立运行时里才用到 cv2/scipy/sklearn，
        # 打进壳层会把单文件从 ~44MB 抬到 ~100MB，这里显式排除。
        "cv2", "scipy", "sklearn",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="米壳OCR古籍智能整理系统",
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False, argv_emulation=False,
    target_arch=None, codesign_identity=None, entitlements_file=None,
    icon=str(ICON) if ICON.is_file() else None,
)
