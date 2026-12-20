"""Build the public tools dashboard from tools/*/tool.yaml.

    python export_site.py            build site_build/
    python export_site.py --upload   build, then upload to the FTP server in site.yaml
    python export_site.py --sync     sync only tools marked `public: true` into the live /tools/ page,
                                     keeping every tool already listed there (also run by ToolHub)
    python export_site.py --sync --dry-run   show what a sync would change, upload nothing

Static tools are copied into the site; link tools point at their url; cli, web and gui tools
point at ToolHub (hub_url in site.yaml), which sits behind Cloudflare Access.
Only public fields go out: never run, setup, env or inputs.
"""
from __future__ import annotations

import argparse
import ftplib
import getpass
import hashlib
import io
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "tools"
OUT = ROOT / "site_build"
TEMPLATE = ROOT / "site" / "index.html"
SKIP = {"node_modules", ".venv", "venv", "target", "__pycache__", ".git", "tool.yaml"}
KINDS = {"cli", "web", "gui", "static", "link"}
PUBLIC = ("id", "name", "description", "kind", "tags", "language", "version")


TEXT_EXT = {".html", ".htm", ".js", ".mjs", ".css", ".json", ".webmanifest", ".txt", ".map", ".xml", ".svg"}


def rebase(folder: Path, prefix: str) -> int:
    """Builds made for a site root (Vite, Next.js export) load files as /assets/..., /_next/... .
    Point those at the tool's own folder on the site. Only names that exist at the top of the
    build are touched, so links to other sites or to the site root stay as they are."""
    names = set()
    for p in folder.iterdir():
        names.add(p.name)
        if p.suffix == ".html":
            names.add(p.stem)
    names.discard("index")
    if not names:
        return 0
    import re
    alt = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    pat = re.compile(r'(["\'`(=]\s*)/(' + alt + r')(?=[/"\'`)?#.\s]|$)')
    changed = 0
    for f in folder.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in TEXT_EXT:
            continue
        try:
            t = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        n = pat.sub(lambda m: m.group(1) + prefix + m.group(2), t)
        if n != t:
            f.write_text(n, encoding="utf-8")
            changed += 1
    return changed


def load_site() -> dict:
    p = ROOT / "site.yaml"
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def tool_entry(folder: Path, m: dict, site: dict, out: Path, warnings: list[str]) -> dict | None:
    """The public registry entry for one tool; copies static builds and icons into out/."""
    hub = str(site.get("hub_url") or "").rstrip("/")
    e = {k: m[k] for k in PUBLIC if m.get(k) not in (None, "", [])}
    kind = m["kind"]
    if kind == "static" and m.get("private"):
        # private: not copied to the public site; served by ToolHub behind the Cloudflare login
        if not hub:
            warnings.append(f"{folder.name}: skipped, private tools need hub_url in site.yaml")
            return None
        e["href"] = f"{hub}/t/{m['id']}/"
        e["hub"] = True
    elif kind == "static":
        src = (folder / (m.get("dist") or ".")).resolve()
        if folder.resolve() not in (src, *src.parents) or not (src / "index.html").is_file():
            warnings.append(f"{folder.name}: skipped, dist has no index.html")
            return None
        dest = out / "t" / m["id"]
        shutil.copytree(src, dest, ignore=lambda d, names: [n for n in names if n in SKIP])
        base = "/" + str(site.get("base_path") or "/tools/").strip("/") + "/"
        rebase(dest, f"{base}t/{m['id']}/")
        e["href"] = f"t/{m['id']}/"
    elif kind == "link":
        e["href"] = m.get("url")
    elif kind == "web" and site.get("web_domain"):
        e["href"] = f"https://{m['id']}.{str(site['web_domain']).strip('.')}/"
        e["hub"] = True
    else:
        if not hub:
            warnings.append(f"{folder.name}: skipped, set hub_url in site.yaml for {kind} tools")
            return None
        e["href"] = f"{hub}/#tool={m['id']}"
        e["hub"] = True
    icon = m.get("icon")
    if isinstance(icon, str) and (folder / icon).is_file() and ".." not in Path(icon).parts:
        dest = out / "icons" / (m["id"] + Path(icon).suffix.lower())
        shutil.copy(folder / icon, dest)
        e["icon"] = f"icons/{dest.name}"
    return e


