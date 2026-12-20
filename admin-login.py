"""Opens the ToolHub dashboard on this computer already signed in as the owner.
Reads admin_token from config.yaml next to this file, so you never have to copy or paste it."""
import webbrowser
from pathlib import Path
import yaml

cfg = yaml.safe_load((Path(__file__).resolve().parent / "config.yaml").read_text(encoding="utf-8")) or {}
token, port = str(cfg.get("admin_token", "")).strip(), cfg.get("port", 8800)
if not token:
    raise SystemExit("No admin_token in config.yaml - start the hub once first (start-hub.bat).")
webbrowser.open(f"http://localhost:{port}/#token={token}")
print("Opened the dashboard signed in. You can close this window.")
