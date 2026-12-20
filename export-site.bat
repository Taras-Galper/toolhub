@echo off
cd /d "%~dp0"
if not exist .venv (
  echo Run start-hub.bat once first, it creates the Python environment.
  pause
  exit /b 1
)
.venv\Scripts\python export_site.py %*
pause
