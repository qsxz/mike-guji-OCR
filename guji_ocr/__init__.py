"""Single-document OCR application package."""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent
MAIN_HTML = PACKAGE_DIR / "reader" / "米壳OCR古籍智能整理系统.html"
READER_DIR = PACKAGE_DIR / "reader"
QUICK_OCR_DIR = PACKAGE_DIR / "quick_ocr"
PDF_EDITOR_DIR = PACKAGE_DIR / "pdf_editor"
SERVICES_DIR = PACKAGE_DIR / "services"
ASSETS_DIR = PACKAGE_DIR / "assets"
SHARED_DIR = PACKAGE_DIR / "shared"
