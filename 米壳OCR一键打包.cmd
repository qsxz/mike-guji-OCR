@echo off
rem Version: V1.1-12.04
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul 2>&1
set "ROOT=%~dp0"
cd /d "%ROOT%"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "MENU_B64=PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT0KICAgICAg57Gz5aOzT0NSIOW8gOa6kOeJiCDCtyDkuIDplK7miZPljIXkuK3lv4MgIChWMS4xKQo9PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PQoKICAxLiDlhY3lronoo4XljZXmlofku7bniYjvvIhXaW4xMCB4NjTvvIxWNy4477yJICAgICAgICAgICBb5o6o6I2QXQogIDIuIOS7heiHquajgO+8iOajgOafpSBQeXRob24gLyBQeUluc3RhbGxlciAvIOa6kOeggei1hOa6kO+8iQogIDAuIOmAgOWHugoK6K+36YCJ5oup77yI5oyJIDEtMiDmiJYgMO+8jOWbnui9puehruiupO+8ie+8mgo="

title MiKe OCR Open-Source Build Center

:menu
cls
powershell -NoProfile -Command "$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new();$s=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('%MENU_B64%'));[Console]::Write($s)" 2>nul
if errorlevel 1 (
    echo ==============================================================
    echo MiKe OCR Open-Source Build Center
    echo 1=portable-one-file 2=self-check 0=exit
)
choice /c 120 /n /m " "
if errorlevel 3 exit /b 0
if errorlevel 2 goto :build2
if errorlevel 1 goto :build1
goto :menu

:build1
set "BUILD_NAME=MikeOCR V7.9 Win10 x64 portable one-file"
set "BUILD_TARGET=installer\build_open_source_onefile.py"
set "ONLY_CHECK=0"
goto :run_build

:build2
set "BUILD_NAME=Self-check only"
set "BUILD_TARGET=installer\build_open_source_onefile.py"
set "ONLY_CHECK=1"
goto :run_build

:run_build
if "%MIKE_OCR_MENU_DRY_RUN%"=="1" goto :dry_run
call :select_python
if errorlevel 1 goto :python_failed
"%PY%" "%BUILD_TARGET%" --self-check
set "RC=%errorlevel%"
if not "%RC%"=="0" goto :finish
if "%ONLY_CHECK%"=="1" goto :finish
"%PY%" "%BUILD_TARGET%"
set "RC=%errorlevel%"
goto :finish

:dry_run
echo.
echo DRYRUN_TARGET=%BUILD_TARGET%
echo DRYRUN_ONLY_CHECK=%ONLY_CHECK%
set "RC=0"
goto :finish

:python_failed
set "RC=1"
echo [ERROR] No usable 64-bit build Python with PyInstaller was found.
goto :finish

:finish
echo.
echo ==============================================================
if "%RC%"=="0" echo [OK] %BUILD_NAME%
if not "%RC%"=="0" echo [FAILED] %BUILD_NAME% - error code %RC%
echo ==============================================================
if "%MIKE_OCR_MENU_DRY_RUN%"=="1" goto :menu
pause
goto :menu

:select_python
set "PY="
if defined MIKE_OCR_BUILD_PYTHON set "PY=%MIKE_OCR_BUILD_PYTHON%"
if not defined PY if exist "%ROOT%..\..\.venv\Scripts\python.exe" set "PY=%ROOT%..\..\.venv\Scripts\python.exe"
if not defined PY if exist "%ROOT%.venv\Scripts\python.exe" set "PY=%ROOT%.venv\Scripts\python.exe"
if not defined PY for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
call :verify_python_pyinstaller
if defined PY exit /b 0
exit /b 1

:verify_python_pyinstaller
if not defined PY exit /b 0
if not exist "%PY%" (
  set "PY="
  exit /b 0
)
"%PY%" -c "import struct,sys; sys.exit(0 if struct.calcsize('P')==8 else 1)" >nul 2>&1
if errorlevel 1 (
  set "PY="
  exit /b 0
)
"%PY%" -c "import PyInstaller" >nul 2>&1
if errorlevel 1 set "PY="
exit /b 0
