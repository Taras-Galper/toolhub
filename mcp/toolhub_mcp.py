"""
ToolHub MCP server - lets AI assistants publish, inspect and test tools on your ToolHub.

Local (Claude desktop, Claude Code, Open WebUI/LibreChat with DeepSeek...):
    python mcp/toolhub_mcp.py --as claude
      -> stdio transport; token for "claude" is read from config.yaml

Remote (ChatGPT, claude.ai custom connectors - via Cloudflare Tunnel / Tailscale Funnel):
    python mcp/toolhub_mcp.py --as chatgpt-deploy --http
      -> streamable HTTP on 127.0.0.1:8801 at a secret path printed on startup

--as picks a token from config.yaml: a scoped deploy token (deploy_tokens) or a publish token
(publish_tokens). With a publish token every submission waits in Review. With a deploy token,
updates the approval rules allow go live at once (staged, health-checked, rolled back on failure);
everything else waits in Review. See TOOLHUB_CHATGPT_INTEGRATION.md.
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
                    help="which token from config.yaml to use: a deploy_tokens name (chatgpt-deploy) "
                         "or a publish_tokens name (claude, chatgpt, deepseek, ...)")
parser.add_argument("--hub", default=os.environ.get("TOOLHUB_URL"), help="hub URL, default http://localhost:<port>")
parser.add_argument("--token", default=os.environ.get("TOOLHUB_TOKEN"), help="explicit token (overrides --as)")
parser.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
parser.add_argument("--port", type=int, default=int(os.environ.get("TOOLHUB_MCP_PORT", 8801)))
parser.add_argument("--bind", default=os.environ.get("TOOLHUB_MCP_BIND", "127.0.0.1"),
                    help="address to listen on in --http mode (default 127.0.0.1: only the local tunnel connects)")
args, _ = parser.parse_known_args()

cfg: dict = {}
if CONFIG_PATH.exists():
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
HUB = (args.hub or f"http://localhost:{cfg.get('port', 8800)}").rstrip("/")
_dep = (cfg.get("deploy_tokens") or {}).get(args.as_name)
TOKEN = args.token or (_dep.get("token") if isinstance(_dep, dict) else None) \
    or (cfg.get("publish_tokens") or {}).get(args.as_name)
if not TOKEN:
    sys.exit(f"No token: start the hub once to create config.yaml, or pass --token. "
             f"(looked for deploy_tokens.{args.as_name} and publish_tokens.{args.as_name})")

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


INSTRUCTIONS = """ToolHub is the user's personal launcher for their own tools, running on their own computer.
Tools can be written in any language; each is a folder with a tool.yaml manifest.
Before publishing, call get_publishing_spec once and follow it exactly. Call get_status to see what your
token may do and the approval rules.
publish_tool either deploys at once (status "deployed"; the hub backs up the old version, installs, builds,
health-checks and rolls back automatically on failure, status "rolled_back") or queues the submission for the
owner's review (status "pending_approval"). New tools, GUI tools and changes to setup/run commands or
dependencies always wait for the owner. Use get_submission to follow a queued submission.
To update a tool, call get_tool with include_contents first, keep the same id and send the change.
After a deploy, test with run_tool. If an update misbehaves, call rollback_tool.
Never put passwords, tokens or other secrets in tool files: static tools are published on a public website."""

mcp = FastMCP("toolhub", instructions=INSTRUCTIONS)

try:
    from mcp.types import ToolAnnotations
    READ = {"annotations": ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)}
    WRITE = {"annotations": ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)}
except ImportError:  # older mcp package
    READ = WRITE = {}


@mcp.tool(**READ)
def get_publishing_spec() -> str:
    """Return the rules for packaging a tool for ToolHub (manifest format, folder layout, input types,
    how arguments and outputs work). Read this before calling publish_tool."""
    return call("GET", "/api/spec")


@mcp.resource("toolhub://spec")
def spec_resource() -> str:
    """ToolHub publishing spec."""
    return call("GET", "/api/spec")


@mcp.tool(**READ)
def list_tools() -> list[dict]:
    """List the tools currently on the dashboard (approved), with their kind, inputs and any manifest errors."""
    keep = ("id", "name", "kind", "description", "language", "version", "tags", "inputs", "errors", "running")
    return [{k: t.get(k) for k in keep} for t in call("GET", "/api/tools")]


@mcp.tool(**READ)
def get_tool(tool_id: str, include_contents: bool = False, paths: list[str] | None = None) -> dict:
    """Get one tool's manifest and file list. Set include_contents=true to also get the text of its files
    (or pass specific paths). Use this before updating an existing tool."""
    t = call("GET", f"/api/tools/{tool_id}")
    if include_contents or paths:
        wanted = paths or [f["path"] for f in t["files"] if f["size"] < 200_000][:60]
        t["contents"] = {p: call("GET", f"/api/tools/{tool_id}/file", params={"path": p}) for p in wanted}
    return t


@mcp.tool(**WRITE)
def publish_tool(
    manifest_yaml: str,
    files: dict[str, str],
    note: str,
    mode: Literal["full", "patch"] = "full",
    delete_files: list[str] | None = None,
    binary_files_base64: dict[str, str] | None = None,
) -> dict:
    """Publish a new tool or an update to an existing one.

    Returns status "deployed" (live now), "rolled_back" (the health check failed and the previous version
    was put back; read steps for the log, fix and publish again), "failed", or "pending_approval" (waiting for
    the owner; follow it with get_submission). The version is bumped automatically when you keep it unchanged.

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


