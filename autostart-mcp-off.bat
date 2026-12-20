@echo off
rem Stop starting the remote MCP server with Windows. A server already running keeps running until restart-mcp.bat or a reboot.
set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ToolHub-MCP.vbs"
if exist "%VBS%" (del "%VBS%" & echo The remote MCP server no longer starts with Windows.) else echo Autostart was not on.
pause
