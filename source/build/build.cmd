@echo off
rem Builds the production --onedir PyInstaller bundle into dist\ScreenGuard\
setlocal
set "ROOT=%~dp0..\.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"
cd /d "%ROOT%"

set "PY="
for %%v in (3.13 3.12 3.11 3.14) do (
  if not defined PY (
    py -%%v -c "import sys" >nul 2>&1 && set "PY=py -%%v"
  )
)
if not defined PY (
  python -c "import sys" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo ERROR: Python 3.11+ not found. Install Python from python.org or Microsoft Store.
  exit /b 1
)

set "VENV=%ROOT%\.venv"
if exist "%VENV%\Scripts\python.exe" (
  "%VENV%\Scripts\python.exe" -c "import sys" >nul 2>&1
  if errorlevel 1 (
    echo Existing .venv is broken; recreating...
    rmdir /s /q "%VENV%"
  )
)
if not exist "%VENV%\Scripts\python.exe" (
  echo Creating virtual environment with %PY%...
  %PY% -m venv "%VENV%" || exit /b 1
)

set "V=%VENV%\Scripts\python.exe"
"%V%" -m pip install --disable-pip-version-check -q --upgrade pip || exit /b 1
"%V%" -m pip install --disable-pip-version-check -q -r "%ROOT%\requirements-dev.txt" || exit /b 1

"%V%" "%ROOT%\source\build\make_icon.py" || exit /b 1

"%V%" -m PyInstaller --noconfirm --clean ^
  --distpath "%ROOT%\dist" ^
  --workpath "%ROOT%\source\build\work" ^
  "%ROOT%\source\build\ScreenGuard.spec" || exit /b 1

echo BUILD OK: %ROOT%\dist\ScreenGuard\ScreenGuard.exe
exit /b 0
