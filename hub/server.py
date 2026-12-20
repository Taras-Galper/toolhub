"""
ToolHub - a language-agnostic launcher for your own tools, served on the local network.

Every tool lives in tools/<id>/ with a tool.yaml manifest. The hub reads manifests,
shows a dashboard, runs tools (CLI / web / GUI), and accepts new tools from AI
assistants through a token-protected publish API. AI submissions land in a pending
queue and nothing runs until you approve it in the dashboard.

Run:  python hub/server.py        (from the toolhub folder)
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil
import uvicorn
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

# ----------------------------------------------------------------------------- paths
ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
PENDING = ROOT / "pending"
VERSIONS = ROOT / "versions"
RUNS = ROOT / "runs"
INBOX = ROOT / "inbox"
STATIC = Path(__file__).resolve().parent / "static"
CONFIG_PATH = ROOT / "config.yaml"
SPEC_PATH = ROOT / "PUBLISHING.md"

for d in (TOOLS, PENDING, VERSIONS, RUNS, INBOX, INBOX / "processed", INBOX / "failed"):
    d.mkdir(parents=True, exist_ok=True)

IS_WINDOWS = os.name == "nt"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")
KINDS = {"cli", "web", "gui", "static", "link"}
RUNNABLE = {"cli", "web", "gui"}  # static and link tools open in the browser
INPUT_TYPES = {"string", "text", "number", "integer", "bool", "select", "file"}
# Folders never copied into pending/versions; carried over from the old version on approve.
ENV_DIRS = {"node_modules", ".venv", "venv", "target", "__pycache__", ".git"}
MAX_UPLOAD = 50 * 1024 * 1024


# ----------------------------------------------------------------------------- config
def load_config() -> dict:
    if not CONFIG_PATH.exists():
        cfg = {
            "host": "0.0.0.0",
            "port": 8800,
            "admin_token": secrets.token_urlsafe(18),
            "publish_tokens": {
                "claude": secrets.token_urlsafe(18),
                "chatgpt": secrets.token_urlsafe(18),
                "deepseek": secrets.token_urlsafe(18),
            },
            # Let AI assistants run tools you have already approved (to test their work).
            "allow_ai_run": True,
        }
        CONFIG_PATH.write_text(
            "# ToolHub config. Tokens were generated on first start - keep this file private.\n"
            + yaml.safe_dump(cfg, sort_keys=False),
            encoding="utf-8",
        )
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}


CFG = load_config()
_CFG_MTIME = CONFIG_PATH.stat().st_mtime


def current_config() -> dict:
    """Re-read config.yaml if it was edited while the hub is running."""
    global CFG, _CFG_MTIME
    try:
        mt = CONFIG_PATH.stat().st_mtime
        if mt != _CFG_MTIME:
            CFG = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
            _CFG_MTIME = mt
    except Exception:  # noqa: BLE001
        pass
    return CFG


def same(a: str, b: str) -> bool:
    return bool(a) and bool(b) and secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def who(request: Request) -> tuple[str, str] | None:
    """Return (role, name) for the request's token, or None. role is 'admin' or 'ai'."""
    tok = request.headers.get("x-toolhub-token") or ""
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
    tok = tok.strip().strip("'\"")
    cfg = current_config()
    for name, t in (cfg.get("publish_tokens") or {}).items():
        if tok and t and same(tok, str(t)):
            return ("ai", name)              # AI assistants stay assistants: they still go through Review
    if tok and same(tok, str(cfg.get("admin_token", ""))):
        return ("admin", "you")
    # require_token: false in config.yaml - anyone on the network is the owner, no token needed
    if cfg.get("require_token", True) is False:
        return ("admin", "you")
    return None


def require(request: Request, *roles: str) -> tuple[str, str]:
    w = who(request)
    if not w:
        raise HTTPException(401, "Missing or invalid token")
    if w[0] not in roles:
        raise HTTPException(403, f"This action needs one of: {', '.join(roles)}")
    return w