def build(site: dict) -> list[str]:
    hub = str(site.get("hub_url") or "").rstrip("/")
    hide = set(site.get("hide") or [])
    warnings: list[str] = []
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "t").mkdir(parents=True)
    (OUT / "icons").mkdir()
    entries = []
    for folder in sorted(p for p in TOOLS.iterdir() if p.is_dir() and not p.name.endswith(".carry")):
        man = folder / "tool.yaml"
        if not man.exists():
            continue
        try:
            m = yaml.safe_load(man.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            warnings.append(f"{folder.name}: tool.yaml is not valid YAML ({e})")
            continue
        if m.get("id") != folder.name or not m.get("name") or m.get("kind") not in KINDS:
            warnings.append(f"{folder.name}: skipped, needs id (= folder name), name and a valid kind")
            continue
        if m["id"] in hide:
            continue
        e = tool_entry(folder, m, site, OUT, warnings)
        if e is None:
            continue
        entries.append(e)
    registry = {
        "title": site.get("title") or "Tools",
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tools": entries,
    }
    (OUT / "registry.json").write_text(json.dumps(registry, indent=2, ensure_ascii=False), encoding="utf-8")
    shutil.copy(TEMPLATE, OUT / "index.html")
    print(f"Built site_build/ with {len(entries)} tools")
    return warnings


def upload(site: dict) -> None:
    ftp_cfg = site.get("ftp") or {}
    host, user = ftp_cfg.get("host"), ftp_cfg.get("user")
    if not host or not user:
        sys.exit("Fill in ftp.host and ftp.user in site.yaml first")
    pw = os.environ.get("TOOLHUB_FTP_PASSWORD") or getpass.getpass(f"FTP password for {user}@{host}: ")
    remote = str(ftp_cfg.get("remote_dir") or "public_html/tools").strip("/")
    try:
        ftp = ftplib.FTP_TLS(host, timeout=30)
        ftp.login(user, pw)
        ftp.prot_p()
    except ftplib.all_errors:
        ftp = ftplib.FTP(host, timeout=30)
        ftp.login(user, pw)
    parts = remote.split("/")
    for i in range(1, len(parts) + 1):
        try:
            ftp.mkd("/".join(parts[:i]))
        except ftplib.error_perm:
            pass  # already there
    count = 0
    for path in sorted(OUT.rglob("*")):
        rel = path.relative_to(OUT).as_posix()
        target = f"{remote}/{rel}"
        if path.is_dir():
            try:
                ftp.mkd(target)
            except ftplib.error_perm:
                pass
            continue
        with path.open("rb") as f:
            ftp.storbinary(f"STOR {target}", f)
        count += 1
    ftp.quit()
    print(f"Uploaded {count} files to {host}/{remote}")

# ----------------------------------------------------------------------------- sync (public: true only)
SYNC_DIR = ROOT / "site_sync"
STATE_PATH = SYNC_DIR / "state.json"


class SyncError(RuntimeError):
    pass


def _remote_dir(site: dict) -> str:
    """The FTP folder of the public /tools/ page. Sync never writes outside it."""
    remote = str((site.get("ftp") or {}).get("remote_dir") or "public_html/tools").strip().strip("/")
    parts = remote.split("/")
    if not remote or any(p in ("", ".", "..") for p in parts) or parts[-1] != "tools":
        raise SyncError(f"ftp.remote_dir must be a folder named 'tools' (got '{remote}')")
    return remote


def _connect(site: dict) -> ftplib.FTP:
    ftp_cfg = site.get("ftp") or {}
    host, user = ftp_cfg.get("host"), ftp_cfg.get("user")
    if not host or not user:
        raise SyncError("Fill in ftp.host and ftp.user in site.yaml first")
    pw = os.environ.get("TOOLHUB_FTP_PASSWORD")
    if not pw:
        raise SyncError("Set the TOOLHUB_FTP_PASSWORD environment variable for the hub (the password is never "
                        "read from a file)")
    port = int(ftp_cfg.get("port") or 21)
    try:
        ftp = ftplib.FTP_TLS(timeout=30)
        ftp.connect(host, port)
        ftp.login(user, pw)
        ftp.prot_p()
        return ftp
    except ftplib.all_errors as e:
        if not ftp_cfg.get("allow_plain_ftp"):
            raise SyncError(f"FTP over TLS failed ({e}). Set ftp.allow_plain_ftp: true in site.yaml only if "
                            "your host has no TLS.") from e
    ftp = ftplib.FTP(timeout=30)
    ftp.connect(host, port)
    ftp.login(user, pw)
    return ftp


def _read_remote(ftp: ftplib.FTP, path: str) -> bytes | None:
    buf = io.BytesIO()
    try:
        ftp.retrbinary(f"RETR {path}", buf.write)
    except ftplib.error_perm as e:
        if str(e).startswith("550"):
            return None  # not there
        raise
    return buf.getvalue()


def _mkdirs(ftp: ftplib.FTP, path: str, made: set[str]) -> None:
    parts = path.split("/")
    for i in range(1, len(parts) + 1):
        d = "/".join(parts[:i])
        if d in made:
            continue
        try:
            ftp.mkd(d)
        except ftplib.error_perm:
            pass  # already there
        made.add(d)


def _put(ftp: ftplib.FTP, remote: str, rel: str, data: bytes, made: set[str]) -> None:
    relp = Path(rel)
    if relp.is_absolute() or ".." in relp.parts or not relp.parts:
        raise SyncError(f"refusing to upload outside {remote}: {rel}")
    target = f"{remote}/{relp.as_posix()}"
    if "/" in relp.as_posix():
        _mkdirs(ftp, target.rsplit("/", 1)[0], made)
    ftp.storbinary(f"STOR {target}", io.BytesIO(data))


def _digest(folder: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(f.relative_to(folder).as_posix().encode() + b"\0" + f.read_bytes())
    return h.hexdigest()


def sync(dry_run: bool = False, only: list[str] | None = None, force: bool = False) -> dict:
    """Merge tools marked `public: true` into the live /tools/ registry and upload what changed.

    - Every tool already listed on the site stays listed (it is only replaced by a newer entry for the same id).
    - A tool with `public: false` in its tool.yaml is taken off the list (its files stay on the server).
    - Tools in site.yaml `hide` are never synced.
    - Only files inside ftp.remote_dir (the /tools/ folder) are written; nothing is ever deleted.
    """
    site = load_site()
    remote = _remote_dir(site)
    hide = set(site.get("hide") or [])
    warnings: list[str] = []
    stage = SYNC_DIR / "stage"
    if stage.exists():
        shutil.rmtree(stage)
    (stage / "t").mkdir(parents=True)
    (stage / "icons").mkdir()
    public, unpublish = {}, set()
    for folder in sorted(p for p in TOOLS.iterdir() if p.is_dir() and not p.name.endswith(".carry")):
        man = folder / "tool.yaml"
        if not man.exists():
            continue
        try:
            m = yaml.safe_load(man.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            warnings.append(f"{folder.name}: tool.yaml is not valid YAML ({e})")
            continue
        if m.get("id") != folder.name or not m.get("name") or m.get("kind") not in KINDS or m["id"] in hide:
            continue
        if m.get("public") is False:
            unpublish.add(m["id"])
        if m.get("public") is not True or (only and m["id"] not in only):
            continue
        e = tool_entry(folder, m, site, stage, warnings)
        if e is not None:
            public[m["id"]] = e

    ftp = None
    if dry_run and not os.environ.get("TOOLHUB_FTP_PASSWORD"):
        raw = None
        url = str(site.get("public_url") or "").rstrip("/")
        if url:
            import urllib.request
            with urllib.request.urlopen(f"{url}/registry.json", timeout=30) as r:
                raw = r.read()
        else:
            warnings.append("dry run without FTP access and without public_url in site.yaml: "
                            "the live registry was not read")
    else:
        ftp = _connect(site)
        raw = _read_remote(ftp, f"{remote}/registry.json")
    try:
        if raw is None and not (site.get("ftp") or {}).get("create_registry") and ftp is not None:
            raise SyncError(f"No registry.json in '{remote}' on the server. Check ftp.remote_dir in site.yaml "
                            "(set ftp.create_registry: true only to start a new tools page there)")
        if raw is None:
            current = {"title": site.get("title") or "Tools", "tools": []}
        else:
            try:
                current = json.loads(raw.decode("utf-8"))
                assert isinstance(current.get("tools"), list)
            except Exception as e:  # noqa: BLE001
                raise SyncError(f"The live registry.json could not be read ({e}); nothing was changed") from e

        listed = [t for t in current["tools"] if isinstance(t, dict) and t.get("id")]
        ids = [t["id"] for t in listed]
        added, updated, removed = [], [], []
        merged = []
        for t in listed:
            if t["id"] in unpublish:
                removed.append(t["id"])
                continue
            if t["id"] in public:
                if public[t["id"]] != t:
                    updated.append(t["id"])
                merged.append(public[t["id"]])
            else:
                merged.append(t)
        for tid in sorted(set(public) - set(ids)):
            added.append(tid)
            merged.append(public[tid])

        state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
        uploads: list[tuple[str, Path]] = []
        new_state = dict(state)
        for tid, e in public.items():
            tdir = stage / "t" / tid
            if tdir.is_dir():
                dg = _digest(tdir)
                if force or state.get(tid) != dg or tid in added:
                    uploads += [(f"t/{tid}/{f.relative_to(tdir).as_posix()}", f)
                                for f in sorted(tdir.rglob("*")) if f.is_file()]
                    if tid not in updated and tid not in added:
                        updated.append(tid)
                new_state[tid] = dg
            if e.get("icon"):
                uploads.append((e["icon"], stage / e["icon"]))
        registry = {"title": current.get("title") or site.get("title") or "Tools",
                    "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tools": merged}
        reg_changed = merged != listed or raw is None
        result = {
            "dry_run": dry_run, "remote_dir": remote, "public_tools": sorted(public),
            "added": added, "updated": sorted(set(updated)), "removed": removed,
            "kept": len([t for t in merged if t["id"] not in public]), "registry_tools": len(merged),
            "files_to_upload": len(uploads) + (1 if reg_changed else 0), "warnings": warnings,
        }
        if dry_run:
            return result
        made: set[str] = {remote}
        for rel, f in uploads:
            _put(ftp, remote, rel, f.read_bytes(), made)
        if _read_remote(ftp, f"{remote}/index.html") is None:
            _put(ftp, remote, "index.html", TEMPLATE.read_bytes(), made)
            result["files_to_upload"] += 1
        if reg_changed:  # the registry goes last, so the page never lists files that are not there yet
            data = json.dumps(registry, indent=2, ensure_ascii=False).encode("utf-8")
            _put(ftp, remote, "registry.json", data, made)
            (SYNC_DIR / "last_registry.json").write_bytes(data)
        SYNC_DIR.mkdir(exist_ok=True)
        STATE_PATH.write_text(json.dumps(new_state, indent=2), encoding="utf-8")
        result["uploaded_files"] = result.pop("files_to_upload")
        return result
    finally:
        if ftp is not None:
            try:
                ftp.quit()
            except ftplib.all_errors:
                ftp.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--upload", action="store_true", help="upload site_build/ over FTP after building")
    ap.add_argument("--sync", action="store_true", help="sync tools marked public: true into the live /tools/ page")
    ap.add_argument("--dry-run", action="store_true", help="with --sync: report what would change, upload nothing")
    ap.add_argument("--force", action="store_true", help="with --sync: upload public tools even if unchanged")
    args = ap.parse_args()
    if args.sync:
        try:
            res = sync(dry_run=args.dry_run, force=args.force)
        except SyncError as e:
            sys.exit(f"Sync failed: {e}")
        print(json.dumps(res, indent=2))
        return
    site = load_site()
    for w in build(site):
        print("  warning:", w)
    if args.upload:
        upload(site)


if __name__ == "__main__":
    main()