@mcp.tool(**READ)
def list_pending() -> list[dict]:
    """List submissions still waiting for the owner's approval."""
    return call("GET", "/api/pending")


@mcp.tool(**READ)
def get_status() -> dict:
    """Hub status: your token's role and scopes, the approval rules (which tools deploy without review),
    pending submissions, recent deployments and the public-site sync state."""
    return call("GET", "/api/status")


@mcp.tool(**READ)
def get_submission(pending_id: str) -> dict:
    """Where a publish_tool submission stands: pending_approval, deployed, rolled_back, failed or rejected."""
    return call("GET", f"/api/submissions/{pending_id}")


@mcp.tool(**READ)
def list_deployments(tool_id: str | None = None, limit: int = 10) -> list[dict]:
    """Recent deployments (deploys, rollbacks, rejections), newest first, optionally for one tool.
    Each has status, version, the backup it made and the setup/build/health steps with their output."""
    params: dict[str, Any] = {"limit": limit}
    if tool_id:
        params["tool_id"] = tool_id
    return call("GET", "/api/deployments", params=params)


@mcp.tool(**READ)
def get_deployment(deployment_id: str) -> dict:
    """One deployment with its steps and logs."""
    return call("GET", f"/api/deployments/{deployment_id}")


@mcp.tool(**READ)
def list_versions(tool_id: str) -> list[str]:
    """Backups of a tool (newest first). Each is a version that was live before a later change."""
    return call("GET", f"/api/tools/{tool_id}/versions")


@mcp.tool(**READ)
def check_tool_health(tool_id: str) -> dict:
    """Run a tool's health check now without changing anything."""
    return call("GET", f"/api/tools/{tool_id}/health")


@mcp.tool(**WRITE)
def rollback_tool(tool_id: str, reason: str, version: str | None = None) -> dict:
    """Put an earlier version of a tool live again. Without version it goes back to the newest backup
    (the version before the last change). The current version is backed up first, so this can be undone."""
    body: dict[str, Any] = {"reason": reason}
    if version:
        body["version"] = version
    return call("POST", f"/api/tools/{tool_id}/rollback", json=body)


@mcp.tool(**WRITE)
def sync_public_site(dry_run: bool = True) -> dict:
    """Sync tools marked public: true to the owner's public tools page. Start with dry_run=true to see what
    would change; tools already listed there stay listed."""
    return call("POST", "/api/sync", json={"dry_run": dry_run}, timeout=600)


def _summ(run: dict, tail: int = 6000) -> dict:
    log = run.get("log", "")
    return {
        "run_id": run["id"], "tool_id": run["tool_id"], "status": run["status"], "exit_code": run.get("exit_code"),
        "outputs": run.get("outputs", []), "port": run.get("port"),
        "log": log if len(log) <= tail else "...[earlier output cut]...\n" + log[-tail:],
    }


@mcp.tool(**WRITE)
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


@mcp.tool(**READ)
def get_run(run_id: str) -> dict:
    """Get the status and console output of a run (use for long runs that outlived run_tool's wait)."""
    return _summ(call("GET", f"/api/runs/{run_id}"))


@mcp.tool(**READ)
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

    if cfg.get("require_token", True) is False and not os.environ.get("TOOLHUB_ALLOW_OPEN_HUB"):
        sys.exit("config.yaml has require_token: false. Set it to true (and restart the hub) before running the "
                 "remote MCP server, so only tokens can change the hub.")
    secret = cfg.get("mcp_secret")
    if not secret:
        secret = secrets.token_urlsafe(16)
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, "a", encoding="utf-8") as f:
                f.write(f"\n# secret path for the remote MCP endpoint\nmcp_secret: {secret}\n")
    # The secret path is the access key - share the URL only with your assistant's connector settings.
    mcp.settings.streamable_http_path = f"/{secret}/mcp"
    # Requests come through the Cloudflare tunnel with the public host name, so host checks are off;
    # the secret path is the key. Stateless JSON responses pass cleanly through proxies.
    mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp.settings.stateless_http = True
    mcp.settings.json_response = True
    host = cfg.get("mcp_public_host") or "<your-tunnel-host>"
    print(f"\n  ToolHub MCP (HTTP) as '{args.as_name}' -> hub {HUB}")
    print(f"    local URL:  http://localhost:{args.port}/{secret}/mcp")
    print(f"    public URL: https://{host}/{secret}/mcp")
    print("    Treat these URLs like a password.\n")
    app = mcp.streamable_http_app()
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def health(_request):
        return JSONResponse({"ok": True, "service": "toolhub-mcp"})
    app.router.routes.append(Route(f"/{secret}/health", health))
    uvicorn.run(app, host=args.bind, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
