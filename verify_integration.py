"""Check the ChatGPT integration end to end, from the ToolHub computer.

    python verify_integration.py                  hub + local MCP server
    python verify_integration.py --public         also the public MCP URL through the Cloudflare tunnel
    python verify_integration.py --public --sync  also a dry run of the public-site sync (needs TOOLHUB_FTP_PASSWORD)

Reads config.yaml and site.yaml. Prints PASS / FAIL / WARN per check and never prints tokens or the MCP secret.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parent
results: list[tuple[str, str, str]] = []


def report(status: str, name: str, detail: str = "") -> None:
    results.append((status, name, detail))
    print(f"  [{status}] {name}" + (f" - {detail}" if detail else ""))


def mask(s: str) -> str:
    return s[:3] + "..." if s else ""


async def mcp_check(url: str, label: str) -> None:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    try:
        async with streamablehttp_client(url, timeout=30) as (r, w, _), ClientSession(r, w) as s:
            init = await s.initialize()
            tools = [t.name for t in (await s.list_tools()).tools]
            st = json.loads((await s.call_tool("get_status", {})).content[0].text)
        report("PASS", f"{label}: MCP handshake", f"server '{init.serverInfo.name}', {len(tools)} tools")
        you = st.get("you", {})
        if you.get("role") == "deployer":
            report("PASS", f"{label}: hub reached through MCP", f"token '{you.get('name')}', scopes {', '.join(you.get('scopes', []))}")
        else:
            report("WARN", f"{label}: hub reached through MCP", f"role is {you.get('role')!r}, not a deploy token "
                   "(start the MCP server with --as chatgpt-deploy)")
    except Exception as e:  # noqa: BLE001
        report("FAIL", f"{label}: MCP", f"{type(e).__name__}: {e}"[:300])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--public", action="store_true", help="also test the public MCP URL")
    ap.add_argument("--public-host", help="public MCP host name (default: mcp_public_host in config.yaml)")
    ap.add_argument("--sync", action="store_true", help="also run a dry run of the public-site sync")
    ap.add_argument("--as", dest="as_name", default="chatgpt-deploy")
    args = ap.parse_args()

    cfg_p = ROOT / "config.yaml"
    if not cfg_p.exists():
        print("config.yaml not found - start the hub once (start-hub.bat).")
        return 1
    cfg = yaml.safe_load(cfg_p.read_text(encoding="utf-8")) or {}
    site = yaml.safe_load((ROOT / "site.yaml").read_text(encoding="utf-8")) if (ROOT / "site.yaml").exists() else {}
    print("\nConfig")
    if cfg.get("require_token", True) is False:
        report("FAIL", "require_token", "is false - set require_token: true and restart the hub")
    else:
        report("PASS", "require_token", "true")
    dep = (cfg.get("deploy_tokens") or {}).get(args.as_name)
    token = dep.get("token") if isinstance(dep, dict) else None
    if token and token != cfg.get("admin_token"):
        report("PASS", f"deploy token '{args.as_name}'", f"present ({mask(token)}), separate from admin_token")
    else:
        report("FAIL", f"deploy token '{args.as_name}'", "missing - restart the hub once to create it")
    secret = str(cfg.get("mcp_secret") or "")
    if len(secret) >= 16:
        report("PASS", "mcp_secret", f"present ({mask(secret)})")
    else:
        report("FAIL", "mcp_secret", "missing or short - run start-remote-mcp.bat once")

    print("\nLocal")
    hub = f"http://localhost:{cfg.get('port', 8800)}"
    try:
        h = httpx.get(f"{hub}/api/health", timeout=10).json()
        report("PASS", "hub is running", f"{hub}, version {h.get('version')}")
        st = httpx.get(f"{hub}/api/status", headers={"X-Toolhub-Token": token or ""}, timeout=10).json()
        report("PASS" if st["you"]["role"] == "deployer" else "FAIL", "deploy token accepted by the hub",
               f"role {st['you']['role']}")
        if st.get("pending"):
            report("WARN", "submissions waiting for review", str(st["pending"]))
    except Exception as e:  # noqa: BLE001
        report("FAIL", "hub is running", f"{hub}: {e} - run restart-hub.bat")
    mport = int(cfg.get("mcp_port") or 8801)
    if secret:
        asyncio.run(mcp_check(f"http://localhost:{mport}/{secret}/mcp", "local MCP"))

    if args.public:
        print("\nPublic (through Cloudflare)")
        host = args.public_host or cfg.get("mcp_public_host")
        if not host:
            report("FAIL", "public host", "set mcp_public_host: mcp.example.com in config.yaml or pass --public-host")
        else:
            asyncio.run(mcp_check(f"https://{host}/{secret}/mcp", f"https://{host}/<secret>/mcp"))
            for path in ("/", "/wrong-secret/mcp"):
                try:
                    r = httpx.get(f"https://{host}{path}", timeout=20, follow_redirects=False)
                    locked = r.status_code in (301, 302, 303, 401, 403) or "cloudflareaccess.com" in r.headers.get("location", "")
                    report("PASS" if locked else "FAIL", f"https://{host}{path} is protected",
                           f"HTTP {r.status_code}" + ("" if locked else " - add the Access application for the whole host"))
                except Exception as e:  # noqa: BLE001
                    report("WARN", f"https://{host}{path}", str(e)[:200])
        hub_url = str(site.get("hub_url") or "").rstrip("/")
        if hub_url:
            try:
                r = httpx.get(f"{hub_url}/api/status", timeout=20, follow_redirects=False)
                locked = r.status_code in (301, 302, 303, 401, 403)
                report("PASS" if locked else "WARN", f"{hub_url} asks for the Cloudflare login", f"HTTP {r.status_code}")
            except Exception as e:  # noqa: BLE001
                report("WARN", f"{hub_url}", str(e)[:200])

    if args.sync:
        print("\nPublic site sync (dry run)")
        try:
            sys.path.insert(0, str(ROOT))
            import export_site
            res = export_site.sync(dry_run=True)
            report("PASS", "sync dry run", f"public tools {res['public_tools']}, would add {res['added']}, update "
                   f"{res['updated']}, remove {res['removed']}, keep {res['kept']} listed tools")
        except Exception as e:  # noqa: BLE001
            report("FAIL", "sync dry run", str(e)[:300])

    fails = [r for r in results if r[0] == "FAIL"]
    print(f"\n{len(results) - len(fails)} of {len(results)} checks passed." if fails else "\nAll checks passed.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
