@echo off
rem Restart the remote MCP server (port 8801) after code or config changes.
cd /d "%~dp0"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":8801 .*LISTENING"') do taskkill /PID %%p /F >nul 2>&1
timeout /t 2 /nobreak >nul
set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ToolHub-MCP.vbs"
if exist "%VBS%" (
  wscript "%VBS%"
  echo Remote MCP server restarted in the background. Log: mcp.log
) else (
  start "ToolHub MCP" start-remote-mcp.bat
  echo Remote MCP server restarted in its own window. Run autostart-mcp-on.bat to have it start with Windows.
)
timeout /t 3 >nul