# ----------------------------------------------------------------------------- manifests
def validate_manifest(m: Any) -> list[str]:
    errs: list[str] = []
    if not isinstance(m, dict):
        return ["tool.yaml must be a mapping"]
    if not isinstance(m.get("id"), str) or not ID_RE.match(m["id"]):
        errs.append("id: required, lowercase letters/digits/dashes, 2-49 chars")
    if not m.get("name"):
        errs.append("name: required")
    if m.get("kind") not in KINDS:
        errs.append(f"kind: must be one of {sorted(KINDS)}")
    kind = m.get("kind")
    if kind in RUNNABLE and (not isinstance(m.get("run"), str) or not m["run"].strip()):
        errs.append("run: required command string")
    if kind == "static":
        d = m.get("dist", ".")
        if not isinstance(d, str) or Path(d).is_absolute() or ".." in Path(d).parts:
            errs.append("dist: a folder inside the tool, e.g. dist or .")
    if kind == "link" and not (isinstance(m.get("url"), str) and re.match(r"^https?://", m["url"])):
        errs.append("url: required http(s) address")
    if "port" in m and not isinstance(m["port"], int):
        errs.append("port: must be an integer")
    seen = set()
    for i, inp in enumerate(m.get("inputs") or []):
        if not isinstance(inp, dict) or not inp.get("name"):
            errs.append(f"inputs[{i}]: needs a name")
            continue
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(inp["name"])):
            errs.append(f"inputs[{i}].name: letters/digits/underscore only")
        if inp["name"] in seen:
            errs.append(f"inputs[{i}].name: duplicate '{inp['name']}'")
        seen.add(inp["name"])
        t = inp.get("type", "string")
        if t not in INPUT_TYPES:
            errs.append(f"inputs[{i}].type: must be one of {sorted(INPUT_TYPES)}")
        if t == "select" and not inp.get("options"):
            errs.append(f"inputs[{i}]: select needs options")
    return errs


def read_manifest(folder: Path) -> tuple[dict | None, list[str]]:
    p = folder / "tool.yaml"
    if not p.exists():
        return None, ["tool.yaml not found"]
    try:
        m = yaml.safe_load(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return None, [f"tool.yaml is not valid YAML: {e}"]
    return m, validate_manifest(m)


def list_files(folder: Path, limit: int = 500) -> list[dict]:
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if any(part in ENV_DIRS for part in rel.parts):
            continue
        if p.is_file():
            out.append({"path": rel.as_posix(), "size": p.stat().st_size})
            if len(out) >= limit:
                break
    return out


def safe_rel(path: str) -> Path:
    rel = Path(path.replace("\\", "/"))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.drive:
        raise HTTPException(400, f"Bad file path: {path}")
    return rel


def read_text_file(folder: Path, path: str) -> str:
    p = folder / safe_rel(path)
    if not p.is_file():
        raise HTTPException(404, "File not found")
    data = p.read_bytes()
    if b"\0" in data[:4096]:
        return f"[binary file, {len(data)} bytes]"
    return data[:400_000].decode("utf-8", errors="replace")


# ----------------------------------------------------------------------------- pending queue
def copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*ENV_DIRS), dirs_exist_ok=True)


def file_digest(folder: Path) -> dict[str, str]:
    import hashlib

    res = {}
    if not folder.exists():
        return res
    for f in list_files(folder, limit=5000):
        res[f["path"]] = hashlib.sha1((folder / f["path"]).read_bytes()).hexdigest()
    return res


def create_pending(src_dir: Path, submitted_by: str, note: str = "", mode: str = "full") -> dict:
    """src_dir holds the submitted files (already extracted). Validates and queues it."""
    m, errs = read_manifest(src_dir)
    if errs:
        raise HTTPException(422, {"error": "Invalid tool.yaml", "details": errs})
    tool_id = m["id"]
    pid = f"{tool_id}--{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    pdir = PENDING / pid
    existing = TOOLS / tool_id
    # patch mode: start from the current version and overlay the submitted files
    if mode == "patch" and existing.exists():
        copy_tree(existing, pdir / "src")
        copy_tree(src_dir, pdir / "src")
    else:
        copy_tree(src_dir, pdir / "src")
    before, after = file_digest(existing), file_digest(pdir / "src")
    meta = {
        "pid": pid,
        "tool_id": tool_id,
        "name": m.get("name"),
        "submitted_by": submitted_by,
        "submitted_at": datetime.now().isoformat(timespec="seconds"),
        "note": note,
        "mode": mode,
        "is_update": existing.exists(),
        "changes": {
            "added": sorted(set(after) - set(before)),
            "removed": sorted(set(before) - set(after)),
            "changed": sorted(k for k in after if k in before and after[k] != before[k]),
        },
    }
    (pdir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def apply_deletes(pdir_src: Path, deletes: list[str]) -> None:
    for d in deletes or []:
        p = pdir_src / safe_rel(d)
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p)


