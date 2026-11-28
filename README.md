# Manual Ops

**English** | [简体中文](README.zh-CN.md)

An Agent Skill and CLI toolset that helps coding agents explore complex web applications, capture accurate screenshots, track progress on disk, and build editable Word (`.docx`) user manuals you can actually ship.

[![CI](https://github.com/OWNER/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## Why I built this

Writing a user manual for a multi-module web application with an AI browser agent sounds simple until you try it on a real system with dozens of screens, tabs, filters, and modals. Prompts alone break down in predictable ways:

- After 30 turns, the agent forgets which tabs or modals it already checked and skips entire modules while still reporting "100% done."
- In a read-only environment, one stray click on a Save, Submit, or Delete button can mutate live or UAT data.
- Screenshots end up with a giant red box around the whole page, seven overlapping boxes on one screen, or boxes shifted off the target field because HiDPI scaling did not match DOM coordinates.
- Patching a `.docx` file directly over and over ruins styles, tables, and image sizes, and nobody checks whether pages actually render cleanly before calling the manual finished.
- Existing PRDs help explain hidden tabs and business rules, yet dumping whole PRDs into the prompt blows up context and tempts the agent to copy stale PRD specs instead of checking the live UI.

`manual-ops` moves those failure points out of prompts and into local files, JSON Schemas, SQLite state, and deterministic CLI checks.

## What it gives you

### 1. Autonomous UI exploration and same-session field-level screenshots
Built on top of vendored [app-docs](vendor/skills/app-docs/SKILL.md) (MIT License, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)), the workflow guides the agent through routes, filters, tabs, modals, and form states. `capture live` takes viewport screenshots (`scale="css"`) and measures Playwright `bounding_box()` coordinates in the same session after verifying geometry stability across three samples. `image annotate` then draws field-level callouts capped at 2 red boxes per image (at most 60% area for one box, 70% combined) without touching the original `raw_image` SHA256. Redaction and cropping stay optional so you do not waste time masking synthetic or non-sensitive screens.

### 2. File-backed progress management and honest coverage
All target-system state lives in an external workspace outside this repo. A single-writer SQLite database (`state.sqlite`) is the authority, and every write atomically exports human-readable views (`progress-summary.md` and `pages-snapshot.json`). Coverage denominators include every declared module and `expected_page_states` from the active `scope` contract. If a declared module has zero registered operations, `system_completion_pct` stays `null` instead of inflating to 100%. Interrupted sessions recover in five deterministic steps without re-running ambiguous writes.

### 3. Optional per-module PRD import (on-demand context)
No real business PRDs are stored in this repository. When a module has a PRD (`.md`, `.txt`, or `.docx`), you can import it into the external workspace with `prd import`. The agent checks headings first (`prd list`) and reads bounded excerpts by section or keyword (`prd read --max-chars ...`). Modules without a PRD fall back to autonomous UI exploration. Imported PRDs are tagged `evidence_role: "external_doc"` and `untrusted_reference_data: true`: they never grant write permissions and never override live UI behavior.

### 4. 7-event lifecycle hooks for Codex and Claude Code
Long manual-writing sessions drift when reminders only live in `SKILL.md`. `manual-ops` ships a stdlib-only entrypoint (`scripts/hook_entry.py`), a shared template (`hooks/hooks.json`), and an installer (`manual_ops.py install-hooks --host codex|claude`) that writes absolute-path hooks and merges cleanly with your existing config:

| Event | What it does |
| :--- | :--- |
| `SessionStart` | Injects read-only rules and the latest workspace progress summary (`additionalContext` JSON). |
| `UserPromptSubmit` | Reminds the agent of active workspace progress and read-only defaults. |
| `PreToolUse` | Blocks `manual_ops.py capture ... --click` commands if no valid active `scope` exists (`permissionDecision: deny`). |
| `PostToolUse` | After file edits or CLI runs, reminds the agent to persist evidence, run `validate`, and rebuild the section DOCX. |
| `PreCompact` | Refreshes readable views and passes progress summary into post-compaction context. |
| `Stop` | Blocks session exit (`decision: block`) when `pending` or `in_progress` operations remain (respects `stop_hook_active` to avoid loops). |
| `SessionEnd` | Refreshes readable progress views before exit. |

Because `hook_entry.py` and `ops/hooks.py` use only the Python standard library, hooks keep running even if the host invokes a minimal Python environment outside your `.venv`.

### 5. Three-layer read-only guard (and its real boundary)
Automatic browser clicks are rejected before browser launch if no active `scope` is registered. Under a `read_only` scope, `capture live` checks three layers:
1. Cross-checks the registered `operation_id` in SQLite so callers cannot downgrade a write operation with `--action-category query`.
2. Inspects each target DOM element before clicking and blocks submit or write-intent controls.
3. Blocks Service Workers (`service_workers="block"`) and aborts `POST`, `PUT`, `PATCH`, and `DELETE` requests at the browser context level.

Practical boundary: these guards block standard mutating HTTP requests and obvious write controls, but they cannot guarantee safety against a web app that mutates server state via `GET` requests or WebSockets. Always pair them with a read-only test account when documenting sensitive environments.

### 6. Section-based incremental Word builds, layout QA, and safe export
Whenever a feature is finished, you update its Markdown file (using a constrained subset with `<!-- claim:CLM-xxxxxx evidence:EV-xxxxxx type:... -->` anchors) and run `doc build` to rebuild the entire section `.docx` cleanly from scratch, checking every claim reference and image SHA256. Releases are staged into immutable `releases/REL-.../` directories. Without a layout renderer (LibreOffice plus `pdftoppm` or PyMuPDF), QA stays in `pending_render` and promotion is blocked. Once QA passes, `release promote` switches `current.json` atomically with `os.replace()`. `release export` stages into a sibling temp directory first, scans text files, `.docx` XML, image metadata, and `.pdf` text (when PyMuPDF is installed), and lists screenshots or unparsed PDFs under `manual_review_required` so binary visual content still gets human review. It never deletes an existing user directory on failure.

## Architecture

```mermaid
flowchart LR
    S["Scope Contract<br/>(modules & expected states)"] --> L["Operation Loop<br/>(SQLite + 7 Hooks)"]
    P["Optional Module PRD<br/>(prd import/list/read)<br/>external_doc only"] -. on-demand clues .-> L
    A["Vendored app-docs<br/>(UI Exploration Baseline)"] --> L
    L --> C["Same-Session Capture<br/>(scale='css' + Read-Only Guard)"]
    C --> I["Field-Level Red Box<br/>(<=2 boxes, raw SHA256 locked)"]
    I --> D["Constrained Markdown<br/>--> Section DOCX Rebuild"]
    D --> R["Immutable Release<br/>(releases/REL-.../)"]
    R --> Q{"Layout QA Gate<br/>(Renderer Ready?)"}
    Q -- No --> Cand["Stay candidate<br/>(pending_render)"]
    Q -- Yes & Passed --> Cur["Atomic current.json Switch<br/>& Temp-Staged Export"]
```

## Sample output

[`examples/demo/sample_output/`](examples/demo/sample_output/) contains a synthetic deliverable generated from the bundled demo app `examples/demo/app.py` (Meridian Risk Desk):

- Annotated screenshot with two field-level red boxes and no full-page framing:
  ![Synthetic Counterparty Review Queue](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- Section Markdown source with claim anchor: [`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- Rebuilt editable Word file: [`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- Candidate release and `pending_render` QA manifests: [`release.json`](examples/demo/sample_output/release.json), [`qa.json`](examples/demo/sample_output/qa.json)

## Quickstart

### 1. Install and check capabilities

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Optional: live browser capture (Playwright + Chromium) and PDF text scan
pip install -e ".[browser,pdf]"
playwright install chromium

# Check available capabilities and vendored skills
manual-ops doctor --json
```

### 2. Initialize an external workspace and register a scope

Keep all target-system state, screenshots, optional PRDs, and releases outside this repository:

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-ws
manual-ops init "$MANUAL_OPS_WORKSPACE"

cat > "$MANUAL_OPS_WORKSPACE/scope.json" <<'EOF'
{
  "contract_version": "1.0.0",
  "scope_id": "SCP-0001",
  "scope_version": 1,
  "project_name": "Meridian Risk Desk Manual",
  "target_system_alias": "meridian-demo",
  "access_mode": "read_only",
  "role_alias": "risk_viewer",
  "authorization_ref": "DEMO-001",
  "navigation_discovery": "complete",
  "allowed_actions": ["query", "detail", "navigation"],
  "forbidden_actions": ["create", "update", "delete", "import_export", "approval"],
  "modules": [
    {
      "module_id": "MOD-RISK",
      "title": "Risk Management",
      "entry_routes": ["/"],
      "expected_page_states": ["list"]
    }
  ],
  "created_at": "2026-11-27T10:00:00Z",
  "updated_at": "2026-11-27T10:00:00Z"
}
EOF

manual-ops scope register --workspace "$MANUAL_OPS_WORKSPACE" "$MANUAL_OPS_WORKSPACE/scope.json"
```

### 3. Install lifecycle hooks (Codex or Claude Code)

```bash
# Preview the merged hook config first, then write it
manual-ops install-hooks --host codex --scope project --project-dir "$MANUAL_OPS_WORKSPACE" --dry-run
manual-ops install-hooks --host codex --scope project --project-dir "$MANUAL_OPS_WORKSPACE"

# For Claude Code
manual-ops install-hooks --host claude --scope project --project-dir "$MANUAL_OPS_WORKSPACE"
```

### 4. Import a module PRD (optional)

```bash
manual-ops prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

manual-ops prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
manual-ops prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

### 5. Run the demo app, build DOCX, record QA, promote, and export

```bash
# Start the local dual-path demo app in another terminal
python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only

# Rebuild the section DOCX from Markdown sources
manual-ops doc build \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --section-title "Risk Management" \
  --md "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" \
  --output-docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx" \
  --out-json "$MANUAL_OPS_WORKSPACE/manuals/build.json"

# Stage an immutable candidate release
manual-ops release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# Render pages for visual QA (exits 13 if LibreOffice/pdftoppm is missing)
manual-ops qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered"

# Record QA verdict (use --engine none --verdict pending_render if no renderer is installed;
# use --engine libreoffice --verdict passed --pages-json <pages.json> after checking rendered PNGs)
manual-ops qa record \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --artifact "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --engine none \
  --verdict pending_render

# Once a passed QA record is recorded, promote and export to a new directory
manual-ops release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001
manual-ops release export --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001 --export-dir /tmp/public-bundle
```

## CLI command groups and exit codes

All 15 command groups are declared in [`contracts/cli.yaml`](contracts/cli.yaml) and validated against Draft 2020-12 JSON Schemas in [`contracts/`](contracts/):

- Diagnostics and hooks: `doctor`, `validate`, `sanitize-check`, `hook`, `install-hooks`
- Workspace state and policy: `init`, `scope`, `state`, `policy`
- Browser capture and red-box annotation: `capture`, `image`
- Optional PRD reference index: `prd`
- Document build, QA, and release: `doc`, `qa`, `release`

Exit codes: `0` (OK), `2` (invalid arguments), `10` (contract error), `11` (policy blocked), `12` (integrity or capture error), `13` (optional capability missing), `14` (sanitization violation).

## Tests and hygiene

```bash
# Standard library unittest suite (skips live Playwright tests if browser extra is not installed)
python3 -m unittest discover -s tests -v

# Full suite including live Chromium HiDPI capture against examples/demo/app.py
python3 -m pytest tests -v

# Build check (same as CI)
python3 -m pip wheel . --no-deps -w dist

# Scan repository for private IPs, local paths, credentials, and sensitive filenames
python3 scripts/manual_ops.py sanitize-check .
```

## License

MIT License. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
