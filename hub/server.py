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


ALL_SCOPES = ["read", "publish", "deploy", "rollback", "run", "sync"]

APPROVAL_DEFAULTS: dict[str, Any] = {
    # Master switch: false sends every AI submission to Review, as before.
    "auto_deploy": True,
    # Tool ids (glob patterns allowed) whose updates go live without Review.
    "trusted_tools": [],
    # Kinds that go live without Review even when the tool is not in trusted_tools.
    "auto_kinds": ["static"],
    # These always go to Review, whatever the lists above say.
    "review_new_tools": True,
    "review_kinds": ["gui"],
    "review_setup_changes": True,     # a change to any key in sensitive_keys
    "review_dependency_changes": True,  # requirements.txt, package.json, Cargo.toml, ...
    "sensitive_keys": ["kind", "setup", "build", "run", "healthcheck", "env", "cwd"],
    # When you approve a new tool or a dependency/setup change, run its setup command as part of the deploy.
    "run_setup_on_approve": True,
}

DEP_FILES = {
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "pipfile.lock",
    "poetry.lock", "uv.lock", "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock",
    "pnpm-lock.yaml", "bun.lockb", "cargo.toml", "cargo.lock", "go.mod", "go.sum", "gemfile", "gemfile.lock",
    "composer.json", "composer.lock", ".npmrc", "build.rs",
}


def ensure_ai_config() -> None:
    """Add a scoped deploy token for ChatGPT and the approval settings to config.yaml if they are missing.
    The file is only appended to, so your own settings and comments stay as they are."""
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    add = ""
    if "deploy_tokens" not in cfg:
        add += (
            "\n# Scoped deploy tokens for AI assistants (separate from admin_token). Scopes: "
            + ", ".join(ALL_SCOPES) + ".\n"
            "# A deploy token can publish, and its updates go live without Review when the approval rules allow it.\n"
            "# It can never approve, reject, delete, run setup commands, launch GUI tools or change this file.\n"
            + yaml.safe_dump({"deploy_tokens": {"chatgpt-deploy": {
                "token": secrets.token_urlsafe(24), "scopes": list(ALL_SCOPES), "tools": ["*"]}}}, sort_keys=False)
        )
    if "approval" not in cfg:
        add += (
            "\n# Which AI updates go live without Review (deploy tokens only; publish_tokens always use Review).\n"
            + yaml.safe_dump({"approval": APPROVAL_DEFAULTS}, sort_keys=False)
        )
    if add:
        with open(CONFIG_PATH, "a", encoding="utf-8") as f:
            f.write(add)


load_config()          # creates config.yaml on the very first start
ensure_ai_config()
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


def deploy_token_entry(name: str) -> dict:
    """The config of a deploy token: {token, scopes, tools}. Missing scopes/tools mean none / all."""
    e = (current_config().get("deploy_tokens") or {}).get(name)
    return e if isinstance(e, dict) else {}


def token_scopes(role: str, name: str) -> set[str]:
    if role == "admin":
        return set(ALL_SCOPES)
    if role == "ai":  # classic publish tokens: publish to Review, read, run approved tools
        return {"read", "publish", "run"}
    if role == "deployer":
        return {s for s in (deploy_token_entry(name).get("scopes") or []) if s in ALL_SCOPES}
    return set()


def token_allows_tool(role: str, name: str, tool_id: str) -> bool:
    if role != "deployer":
        return True
    import fnmatch
    pats = deploy_token_entry(name).get("tools") or ["*"]
    return any(fnmatch.fnmatchcase(tool_id, str(p)) for p in pats)


def who(request: Request) -> tuple[str, str] | None:
    """Return (role, name) for the request's token, or None.
    role is 'admin', 'ai' (publish token: always Review) or 'deployer' (scoped deploy token)."""
    tok = request.headers.get("x-toolhub-token") or ""
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
    tok = tok.strip().strip("'\"")
    cfg = current_config()
    for name, e in (cfg.get("deploy_tokens") or {}).items():
        t = e.get("token") if isinstance(e, dict) else None
        if tok and t and same(tok, str(t)):
            return ("deployer", str(name))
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


def require_scope(request: Request, scope: str, tool_id: str | None = None) -> tuple[str, str]:
    """Any token type whose scopes include `scope` (and, for deploy tokens, whose tools list covers tool_id)."""
    w = who(request)
    if not w:
        raise HTTPException(401, "Missing or invalid token")
    if scope not in token_scopes(*w):
        raise HTTPException(403, f"This token does not have the '{scope}' scope")
    if tool_id and not token_allows_tool(w[0], w[1], tool_id):
        raise HTTPException(403, f"This token may not change the tool '{tool_id}'")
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
    if "public" in m and not isinstance(m["public"], bool):
        errs.append("public: must be true or false")
    for key in ("healthcheck_timeout", "build_timeout", "setup_timeout"):
        if key in m and not (isinstance(m[key], int) and 0 < m[key] <= 7200):
            errs.append(f"{key}: seconds, 1-7200")
    for key in ("build", "healthcheck", "health_path"):
        if key in m and not isinstance(m[key], str):
            errs.append(f"{key}: must be a string")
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