def archive_tool(tool_id: str, reason: str) -> str | None:
    src = TOOLS / tool_id
    if not src.exists():
        return None
    vdir = VERSIONS / tool_id
    vdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    zpath = vdir / f"{stamp}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in list_files(src, limit=100_000):
            z.write(src / f["path"], f["path"])
        z.writestr("_archive.json", json.dumps({"reason": reason, "at": stamp}))
    return zpath.name


def install_folder(tool_id: str, new_src: Path, reason: str) -> None:
    """Replace tools/<id> with new_src, archiving the old version and keeping env dirs."""
    target = TOOLS / tool_id
    stop_tool_processes(tool_id)
    carry = Path(str(target) + ".carry")
    if target.exists():
        archive_tool(tool_id, reason)
        carry.mkdir(exist_ok=True)
        for name in ENV_DIRS - {".git", "__pycache__"}:
            if (target / name).exists():
                shutil.move(str(target / name), str(carry / name))
        shutil.rmtree(target)
    shutil.move(str(new_src), str(target))
    if carry.exists():
        for child in carry.iterdir():
            if not (target / child.name).exists():
                shutil.move(str(child), str(target / child.name))
        shutil.rmtree(carry, ignore_errors=True)


def extract_zip(data: bytes, dest: Path) -> Path:
    """Extract a zip safely; return the folder that contains tool.yaml."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        total = 0
        for info in z.infolist():
            rel = safe_rel(info.filename) if info.filename.strip("/") else None
            if rel is None or info.is_dir():
                continue
            total += info.file_size
            if total > 500 * 1024 * 1024:
                raise HTTPException(413, "Zip too large when extracted")
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as fsrc, open(out, "wb") as fdst:
                shutil.copyfileobj(fsrc, fdst)
    if (dest / "tool.yaml").exists():
        return dest
    subs = [p for p in dest.iterdir() if p.is_dir() and (p / "tool.yaml").exists()]
    if len(subs) == 1:
        return subs[0]
    raise HTTPException(422, "Zip must contain tool.yaml at the top level or inside one folder")


def scratch_dir() -> Path:
    d = PENDING / ".incoming" / secrets.token_hex(6)
    d.mkdir(parents=True)
    return d


# ----------------------------------------------------------------------------- runner
RUN_LOCK = threading.Lock()
RUNS_MEM: dict[str, dict] = {}
PROCS: dict[str, psutil.Popen | subprocess.Popen] = {}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("", 0))
        return s.getsockname()[1]


def resolve_exe(token: str, cwd: Path) -> str:
    local = cwd / token
    if local.exists():
        return str(local)
    found = shutil.which(token)
    return found or token


def split_cmd(cmd: str) -> list[str]:
    return _split_win(cmd) if IS_WINDOWS else shlex.split(cmd)


def _split_win(cmd: str) -> list[str]:
    parts = shlex.split(cmd, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p for p in parts]


def build_argv(m: dict, values: dict[str, Any], out_dir: Path, tool_dir: Path, base_cmd: str) -> list[str]:
    argv = split_cmd(base_cmd)
    if not argv:
        raise HTTPException(400, "Empty run command")
    argv[0] = resolve_exe(argv[0], tool_dir)
    subs = {k: ("" if v is None else str(v)) for k, v in values.items()}
    subs["out"] = str(out_dir)
    template = m.get("args")
    if template:
        for tok in split_cmd(template):
            # a token like "{width}" with no value is dropped, together with a preceding flag
            names = re.findall(r"\{(\w+)\}", tok)
            val = tok
            for n in names:
                val = val.replace("{" + n + "}", subs.get(n, ""))
            if names and all(subs.get(n, "") == "" for n in names):
                if argv and argv[-1].startswith("-") and len(argv) > 1 and not re.findall(r"\{", argv[-1]):
                    argv.pop()
                continue
            argv.append(val)
    else:
        for inp in m.get("inputs") or []:
            n, t = inp["name"], inp.get("type", "string")
            v = values.get(n)
            if t == "bool":
                if v in (True, "true", "on", "1", 1):
                    argv.append(f"--{n}")
            elif v not in (None, ""):
                argv += [f"--{n}", str(v)]
    return argv


def _save_run(run: dict) -> None:
    (RUNS / run["id"] / "run.json").write_text(json.dumps(run, indent=2), encoding="utf-8")


def start_run(tool_id: str, values: dict[str, Any], uploads: dict[str, tuple[str, bytes]], by: str, setup: bool = False) -> dict:
    tool_dir = TOOLS / tool_id
    m, errs = read_manifest(tool_dir)
    if errs:
        raise HTTPException(422, {"error": "Tool manifest invalid", "details": errs})
    kind = "cli" if setup else m["kind"]
    if kind not in RUNNABLE:
        raise HTTPException(400, "Static and link tools open in the browser; there is nothing to run")
    cmd = m.get("setup") if setup else m["run"]
    if not cmd:
        raise HTTPException(400, "This tool has no setup command")
    if kind == "web":
        for r in RUNS_MEM.values():
            if r["tool_id"] == tool_id and r["kind"] == "web" and r["status"] == "running":
                return r  # already running - reuse

    rid = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    rdir = RUNS / rid
    in_dir, out_dir = rdir / "in", rdir / "out"
    in_dir.mkdir(parents=True)
    out_dir.mkdir()

    # validate and coerce inputs
    clean: dict[str, Any] = {}
    if not setup:
        for inp in m.get("inputs") or []:
            n, t = inp["name"], inp.get("type", "string")
            if t == "file":
                if n in uploads:
                    fname, data = uploads[n]
                    fname = Path(fname).name or n
                    (in_dir / fname).write_bytes(data)
                    clean[n] = str(in_dir / fname)
                elif inp.get("required"):
                    raise HTTPException(400, f"Missing file input: {n}")
                continue
            v = values.get(n, inp.get("default"))
            if v in (None, "") and inp.get("required"):
                raise HTTPException(400, f"Missing input: {n}")
            if v not in (None, ""):
                try:
                    if t == "number":
                        v = float(v)
                        v = int(v) if v.is_integer() else v
                    elif t == "integer":
                        v = int(v)
                    elif t == "bool":
                        v = v in (True, "true", "on", "1", 1)
                    elif t == "select" and str(v) not in [str(o) for o in inp["options"]]:
                        raise ValueError(f"must be one of {inp['options']}")
                except ValueError as e:
                    raise HTTPException(400, f"Input {n}: {e}") from e
            clean[n] = v

    work = (tool_dir / str(m["cwd"])).resolve() if m.get("cwd") else tool_dir  # cwd: run from another folder (e.g. the project's own)
    argv = build_argv(m, clean, out_dir, work, cmd) if not setup else [resolve_exe(split_cmd(cmd)[0], work)] + split_cmd(cmd)[1:]
    env = os.environ.copy()
    env.update({
        "TOOLHUB_OUT": str(out_dir),
        "TOOLHUB_IN": str(in_dir),
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    port = None
    if kind == "web":
        port = int(m.get("port") or free_port())
        env["PORT"] = str(port)
    for k, v in (m.get("env") or {}).items():
        env[str(k)] = str(v)

    run = {
        "id": rid, "tool_id": tool_id, "tool_name": m.get("name"), "kind": kind,
        "setup": setup, "by": by, "argv": argv, "inputs": {k: v for k, v in clean.items()},
        "status": "running", "started_at": datetime.now().isoformat(timespec="seconds"),
        "ended_at": None, "exit_code": None, "port": port, "outputs": [],
    }
    log = open(rdir / "log.txt", "wb")
    log.write(("$ " + " ".join(argv) + "\n").encode())
    log.flush()
    kwargs: dict[str, Any] = {"cwd": str(work), "env": env}
    if IS_WINDOWS:
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        if kind == "gui":
            kwargs["creationflags"] |= subprocess.DETACHED_PROCESS
    try:
        proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kwargs)
    except OSError as e:
        log.write(f"\n[toolhub] failed to start: {e}\n".encode())
        log.close()
        run.update(status="failed", exit_code=-1, ended_at=datetime.now().isoformat(timespec="seconds"))
        RUNS_MEM[rid] = run
        _save_run(run)
        return run

    with RUN_LOCK:
        RUNS_MEM[rid] = run
        PROCS[rid] = proc
    _save_run(run)
    threading.Thread(target=_watch, args=(rid, proc, log, m), daemon=True).start()
    return run


def _watch(rid: str, proc: subprocess.Popen, log, m: dict) -> None:
    code = proc.wait()
    log.write(f"\n[toolhub] exited with code {code}\n".encode())
    log.close()
    with RUN_LOCK:
        run = RUNS_MEM[rid]
        if run["status"] == "running":
            run["status"] = "done" if code == 0 else "failed"
        run["exit_code"] = code
        run["ended_at"] = datetime.now().isoformat(timespec="seconds")
        out_dir = RUNS / rid / "out"
        run["outputs"] = [f["path"] for f in list_files(out_dir)]
        PROCS.pop(rid, None)
    _save_run(run)


def kill_tree(proc) -> None:
    try:
        parent = psutil.Process(proc.pid)
        for c in parent.children(recursive=True):
            c.kill()
        parent.kill()
    except psutil.NoSuchProcess:
        pass


def stop_run(rid: str) -> None:
    with RUN_LOCK:
        proc = PROCS.get(rid)
        if rid in RUNS_MEM and proc:
            RUNS_MEM[rid]["status"] = "stopped"
    if proc:
        kill_tree(proc)


def stop_tool_processes(tool_id: str) -> None:
    for rid, run in list(RUNS_MEM.items()):
        if run["tool_id"] == tool_id and rid in PROCS:
            stop_run(rid)


def load_old_runs(limit: int = 100) -> None:
    for d in sorted(RUNS.iterdir(), reverse=True)[:limit]:
        p = d / "run.json"
        if p.exists():
            try:
                r = json.loads(p.read_text(encoding="utf-8"))
                if r.get("status") == "running":
                    r["status"] = "lost"  # hub restarted while it ran
                RUNS_MEM[r["id"]] = r
            except Exception:  # noqa: BLE001
                pass


# ----------------------------------------------------------------------------- inbox watcher
def inbox_loop() -> None:
    while True:
        for z in sorted(INBOX.glob("*.zip")):
            try:
                time.sleep(0.5)  # let the copy finish
                tmp = scratch_dir()
                root = extract_zip(z.read_bytes(), tmp)
                create_pending(root, "inbox", note=f"from inbox: {z.name}")
                shutil.rmtree(tmp, ignore_errors=True)
                shutil.move(str(z), str(INBOX / "processed" / z.name))
            except Exception as e:  # noqa: BLE001
                detail = getattr(e, "detail", str(e))
                shutil.move(str(z), str(INBOX / "failed" / z.name))
                (INBOX / "failed" / (z.name + ".error.txt")).write_text(str(detail), encoding="utf-8")
        time.sleep(3)


# ----------------------------------------------------------------------------- API
app = FastAPI(title="ToolHub", docs_url="/api/docs")

# ---- web tools on their own hostname: <tool-id>.<web_domain> (e.g. sign-studio.taftaras.com)
# The Cloudflare tunnel sends *.<web_domain> here; Cloudflare Access does the login in front of it.
HOP = {"host", "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "content-length", "content-encoding"}


def _running_port(tool_id: str) -> int | None:
    for r in RUNS_MEM.values():
        if r["tool_id"] == tool_id and r["kind"] == "web" and r["status"] == "running" and r.get("port"):
            return r["port"]
    return None


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


async def proxy_web(tool_id: str, request: Request):
    import asyncio
    import httpx
    from fastapi.responses import Response
    m, errs = read_manifest(TOOLS / tool_id)
    if errs or not m or m.get("kind") != "web":
        return PlainTextResponse("No such web tool", status_code=404)
    port = _running_port(tool_id)
    if port is None:
        run = start_run(tool_id, {}, {}, "owner (web link)")
        port = run.get("port")
        if run.get("status") != "running" or not port:
            return PlainTextResponse(f"{m.get('name')} failed to start - see Runs in ToolHub", status_code=502)
    for _ in range(60):  # wait up to 30 s for a fresh start
        if _port_open(port):
            break
        if _running_port(tool_id) is None:
            return PlainTextResponse(f"{m.get('name')} stopped while starting - see Runs in ToolHub", status_code=502)
        await asyncio.sleep(0.5)
    else:
        return PlainTextResponse(f"{m.get('name')} did not open port {port} - see Runs in ToolHub", status_code=504)
    url = f"http://127.0.0.1:{port}{request.url.path}" + (f"?{request.url.query}" if request.url.query else "")
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
    headers["x-forwarded-host"] = request.headers.get("host", "")
    headers["x-forwarded-proto"] = request.headers.get("x-forwarded-proto", "https")
    async with httpx.AsyncClient(timeout=600, follow_redirects=False) as client:
        try:
            r = await client.request(request.method, url, headers=headers, content=await request.body())
        except httpx.HTTPError as e:
            return PlainTextResponse(f"{m.get('name')}: {e}", status_code=502)
    out = {k: v for k, v in r.headers.items() if k.lower() not in HOP and k.lower() != "set-cookie"}
    loc = out.get("location")
    if loc and loc.startswith(f"http://127.0.0.1:{port}"):
        out["location"] = loc[len(f"http://127.0.0.1:{port}"):] or "/"
    resp = Response(content=r.content, status_code=r.status_code, headers=out)
    for c in r.headers.get_list("set-cookie"):
        resp.headers.append("set-cookie", c)
    return resp


@app.middleware("http")
async def web_tool_hosts(request: Request, call_next):
    domain = str(current_config().get("web_domain") or "").lower().strip(".")
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if domain and host.endswith("." + domain):
        tool_id = host[: -len(domain) - 1]
        if tool_id != "hub" and ID_RE.match(tool_id):
            return await proxy_web(tool_id, request)
    return await call_next(request)


@app.get("/api/info")
def info():
    return {"web_domain": current_config().get("web_domain") or None}


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/t/{tool_id}")
def static_tool_root(tool_id: str):
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/t/{tool_id}/")


@app.get("/t/{tool_id}/{path:path}")
def static_tool(tool_id: str, path: str = ""):
    """Serve a static tool (kind: static) from its dist folder, so it also works on the LAN."""
    if not ID_RE.match(tool_id):
        raise HTTPException(404, "No such tool")
    m, errs = read_manifest(TOOLS / tool_id)
    if errs or not m or m.get("kind") != "static":
        raise HTTPException(404, "No such static tool")
    root = (TOOLS / tool_id / (m.get("dist") or ".")).resolve()
    f = (root / (path or "index.html")).resolve()
    if f.is_dir():
        f = f / "index.html"
    if root != f and root not in f.parents or not f.is_file() or f.name == "tool.yaml":
        raise HTTPException(404, "Not found")
    return FileResponse(f)


@app.get("/api/whoami")
def whoami(request: Request):
    w = who(request)
    return {"role": w[0], "name": w[1]} if w else {"role": None}


@app.get("/api/spec", response_class=PlainTextResponse)
def spec():
    return SPEC_PATH.read_text(encoding="utf-8") if SPEC_PATH.exists() else "PUBLISHING.md missing"


def tool_summary(folder: Path) -> dict:
    m, errs = read_manifest(folder)
    running = [r["id"] for r in RUNS_MEM.values() if r["tool_id"] == folder.name and r["status"] == "running"]
    info = {"folder": folder.name, "errors": errs, "running": running}
    if m and isinstance(m, dict):
        info.update({k: m.get(k) for k in ("id", "name", "kind", "description", "icon", "tags", "inputs", "port", "setup", "language", "version", "url", "dist")})
    if m and isinstance(m, dict) and m.get("id") != folder.name:
        info["errors"] = errs + [f"id '{m.get('id')}' does not match folder name '{folder.name}'"]
    info["has_versions"] = (VERSIONS / folder.name).exists()
    return info


@app.get("/api/tools")
def tools_list():
    return [tool_summary(p) for p in sorted(TOOLS.iterdir()) if p.is_dir() and not p.name.endswith(".carry")]


@app.get("/api/tools/{tool_id}")
def tool_get(tool_id: str):
    folder = TOOLS / tool_id
    if not folder.is_dir():
        raise HTTPException(404, "No such tool")
    info = tool_summary(folder)
    info["manifest_yaml"] = (folder / "tool.yaml").read_text(encoding="utf-8") if (folder / "tool.yaml").exists() else ""
    info["files"] = list_files(folder)
    return info


@app.get("/api/tools/{tool_id}/file", response_class=PlainTextResponse)
def tool_file(tool_id: str, path: str):
    return read_text_file(TOOLS / tool_id, path)


@app.get("/api/tools/{tool_id}/versions")
def tool_versions(tool_id: str):
    vdir = VERSIONS / tool_id
    return sorted([p.name for p in vdir.glob("*.zip")], reverse=True) if vdir.exists() else []


@app.post("/api/tools/{tool_id}/restore")
async def tool_restore(tool_id: str, request: Request):
    require(request, "admin")
    body = await request.json()
    zpath = VERSIONS / tool_id / Path(str(body.get("version", ""))).name
    if not zpath.is_file():
        raise HTTPException(404, "No such version")
    tmp = scratch_dir()
    root = extract_zip(zpath.read_bytes(), tmp)
    (root / "_archive.json").unlink(missing_ok=True)
    install_folder(tool_id, root, reason=f"before restoring {zpath.name}")
    shutil.rmtree(tmp, ignore_errors=True)
    return {"ok": True}


@app.delete("/api/tools/{tool_id}")
def tool_remove(tool_id: str, request: Request):
    require(request, "admin")
    if not (TOOLS / tool_id).is_dir():
        raise HTTPException(404, "No such tool")
    stop_tool_processes(tool_id)
    name = archive_tool(tool_id, "removed from dashboard")
    shutil.rmtree(TOOLS / tool_id)
    return {"ok": True, "archived_as": name}


# ---- publish
@app.post("/api/publish")
async def publish_json(request: Request):
    """JSON publish (used by the MCP server and any AI that can make HTTP calls).

    { "manifest": "<tool.yaml text>" | {..},
      "files": {"relative/path.py": "text content"},
      "binary_files": {"relative/icon.png": "<base64>"},
      "delete_files": ["old.py"],          # patch mode only
      "mode": "full" | "patch",            # patch = keep current files, overlay these
      "note": "what changed and why" }
    """
    role, name = require(request, "admin", "ai")
    body = await request.json()
    tmp = scratch_dir()
    try:
        man = body.get("manifest")
        if isinstance(man, dict):
            man = yaml.safe_dump(man, sort_keys=False, allow_unicode=True)
        files = dict(body.get("files") or {})
        if man:
            files["tool.yaml"] = man
        mode = body.get("mode", "full")
        if mode not in ("full", "patch"):
            raise HTTPException(400, "mode must be 'full' or 'patch'")
        total = 0
        for path, content in files.items():
            p = tmp / safe_rel(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            data = str(content).encode("utf-8")
            total += len(data)
            p.write_bytes(data)
        for path, b64 in (body.get("binary_files") or {}).items():
            p = tmp / safe_rel(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(b64)
            total += len(data)
            p.write_bytes(data)
        if total > MAX_UPLOAD:
            raise HTTPException(413, "Upload too large")
        if mode == "patch" and not (tmp / "tool.yaml").exists():
            # allow patches without resending the manifest
            m_id = body.get("tool_id")
            if not m_id or not (TOOLS / m_id / "tool.yaml").exists():
                raise HTTPException(400, "Patch without a manifest needs tool_id of an existing tool")
            shutil.copy(TOOLS / m_id / "tool.yaml", tmp / "tool.yaml")
        meta = create_pending(tmp, name if role == "ai" else "you", body.get("note", ""), mode)
        if body.get("delete_files"):
            apply_deletes(PENDING / meta["pid"] / "src", body["delete_files"])
        auto = role == "admin" and body.get("auto_approve")
        if auto:
            return approve(meta["pid"])
        return {"ok": True, "status": "pending_approval", "pending_id": meta["pid"], "changes": meta["changes"],
                "message": "Submitted. It will appear on the dashboard after the owner approves it."}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/publish/zip")
async def publish_zip(request: Request):
    role, name = require(request, "admin", "ai")
    form = await request.form()
    up = form.get("file")
    if up is None:
        raise HTTPException(400, "Send the zip as form field 'file'")
    data = await up.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Upload too large")
    tmp = scratch_dir()
    try:
        root = extract_zip(data, tmp)
        meta = create_pending(root, name if role == "ai" else "you", str(form.get("note") or ""), str(form.get("mode") or "full"))
        return {"ok": True, "status": "pending_approval", "pending_id": meta["pid"], "changes": meta["changes"]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- pending review
@app.get("/api/pending")
def pending_list():
    out = []
    for d in sorted(PENDING.iterdir()):
        if d.is_dir() and (d / "meta.json").exists():
            out.append(json.loads((d / "meta.json").read_text(encoding="utf-8")))
    return out


@app.get("/api/pending/{pid}")
def pending_get(pid: str):
    d = PENDING / Path(pid).name
    if not (d / "meta.json").exists():
        raise HTTPException(404, "No such submission")
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    meta["files"] = list_files(d / "src")
    meta["manifest_yaml"] = (d / "src" / "tool.yaml").read_text(encoding="utf-8")
    return meta


@app.get("/api/pending/{pid}/file", response_class=PlainTextResponse)
def pending_file(pid: str, path: str):
    return read_text_file(PENDING / Path(pid).name / "src", path)


def approve(pid: str) -> dict:
    d = PENDING / Path(pid).name
    if not (d / "meta.json").exists():
        raise HTTPException(404, "No such submission")
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    install_folder(meta["tool_id"], d / "src", reason=f"replaced by {pid}")
    shutil.rmtree(d, ignore_errors=True)
    return {"ok": True, "status": "approved", "tool_id": meta["tool_id"]}


@app.post("/api/pending/{pid}/approve")
def pending_approve(pid: str, request: Request):
    require(request, "admin")
    return approve(pid)


@app.post("/api/pending/{pid}/reject")
def pending_reject(pid: str, request: Request):
    require(request, "admin")
    d = PENDING / Path(pid).name
    if not d.exists():
        raise HTTPException(404, "No such submission")
    shutil.rmtree(d)
    return {"ok": True, "status": "rejected"}


# ---- runs
@app.post("/api/tools/{tool_id}/run")
async def tool_run(tool_id: str, request: Request):
    role, name = require(request, "admin", "ai")
    if role == "ai" and not current_config().get("allow_ai_run", True):
        raise HTTPException(403, "AI runs are disabled in config.yaml")
    if not (TOOLS / tool_id).is_dir():
        raise HTTPException(404, "No such tool (it may still be pending approval)")
    values: dict[str, Any] = {}
    uploads: dict[str, tuple[str, bytes]] = {}
    setup = request.query_params.get("setup") == "1"
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/"):
        form = await request.form()
        values = json.loads(str(form.get("inputs") or "{}"))
        for key, val in form.multi_items():
            if hasattr(val, "read") and key != "inputs":
                uploads[key] = (val.filename or key, await val.read())
    else:
        body = await request.json() if (await request.body()) else {}
        values = dict(body.get("inputs") or {})
        # file inputs from AI: {"name": {"filename": "x.png", "base64": "..."}}
        for k, v in list(values.items()):
            if isinstance(v, dict) and "base64" in v:
                uploads[k] = (v.get("filename") or k, base64.b64decode(v["base64"]))
                values.pop(k)
        setup = setup or bool(body.get("setup"))
    if setup and role != "admin":
        raise HTTPException(403, "Only the owner can run setup commands")
    m, _ = read_manifest(TOOLS / tool_id)
    if role == "ai" and m and m.get("kind") == "gui":
        raise HTTPException(403, "AI assistants cannot launch GUI tools")
    return start_run(tool_id, values, uploads, name, setup=setup)


@app.get("/api/runs")
def runs_list(tool_id: str | None = None, limit: int = 40):
    rs = sorted(RUNS_MEM.values(), key=lambda r: r["id"], reverse=True)
    if tool_id:
        rs = [r for r in rs if r["tool_id"] == tool_id]
    return rs[:limit]


@app.get("/api/runs/{rid}")
def run_get(rid: str, offset: int = 0):
    run = RUNS_MEM.get(rid)
    if not run:
        raise HTTPException(404, "No such run")
    logp = RUNS / rid / "log.txt"
    chunk, size = "", 0
    if logp.exists():
        with open(logp, "rb") as f:
            f.seek(offset)
            data = f.read(200_000)
            size = offset + len(data)
            chunk = data.decode("utf-8", errors="replace")
    return {**run, "log": chunk, "log_offset": size}


@app.get("/api/runs/{rid}/out/{path:path}")
def run_output(rid: str, path: str):
    p = RUNS / Path(rid).name / "out" / safe_rel(path)
    if not p.is_file():
        raise HTTPException(404, "No such output")
    return FileResponse(p, filename=p.name)


@app.post("/api/runs/{rid}/stop")
def run_stop(rid: str, request: Request):
    require(request, "admin")
    stop_run(rid)
    return {"ok": True}


@app.exception_handler(HTTPException)
async def http_err(_: Request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


# ----------------------------------------------------------------------------- main
def lan_ips() -> list[str]:
    ips = []
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith("127."):
                ips.append(a.address)
    return ips


def main() -> None:
    load_old_runs()
    shutil.rmtree(PENDING / ".incoming", ignore_errors=True)
    threading.Thread(target=inbox_loop, daemon=True).start()
    port = int(CFG.get("port", 8800))
    tok = CFG.get("admin_token", "")
    print("\n  ToolHub is running")
    print(f"    this computer:  http://localhost:{port}")
    for ip in lan_ips():
        print(f"    on your LAN:    http://{ip}:{port}")
    print("\n  Owner login - open this link once on each device (it saves the token in that browser):")
    print(f"    http://localhost:{port}/#token={tok}")
    for ip in lan_ips():
        print(f"    http://{ip}:{port}/#token={tok}")
    print("  Keep these links private.\n")
    uvicorn.run(app, host=CFG.get("host", "0.0.0.0"), port=port, log_level="warning")


if __name__ == "__main__":
    main()
