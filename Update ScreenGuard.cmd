@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0msix\build_msix.ps1" %*
if errorlevel 1 (
  echo.
  echo MSIX build failed. Review the output above.
  pause
  exit /b 1
)
exit /b 0
