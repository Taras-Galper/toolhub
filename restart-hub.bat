@echo off
rem Restart ToolHub after code or config changes.
cd /d "%~dp0"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8800 .*LISTENING"') do taskkill /PID %%p /F >nul 2>&1
timeout /t 2 /nobreak >nul
set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ToolHub.vbs"
if exist "%VBS%" (
  wscript "%VBS%"
  echo ToolHub restarted in the background.
) else (
  start "ToolHub" start-hub.bat
  echo ToolHub restarted in its own window. Run autostart-on.bat to have it start with Windows instead.
)
timeout /t 3 >nul
