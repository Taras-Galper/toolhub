@echo off
rem Stop starting ToolHub with Windows. A hub already running keeps running until you restart or end python.exe.
set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ToolHub.vbs"
if exist "%VBS%" (del "%VBS%" & echo ToolHub no longer starts with Windows.) else echo Autostart was not on.
pause
