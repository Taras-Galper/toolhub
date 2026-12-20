@echo off
rem Remote MCP endpoint for cloud assistants (ChatGPT, claude.ai). Cloudflare Tunnel sends mcp.<your domain> here.
rem Uses the scoped deploy token "chatgpt-deploy" from config.yaml (never the admin token).
cd /d "%~dp0"
.venv\Scripts\python mcp\toolhub_mcp.py --as chatgpt-deploy --http
pause
