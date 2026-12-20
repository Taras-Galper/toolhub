# ToolHub

A launcher for your own tools, whatever language they're written in, reachable from any device on your
LAN. AI assistants (Claude, ChatGPT, DeepSeek) can publish tools to it, and nothing goes live until you
approve it.

```
toolhub/
  hub/server.py          the hub (dashboard + API)
  mcp/toolhub_mcp.py     MCP server so AI assistants can publish and test tools
  tools/<id>/tool.yaml   one folder per tool  <- your tools live here
  PUBLISHING.md          the packaging rules (give this to any AI)
  pending/  versions/  runs/  inbox/  deployments/    managed by the hub
  TOOLHUB_CHATGPT_INTEGRATION.md   connecting ChatGPT: deploy token, approval rules, MCP, owner checklist
```

## 1. Start the hub (Windows)

Double-click **`start-hub.bat`**. The first time it creates a virtual environment and installs the
requirements (Python 3.10+ needed). It prints the addresses, e.g.

```
this computer:  http://localhost:8800
on your LAN:    http://192.168.1.20:8800
```

The first start also creates **`config.yaml`** with random tokens: one `admin_token` for you and one
publish token per assistant. Open the dashboard, click **Token**, paste the `admin_token`. Do this once
per device (phone, laptop). Without it, the dashboard is view-only.

If other devices can't connect, allow Python through Windows Firewall for private networks.

## 2. Add your existing tools

Make a folder in `tools/`, add a `tool.yaml`, done - tools you add by hand are trusted and show up
immediately. Two examples are included (`dxf-plate`, a CLI tool, and `sheet-calc`, a web tool).

```yaml
id: my-tool
name: My Tool
kind: cli              # cli | web | gui
run: python main.py    # or: target/release/my_tool.exe, node index.js, dotnet run, ...
setup: pip install -r requirements.txt   # optional; "Setup" button runs it
inputs:
  - { name: width, type: number, unit: mm, default: 100 }
  - { name: sketch, type: file, accept: [.png, .jpg] }
```

- **cli**: the dashboard builds a form from `inputs`, passes them as `--name value`, streams the console
  output live and offers files written to `%TOOLHUB_OUT%` as downloads.
- **web**: the hub starts it with `PORT` set and links to it. The program must listen on `0.0.0.0:$PORT`.
- **gui**: launches the program on the host computer (handy from your phone, but the window opens on the PC).

Full format: `PUBLISHING.md`.

## 3. Let AI assistants publish

Every submission goes to the **Review** tab. You see who sent it, the note, which files were added or
changed, and the code. **Approve** puts it live (the previous version is archived - **History** restores
it). **Reject** discards it. Assistants can't approve, can't run setup commands and can't launch GUI tools.
They can run approved tools to test their work (turn off with `allow_ai_run: false` in config.yaml).

### Claude desktop / Claude Code (local)

Claude desktop: Settings -> Developer -> Edit Config, then add (adjust the path):

```json
{
  "mcpServers": {
    "toolhub": {
      "command": "C:\\toolhub\\.venv\\Scripts\\python.exe",
      "args": ["C:\\toolhub\\mcp\\toolhub_mcp.py", "--as", "claude"]
    }
  }
}
```

Claude Code: `claude mcp add toolhub -- C:\toolhub\.venv\Scripts\python.exe C:\toolhub\mcp\toolhub_mcp.py --as claude`

Restart, then say: *"Publish this script to my ToolHub."* Claude reads the spec, packages the tool,
submits it, and after you approve can run it and fix errors.

If Claude runs on a different machine than the hub, add `--hub http://<hub-ip>:8800` and
`--token <claude token from config.yaml>`.

### DeepSeek

The DeepSeek website can't call outside tools. Use the DeepSeek API inside a local chat app that
supports MCP (Open WebUI, LibreChat, Cherry Studio, ...) and add the same command with `--as deepseek`.

### ChatGPT / claude.ai (cloud) - automatic deploys

See **`TOOLHUB_CHATGPT_INTEGRATION.md`** for the full setup and the owner checklist. In short:

1. The hub creates a **scoped deploy token** `chatgpt-deploy` in config.yaml (separate from `admin_token`).
   Its updates go live without Review when the `approval:` rules allow it (static tools and
   `trusted_tools`); new tools, GUI tools and setup/dependency changes still wait in **Review**.
