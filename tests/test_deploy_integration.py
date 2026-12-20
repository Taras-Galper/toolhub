"""Integration tests for the AI deploy features: scoped tokens, approval rules, staged deploys with
health checks and rollback, versioning, the public-site sync and the remote MCP server.

Run from the toolhub folder:   python -m pytest tests -q
Every test works on a throw-away copy of the hub in a temp folder; your tools and config are not touched.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ADMIN, PUB, DEP, NARROW = "admin-test-token", "publish-test-token", "deploy-test-token", "narrow-test-token"
PY = Path(sys.executable)


# ----------------------------------------------------------------------------- helpers
def make_root(tmp: Path, extra_cfg: dict | None = None, with_deploy: bool = True) -> Path:
    root = tmp / "toolhub"
    for name in ("hub", "mcp", "site"):
        shutil.copytree(REPO / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "*.before-*"))
    for name in ("export_site.py", "PUBLISHING.md", "site.yaml"):
        shutil.copy(REPO / name, root / name)
    (root / "tools").mkdir()
    cfg = {"host": "127.0.0.1", "port": free_port(), "admin_token": ADMIN,
           "publish_tokens": {"chatgpt": PUB}, "allow_ai_run": True}
    if with_deploy:
        cfg["deploy_tokens"] = {
            "chatgpt-deploy": {"token": DEP, "scopes": ["read", "publish", "deploy", "rollback", "run", "sync"],
                               "tools": ["*"]},
            "narrow": {"token": NARROW, "scopes": ["read", "publish", "deploy"], "tools": ["demo-*"]},
        }
    cfg.update(extra_cfg or {})
    (root / "config.yaml").write_text("# my own comment\n" + yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return root


def load_hub(root: Path):
    name = f"toolhub_server_{abs(hash(root))}"
    spec = importlib.util.spec_from_file_location(name, root / "hub" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def H(tok: str) -> dict:
    return {"X-Toolhub-Token": tok}


STATIC_MAN = "id: {id}\nname: Demo\nkind: static\ndist: dist\nversion: 1.0.0\n"


def publish(c, tok, manifest, files, mode="full", **extra):
    body = {"manifest": manifest, "files": files, "note": "test", "mode": mode, **extra}
    r = c.post("/api/publish", json=body, headers=H(tok))
    return r


@pytest.fixture()
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(PY.parent) + os.pathsep + os.environ["PATH"])
    root = make_root(tmp_path)
    mod = load_hub(root)
    from fastapi.testclient import TestClient
    return mod, TestClient(mod.app), root


def owner_add_static(c, tool_id="demo-site"):
    r = publish(c, ADMIN, STATIC_MAN.format(id=tool_id), {"dist/index.html": "<h1>v1</h1>"}, auto_approve=True)
    assert r.status_code == 200 and r.json()["status"] == "deployed", r.text


# ----------------------------------------------------------------------------- config and tokens
def test_config_gets_deploy_token_and_approval_appended(tmp_path):
    root = make_root(tmp_path, with_deploy=False)
    load_hub(root)
    text = (root / "config.yaml").read_text(encoding="utf-8")
    cfg = yaml.safe_load(text)
    assert text.startswith("# my own comment")
    assert cfg["admin_token"] == ADMIN and cfg["publish_tokens"] == {"chatgpt": PUB}
    tok = cfg["deploy_tokens"]["chatgpt-deploy"]
    assert len(tok["token"]) >= 30 and tok["token"] not in (ADMIN, PUB)
    assert set(tok["scopes"]) == {"read", "publish", "deploy", "rollback", "run", "sync"}
    assert cfg["approval"]["review_kinds"] == ["gui"]
    load_hub(root)  # second start appends nothing
    assert (root / "config.yaml").read_text(encoding="utf-8") == text


def test_fresh_install_creates_config_with_deploy_token(tmp_path):
    root = make_root(tmp_path)
    (root / "config.yaml").unlink()
    load_hub(root)
    cfg = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["admin_token"] and cfg["publish_tokens"]["chatgpt"]
    assert cfg["deploy_tokens"]["chatgpt-deploy"]["token"] not in (cfg["admin_token"], cfg["publish_tokens"]["chatgpt"])
    assert cfg["approval"]["auto_deploy"] is True


def test_whoami_roles(hub):
    _, c, _ = hub
    assert c.get("/api/whoami", headers=H(ADMIN)).json() == {"role": "admin", "name": "you"}
    assert c.get("/api/whoami", headers=H(PUB)).json() == {"role": "ai", "name": "chatgpt"}
    assert c.get("/api/whoami", headers={"Authorization": f"Bearer {DEP}"}).json() == {
        "role": "deployer", "name": "chatgpt-deploy"}
    assert c.get("/api/whoami", headers=H("nope")).json() == {"role": None}
    st = c.get("/api/status", headers=H(DEP)).json()
    assert st["you"]["role"] == "deployer" and "deploy" in st["you"]["scopes"] and st["require_token"] is True


def test_deploy_token_cannot_do_owner_things(hub):
    _, c, _ = hub
    owner_add_static(c)
    r = publish(c, DEP, STATIC_MAN.format(id="demo-new"), {"dist/index.html": "x"})
    pid = r.json()["pending_id"]
    assert c.post(f"/api/pending/{pid}/approve", headers=H(DEP)).status_code == 403
    assert c.post(f"/api/pending/{pid}/reject", headers=H(DEP)).status_code == 403
    assert c.delete("/api/tools/demo-site", headers=H(DEP)).status_code == 403
    assert c.post("/api/tools/demo-site/restore", json={"version": "x"}, headers=H(DEP)).status_code == 403
    # auto_approve from a deploy token is ignored: a new tool still waits
    r = publish(c, DEP, STATIC_MAN.format(id="demo-other"), {"dist/index.html": "x"}, auto_approve=True)
    assert r.json()["status"] == "pending_approval"


def test_narrow_token_is_limited_to_its_tools_and_scopes(hub):
    _, c, _ = hub
    owner_add_static(c, "demo-site")
    owner_add_static(c, "other-site")
    r = publish(c, NARROW, STATIC_MAN.format(id="other-site"), {"dist/index.html": "v2"})
    assert r.status_code == 403
    r = publish(c, NARROW, STATIC_MAN.format(id="demo-site"), {"dist/index.html": "v2"})
    assert r.json()["status"] == "deployed"
    assert c.post("/api/tools/demo-site/rollback", json={}, headers=H(NARROW)).status_code == 403
    assert c.post("/api/sync", json={"dry_run": True}, headers=H(NARROW)).status_code == 403


# ----------------------------------------------------------------------------- approval rules
def test_static_update_auto_deploys_with_version_bump_and_backup(hub):
    mod, c, root = hub
    owner_add_static(c)
    r = publish(c, DEP, STATIC_MAN.format(id="demo-site"), {"dist/index.html": "<h1>v2</h1>"})
    j = r.json()
    assert j["status"] == "deployed", j
    assert j["version"] == "1.0.1" and j["previous_version"] == "1.0.0" and j["backup"]
    assert "version: 1.0.1" in (root / "tools/demo-site/tool.yaml").read_text()
    assert (root / "tools/demo-site/dist/index.html").read_text() == "<h1>v2</h1>"
    assert c.get("/t/demo-site/").text == "<h1>v2</h1>"
    assert c.get("/api/tools/demo-site/versions").json() == [j["backup"]]
    assert c.get(f"/api/submissions/{j['pending_id']}").json()["status"] == "deployed"
    deps = c.get("/api/deployments", params={"tool_id": "demo-site"}).json()
    assert [d["status"] for d in deps] == ["deployed", "deployed"] and deps[0]["number"] == 2


def test_explicit_version_is_kept(hub):
    _, c, _ = hub
    owner_add_static(c)
    j = publish(c, DEP, STATIC_MAN.format(id="demo-site").replace("1.0.0", "2.0.0"), {"dist/index.html": "v2"}).json()
    assert j["version"] == "2.0.0" and not j["version_bumped"]
    # a stale manifest with an older version does not go backwards
    j = publish(c, DEP, STATIC_MAN.format(id="demo-site"), {"dist/index.html": "v3"}).json()
    assert j["version"] == "2.0.1" and j["version_bumped"]


def test_broken_static_update_rolls_back(hub):
    _, c, root = hub
    owner_add_static(c)
    j = publish(c, DEP, STATIC_MAN.format(id="demo-site"), {"dist/app.js": "x"}).json()  # no index.html
    assert j["status"] == "rolled_back", j
    assert (root / "tools/demo-site/dist/index.html").read_text() == "<h1>v1</h1>"
    assert "version: 1.0.0" in (root / "tools/demo-site/tool.yaml").read_text()
    health = [s for s in j["steps"] if s["step"] == "health"][0]
    assert not health["ok"] and "index.html" in health["detail"]


def test_install_failure_restores_backup(hub, monkeypatch):
    mod, c, root = hub
    owner_add_static(c)
    real_move = mod.shutil.move
    fails = [1]

    def locked(src, dst, *a, **k):  # simulate a locked file once, after the old folder was removed
        if str(dst) == str(root / "tools" / "demo-site") and fails:
            fails.pop()
            raise PermissionError("file is in use")
        return real_move(src, dst, *a, **k)
    monkeypatch.setattr(mod.shutil, "move", locked)
    j = publish(c, DEP, STATIC_MAN.format(id="demo-site"), {"dist/index.html": "v2"}).json()
    monkeypatch.setattr(mod.shutil, "move", real_move)
    assert j["status"] == "rolled_back" and "file is in use" in j["message"], j
    assert (root / "tools/demo-site/dist/index.html").read_text() == "<h1>v1</h1>"
    assert c.get("/api/pending").json()  # still waiting, not lost


@pytest.mark.parametrize("change,reason", [
    ({"run": "python other.py"}, "'run' changed"),
    ({"setup": "pip install -r requirements.txt"}, "'setup' changed"),
    ({"env": {"A": "1"}}, "'env' changed"),
])
def test_sensitive_manifest_changes_go_to_review(hub, change, reason):
    mod, c, _ = hub
    man = {"id": "demo-cli", "name": "Demo", "kind": "cli", "run": "python main.py", "version": "1.0.0"}
    publish(c, ADMIN, man, {"main.py": "print('hi')\n"}, auto_approve=True)
    cfg_path = Path(mod.CONFIG_PATH)
    cfg = yaml.safe_load(cfg_path.read_text())
    cfg["approval"] = {"trusted_tools": ["demo-cli"]}
    cfg_path.write_text(yaml.safe_dump(cfg))
    j = publish(c, DEP, {**man, **change}, {"main.py": "print('hi')\n"}).json()
    assert j["status"] == "pending_approval" and any(reason in r for r in j["decision"]["reasons"]), j
    # the same tool without sensitive changes deploys, because it is trusted
    j = publish(c, DEP, man, {"main.py": "print('hello')\n"}).json()
    assert j["status"] == "deployed", j


def test_dependency_change_new_tool_gui_and_untrusted_go_to_review(hub):
    _, c, _ = hub
    man = {"id": "demo-cli", "name": "Demo", "kind": "cli", "run": "python main.py"}
    publish(c, ADMIN, man, {"main.py": "print(1)\n"}, auto_approve=True)
    j = publish(c, DEP, man, {"main.py": "print(2)\n"}).json()
    assert j["status"] == "pending_approval" and "not in approval.trusted_tools" in j["decision"]["reasons"][0]
    j = publish(c, DEP, man, {"main.py": "print(2)\n", "requirements.txt": "requests==2.0\n"}).json()
    assert any("dependency files changed: requirements.txt" in r for r in j["decision"]["reasons"])
    j = publish(c, DEP, {"id": "demo-gui", "name": "G", "kind": "gui", "run": "x.exe"}, {}).json()
    assert {"new tool", "kind 'gui' is always reviewed"} <= set(j["decision"]["reasons"])
    j = publish(c, PUB, STATIC_MAN.format(id="demo-pub"), {"dist/index.html": "x"}).json()
    assert j["status"] == "pending_approval" and "always reviewed" in j["decision"]["reasons"][0]
    pend = c.get("/api/pending").json()
    assert len(pend) == 4 and all("decision" in p for p in pend)


def test_auto_deploy_switch_off(hub):
    mod, c, _ = hub
    owner_add_static(c)
    cfg = yaml.safe_load(Path(mod.CONFIG_PATH).read_text())
    cfg["approval"] = {"auto_deploy": False}
    Path(mod.CONFIG_PATH).write_text(yaml.safe_dump(cfg))
    j = publish(c, DEP, STATIC_MAN.format(id="demo-site"), {"dist/index.html": "v2"}).json()
    assert j["status"] == "pending_approval" and j["decision"]["reasons"] == ["approval.auto_deploy is off"]


def test_owner_approval_runs_setup_and_reject_is_recorded(hub):
    _, c, root = hub
    man = {"id": "demo-cli", "name": "Demo", "kind": "cli", "run": "python main.py",
           "setup": "python -c \"open('installed.txt','w').write('ok')\""}
    pid = publish(c, DEP, man, {"main.py": "print(1)\n"}).json()["pending_id"]
    j = c.post(f"/api/pending/{pid}/approve", headers=H(ADMIN)).json()
    assert j["status"] == "deployed" and j["approved"] is True, j
    assert [s["step"] for s in j["steps"]] == ["install", "setup", "health"]
    assert (root / "tools/demo-cli/installed.txt").read_text() == "ok"
    pid = publish(c, DEP, {**man, "version": "9.0.0"}, {"main.py": "print(2)\n"}).json()["pending_id"]
    assert c.post(f"/api/pending/{pid}/reject", headers=H(ADMIN)).json()["status"] == "rejected"
    assert c.get(f"/api/submissions/{pid}").json()["status"] == "rejected"


def test_publish_token_flow_unchanged(hub):
    _, c, root = hub
    j = publish(c, PUB, STATIC_MAN.format(id="demo-pub"), {"dist/index.html": "x"}).json()
    assert j["status"] == "pending_approval" and j["ok"] is True
    j = c.post(f"/api/pending/{j['pending_id']}/approve", headers=H(ADMIN)).json()
    assert j["ok"] and j["status"] == "deployed"
    assert (root / "tools/demo-pub/dist/index.html").exists()


# ----------------------------------------------------------------------------- languages and health checks
def trust_all(mod):
    cfg = yaml.safe_load(Path(mod.CONFIG_PATH).read_text())
    cfg["approval"] = {"trusted_tools": ["*"]}
    Path(mod.CONFIG_PATH).write_text(yaml.safe_dump(cfg))


def test_python_cli_syntax_error_and_healthcheck(hub):
    mod, c, root = hub
    trust_all(mod)
    man = {"id": "demo-py", "name": "Py", "kind": "cli", "run": "python main.py", "version": "1.0.0",
           "healthcheck": "python main.py --selftest"}
    good = "import sys\nprint('ok')\nsys.exit(0)\n"
    assert publish(c, ADMIN, man, {"main.py": good}, auto_approve=True).json()["status"] == "deployed"
    j = publish(c, DEP, man, {"main.py": "def broken(:\n"}).json()
    assert j["status"] == "rolled_back" and "main.py:1" in j["steps"][1]["detail"], j
    j = publish(c, DEP, man, {"main.py": "import sys\nsys.exit(3)\n"}).json()
    assert j["status"] == "rolled_back" and "[exit code 3]" in j["steps"][1]["detail"], j
    assert (root / "tools/demo-py/main.py").read_text() == good
    j = publish(c, DEP, man, {"main.py": good.replace("ok", "ok2")}).json()
    assert j["status"] == "deployed" and j["version"] == "1.0.1"
    run = c.post("/api/tools/demo-py/run", json={}, headers=H(DEP)).json()
    for _ in range(50):
        r = c.get(f"/api/runs/{run['id']}").json()
        if r["status"] != "running":
            break
        time.sleep(0.1)
    assert r["status"] == "done" and "ok2" in r["log"]


WEB_APP = textwrap.dedent("""
    import http.server, os
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path != '/boom' else 500); self.end_headers(); self.wfile.write(b'hi')
        def log_message(self, *a): pass
    http.server.ThreadingHTTPServer(('0.0.0.0', int(os.environ['PORT'])), H).serve_forever()
