<div align="center">

# Manual Ops

### Verifiable Word (`.docx`) user manual workflow and CLI for complex web apps

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Agent Skill](https://img.shields.io/badge/Agent-Skill-0ea5e9.svg)](SKILL.md)
[![Hooks: Codex & Claude Code](https://img.shields.io/badge/Hooks-Codex%20%26%20Claude%20Code-7c3aed.svg)](hooks/hooks.json)
[![LLM Agnostic](https://img.shields.io/badge/LLM-Agnostic-6366f1.svg)](#working-with-different-ai-tools)
[![Open Source](https://img.shields.io/badge/Open%20Source-MIT-16a34a.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![CI](https://github.com/littlericeee/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

<br>

An Agent Skill and CLI toolset for exploring multi-module web applications, tracking progress on disk, capturing field-level red-box screenshots, and building editable Word manuals.

**16 CLI groups · 3 Word template modes · 7 cross-host hooks · 3-layer read-only guard**

[简体中文](README.md) · [Why I built this](#why-i-built-this) · [Core capabilities](#core-capabilities) · [End-to-end walkthrough](#end-to-end-walkthrough-empty-workspace-to-word) · [Install](#install-and-capability-check) · [Hooks](#4-7-event-lifecycle-hooks-for-codex-and-claude-code) · [Sample output](#sample-output) · [Contributing](CONTRIBUTING.md)

</div>

## Why I built this

Whether you are documenting a SaaS workspace, an internal admin console, an operations dashboard, or a financial risk or ERP system with dozens of screens, tabs, filters, and modals, writing a user manual with a browser agent breaks down in predictable ways when you rely on prompts alone:

- After 30 turns, the agent forgets which tabs or modals it already checked and skips entire modules while still reporting "100% done."
- In a read-only environment, one stray click on a Save, Submit, or Delete button can mutate live or UAT data.
- Screenshots end up with a giant red box around the whole page, seven overlapping boxes on one screen, or boxes shifted off the target field because HiDPI scaling did not match DOM coordinates.
- Patching a `.docx` file directly over and over ruins styles, tables, and image sizes, and nobody checks whether pages actually render cleanly before calling the manual finished.
- Existing PRDs help explain hidden tabs and business rules, yet dumping whole PRDs into the prompt blows up context and tempts the agent to copy stale PRD specs instead of checking the live UI.

`manual-ops` moves those failure points out of prompts and into local files, JSON Schemas, SQLite state, and deterministic CLI checks.

## Core capabilities

### 1. Autonomous UI exploration and field-level screenshots
Exploration builds on vendored [app-docs](vendor/skills/app-docs/SKILL.md) (MIT License, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) to walk through routes, filters, tabs, modals, and form states.

`capture live` takes viewport screenshots (`scale="css"`) and measures Playwright `bounding_box()` coordinates in the same session after confirming geometry stability across three samples. `image annotate` draws red boxes only around target controls, with at most 2 boxes per image (at most 60% area for one box, 70% combined) and no changes to the original `raw_image` SHA256. Redaction and cropping stay optional on demand.

### 2. File-backed progress management and honest coverage
All target-system SQLite databases, screenshots, optional PRDs, and Word files stay in an external workspace outside this repository. `state.sqlite` is the single writer, and every write atomically updates `progress-summary.md` and `pages-snapshot.json`. Coverage denominators include every declared module and `expected_page_states` in the active `scope`. Interrupted sessions recover in five steps, marking ambiguous writes as blocked so they are never retried blindly.

### 3. Optional per-module PRD import
This repository does not include any real business PRDs. When a module has a PRD (`.md`, `.txt`, or `.docx`), import it into the external workspace with `prd import`. The agent reads section headings first (`prd list`) and fetches bounded excerpts by section or keyword (`prd read --max-chars ...`). Modules without a PRD fall back to exploring the live UI directly. Imported PRDs carry `evidence_role: "external_doc"` and `untrusted_reference_data: true`: they provide clues for hidden tabs or rules, never grant write permissions, and yield to observed live UI behavior on any conflict.

### 4. 7-event lifecycle hooks for Codex and Claude Code
Reminders stored only in `SKILL.md` fade over long sessions, and Codex does not auto-load hooks declared in `SKILL.md` frontmatter. `manual-ops` includes a stdlib-only entrypoint (`scripts/hook_entry.py`), a shared template (`hooks/hooks.json`), and `install-hooks` to merge absolute-path hooks into your Codex or Claude Code config with a `.bak` backup:

| Event | Behavior |
| :--- | :--- |
| `SessionStart` | Injects read-only rules and the latest workspace progress summary (`additionalContext` JSON). |
| `UserPromptSubmit` | Reminds the agent of read-only defaults and current progress before each turn. |
| `PreToolUse` | Denies `manual_ops.py capture ... --click` commands when no valid active `scope` exists (`permissionDecision: deny`). |
| `PostToolUse` | After file writes or CLI calls, reminds the agent to persist evidence, run `validate`, and rebuild the section DOCX. |
| `PreCompact` | Refreshes readable views and carries progress summary into post-compaction context. |
| `Stop` | Blocks session exit (`decision: block`) while `pending` or `in_progress` operations remain (respects `stop_hook_active` to avoid loops). |
| `SessionEnd` | Refreshes readable progress views before exit. |

Because `hook_entry.py` and `ops/hooks.py` use only the Python standard library, hooks keep running even if the host calls a minimal system Python outside your `.venv`.

### 5. Three-layer read-only guard and its boundary
Without a registered active `scope`, `capture live` refuses automatic clicks before launching a browser. Under a `read_only` scope, it checks three layers:
1. Cross-checks the registered `operation_id` in SQLite so callers cannot downgrade a write operation with `--action-category query`.
2. Inspects target DOM element attributes and text before clicking, blocking submit or write-intent controls.
3. Blocks Service Workers (`service_workers="block"`) and aborts `POST`, `PUT`, `PATCH`, and `DELETE` requests in the browser context.

Boundary: these checks stop standard mutating HTTP requests and obvious write buttons, but they cannot block a server that mutates state through `GET` requests or WebSockets. Pair them with a read-only test account when documenting sensitive environments.

### 6. Three Word template modes, clean user output, layout QA, and safe export
Teams rarely share one Word style, so `manual-ops` supports three template modes across both `zh-CN` and `en-US` locales:
- **Mode A (Built-in presets)**: Four original MIT templates (`modern-saas`, `enterprise-sop` aligned with ISO/IEC/IEEE 26514 and GB/T 8567, `quickstart-guide`, and `compliance-audit`) ready out of the box.
- **Mode B (Reference existing manual)**: Pass an existing `.docx` manual to `manual-ops template extract` to detect locale, margins, fonts, heading colors, table header shading, caption format, and section skeleton into `template_profile.json`.
- **Mode C (Custom Word template)**: Pass a `.docx` template with company branding, headers/footers, and placeholders (`{{SECTION_TITLE}}`, `{{VERSION}}`, `{{DATE}}`, `{{ROLE_ALIAS}}`) to `manual-ops template inspect` to bind styles and build directly from that carrier.

After each feature is written in constrained Markdown (with `<!-- claim:CLM-xxxxxx evidence:EV-xxxxxx type:... -->` anchors), `doc build` rebuilds the full section `.docx` from scratch and verifies claim references and image SHA256. End-user Word files omit internal build stats and keep gaps in `state.sqlite` / `release.json` by default (only rendering a gaps appendix under `compliance-audit` or `--include-gaps-appendix`), while flagging AI process or placeholder phrases via `prose_warnings`. Browser capture also supports `capture login` (visible browser manual SSO/QR login into an external profile), `--headed`, `--channel`, and `--scroll-to` / `--full-page` for long forms.

Candidates go into immutable `releases/REL-.../` directories. Without LibreOffice plus `pdftoppm` or PyMuPDF, QA stays in `pending_render` and promotion is refused. Once layout QA passes, `release promote` switches `current.json` atomically via `os.replace()`. `release export` copies and scans inside a sibling temp directory first and never deletes an existing user folder on failure. Scanning checks text files, `.docx` XML, image metadata, and `.pdf` text when PyMuPDF is installed, and lists screenshots or unparsed PDFs in `manual_review_required` for human visual review.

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

[`examples/demo/sample_output/`](examples/demo/sample_output/) contains a synthetic deliverable generated from `examples/demo/app.py` (Meridian Risk Desk):

- Annotated screenshot with two field-level red boxes and no full-page framing:
  ![Synthetic Counterparty Review Queue](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- Section Markdown source with claim anchor: [`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- Rebuilt editable Word file: [`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- Candidate release and `pending_render` QA manifests: [`release.json`](examples/demo/sample_output/release.json), [`qa.json`](examples/demo/sample_output/qa.json)

## Install and capability check

```bash
git clone https://github.com/littlericeee/manual-ops.git
cd manual-ops

python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Optional: enable live browser capture (Playwright + Chromium) and PDF text scanning
pip install -e ".[browser,pdf]"
playwright install chromium

# Check runtime capabilities and vendored skills
manual-ops doctor --json
```

Install the 7-event hooks for Codex or Claude Code (preview with `--dry-run` first):

```bash
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws --dry-run
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws

# For Claude Code
manual-ops install-hooks --host claude --scope project --project-dir /tmp/manual-ops-ws
```

## End-to-end walkthrough: empty workspace to Word

You can copy and run the commands below starting from an empty `/tmp/manual-ops-demo` directory to generate an editable `.docx` and a sanitized export bundle.

### Step 1: Initialize an external workspace and register a scope

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-demo/ws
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

### Step 2: Import a module PRD (optional)

Skip this step if the module has no PRD.

```bash
manual-ops prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

manual-ops prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
manual-ops prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

### Step 3: Capture a live screenshot or reuse the sample image

Option A (Playwright installed, capturing against the local demo app):

```bash
# In another terminal: python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only
manual-ops capture live \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --url http://127.0.0.1:8765/ \
  --output-raw "$MANUAL_OPS_WORKSPACE/screenshots/limits-raw.png" \
  --selector "[data-testid='filter-counterparty']" "Counterparty Filter" \
  --selector "[data-testid='btn-query']" "Query Button" \
  --page-id PG-000001 \
  --operation-id OP-000001 \
  --device-scale-factor 2 \
  --out-json "$MANUAL_OPS_WORKSPACE/ev-001.json"

manual-ops image annotate \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --output-path "$MANUAL_OPS_WORKSPACE/screenshots/limits-annotated.png" \
  --from-evidence-json "$MANUAL_OPS_WORKSPACE/ev-001.json"
```

Option B (without Playwright, copying the synthetic sample screenshot):

```bash
cp examples/demo/sample_output/meridian-risk-desk-annotated.png "$MANUAL_OPS_WORKSPACE/screenshots/limits-annotated.png"
```

### Step 4: Write feature Markdown and build the section `.docx`

```bash
cat > "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" <<'EOF'
# Counterparty Limits

<!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->
Use the **Counterparty** filter and click **Query** to inspect read-only exposure limits.

![Counterparty Limits List](screenshots/limits-annotated.png)

## Steps

1. Open **Risk Management** -> **Counterparty Limits**.
2. Type a counterparty name in the search input and click **Query**.
3. Review the **Risk Tier** and **Status** columns in the table.
EOF

manual-ops doc build \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --section-title "Risk Management" \
  --md "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" \
  --output-docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx" \
  --out-json "$MANUAL_OPS_WORKSPACE/manuals/build.json"
```

You now have an editable Word manual at `$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx`. When you finish a second feature (`02-alerts.md`), pass both `--md` files to `doc build` to rebuild the full section cleanly.

### Step 5: Stage candidate release, record QA, and export safely

```bash
# 1. Stage into an immutable release directory
manual-ops release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# 2. Render pages for visual QA (exits 13 if LibreOffice or pdftoppm is missing)
manual-ops qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered" || true

# 3. Record QA verdict (use --engine none --verdict pending_render without a renderer;
#    use --engine libreoffice --verdict passed --pages-json <pages.json> after checking rendered PNGs)
manual-ops qa record \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --artifact "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --engine none \
  --verdict pending_render

# 4. Export into a fresh directory (staged and scanned in a sibling temp dir first)
manual-ops release export \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --export-dir /tmp/manual-ops-demo/bundle
```

> Once a `passed` QA record is saved with a real layout renderer, run `manual-ops release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001` to switch `current.json` atomically and archive the previous version.

## Where it fits

Use `manual-ops` when documenting multi-module web applications (SaaS products, admin consoles, risk, operations, or finance tools) into editable Word manuals where missed pages and read-only safety matter. For a small static site, hand-writing or plain `app-docs` is simpler; for developer API or SDK references, OpenAPI, Sphinx, or TypeDoc are better tools.

## Working with different AI tools

The repository follows the Agent Skill layout and ships native hook installation for Codex and Claude Code, while the workflow and CLI remain model-agnostic. Any coding agent with terminal access (Cursor, Antigravity, Codex, Claude Code, etc.) can read `SKILL.md` and run `manual-ops`. You can also call `manual-ops` directly from the shell as a standalone screenshot callout, Markdown-to-DOCX, and release verification tool.

## CLI command groups and exit codes

All 16 command groups are declared in [`contracts/cli.yaml`](contracts/cli.yaml) and validated against Draft 2020-12 JSON Schemas in [`contracts/`](contracts/):

- Diagnostics and hooks: `doctor`, `validate`, `sanitize-check`, `hook`, `install-hooks`
- Workspace state and policy: `init`, `scope`, `state`, `policy`
- Browser capture and red-box annotation: `capture` (`live` / `login`), `image`
- Optional PRD index and Word templates: `prd`, `template` (`list` / `show` / `extract` / `inspect`)
- Document build, QA, and release: `doc`, `qa`, `release`

Exit codes: `0` (OK), `2` (invalid arguments), `10` (contract error), `11` (policy blocked), `12` (integrity or capture error), `13` (optional capability missing), `14` (sanitization violation).

## Tests and build checks

```bash
# Standard library unittest suite (skips live Playwright tests if browser extra is not installed)
python3 -m unittest discover -s tests -v

# Full suite including live Chromium HiDPI capture against examples/demo/app.py
python3 -m pytest tests -v

# Wheel build check (matches CI)
python3 -m pip wheel . --no-deps -w dist

# Scan for private IPs, local paths, credentials, and sensitive filenames
python3 scripts/manual_ops.py sanitize-check .
```

## License and credits

Released under the [MIT License](LICENSE).

The exploration baseline in [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) is vendored verbatim from `jezweb/claude-skills` (MIT License). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for attribution details.

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, testing, and sanitization rules.
