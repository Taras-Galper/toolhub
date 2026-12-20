"""
ToolHub MCP server - lets AI assistants publish, inspect and test tools on your ToolHub.

Local (Claude desktop, Claude Code, Open WebUI/LibreChat with DeepSeek...):
    python mcp/toolhub_mcp.py --as claude
      -> stdio transport; token for "claude" is read from config.yaml

Remote (ChatGPT, claude.ai custom connectors - via Cloudflare Tunnel / Tailscale Funnel):
    python mcp/toolhub_mcp.py --as chatgpt --http
      -> streamable HTTP on port 8801 at a secret path printed on startup

Every publish lands in the hub's approval queue; the owner approves it in the dashboard.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Literal

import logging

import httpx
import yaml
from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parent.parent
logging.getLogger("httpx").setLevel(logging.WARNING)
CONFIG_PATH = ROOT / "config.yaml"

parser = argparse.ArgumentParser(description="ToolHub MCP server")
parser.add_argument("--as", dest="as_name", default=os.environ.get("TOOLHUB_AS", "claude"),
                    help="which publish token from config.yaml to use (claude, chatgpt, deepseek, ...)")
parser.add_argument("--hub", default=os.environ.get("TOOLHUB_URL"), help="hub URL, default http://localhost:<port>")
parser.add_argument("--token", default=os.environ.get("TOOLHUB_TOKEN"), help="explicit token (overrides --as)")
parser.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
parser.add_argument("--port", type=int, default=int(os.environ.get("TOOLHUB_MCP_PORT", 8801)))
args, _ = parser.parse_known_args()

cfg: dict = {}
if CONFIG_PATH.exists():
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
HUB = (args.hub or f"http://localhost:{cfg.get('port', 8800)}").rstrip("/")
TOKEN = args.token or (cfg.get("publish_tokens") or {}).get(args.as_name)
if not TOKEN:
    sys.exit(f"No token: start the hub once to create config.yaml, or pass --token. (looked for publish_tokens.{args.as_name})")

client = httpx.Client(base_url=HUB, headers={"X-Toolhub-Token": TOKEN}, timeout=60)


def call(method: str, path: str, **kw) -> Any:
    try:
        r = client.request(method, path, **kw)
    except httpx.ConnectError:
        raise RuntimeError(f"Cannot reach ToolHub at {HUB}. Is the hub running?") from None
    try:
        data = r.json()
    except ValueError:
        data = r.text
    if r.status_code >= 400:
        detail = data.get("error") if isinstance(data, dict) else data
        raise RuntimeError(f"ToolHub error {r.status_code}: {json.dumps(detail) if not isinstance(detail, str) else detail}")
    return data


INSTRUCTIONS = """ToolHub is the user's personal launcher for their own tools, running on their local network.
Tools can be written in any language; each is a folder with a tool.yaml manifest.
Before publishing, call get_publishing_spec once and follow it exactly.
Publishing never goes live immediately: it enters an approval queue and the user approves it in the dashboard.
After the user approves, you can call run_tool to test the tool and read its logs."""

mcp = FastMCP("toolhub", instructions=INSTRUCTIONS)


@mcp.tool()
def get_publishing_spec() -> str:
    """Return the rules for packaging a tool for ToolHub (manifest format, folder layout, input types,
    how arguments and outputs work). Read this before calling publish_tool."""
    return call("GET", "/api/spec")


@mcp.resource("toolhub://spec")
def spec_resource() -> str:
    """ToolHub publishing spec."""
    return call("GET", "/api/spec")


@mcp.tool()
def list_tools() -> list[dict]:
    """List the tools currently on the dashboard (approved), with their kind, inputs and any manifest errors."""
    keep = ("id", "name", "kind", "description", "language", "version", "tags", "inputs", "errors", "running")
    return [{k: t.get(k) for k in keep} for t in call("GET", "/api/tools")]


@mcp.tool()
def get_tool(tool_id: str, include_contents: bool = False, paths: list[str] | None = None) -> dict:
    """Get one tool's manifest and file list. Set include_contents=true to also get the text of its files
    (or pass specific paths). Use this before updating an existing tool."""
    t = call("GET", f"/api/tools/{tool_id}")
    if include_contents or paths:
        wanted = paths or [f["path"] for f in t["files"] if f["size"] < 200_000][:60]
        t["contents"] = {p: call("GET", f"/api/tools/{tool_id}/file", params={"path": p}) for p in wanted}
    return t


@mcp.tool()
def publish_tool(
    manifest_yaml: str,
    files: dict[str, str],
    note: str,
    mode: Literal["full", "patch"] = "full",
    delete_files: list[str] | None = None,
    binary_files_base64: dict[str, str] | None = None,
) -> dict:
    """Submit a new tool, or an update to an existing one, to the approval queue.

    manifest_yaml: full text of tool.yaml (see get_publishing_spec). The id decides which tool this is.
    files: relative path -> text content, e.g. {"main.py": "...", "requirements.txt": "..."}. Do not include tool.yaml here.
    note: one or two sentences for the owner: what the tool does, or what changed and why.
    mode: "full" replaces the tool's files entirely; "patch" keeps existing files and overlays these.
    delete_files: (patch mode) paths to remove.
    binary_files_base64: relative path -> base64 for images or other binary files.
    """
    body = {"manifest": manifest_yaml, "files": files, "note": note, "mode": mode,
            "delete_files": delete_files or [], "binary_files": binary_files_base64 or {}}
    return call("POST", "/api/publish", json=body)


@mcp.tool()
def list_pending() -> list[dict]:
    """List submissions still waiting for the owner's approval."""
    return call("GET", "/api/pending")


