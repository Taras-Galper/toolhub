# ToolHub publishing spec

You are packaging a tool for **ToolHub**, the owner's personal launcher that runs tools on their local
network. Tools can be in any language. Follow these rules exactly so the tool drops in cleanly.

## 1. Folder layout

A tool is one folder. Its name equals the manifest `id`.

```
<id>/
  tool.yaml          required - the manifest
  <your code>        any language, any structure
  README.md          optional - short usage notes
```

Do not include `node_modules/`, `.venv/`, `target/`, `__pycache__/` or build output; the owner runs the
`setup` command once to install dependencies.

## 2. tool.yaml

```yaml
id: dxf-bracket            # lowercase, digits, dashes; 2-49 chars; unique
name: DXF Bracket Generator
description: Makes an L-bracket DXF from width, height and hole size.
version: 1.0.0
language: python           # informational: python, rust, node, csharp, go, ...
kind: cli                  # cli | web | gui | static | link  (see section 3)
tags: [sheet-metal, dxf]
setup: pip install -r requirements.txt   # optional, run once by the owner
run: python main.py        # command, run with the tool folder as working directory
args: "--width {width} --height {height} --out {out}"   # optional, see section 4
inputs:                    # optional; the dashboard builds a form from these
  - { name: width,  type: number, unit: mm, required: true, default: 100 }
  - { name: height, type: number, unit: mm, default: 50 }
  - { name: material, type: select, options: [steel, aluminium, stainless], default: steel }
  - { name: mirror, type: bool, label: Mirror part }
  - { name: sketch, type: file, accept: [.png, .jpg, .pdf], help: Customer sketch }
  - { name: notes, type: text }
env:                       # optional extra environment variables
  SOME_SETTING: "1"
port: 5173                 # web tools only, optional (otherwise the hub assigns one)
cwd: .                     # optional working folder, relative to the tool (owner-added tools may point at a project elsewhere)
build: cargo build --release  # optional, runs on every deploy before the health check (compiled tools)
healthcheck: python main.py --selftest   # optional, must exit 0 within healthcheck_timeout seconds
healthcheck_timeout: 60    # optional, default 60
health_path: /             # web tools only, optional: GET this path must answer below 500
public: true               # optional: also list the tool on the public tools page (see section 9)
```

Input types: `string`, `text` (multi-line), `number`, `integer`, `bool`, `select` (needs `options`),
`file`. Optional keys on any input: `label`, `unit`, `default`, `required`, `help`, `accept` (file only).

## 3. Kinds

- **cli** - runs, prints progress to stdout/stderr, writes result files, exits. Exit code 0 = success.
  The owner can run it from any device on the LAN; output files become download buttons.
- **web** - a long-running server with its own UI. It **must listen on `0.0.0.0` at the port in the
  `PORT` environment variable** (or the fixed `port` from the manifest). The dashboard links to it.
- **gui** - a desktop program that opens a window on the host computer. Use only when unavoidable.
- **static** - a web page that runs entirely in the browser (HTML/JS/CSS, WASM). No `run` or `setup`
  needed at runtime. Set `dist:` to the folder holding `index.html` (default `.`); build it before
  publishing and include the built files. Use relative paths only. Static tools are copied to the public
  website, so they must not contain secrets. Prefer this kind whenever a tool can run in the browser.
  Add `private: true` to keep it off the public site; it is then served only through ToolHub, behind the login.
- **link** - a tool hosted somewhere else. Set `url:` (https). Nothing else is needed.

Optional `icon:` - a square .png/.svg/.webp inside the tool folder, shown on the dashboards.

## 4. How inputs reach the program

- Without `args`: every input is passed as `--<name> <value>`. A `bool` becomes a bare `--<name>` flag
  when true. Empty optional inputs are left out.
- With `args`: a template; `{name}` is replaced by the value. A token whose placeholders are all empty is
  dropped together with the flag before it. `{out}` is the output folder.
- `file` inputs arrive as an absolute path to the uploaded file.

Parse arguments properly (argparse, clap, commander, System.CommandLine, ...). Accept numbers as strings.

## 5. Outputs

Write every result file into the folder given by the environment variable **`TOOLHUB_OUT`** (also
available as `{out}` in `args`). Never write results into the tool folder. Print a clear final line,
e.g. `Saved bracket_100x50.dxf`. Make the tool also work outside ToolHub: default to `./out` when
`TOOLHUB_OUT` is not set.

## 6. Rules

- No network calls unless the tool's purpose needs them; no telemetry.
- Never read or write outside the tool folder, `TOOLHUB_OUT`, `TOOLHUB_IN` and paths given as inputs.
- Must run on Windows (the host is Windows 11). Use paths via the language's path library; no bash-only
  commands in `run` or `setup`. Prefer `python` over `python3` in commands.
- Keep dependencies few and pinned (`requirements.txt`, `package.json`, `Cargo.toml`).
- For compiled languages, `setup` builds (`cargo build --release`) and `run` points at the binary
  (`target/release/<name>.exe`), or `run: cargo run --release --`.

## 7. Updating an existing tool

Keep the same `id`. Read the current files first (`get_tool` with contents). Send all files with mode
`full`, or only changed files with mode `patch` (plus `delete_files` for removals). Explain the change in
`note`. Bump `version` yourself for a bigger change; if you leave it unchanged, the hub bumps the patch
number (1.2.3 -> 1.2.4).

## 8. After publishing: deploys, health checks and rollback

`publish_tool` answers with a `status`:

- **deployed** - the change is live. The hub backed up the old version, installed the new one, ran
  `build` (if set) and a health check.
- **rolled_back** - the health check failed, so the hub put the previous version back. Read `steps` for the
  log, fix the problem and publish again.
- **pending_approval** - the owner reviews it first. `decision.reasons` says why. Follow it with
  `get_submission`. New tools, `gui` tools and changes to `kind`, `setup`, `build`, `run`, `healthcheck`,
  `env`, `cwd` or to dependency files (requirements.txt, package.json, Cargo.toml, lock files, ...) always
  wait for the owner. When the owner approves a new tool or a dependency change, the hub runs `setup` for you.

Health checks per kind: `static` needs `<dist>/index.html`; `cli`/`gui`: every `.py` file must compile, a
`node <file>` entry must pass `node --check`, a `run` path inside the tool (such as
`target/release/x.exe`) must exist, and `healthcheck` must exit 0; `web`: the tool must start and open its
port within `healthcheck_timeout` (and answer `health_path`). GUI tools are never launched.

After a deploy, test the tool with `run_tool`. If something is wrong, `rollback_tool` puts the previous
version back (it backs up the current one first). `list_versions` lists the backups.

## 9. The public tools page

Tools with `public: true` are synced to the owner's public tools page: static tools are copied there,
web tools link to `https://<id>.<web_domain>/`, other kinds link to ToolHub. `public: false` takes a tool off
the page. Never put secrets in a public tool. Only `id, name, description, kind, tags, language, version` and
the icon are published, never `run`, `setup`, `env` or `inputs`.