2. Every deploy backs up the old version, installs, builds, runs a **health check** and **rolls back by
   itself** if the check fails. The **Deploys** tab shows each one with its log.
3. **`start-remote-mcp.bat`** serves MCP at `http://localhost:8801/<mcp_secret>/mcp`; a Cloudflare Tunnel
   hostname (e.g. `mcp.<your-domain>`) points at it, with a Cloudflare Access bypass on the secret path only.
4. **`verify-integration.bat --public`** checks the whole chain.

The secret path is the key - treat the URL like a password. To rotate it, delete `mcp_secret` from
config.yaml and run `restart-mcp.bat`.

### Any other AI (no tools at all)

Paste `PUBLISHING.md` into the chat and ask for a zip of the tool folder. Drop the zip into `inbox/` -
it shows up in Review within seconds. Failed zips go to `inbox/failed/` with an error note.

## Public dashboard (your website)

`export-site.bat` builds `site_build/` from the same `tool.yaml` files: a dashboard page plus
`registry.json`. Settings are in `site.yaml`.

- **static** tools are copied into the site and run from it.
- **link** tools open their `url`.
- **cli / web / gui** tools open ToolHub at `hub_url` (`#tool=<id>` scrolls to the card). Put ToolHub
  behind Cloudflare Tunnel + Access before setting this - with `require_token: false` anyone who reaches
  the hub can run tools.

Web tools also get their own address, `https://<tool-id>.<web_domain>/` (`web_domain` in config.yaml),
through the same tunnel; the hub starts the tool on the first visit. Cloudflare needs a `*` tunnel route and
the `*` hostname on the Access application.

`autostart-on.bat` makes the hub start hidden when you sign in to Windows (log in `hub.log`);
`autostart-off.bat` undoes it.

`export-site.bat --upload` also uploads to the FTP account in `site.yaml` (password asked each time).
Only public fields are exported, never `run`, `setup`, `env` or `inputs`.

**`sync-site.bat`** (and ToolHub itself after a deploy, with `site_sync: {auto: true}` in config.yaml) syncs
only tools marked `public: true` into the live `/tools/` page. It reads the live `registry.json` first and
keeps every tool already listed, writes only inside `ftp.remote_dir` (a folder named `tools`), never deletes
anything, and takes the FTP password only from the `TOOLHUB_FTP_PASSWORD` environment variable.
`sync-site.bat --dry-run` shows what it would change.

## API (for scripts)

Interactive docs at `http://<hub>:8800/api/docs`. Send a token as `X-Toolhub-Token` or `Authorization: Bearer`.
Full reference with example payloads: `TOOLHUB_CHATGPT_INTEGRATION.md`.

| Endpoint | Who |
|---|---|
| `POST /api/publish` (JSON) / `POST /api/publish/zip` | admin, AI, deploy token (`publish`) |
| `GET /api/submissions/{pending_id}` | anyone on LAN |
| `POST /api/pending/{id}/approve` / `reject` | admin |
| `POST /api/tools/{id}/run` | admin, AI, deploy token (`run`; approved tools) |
| `POST /api/tools/{id}/rollback` | admin, deploy token (`rollback`) |
| `GET /api/tools/{id}/health` | admin, AI, deploy token (`run`) |
| `GET /api/status`, `GET /api/health`, `GET /api/deployments[/{id}]` | anyone on LAN |
| `POST /api/sync` | admin, deploy token (`sync`) |
| `GET /api/runs/{id}` / `GET /api/runs/{id}/out/{file}` | anyone on LAN |
| `POST /api/tools/{id}/restore`, `DELETE /api/tools/{id}` | admin |

Tests: `.venv\Scripts\python -m pip install pytest pyftpdlib pyopenssl`, then
`.venv\Scripts\python -m pytest tests -q` (works on a temporary copy; your tools are not touched).

## Notes and limits

- Reading the dashboard needs no token on the LAN; anything that changes or runs things does.
- Removing a tool archives it to `versions/` first.
- `node_modules`, `.venv`, `target` are not copied into submissions or archives; on an update they are
  carried over from the old version, so you don't reinstall dependencies every time.
- If the hub restarts while a tool is running, that run shows as "lost".
- Ideas for later: start tools in Docker, a reverse proxy for `name.tools.lan` URLs, chaining tools.
