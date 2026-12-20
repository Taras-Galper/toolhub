@echo off
rem Checks the hub, the local MCP server and (with --public) the Cloudflare URL. Never prints tokens.
cd /d "%~dp0"
.venv\Scripts\python verify_integration.py %*
pause