def bump_version(v: str) -> str | None:
    """1.2.3 -> 1.2.4, 1.2 -> 1.2.1; None when the version is not numeric."""
    mt = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?(.*)$", str(v).strip())
    if not mt:
        return None
    major, minor, patch = mt.group(1), mt.group(2), mt.group(3)
    return f"{major}.{minor}.{int(patch) + 1}" if patch is not None else f"{major}.{minor}.1"


def _vtuple(v: Any) -> tuple[int, ...] | None:
    mt = re.match(r"^(\d+(?:\.\d+)*)", str(v or "").strip())
    return tuple(int(x) for x in mt.group(1).split(".")) if mt else None


def version_newer(new: Any, old: Any) -> bool:
    """True when `new` is a higher version than `old` (or the versions cannot be compared and differ)."""
    if new in (None, ""):
        return False
    a, b = _vtuple(new), _vtuple(old)
    if a is None or b is None:
        return str(new) != str(old)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def set_manifest_version(folder: Path, version: str) -> None:
    """Change the version line of tool.yaml in place, keeping comments and layout."""
    p = folder / "tool.yaml"
    text = p.read_text(encoding="utf-8")
    line = f"version: {version}"
    if re.search(r"(?m)^version\s*:.*$", text):
        text = re.sub(r"(?m)^version\s*:.*$", line, text, count=1)
    else:
        text = re.sub(r"(?m)^(id\s*:.*)$", lambda mt: mt.group(1) + "\n" + line, text, count=1)
    p.write_text(text, encoding="utf-8")


def approval_settings() -> dict:
    a = current_config().get("approval")
    return {**APPROVAL_DEFAULTS, **(a if isinstance(a, dict) else {})}


def decide_approval(role: str, name: str, old: dict | None, new: dict, changes: dict) -> dict:
    """Decide whether a submission can go live without Review. Returns {auto, reasons}.
    Only deploy tokens with the 'deploy' scope can skip Review; everything else is reviewed."""
    import fnmatch
    pol = approval_settings()
    tool_id = new.get("id", "")
    if role != "deployer":
        return {"auto": False, "reasons": ["submitted with a publish token or the inbox: always reviewed"]}
    if "deploy" not in token_scopes(role, name):
        return {"auto": False, "reasons": [f"token '{name}' has no 'deploy' scope"]}
    if not pol.get("auto_deploy", True):
        return {"auto": False, "reasons": ["approval.auto_deploy is off"]}
    review: list[str] = []
    if old is None and pol.get("review_new_tools", True):
        review.append("new tool")
    kinds = {k for k in ((old or {}).get("kind"), new.get("kind")) if k}
    for k in sorted(kinds & set(pol.get("review_kinds") or [])):
        review.append(f"kind '{k}' is always reviewed")
    if old is not None and pol.get("review_setup_changes", True):
        for key in pol.get("sensitive_keys") or []:
            if old.get(key) != new.get(key):
                review.append(f"'{key}' changed in tool.yaml")
    if pol.get("review_dependency_changes", True):
        # added or changed only: dropping a lock file the build generated cannot bring in new code
        touched = changes.get("added", []) + changes.get("changed", [])
        deps = sorted({p for p in touched if Path(p).name.lower() in DEP_FILES})
        if deps:
            review.append("dependency files changed: " + ", ".join(deps[:8]))
    if review:
        return {"auto": False, "reasons": review}
    trusted = any(fnmatch.fnmatchcase(tool_id, str(p)) for p in pol.get("trusted_tools") or [])
    if trusted:
        return {"auto": True, "reasons": [f"'{tool_id}' is in approval.trusted_tools"]}
    if new.get("kind") in set(pol.get("auto_kinds") or []):
        return {"auto": True, "reasons": [f"kind '{new.get('kind')}' is in approval.auto_kinds"]}
    return {"auto": False, "reasons": [f"'{tool_id}' is not in approval.trusted_tools"]}


