@echo off
setlocal
cd /d "%~dp0"
set "MIKE_OCR_NO_LOCAL=0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "launcher\mike_ocr_app_launcher.py"
) else (
  python "launcher\mike_ocr_app_launcher.py"
)
endlocal
