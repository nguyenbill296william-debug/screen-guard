@echo off
rem Double-click to rebuild ScreenGuard.exe with the official python.org Python on this PC.
rem (Its files are signed, so Windows Smart App Control doesn't block them.)
rem Result: Downloads\ScreenGuard\ScreenGuard.exe and ScreenGuard.zip
setlocal
cd /d "%~dp0.."
echo Building Screen Guard... (this takes a few minutes, the window closes by itself)
call :main > "%~dp0build_log.txt" 2>&1
if errorlevel 1 (
  echo.
  echo Build FAILED - see build\build_log.txt
  type "%~dp0build_log.txt"
  pause
  exit /b 1
)
exit /b 0

:main
set "PY="
for %%v in (3.12 3.13 3.11 3.14 3.10) do (
  if not defined PY (
    py -%%v -c "import sys" >nul 2>&1 && set "PY=py -%%v"
  )
)
if not defined PY (
  python -c "import sys; assert 'WindowsApps' not in sys.executable" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo ERROR: no python.org Python found
  exit /b 1
)
echo Using: %PY%
%PY% -c "import sys; print(sys.version); print(sys.executable)"
powershell -NoProfile -Command "$b = (%PY% -c 'import sys;print(sys.base_prefix)'); (Get-AuthenticodeSignature (Join-Path $b 'DLLs\_socket.pyd')).SignerCertificate.Subject" 2>nul

if not exist ".buildenv\Scripts\python.exe" (
  echo Creating build environment...
  %PY% -m venv .buildenv || exit /b 1
)
set "V=.buildenv\Scripts\python.exe"
"%V%" -m pip install --disable-pip-version-check -q --upgrade pip
"%V%" -m pip install --disable-pip-version-check -q pyinstaller "opencv-python-headless<5" numpy pillow pystray sv_ttk comtypes || exit /b 1
"%V%" build\make_icon.py || exit /b 1

"%V%" -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name ScreenGuard ^
  --icon "%CD%\build\screenguard.ico" ^
  --add-data "%CD%\build\screenguard.ico;." ^
  --version-file "%CD%\build\version_info.txt" ^
  --hidden-import pystray._win32 ^
  --collect-data sv_ttk ^
  --exclude-module unittest --exclude-module pydoc_data --exclude-module setuptools ^
  --exclude-module PIL._avif --exclude-module PIL.AvifImagePlugin ^
  --exclude-module PIL._webp --exclude-module PIL.WebPImagePlugin ^
  --exclude-module PIL._imagingcms --exclude-module PIL.ImageCms ^
  --exclude-module PIL._imagingft --exclude-module lib2to3 ^
  --distpath dist --workpath build\work --specpath build ^
  screenguard.py || exit /b 1

set "OUT=%USERPROFILE%\Downloads\ScreenGuard"
if not exist "%OUT%" mkdir "%OUT%"
rem close the running copy so it can be replaced
taskkill /im ScreenGuard.exe /f >nul 2>&1
timeout /t 2 /nobreak >nul
copy /y dist\ScreenGuard.exe "%OUT%\ScreenGuard.exe" || exit /b 1
powershell -NoProfile -Command "Compress-Archive -Force -Path '%OUT%\ScreenGuard.exe' -DestinationPath '%OUT%\ScreenGuard.zip'"
echo BUILD OK: %OUT%\ScreenGuard.exe
start "" "%OUT%\ScreenGuard.exe"
exit /b 0