def create_pending(src_dir: Path, submitted_by: str, note: str = "", mode: str = "full",
                   role: str = "ai", deletes: list[str] | None = None) -> dict:
    """src_dir holds the submitted files (already extracted). Validates and queues it."""
    m, errs = read_manifest(src_dir)
    if errs:
        raise HTTPException(422, {"error": "Invalid tool.yaml", "details": errs})
    tool_id = m["id"]
    pid = f"{tool_id}--{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    pdir = PENDING / pid
    existing = TOOLS / tool_id
    old_m = None
    if (existing / "tool.yaml").exists():
        om, oerrs = read_manifest(existing)
        old_m = om if isinstance(om, dict) else {}
    # patch mode: start from the current version and overlay the submitted files
    if mode == "patch" and existing.exists():
        copy_tree(existing, pdir / "src")
        copy_tree(src_dir, pdir / "src")
    else:
        copy_tree(src_dir, pdir / "src")
    if deletes:
        apply_deletes(pdir / "src", [d for d in deletes if d != "tool.yaml"])
    # automatic versioning: an update that keeps the old version number gets the next patch version
    version_bumped = False
    if old_m is not None and old_m.get("version") and not version_newer(m.get("version"), old_m["version"]):
        nv = bump_version(str(old_m["version"]))
        if nv:
            set_manifest_version(pdir / "src", nv)
            m["version"] = nv
            version_bumped = True
    before, after = file_digest(existing), file_digest(pdir / "src")
    changes = {
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
        "changed": sorted(k for k in after if k in before and after[k] != before[k]),
    }
    decision = decide_approval(role, submitted_by, old_m, m, changes)
    touched = changes["added"] + changes["changed"]
    deps_changed = any(Path(p).name.lower() in DEP_FILES for p in touched)
    setup_changed = old_m is not None and old_m.get("setup") != m.get("setup")
    meta = {
        "pid": pid,
        "tool_id": tool_id,
        "name": m.get("name"),
        "submitted_by": submitted_by,
        "submitted_at": datetime.now().isoformat(timespec="seconds"),
        "note": note,
        "mode": mode,
        "is_update": existing.exists(),
        "role": role,
        "version": m.get("version"),
        "previous_version": (old_m or {}).get("version"),
        "version_bumped": version_bumped,
        "changes": changes,
        "decision": decision,
        "deps_changed": deps_changed,
        "setup_changed": setup_changed,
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
    n = 2
    while zpath.exists():  # two archives in the same second must not overwrite each other
        zpath = vdir / f"{stamp}-{n}.zip"
        n += 1
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in list_files(src, limit=100_000):
            z.write(src / f["path"], f["path"])
        z.writestr("_archive.json", json.dumps({"reason": reason, "at": stamp}))
    return zpath.name


def install_folder(tool_id: str, new_src: Path, reason: str) -> str | None:
    """Replace tools/<id> with new_src, archiving the old version and keeping env dirs.
    Returns the archive name of the version it replaced (None for a new tool)."""
    target = TOOLS / tool_id
    stop_tool_processes(tool_id)
    carry = Path(str(target) + ".carry")
    archived = None
    if target.exists():
        archived = archive_tool(tool_id, reason)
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
    return archived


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


# ----------------------------------------------------------------------------- deploys
# Every change that goes live (approval, automatic deploy, rollback, restore) is a deployment:
#   1. the current version is backed up to versions/<id>/<stamp>.zip
#   2. the new files are installed (node_modules, .venv, target are carried over)
#   3. setup (approved dependency changes only) and build commands run
#   4. a health check runs; if it fails, the backup is installed again (automatic rollback)
# Each deployment is recorded in deployments/<deployment-id>.json.
DEPLOYS = ROOT / "deployments"
DEPLOYS.mkdir(exist_ok=True)
DEPLOY_LOCK = threading.RLock()
HUB_VERSION = "2.0.0"


def versions_sorted(tool_id: str) -> list[Path]:
    vdir = VERSIONS / tool_id
    if not vdir.exists():
        return []
    return sorted(vdir.glob("*.zip"), key=lambda p: (p.stat().st_mtime, p.name), reverse=True)


def save_deployment(dep: dict) -> None:
    (DEPLOYS / f"{dep['id']}.json").write_text(json.dumps(dep, indent=2), encoding="utf-8")


def list_deployments(tool_id: str | None = None, pid: str | None = None, limit: int = 50) -> list[dict]:
    out = []
    for p in sorted(DEPLOYS.glob("*.json"), reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if tool_id and d.get("tool_id") != tool_id:
            continue
        if pid and d.get("pending_id") != pid:
            continue
        out.append(d)
        if len(out) >= limit:
            break
    return out


def new_deployment(tool_id: str, action: str, by: str, **extra: Any) -> dict:
    number = len(list_deployments(tool_id=tool_id, limit=100_000)) + 1
    dep = {
        "id": f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{tool_id}",
        "tool_id": tool_id, "number": number, "action": action, "by": by, "status": "deploying",
        "started_at": datetime.now().isoformat(timespec="seconds"), "ended_at": None,
        "backup": None, "version": None, "previous_version": None, "steps": [], **extra,
    }
    save_deployment(dep)
    return dep


def _step(dep: dict, name: str, ok: bool, detail: str = "") -> None:
    dep["steps"].append({"step": name, "ok": ok, "detail": detail[-4000:],
                         "at": datetime.now().isoformat(timespec="seconds")})
    save_deployment(dep)


def run_command(cmd: str, work: Path, timeout: int, extra_env: dict | None = None) -> tuple[bool, str]:
    """Run an owner-approved manifest command (setup, build, healthcheck) and capture its output."""
    argv = split_cmd(cmd)
    if not argv:
        return False, "empty command"
    argv[0] = resolve_exe(argv[0], work)
    out_dir = RUNS / ".deploy-out" / secrets.token_hex(4)
    out_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({"TOOLHUB_OUT": str(out_dir), "TOOLHUB_IN": str(out_dir), "PYTHONUNBUFFERED": "1",
                "PYTHONIOENCODING": "utf-8", "TOOLHUB_HEALTHCHECK": "1"})
    env.update({str(k): str(v) for k, v in (extra_env or {}).items()})
    try:
        r = subprocess.run(argv, cwd=str(work), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=timeout)
        text = (r.stdout + r.stderr).decode("utf-8", errors="replace")
        return r.returncode == 0, f"$ {cmd}\n{text}\n[exit code {r.returncode}]"
    except subprocess.TimeoutExpired:
        return False, f"$ {cmd}\n[timed out after {timeout} s]"
    except OSError as e:
        return False, f"$ {cmd}\n[failed to start: {e}]"
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def _syntax_check(folder: Path, m: dict) -> tuple[bool, str]:
    """Cheap checks that catch a broken upload before anyone runs it."""
    problems, checked = [], 0
    for f in list_files(folder, limit=5000):
        if f["path"].endswith(".py"):
            checked += 1
            try:
                compile((folder / f["path"]).read_bytes(), f["path"], "exec")
            except SyntaxError as e:
                problems.append(f"{f['path']}:{e.lineno}: {e.msg}")
    run = str(m.get("run") or "")
    argv = split_cmd(run) if run else []
    node = shutil.which("node")
    if argv and Path(argv[0]).stem.lower() == "node" and len(argv) > 1 and node:
        entry = folder / argv[1]
        if entry.suffix in (".js", ".mjs", ".cjs") and entry.is_file():
            checked += 1
            r = subprocess.run([node, "--check", str(entry)], capture_output=True, timeout=60)
            if r.returncode != 0:
                problems.append(f"{argv[1]}: " + r.stderr.decode("utf-8", errors="replace").strip()[-800:])
    # a run command that points at a file inside the tool (target/release/x.exe, bin/tool) must exist
    if argv and not m.get("cwd") and ("/" in argv[0] or "\\" in argv[0]):
        if not (folder / argv[0]).exists():
            problems.append(f"run points at {argv[0]}, which does not exist (does it need a build step?)")
    if problems:
        return False, "\n".join(problems)
    return True, f"{checked} file(s) checked"


def health_check(tool_id: str, was_running: bool = False) -> tuple[bool, str]:
    """Check that the installed tool works. Kind-specific, plus the manifest's own healthcheck command."""
    import urllib.error
    import urllib.request
    folder = TOOLS / tool_id
    m, errs = read_manifest(folder)
    if errs or not m:
        return False, "tool.yaml invalid: " + "; ".join(errs)
    kind = m["kind"]
    timeout = int(m.get("healthcheck_timeout") or 60)
    if kind == "static":
        idx = folder / (m.get("dist") or ".") / "index.html"
        if not idx.is_file() or idx.stat().st_size == 0:
            return False, f"{(m.get('dist') or '.')}/index.html is missing or empty"
        return True, "index.html present"
    if kind == "link":
        return True, "link tool"
    work = (folder / str(m["cwd"])).resolve() if m.get("cwd") else folder
    if not work.is_dir():
        return False, f"working folder {work} does not exist"
    ok, detail = _syntax_check(folder, m)
    if not ok:
        return False, detail
    notes = [detail]
    if m.get("healthcheck"):
        ok, out = run_command(str(m["healthcheck"]), work, timeout, m.get("env"))
        if not ok:
            return False, out
        notes.append("healthcheck command passed")
    if kind == "web":
        run = start_run(tool_id, {}, {}, "toolhub (health check)")
        port = run.get("port")
        ok, why = False, "did not start"
        deadline = time.time() + timeout
        while time.time() < deadline and port:
            if _port_open(port):
                ok, why = True, f"listening on port {port}"
                break
            if RUNS_MEM.get(run["id"], {}).get("status") != "running":
                why = "exited during start-up"
                break
            time.sleep(0.5)
        else:
            why = why if port else "no port"
        if ok and m.get("health_path"):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{m['health_path']}", timeout=15) as r:
                    code = r.status
            except urllib.error.HTTPError as e:
                code = e.code
            except Exception as e:  # noqa: BLE001
                code, why = 0, str(e)
            ok = 0 < code < 500
            why = f"GET {m['health_path']} -> {code}" if code else why
        if not ok:
            logp = RUNS / run["id"] / "log.txt"
            tail = logp.read_text(encoding="utf-8", errors="replace")[-2000:] if logp.exists() else ""
            stop_run(run["id"])
            return False, f"web tool {why}\n{tail}"
        if not was_running:
            stop_run(run["id"])
        notes.append(f"web tool {why}")
    if kind == "gui":
        notes.append("gui tools are never launched by a health check")
    return True, "; ".join(notes)


def _install_backup(tool_id: str, zname: str, reason: str) -> str | None:
    zpath = VERSIONS / tool_id / Path(zname).name
    tmp = scratch_dir()
    try:
        root = extract_zip(zpath.read_bytes(), tmp)
        (root / "_archive.json").unlink(missing_ok=True)
        return install_folder(tool_id, root, reason=reason)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _post_install(dep: dict, tool_id: str, run_setup: bool, was_running: bool) -> bool:
    """setup -> build -> health check. Returns True when the tool is healthy."""
    m, errs = read_manifest(TOOLS / tool_id)
    if errs or not m:
        _step(dep, "manifest", False, "; ".join(errs))
        return False
    work = (TOOLS / tool_id / str(m["cwd"])).resolve() if m.get("cwd") else TOOLS / tool_id
    if run_setup and m.get("setup") and m["kind"] in RUNNABLE:
        ok, out = run_command(str(m["setup"]), work, int(m.get("setup_timeout") or 1800), m.get("env"))
        _step(dep, "setup", ok, out)
        if not ok:
            return False
    if m.get("build"):
        ok, out = run_command(str(m["build"]), work, int(m.get("build_timeout") or 1800), m.get("env"))
        _step(dep, "build", ok, out)
        if not ok:
            return False
    ok, detail = health_check(tool_id, was_running)
    _step(dep, "health", ok, detail)
    return ok


def _finish(dep: dict, status: str, message: str) -> dict:
    dep.update(status=status, message=message, ended_at=datetime.now().isoformat(timespec="seconds"))
    save_deployment(dep)
    return dep


def deploy_pending(pid: str, approved_by: str, by: str | None = None) -> dict:
    """Install a pending submission as a staged deploy with backup, health check and automatic rollback."""
    d = PENDING / Path(pid).name
    if not (d / "meta.json").exists():
        raise HTTPException(404, "No such submission")
    with DEPLOY_LOCK:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        tool_id = meta["tool_id"]
        was_running = bool(_running_port(tool_id))
        dep = new_deployment(tool_id, "deploy", by or meta.get("submitted_by", "?"), pending_id=pid,
                             approved_by=approved_by, note=meta.get("note", ""), decision=meta.get("decision"),
                             version=meta.get("version"), previous_version=meta.get("previous_version"),
                             changes=meta.get("changes"))
        t0 = time.time()
        try:
            dep["backup"] = install_folder(tool_id, d / "src", reason=f"replaced by {pid}")
        except Exception as e:  # noqa: BLE001  (e.g. a file locked by a program on Windows)
            _step(dep, "install", False, str(e))
            fresh = [b for b in versions_sorted(tool_id) if b.stat().st_mtime >= t0 - 1]
            if not fresh:
                return _finish(dep, "failed", f"Could not install: {e}. The live version was not changed; "
                                              "the submission is still in Review.")
            try:
                shutil.rmtree(TOOLS / tool_id, ignore_errors=True)
                _install_backup(tool_id, fresh[0].name, reason=f"failed install {dep['id']}")
                _step(dep, "rollback", True, f"restored {fresh[0].name}")
            except Exception as e2:  # noqa: BLE001
                _step(dep, "rollback", False, str(e2))
                return _finish(dep, "failed", f"Could not install ({e}) and could not restore {fresh[0].name} "
                                              f"({e2}). Restore it from History.")
            return _finish(dep, "rolled_back", f"Could not install: {e}. The previous version was put back; "
                                               "the submission is still in Review.")
        shutil.rmtree(d, ignore_errors=True)
        _step(dep, "install", True, f"backup: {dep['backup']}" if dep["backup"] else "new tool")
        needs_setup = not meta.get("is_update") or meta.get("deps_changed") or meta.get("setup_changed")
        run_setup = bool(approved_by == "owner" and approval_settings().get("run_setup_on_approve", True)
                         and needs_setup)
        if _post_install(dep, tool_id, run_setup, was_running):
            res = _finish(dep, "deployed", f"{tool_id} {dep.get('version') or ''} is live.".replace("  ", " "))
            schedule_site_sync(tool_id)
            return res
        if dep["backup"]:
            try:
                _install_backup(tool_id, dep["backup"], reason=f"failed deploy {dep['id']}")
                m, _ = read_manifest(TOOLS / tool_id)
                if m and m.get("build"):
                    work = (TOOLS / tool_id / str(m["cwd"])).resolve() if m.get("cwd") else TOOLS / tool_id
                    ok, out = run_command(str(m["build"]), work, int(m.get("build_timeout") or 1800), m.get("env"))
                    _step(dep, "rebuild previous", ok, out)
                ok, detail = health_check(tool_id, was_running)
                _step(dep, "rollback", True, f"restored {dep['backup']}; health: {'ok' if ok else detail}")
            except Exception as e:  # noqa: BLE001
                _step(dep, "rollback", False, str(e))
                return _finish(dep, "failed", f"The health check failed and the rollback failed too: {e}")
            return _finish(dep, "rolled_back",
                           "The health check failed, so the previous version was put back. See steps for the log.")
        return _finish(dep, "failed", "The health check failed. This is a new tool, so there was nothing to roll "
                                      "back to; it stays installed for the owner to fix (try Setup).")


def rollback_tool(tool_id: str, by: str, version: str | None = None, reason: str = "") -> dict:
    """Put an earlier backup live again (default: the newest backup), with a health check."""
    if not (TOOLS / tool_id).is_dir():
        raise HTTPException(404, "No such tool")
    backups = versions_sorted(tool_id)
    if version:
        target = VERSIONS / tool_id / Path(version).name
        if not target.is_file():
            raise HTTPException(404, "No such version; see GET /api/tools/{id}/versions")
    elif backups:
        target = backups[0]
    else:
        raise HTTPException(404, "This tool has no earlier versions to roll back to")
    with DEPLOY_LOCK:
        was_running = bool(_running_port(tool_id))
        old_m, _ = read_manifest(TOOLS / tool_id)
        dep = new_deployment(tool_id, "rollback", by, note=reason, restored=target.name,
                             previous_version=(old_m or {}).get("version"))
        dep["backup"] = _install_backup(tool_id, target.name, reason=f"before rollback to {target.name}")
        _step(dep, "install", True, f"restored {target.name}; current version backed up as {dep['backup']}")
        m, _ = read_manifest(TOOLS / tool_id)
        dep["version"] = (m or {}).get("version")
        if _post_install(dep, tool_id, False, was_running):
            res = _finish(dep, "deployed", f"Rolled back to {target.name}.")
            schedule_site_sync(tool_id)
            return res
        return _finish(dep, "failed", f"Rolled back to {target.name}, but its health check failed. "
                                      f"The version before the rollback is in {dep['backup']}.")


# ----------------------------------------------------------------------------- public site sync
SYNC_STATE: dict[str, Any] = {"status": "idle"}
SYNC_LOCK = threading.Lock()


_EXPORT_MOD = None


def _export_site():
    """export_site.py from this ToolHub folder (loaded by path, once)."""
    global _EXPORT_MOD
    if _EXPORT_MOD is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("toolhub_export_site", ROOT / "export_site.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _EXPORT_MOD = mod
    return _EXPORT_MOD


def run_site_sync(dry_run: bool = False, only: list[str] | None = None, by: str = "owner") -> dict:
    """Sync tools marked public: true to the website's /tools/ folder (see export_site.sync)."""
    if not SYNC_LOCK.acquire(blocking=False):
        return {"status": "busy", "message": "A sync is already running"}
    try:
        SYNC_STATE.update(status="running", started_at=datetime.now().isoformat(timespec="seconds"), by=by)
        try:
            res = _export_site().sync(dry_run=dry_run, only=only)
            SYNC_STATE.clear()
            SYNC_STATE.update(status="ok", **res, by=by, ended_at=datetime.now().isoformat(timespec="seconds"))
        except Exception as e:  # noqa: BLE001
            SYNC_STATE.clear()
            SYNC_STATE.update(status="failed", error=str(e), by=by,
                              ended_at=datetime.now().isoformat(timespec="seconds"))
        return dict(SYNC_STATE)
    finally:
        SYNC_LOCK.release()


def schedule_site_sync(tool_id: str) -> None:
    """After a deploy, sync the public site in the background if the tool is public and auto sync is on."""
    s = current_config().get("site_sync")
    if not (isinstance(s, dict) and s.get("auto")):
        return
    m, _ = read_manifest(TOOLS / tool_id)
    if not (m and m.get("public") is True):
        return
    if not os.environ.get("TOOLHUB_FTP_PASSWORD"):
        SYNC_STATE.update(status="skipped", error="TOOLHUB_FTP_PASSWORD is not set in the hub's environment")
        return
    threading.Thread(target=run_site_sync, kwargs={"only": [tool_id], "by": "auto"}, daemon=True).start()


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
    return [p.name for p in versions_sorted(tool_id)] if vdir.exists() else []


@app.post("/api/tools/{tool_id}/restore")
async def tool_restore(tool_id: str, request: Request):
    require(request, "admin")
    body = await request.json()
    zpath = VERSIONS / tool_id / Path(str(body.get("version", ""))).name
    if not zpath.is_file():
        raise HTTPException(404, "No such version")
    from starlette.concurrency import run_in_threadpool
    dep = await run_in_threadpool(rollback_tool, tool_id, "you", zpath.name, "restored from the dashboard")
    return {"ok": True, "deployment": dep}


@app.post("/api/tools/{tool_id}/rollback")
async def tool_rollback(tool_id: str, request: Request):
    """Put an earlier version live again. Body (optional): {"version": "<zip name>", "reason": "..."}.
    Without a version it rolls back to the newest backup (the version before the last change)."""
    role, name = require_scope(request, "rollback", tool_id)
    body = await request.json() if (await request.body()) else {}
    from starlette.concurrency import run_in_threadpool
    dep = await run_in_threadpool(rollback_tool, tool_id, name if role != "admin" else "you",
                                  body.get("version") or None, str(body.get("reason") or ""))
    return {"ok": dep["status"] == "deployed", **_dep_public(dep)}


@app.get("/api/tools/{tool_id}/health")
def tool_health(tool_id: str, request: Request):
    """Run the health check of an installed tool now (does not change anything; may start a web tool)."""
    require_scope(request, "run")
    if not (TOOLS / tool_id).is_dir():
        raise HTTPException(404, "No such tool")
    ok, detail = health_check(tool_id, was_running=bool(_running_port(tool_id)))
    return {"ok": ok, "tool_id": tool_id, "detail": detail}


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
    role, name = require_scope(request, "publish")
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
            m_id = str(body.get("tool_id") or "")
            if not ID_RE.match(m_id) or not (TOOLS / m_id / "tool.yaml").exists():
                raise HTTPException(400, "Patch without a manifest needs tool_id of an existing tool")
            shutil.copy(TOOLS / m_id / "tool.yaml", tmp / "tool.yaml")
        m_new, _ = read_manifest(tmp)
        if isinstance(m_new, dict) and isinstance(m_new.get("id"), str) and not token_allows_tool(role, name, m_new["id"]):
            raise HTTPException(403, f"This token may not change the tool '{m_new['id']}'")
        meta = create_pending(tmp, name if role != "admin" else "you", body.get("note", ""), mode,
                              role=role, deletes=body.get("delete_files") or [])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return await _after_submit(meta, role, bool(body.get("auto_approve")))


def _dep_public(dep: dict) -> dict:
    keep = ("id", "tool_id", "number", "action", "status", "message", "version", "previous_version", "backup",
            "restored", "pending_id", "by", "approved_by", "started_at", "ended_at", "steps", "decision", "note")
    out = {k: dep.get(k) for k in keep if k in dep}
    out["deployment_id"] = dep.get("id")
    return out


async def _after_submit(meta: dict, role: str, owner_auto: bool) -> dict:
    """Deploy now (owner's auto_approve, or a deploy token the approval rules allow) or leave it in Review."""
    from starlette.concurrency import run_in_threadpool
    base = {"pending_id": meta["pid"], "tool_id": meta["tool_id"], "version": meta.get("version"),
            "version_bumped": meta.get("version_bumped"), "changes": meta["changes"], "decision": meta.get("decision")}
    if (role == "admin" and owner_auto) or (role == "deployer" and (meta.get("decision") or {}).get("auto")):
        dep = await run_in_threadpool(deploy_pending, meta["pid"], "owner" if role == "admin" else "policy")
        return {"ok": dep["status"] == "deployed", **base, **_dep_public(dep)}
    return {"ok": True, "status": "pending_approval", **base,
            "message": "Submitted. It goes live after the owner approves it in the Review tab."}


@app.post("/api/publish/zip")
async def publish_zip(request: Request):
    role, name = require_scope(request, "publish")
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
        m_new, _ = read_manifest(root)
        if isinstance(m_new, dict) and isinstance(m_new.get("id"), str) and not token_allows_tool(role, name, m_new["id"]):
            raise HTTPException(403, f"This token may not change the tool '{m_new['id']}'")
        mode = str(form.get("mode") or "full")
        if mode not in ("full", "patch"):
            raise HTTPException(400, "mode must be 'full' or 'patch'")
        meta = create_pending(root, name if role != "admin" else "you", str(form.get("note") or ""), mode, role=role)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return await _after_submit(meta, role, str(form.get("auto_approve") or "") in ("1", "true"))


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
    dep = deploy_pending(pid, "owner")
    return {"ok": dep["status"] == "deployed", "approved": True, **_dep_public(dep)}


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
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8")) if (d / "meta.json").exists() else {}
    shutil.rmtree(d)
    if meta.get("tool_id"):
        dep = new_deployment(meta["tool_id"], "review", meta.get("submitted_by", "?"), pending_id=Path(pid).name,
                             note=meta.get("note", ""), version=meta.get("version"))
        _finish(dep, "rejected", "The owner rejected this submission.")
    return {"ok": True, "status": "rejected"}


# ---- deployments, status, sync
@app.get("/api/deployments")
def deployments_list(tool_id: str | None = None, pending_id: str | None = None, limit: int = 20):
    return [_dep_public(d) for d in list_deployments(tool_id, pending_id, max(1, min(limit, 200)))]


@app.get("/api/deployments/{did}")
def deployment_get(did: str):
    p = DEPLOYS / f"{Path(did).name}.json"
    if not p.is_file():
        raise HTTPException(404, "No such deployment")
    return _dep_public(json.loads(p.read_text(encoding="utf-8")))


@app.get("/api/submissions/{pid}")
def submission_get(pid: str):
    """Where a submission stands: pending_approval, deployed, rolled_back, failed or rejected."""
    pid = Path(pid).name
    d = PENDING / pid
    if (d / "meta.json").exists():
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        return {"pending_id": pid, "status": "pending_approval", "tool_id": meta["tool_id"],
                "decision": meta.get("decision"), "version": meta.get("version")}
    deps = list_deployments(pid=pid, limit=1)
    if not deps:
        raise HTTPException(404, "No such submission")
    return {"pending_id": pid, **_dep_public(deps[0])}


@app.get("/api/health")
def hub_health():
    return {"ok": True, "service": "toolhub", "version": HUB_VERSION}


@app.get("/api/status")
def hub_status(request: Request):
    w = who(request)
    cfg = current_config()
    tools = [p for p in TOOLS.iterdir() if p.is_dir() and not p.name.endswith(".carry")]
    pending = [d for d in PENDING.iterdir() if d.is_dir() and (d / "meta.json").exists()]
    warnings = []
    if cfg.get("require_token", True) is False:
        warnings.append("require_token is false: anyone who reaches the hub acts as the owner")
    out = {
        "ok": True, "version": HUB_VERSION, "time": datetime.now().isoformat(timespec="seconds"),
        "you": {"role": w[0], "name": w[1], "scopes": sorted(token_scopes(*w))} if w else {"role": None},
        "require_token": cfg.get("require_token", True) is not False,
        "tools": len(tools), "pending": len(pending),
        "running": sorted({r["tool_id"] for r in RUNS_MEM.values() if r["status"] == "running"}),
        "approval": approval_settings(),
        "recent_deployments": [{k: d.get(k) for k in ("id", "tool_id", "action", "status", "version", "ended_at")}
                               for d in list_deployments(limit=5)],
        "site_sync": dict(SYNC_STATE),
        "warnings": warnings,
    }
    if w and w[0] == "deployer":
        out["you"]["tools"] = deploy_token_entry(w[1]).get("tools") or ["*"]
    return out


@app.post("/api/sync")
async def site_sync(request: Request):
    """Sync tools marked public: true to the public /tools/ page. Body: {"dry_run": true} to only report."""
    role, name = require_scope(request, "sync")
    body = await request.json() if (await request.body()) else {}
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(run_site_sync, bool(body.get("dry_run")), body.get("only") or None,
                                   name if role != "admin" else "you")


@app.get("/api/sync")
def site_sync_status():
    return dict(SYNC_STATE)


# ---- runs
@app.post("/api/tools/{tool_id}/run")
async def tool_run(tool_id: str, request: Request):
    role, name = require_scope(request, "run")
    if role != "admin" and not current_config().get("allow_ai_run", True):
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
    if role != "admin" and m and m.get("kind") == "gui":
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
    if CFG.get("require_token", True) is False:
        print("  WARNING: require_token is false in config.yaml - anyone who reaches the hub acts as the owner.")
        print("           Set require_token: true before exposing the remote MCP server.\n")
    print(f"  Deploy tokens for AI assistants: {', '.join((CFG.get('deploy_tokens') or {}).keys()) or 'none'}"
          " (values are in config.yaml)\n")
    uvicorn.run(app, host=CFG.get("host", "0.0.0.0"), port=port, log_level="warning")


if __name__ == "__main__":
    main()