""")


def test_python_web_tool_health_and_rollback(hub):
    mod, c, root = hub
    trust_all(mod)
    man = {"id": "demo-web", "name": "Web", "kind": "web", "run": "python app.py", "health_path": "/",
           "healthcheck_timeout": 20, "version": "1.0.0"}
    j = publish(c, ADMIN, man, {"app.py": WEB_APP}, auto_approve=True).json()
    assert j["status"] == "deployed", j
    assert not [r for r in mod.RUNS_MEM.values() if r["status"] == "running"]  # health run was stopped
    j = publish(c, DEP, man, {"app.py": "import sys\nsys.exit(1)\n"}).json()
    assert j["status"] == "rolled_back" and "exited during start-up" in j["steps"][1]["detail"], j
    j = publish(c, DEP, man, {"app.py": WEB_APP + "\n# v2\n"}).json()
    assert j["status"] == "deployed"
    assert c.get("/api/tools/demo-web/health", headers=H(DEP)).json()["ok"] is True
    for r in list(mod.RUNS_MEM):
        mod.stop_run(r)


def test_node_tool_syntax_check(hub):
    mod, c, root = hub
    trust_all(mod)
    man = {"id": "demo-node", "name": "Node", "kind": "cli", "run": "node index.mjs", "version": "1.0.0"}
    assert publish(c, ADMIN, man, {"index.mjs": "console.log('ok')\n"}, auto_approve=True).json()["status"] == "deployed"
    j = publish(c, DEP, man, {"index.mjs": "console.log('ok'\n"}).json()
    assert j["status"] == "rolled_back" and "index.mjs" in j["steps"][1]["detail"], j
    assert (root / "tools/demo-node/index.mjs").read_text() == "console.log('ok')\n"


@pytest.mark.skipif(not shutil.which("cargo"), reason="cargo not installed")
def test_rust_tool_build_and_rollback(hub):
    mod, c, root = hub
    trust_all(mod)
    exe = "target/release/demo_rs" + (".exe" if os.name == "nt" else "")
    man = {"id": "demo-rs", "name": "Rust", "kind": "cli", "run": exe, "build": "cargo build --release --offline",
           "healthcheck": exe, "version": "0.1.0", "language": "rust"}
    cargo = '[package]\nname = "demo_rs"\nversion = "0.1.0"\nedition = "2021"\n'
    files = {"Cargo.toml": cargo, "src/main.rs": 'fn main() { println!("v1"); }\n'}
    j = publish(c, ADMIN, man, files, auto_approve=True).json()
    assert j["status"] == "deployed", j
    j = publish(c, DEP, man, {**files, "src/main.rs": "fn main() { let x: u8 = \"no\"; }\n"}).json()
    assert j["status"] == "rolled_back", j
    assert [s["step"] for s in j["steps"]] == ["install", "build", "rebuild previous", "rollback"]
    out = subprocess.run([str(root / "tools/demo-rs" / exe)], capture_output=True, text=True).stdout
    assert out.strip() == "v1"
    j = publish(c, DEP, man, {**files, "src/main.rs": 'fn main() { println!("v2"); }\n'}).json()
    assert j["status"] == "deployed" and (root / "tools/demo-rs/target").is_dir()
    assert subprocess.run([str(root / "tools/demo-rs" / exe)], capture_output=True, text=True).stdout.strip() == "v2"


def test_rollback_endpoint_and_patch_mode(hub):
    mod, c, root = hub
    owner_add_static(c)
    publish(c, DEP, STATIC_MAN.format(id="demo-site"), {"dist/index.html": "<h1>v2</h1>", "dist/a.js": "1"})
    j = publish(c, DEP, None, {"dist/b.js": "2"}, mode="patch", tool_id="demo-site", delete_files=["dist/a.js"]).json()
    assert j["status"] == "deployed" and j["version"] == "1.0.2", j
    assert j["changes"] == {"added": ["dist/b.js"], "removed": ["dist/a.js"], "changed": ["tool.yaml"]}
    j = c.post("/api/tools/demo-site/rollback", json={"reason": "test"}, headers=H(DEP)).json()
    assert j["ok"] and j["action"] == "rollback" and j["version"] == "1.0.1"
    assert (root / "tools/demo-site/dist/a.js").exists() and not (root / "tools/demo-site/dist/b.js").exists()
    vs = c.get("/api/tools/demo-site/versions").json()
    j = c.post("/api/tools/demo-site/rollback", json={"version": vs[-1]}, headers=H(DEP)).json()
    assert j["version"] == "1.0.0" and (root / "tools/demo-site/dist/index.html").read_text() == "<h1>v1</h1>"
    # owner restore still works and is recorded
    vs = c.get("/api/tools/demo-site/versions").json()
    assert c.post("/api/tools/demo-site/restore", json={"version": vs[0]}, headers=H(ADMIN)).json()["ok"]


def test_require_token_false_warns(tmp_path):
    root = make_root(tmp_path, {"require_token": False})
    mod = load_hub(root)
    from fastapi.testclient import TestClient
    st = TestClient(mod.app).get("/api/status").json()
    assert st["require_token"] is False and st["warnings"]


# ----------------------------------------------------------------------------- public site sync
LIVE_REGISTRY = REPO / "site_upload" / "tools" / "registry.json"


@pytest.fixture()
def ftp_server(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("openssl is needed to make a test certificate")
    pytest.importorskip("pyftpdlib")
    pytest.importorskip("OpenSSL")
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import TLS_FTPHandler
    from pyftpdlib.servers import FTPServer
    home = tmp_path / "ftp"
    (home / "public_html" / "tools").mkdir(parents=True)
    (home / "public_html" / "index.html").write_text("main site")
    shutil.copy(LIVE_REGISTRY, home / "public_html" / "tools" / "registry.json")
    (home / "public_html" / "tools" / "index.html").write_text("tools page")
    cert = tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
                    "-keyout", str(cert), "-out", str(cert), "-days", "1"], check=True, capture_output=True)
    auth = DummyAuthorizer()
    auth.add_user("tester", "ftp-test-password", str(home), perm="elradfmwMT")
    handler = type("H", (TLS_FTPHandler,), {"certfile": str(cert), "authorizer": auth, "tls_data_required": True})
    server = FTPServer(("127.0.0.1", 0), handler)
    port = server.socket.getsockname()[1]
    t = threading.Thread(target=server.serve_forever, kwargs={"timeout": 0.2}, daemon=True)
    t.start()
    yield home, port
    server.close_all()


def snapshot(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_sync_public_tools_keeps_existing_and_stays_in_tools(hub, ftp_server, monkeypatch):
    mod, c, root = hub
    home, port = ftp_server
    site = yaml.safe_load((root / "site.yaml").read_text())
    site["ftp"] = {"host": "127.0.0.1", "port": port, "user": "tester", "remote_dir": "public_html/tools"}
    (root / "site.yaml").write_text(yaml.safe_dump(site))
    before_live = json.loads(LIVE_REGISTRY.read_text())
    outside_before = {k: v for k, v in snapshot(home).items() if not k.startswith("public_html/tools/")}
    # one public static tool, one public web tool, one tool without the flag, one hidden public tool
    publish(c, ADMIN, STATIC_MAN.format(id="demo-public") + "public: true\ndescription: Public demo\n",
            {"dist/index.html": '<script src="/assets/x.js"></script>', "dist/assets/x.js": "1"}, auto_approve=True)
    publish(c, ADMIN, {"id": "demo-webpub", "name": "W", "kind": "web", "run": "python app.py", "public": True},
            {"app.py": WEB_APP}, auto_approve=True)
    publish(c, ADMIN, STATIC_MAN.format(id="demo-private"), {"dist/index.html": "x"}, auto_approve=True)
    publish(c, ADMIN, STATIC_MAN.format(id="sheet-calc") + "public: true\n", {"dist/index.html": "x"}, auto_approve=True)
    for r in list(mod.RUNS_MEM):
        mod.stop_run(r)

    monkeypatch.delenv("TOOLHUB_FTP_PASSWORD", raising=False)
    j = c.post("/api/sync", json={}, headers=H(DEP)).json()
    assert j["status"] == "failed" and "TOOLHUB_FTP_PASSWORD" in j["error"]
    monkeypatch.setenv("TOOLHUB_FTP_PASSWORD", "ftp-test-password")

    j = c.post("/api/sync", json={"dry_run": True}, headers=H(DEP)).json()
    assert j["status"] == "ok" and j["added"] == ["demo-public", "demo-webpub"] and j["kept"] == 17, j
    assert json.loads((home / "public_html/tools/registry.json").read_text()) == before_live  # dry run: untouched

    j = c.post("/api/sync", json={}, headers=H(DEP)).json()
    assert j["status"] == "ok" and j["registry_tools"] == 19, j
    live = json.loads((home / "public_html/tools/registry.json").read_text())
    assert live["tools"][:17] == before_live["tools"]  # the 17 existing tools, unchanged and in order
    new = {t["id"]: t for t in live["tools"][17:]}
    assert new["demo-public"]["href"] == "t/demo-public/" and new["demo-webpub"]["href"] == "https://demo-webpub.taftaras.com/"
    page = (home / "public_html/tools/t/demo-public/index.html").read_text()
    assert '"/tools/t/demo-public/assets/x.js"' in page
    assert (home / "public_html/tools/index.html").read_text() == "tools page"  # existing page kept
    outside_after = {k: v for k, v in snapshot(home).items() if not k.startswith("public_html/tools/")}
    assert outside_after == outside_before

    # second sync: nothing changed, nothing uploaded
    j = c.post("/api/sync", json={}, headers=H(DEP)).json()
    assert j["uploaded_files"] == 0 and j["added"] == [] and j["updated"] == [], j

    # an update to a public tool syncs it again; public: false takes it off the list
    j = publish(c, DEP, STATIC_MAN.format(id="demo-public") + "public: true\ndescription: Changed\n",
                {"dist/index.html": "v2"}).json()
    assert j["status"] == "deployed"
    j = c.post("/api/sync", json={}, headers=H(DEP)).json()
    assert j["updated"] == ["demo-public"]
    assert (home / "public_html/tools/t/demo-public/index.html").read_text() == "v2"
    publish(c, ADMIN, STATIC_MAN.format(id="demo-public") + "public: false\n", {"dist/index.html": "v2"}, auto_approve=True)
    j = c.post("/api/sync", json={}, headers=H(DEP)).json()
    assert j["removed"] == ["demo-public"]
    live = json.loads((home / "public_html/tools/registry.json").read_text())
    assert live["tools"][:17] == before_live["tools"] and len(live["tools"]) == 18

    # a tools folder without a registry (wrong path) is refused
    site["ftp"]["remote_dir"] = "public_html/other/tools"
    (root / "site.yaml").write_text(yaml.safe_dump(site))
    j = c.post("/api/sync", json={}, headers=H(DEP)).json()
    assert j["status"] == "failed" and "No registry.json" in j["error"]
    assert not (home / "public_html/other").exists()

    # a remote_dir that is not the tools folder is refused
    site["ftp"]["remote_dir"] = "public_html"
    (root / "site.yaml").write_text(yaml.safe_dump(site))
    j = c.post("/api/sync", json={}, headers=H(DEP)).json()
    assert j["status"] == "failed" and "named 'tools'" in j["error"]


def test_auto_sync_after_deploy(hub, ftp_server, monkeypatch):
    mod, c, root = hub
    home, port = ftp_server
    site = yaml.safe_load((root / "site.yaml").read_text())
    site["ftp"] = {"host": "127.0.0.1", "port": port, "user": "tester", "remote_dir": "public_html/tools"}
    (root / "site.yaml").write_text(yaml.safe_dump(site))
    cfg = yaml.safe_load(Path(mod.CONFIG_PATH).read_text())
    cfg["site_sync"] = {"auto": True}
    Path(mod.CONFIG_PATH).write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv("TOOLHUB_FTP_PASSWORD", "ftp-test-password")
    publish(c, ADMIN, STATIC_MAN.format(id="demo-auto") + "public: true\n", {"dist/index.html": "a"}, auto_approve=True)
    for _ in range(100):
        if (home / "public_html/tools/t/demo-auto/index.html").exists() and mod.SYNC_STATE.get("status") == "ok":
            break
        time.sleep(0.1)
    live = json.loads((home / "public_html/tools/registry.json").read_text())
    assert mod.SYNC_STATE.get("status") == "ok", mod.SYNC_STATE
    assert live["tools"][-1]["id"] == "demo-auto" and len(live["tools"]) == 18


# ----------------------------------------------------------------------------- MCP over HTTP (as ChatGPT uses it)
def wait_port(port: int, timeout: float = 20) -> None:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise TimeoutError(port)


def test_remote_mcp_end_to_end(tmp_path):
    import asyncio
    root = make_root(tmp_path, {"mcp_secret": "test-secret-path"})
    hub_port = yaml.safe_load((root / "config.yaml").read_text())["port"]
    mcp_port = free_port()
    env = {**os.environ, "PATH": str(PY.parent) + os.pathsep + os.environ["PATH"]}
    hub_p = subprocess.Popen([str(PY), "hub/server.py"], cwd=root, env=env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    mcp_p = subprocess.Popen([str(PY), "mcp/toolhub_mcp.py", "--as", "chatgpt-deploy", "--http", "--port",
                              str(mcp_port)], cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        wait_port(hub_port)
        wait_port(mcp_port)
        import httpx
        assert httpx.get(f"http://127.0.0.1:{mcp_port}/test-secret-path/health").json()["ok"]
        assert httpx.post(f"http://127.0.0.1:{mcp_port}/wrong/mcp", json={}).status_code == 404
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async def go():
            url = f"http://127.0.0.1:{mcp_port}/test-secret-path/mcp"
            async with streamablehttp_client(url) as (r, w, _), ClientSession(r, w) as s:
                await s.initialize()
                names = {t.name: t for t in (await s.list_tools()).tools}
                st = json.loads((await s.call_tool("get_status", {})).content[0].text)
                pub = json.loads((await s.call_tool("publish_tool", {
                    "manifest_yaml": STATIC_MAN.format(id="demo-mcp"), "files": {"dist/index.html": "v1"},
                    "note": "first"})).content[0].text)
                return names, st, pub
        names, st, pub = asyncio.run(go())
        assert {"publish_tool", "rollback_tool", "get_status", "list_deployments", "sync_public_site",
                "get_submission", "check_tool_health"} <= set(names)
        assert names["get_status"].annotations.readOnlyHint is True
        assert st["you"] == {"role": "deployer", "name": "chatgpt-deploy",
                             "scopes": ["deploy", "publish", "read", "rollback", "run", "sync"], "tools": ["*"]}
        assert pub["status"] == "pending_approval" and "new tool" in pub["decision"]["reasons"]
        # the owner approves, then ChatGPT's update goes live by itself
        import httpx
        hub = f"http://127.0.0.1:{hub_port}"
        assert httpx.post(f"{hub}/api/pending/{pub['pending_id']}/approve", headers=H(ADMIN), timeout=60).json()["ok"]

        async def update():
            url = f"http://127.0.0.1:{mcp_port}/test-secret-path/mcp"
            async with streamablehttp_client(url) as (r, w, _), ClientSession(r, w) as s:
                await s.initialize()
                up = json.loads((await s.call_tool("publish_tool", {
                    "manifest_yaml": STATIC_MAN.format(id="demo-mcp"), "files": {"dist/index.html": "v2"},
                    "note": "second"})).content[0].text)
                rb = json.loads((await s.call_tool("rollback_tool", {"tool_id": "demo-mcp", "reason": "t"})).content[0].text)
                return up, rb
        up, rb = asyncio.run(update())
        assert up["status"] == "deployed" and up["version"] == "1.0.1"
        assert rb["status"] == "deployed" and rb["version"] == "1.0.0"
        assert httpx.get(f"{hub}/t/demo-mcp/").text == "v1"
    finally:
        for p in (mcp_p, hub_p):
            p.terminate()
            p.wait(10)


def test_remote_mcp_refuses_open_hub(tmp_path):
    root = make_root(tmp_path, {"require_token": False, "mcp_secret": "x"})
    r = subprocess.run([str(PY), "mcp/toolhub_mcp.py", "--as", "chatgpt-deploy", "--http"], cwd=root,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "require_token" in (r.stdout + r.stderr)


# ----------------------------------------------------------------------------- existing tools are preserved
def test_existing_tools_still_load_and_export_identically(tmp_path):
    """The real tools/ folder: every manifest reads the same as before, and the public build is unchanged."""
    root = make_root(tmp_path)
    shutil.rmtree(root / "tools")
    shutil.copytree(REPO / "tools", root / "tools")
    mod = load_hub(root)
    from fastapi.testclient import TestClient
    tools = TestClient(mod.app).get("/api/tools").json()
    assert len(tools) == len([p for p in (REPO / "tools").iterdir() if p.is_dir()])
    assert all(not t["errors"] for t in tools), [t for t in tools if t["errors"]]
    # build with the original exporter (git HEAD) and the new one; the registries must match
    old = subprocess.run(["git", "show", "main:export_site.py"], cwd=REPO, capture_output=True, text=True)
    if old.returncode != 0:
        pytest.skip("main branch not available")
    (root / "export_site_old.py").write_text(old.stdout.replace('OUT = ROOT / "site_build"', 'OUT = ROOT / "site_build_old"'))
    for script in ("export_site_old.py", "export_site.py"):
        subprocess.run([str(PY), script], cwd=root, check=True, capture_output=True)
    a = json.loads((root / "site_build_old/registry.json").read_text())
    b = json.loads((root / "site_build/registry.json").read_text())
    assert a["tools"] == b["tools"] and len(b["tools"]) >= 17
    assert snapshot(root / "site_build_old") .keys() == snapshot(root / "site_build").keys()
