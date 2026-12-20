@echo off
rem Start ToolHub hidden every time you sign in to Windows. Log: hub.log. Undo: autostart-off.bat
cd /d "%~dp0"
if not exist .venv (
  echo Run start-hub.bat once first, it creates the Python environment.
  pause
  exit /b 1
)
set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ToolHub.vbs"
> "%VBS%" echo Set sh = CreateObject("WScript.Shell")
>> "%VBS%" echo sh.CurrentDirectory = "%~dp0"
>> "%VBS%" echo sh.Run "cmd /c .venv\Scripts\python.exe hub\server.py >> hub.log 2>&1", 0, False
echo ToolHub will now start by itself when you sign in.
netstat -ano | findstr /r /c:":8800 .*LISTENING" >nul
if errorlevel 1 (
  wscript "%VBS%"
  echo Started it in the background now.
) else (
  echo ToolHub is already running - close its window and it will run hidden from the next sign-in,
  echo or run "%VBS%" after closing it.
)
pause
