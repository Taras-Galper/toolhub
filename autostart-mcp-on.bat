@echo off
rem Start the remote MCP server hidden every time you sign in to Windows. Log: mcp.log. Undo: autostart-mcp-off.bat
cd /d "%~dp0"
if not exist .venv (
  echo Run start-hub.bat once first, it creates the Python environment.
  pause
  exit /b 1
)
set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ToolHub-MCP.vbs"
> "%VBS%" echo Set sh = CreateObject("WScript.Shell")
>> "%VBS%" echo sh.CurrentDirectory = "%~dp0"
>> "%VBS%" echo sh.Run "cmd /c .venv\Scripts\python.exe mcp\toolhub_mcp.py --as chatgpt-deploy --http >> mcp.log 2>&1", 0, False
echo The remote MCP server will now start by itself when you sign in.
netstat -ano | findstr /r /c:":8801 .*LISTENING" >nul
if errorlevel 1 (
  wscript "%VBS%"
  echo Started it in the background now.
) else (
  echo It is already running - run restart-mcp.bat to switch it to the background.
)
pause
