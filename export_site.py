"""Build the public tools dashboard from tools/*/tool.yaml.

    python export_site.py            build site_build/
    python export_site.py --upload   build, then upload to the FTP server in site.yaml

Static tools are copied into the site; link tools point at their url; cli, web and gui tools
point at ToolHub (hub_url in site.yaml), which sits behind Cloudflare Access.
Only public fields go out: never run, setup, env or inputs.
"""
from __future__ import annotations

import argparse
import ftplib
import getpass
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
        e = {k: m[k] for k in PUBLIC if m.get(k) not in (None, "", [])}
        kind = m["kind"]
        if kind == "static" and m.get("private"):
            # private: not copied to the public site; served by ToolHub behind the Cloudflare login
            if not hub:
                warnings.append(f"{folder.name}: skipped, private tools need hub_url in site.yaml")
                continue
            e["href"] = f"{hub}/t/{m['id']}/"
            e["hub"] = True
        elif kind == "static":
            src = (folder / (m.get("dist") or ".")).resolve()
            if folder.resolve() not in (src, *src.parents) or not (src / "index.html").is_file():
                warnings.append(f"{folder.name}: skipped, dist has no index.html")
                continue
            dest = OUT / "t" / m["id"]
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
                continue
            e["href"] = f"{hub}/#tool={m['id']}"
            e["hub"] = True
        icon = m.get("icon")
        if isinstance(icon, str) and (folder / icon).is_file() and ".." not in Path(icon).parts:
            dest = OUT / "icons" / (m["id"] + Path(icon).suffix.lower())
            shutil.copy(folder / icon, dest)
            e["icon"] = f"icons/{dest.name}"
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--upload", action="store_true", help="upload site_build/ over FTP after building")
    args = ap.parse_args()
    site = load_site()
    for w in build(site):
        print("  warning:", w)
    if args.upload:
        upload(site)


if __name__ == "__main__":
    main()
