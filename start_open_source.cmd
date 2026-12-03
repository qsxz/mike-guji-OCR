@echo off
setlocal
cd /d "%~dp0"
set "MIKE_OCR_NO_LOCAL=1"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "mike_ocr_app_launcher.py"
) else (
  python "mike_ocr_app_launcher.py"
)
endlocal
