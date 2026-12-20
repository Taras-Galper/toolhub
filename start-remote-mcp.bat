@echo off
rem Remote MCP endpoint for cloud assistants (ChatGPT, claude.ai). Put a tunnel in front of port 8801.
cd /d "%~dp0"
.venv\Scripts\python mcp\toolhub_mcp.py --as chatgpt --http
pause