def _summ(run: dict, tail: int = 6000) -> dict:
    log = run.get("log", "")
    return {
        "run_id": run["id"], "tool_id": run["tool_id"], "status": run["status"], "exit_code": run.get("exit_code"),
        "outputs": run.get("outputs", []), "port": run.get("port"),
        "log": log if len(log) <= tail else "...[earlier output cut]...\n" + log[-tail:],
    }


@mcp.tool()
def run_tool(tool_id: str, inputs: dict[str, Any] | None = None, wait_seconds: int = 60) -> dict:
    """Run an approved tool with the given inputs and wait up to wait_seconds for it to finish.
    Returns status, exit code, console output and output file names. For file inputs pass
    {"name": {"filename": "x.png", "base64": "..."}}. Web tools return as soon as they start (see port)."""
    run = call("POST", f"/api/tools/{tool_id}/run", json={"inputs": inputs or {}})
    deadline = time.time() + max(0, min(wait_seconds, 600))
    while True:
        r = call("GET", f"/api/runs/{run['id']}")
        if r["status"] != "running" or r["kind"] == "web" or time.time() > deadline:
            return _summ(r)
        time.sleep(1)


@mcp.tool()
def get_run(run_id: str) -> dict:
    """Get the status and console output of a run (use for long runs that outlived run_tool's wait)."""
    return _summ(call("GET", f"/api/runs/{run_id}"))


@mcp.tool()
def read_run_output(run_id: str, path: str) -> str:
    """Read a text output file produced by a run (e.g. a .dxf, .csv, .json). Returns at most 100 KB."""
    try:
        r = client.get(f"/api/runs/{run_id}/out/{path}")
    except httpx.ConnectError:
        raise RuntimeError(f"Cannot reach ToolHub at {HUB}") from None
    if r.status_code >= 400:
        raise RuntimeError(f"ToolHub error {r.status_code}")
    if b"\0" in r.content[:4096]:
        return f"[binary file, {len(r.content)} bytes]"
    return r.content[:100_000].decode("utf-8", errors="replace")


def main() -> None:
    if not args.http:
        mcp.run()  # stdio
        return
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    secret = cfg.get("mcp_secret")
    if not secret:
        secret = secrets.token_urlsafe(16)
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, "a", encoding="utf-8") as f:
                f.write(f"\n# secret path for the remote MCP endpoint\nmcp_secret: {secret}\n")
    # The secret path is the access key - share the URL only with your assistant's connector settings.
    mcp.settings.streamable_http_path = f"/{secret}/mcp"
    mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    print(f"\n  ToolHub MCP (HTTP) as '{args.as_name}'")
    print(f"    local URL:  http://localhost:{args.port}/{secret}/mcp")
    print(f"    behind a tunnel use:  https://<your-tunnel-host>/{secret}/mcp\n")
    uvicorn.run(mcp.streamable_http_app(), host="0.0.0.0", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
