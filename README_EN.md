<div align="center">

# Manual Ops

### Verifiable Word (`.docx`) user manual workflow and CLI for complex web apps

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Agent Skill](https://img.shields.io/badge/Agent-Skill-0ea5e9.svg)](SKILL.md)
[![Hooks: Codex & Claude Code](https://img.shields.io/badge/Hooks-Codex%20%26%20Claude%20Code-7c3aed.svg)](hooks/hooks.json)
[![LLM Agnostic](https://img.shields.io/badge/LLM-Agnostic-6366f1.svg)](#installation)
[![Open Source](https://img.shields.io/badge/Open%20Source-MIT-16a34a.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![CI](https://github.com/littlericeee/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

<br>

An Agent Skill and CLI toolset for exploring multi-module web applications, tracking progress on disk, capturing field-level red-box screenshots, and building editable Word manuals.

**16 CLI groups · 3 Word template modes · 7 cross-host hooks · 3-layer read-only guard**

[简体中文](README.md) · [Why I built this](#why-i-built-this) · [Core capabilities](#core-capabilities) · [Sample output](#sample-output) · [Installation](#installation) · [Usage](#usage) · [Architecture](#architecture) · [CLI walkthrough](#offline-verification-and-cli-walkthrough) · [Contributing](CONTRIBUTING.md)

</div>

## Why I built this

Whether you are documenting a SaaS workspace, an internal admin console, an operations dashboard, or a financial risk or ERP system with dozens of screens, tabs, filters, and modals, writing a user manual with a browser agent breaks down in predictable ways when you rely on prompts alone:

- After 30 turns, the agent forgets which tabs or modals it already checked and skips entire modules while still reporting "100% done."
- In a read-only environment, one stray click on a Save, Submit, or Delete button can mutate live or UAT data.
- Screenshots end up with a giant red box around the whole page, seven overlapping boxes on one screen, or boxes shifted off the target field because HiDPI scaling did not match DOM coordinates.
- Patching a `.docx` file directly over and over ruins styles, tables, and image sizes, and nobody checks whether pages actually render cleanly before calling the manual finished.
- Existing PRDs help explain hidden tabs and business rules, yet dumping whole PRDs into the prompt blows up context and tempts the agent to copy stale PRD specs instead of checking the live UI.

`manual-ops` moves those failure points out of prompts and into a local ledger, structured schemas, and deterministic checks.

## Core capabilities

### 1. Autonomous UI exploration and field-level screenshots
Exploration builds on vendored [app-docs](vendor/skills/app-docs/SKILL.md) (MIT License, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) to walk through routes, filters, tabs, modals, and form states.

Screenshots and control coordinates are collected inside the same browser session only after three samples confirm geometry stability, avoiding HiDPI box drift. Red boxes mark just the target controls (at most 2 boxes per image, capped at 60% area for one box and 70% combined) while keeping the raw screenshot untouched. Redaction and cropping stay optional on demand.

### 2. File-backed progress management and honest coverage
Databases, screenshots, optional PRDs, and Word deliverables all stay in an external folder outside this repository. Every state change writes through a single SQLite ledger and refreshes readable progress summaries atomically. Coverage counts every declared module and page state against a fixed denominator, and crash recovery marks ambiguous writes as blocked instead of retrying them blindly.

### 3. Optional per-module PRD import
This repository does not include any real business PRDs. When a module has a PRD in Markdown, plain text, or Word format, you can import it per module into the external workspace. The agent reads section headings first and pulls bounded excerpts on demand instead of flooding context; modules without a PRD explore the live UI directly. Imported PRDs remain untrusted clues only, never grant write access, and yield to observed UI behavior on any conflict.

### 4. 7-event lifecycle hooks for Codex and Claude Code
Instructions kept only in a prompt fade over long sessions, and Codex and Claude Code load hooks differently. One command merges host hook configs cleanly with a backup so these checks fire across turns:

| Event | Behavior |
| :--- | :--- |
| `SessionStart` | Injects read-only rules and the latest workspace progress summary at startup. |
| `UserPromptSubmit` | Reminds the agent of read-only defaults and current progress before each turn. |
| `PreToolUse` | Denies automatic click capture commands when no valid active scope exists. |
| `PostToolUse` | After file writes or CLI calls, reminds the agent to register evidence, validate records, and rebuild the section DOCX. |
| `PreCompact` | Refreshes readable views and carries the progress summary across context compaction. |
| `Stop` | Blocks early session exit while pending or in-progress operations remain, while preventing infinite loops. |
| `SessionEnd` | Refreshes readable progress views before exit. |

Because the hook entrypoint uses only the Python standard library, hooks keep running even when a host invokes a bare system Python.

### 5. Three-layer read-only guard and its boundary
Without an active scope, click capture is rejected before a browser even launches. Under read-only mode, three checks run in sequence:
1. Cross-checks the registered task category in SQLite so a write operation cannot be disguised as a read-only query.
2. Inspects target button labels and DOM attributes before clicking, blocking Save, Submit, and Delete controls.
3. Blocks Service Workers and aborts mutating HTTP requests in the browser context unless a verified read-only `POST` query endpoint matches an explicit allowlist, distinguishing page-load blocks from post-click blocks.

Boundary: these checks stop standard mutating HTTP requests and obvious write buttons, but they cannot block a server that mutates state through `GET` requests or WebSockets. Pair them with a read-only test account when documenting sensitive environments.

### 6. Three Word template modes
Teams rarely share one Word style, so `manual-ops` supports three template modes across both Chinese and English manuals:
- **Mode A (Built-in presets)**: Four original MIT templates (`modern-saas`, `enterprise-sop` aligned with ISO/IEC/IEEE 26514 and GB/T 8567, `quickstart-guide`, and `compliance-audit`) ready out of the box.
- **Mode B (Reference existing manual)**: Extract locale, paper margins, fonts, heading colors, table header shading, caption style, and section structure from an existing `.docx` manual into a reusable profile.
- **Mode C (Custom Word template)**: Apply a company `.docx` template carrying brand styling, headers/footers, and title, version, date, and role placeholders directly.

## Sample output

This synthetic deliverable comes from the bundled demo app [`examples/demo/app.py`](examples/demo/app.py) (Meridian Risk Desk). On the left is a field-level DOM red-box capture in read-only mode; on the right is a preview of the generated Word section built with the `modern-saas` preset.

| 1. Field-level red-box screenshot (at most 2 boxes) | 2. Generated Word section preview (`meridian-risk-desk.docx`) |
|---|---|
| ![Synthetic counterparty review queue with field-level red boxes](examples/demo/sample_output/meridian-risk-desk-annotated.png) | ![Preview of generated meridian-risk-desk.docx section](examples/demo/sample_output/meridian-risk-desk-docx-preview.png) |

Sample artifacts:
- Constrained Markdown source with claim anchors: [`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- Rebuilt editable Word file: [`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- Candidate release and QA manifests: [`release.json`](examples/demo/sample_output/release.json), [`qa.json`](examples/demo/sample_output/qa.json) (the right preview shows the generated `.docx` content and structure; without LibreOffice, `qa.json` stays `pending_render` and the release remains a `candidate`)

## Installation

### 1. Install the Agent Skill

Choose the command for your host tool:

**Claude Code**

```bash
npx skills add littlericeee/manual-ops --skill manual-ops --global --agent claude-code
```

**Codex**

```bash
npx skills add littlericeee/manual-ops --skill manual-ops --global --agent codex
```

**Other agents (Cursor, Windsurf, Gemini CLI, GitHub Copilot, and others)**

```bash
npx skills add littlericeee/manual-ops --skill manual-ops --global --agent '*'
```

Passing `--skill manual-ops` selects the primary skill (the repo also vendors the `app-docs` baseline under `vendor/skills/app-docs/`). Omit `--global` to install only for the current project.

**Manual install and standalone CLI use**

If your host does not use the Skills CLI, load the cloned repository root or copy [SKILL.md](SKILL.md), [references/](references), [templates/](templates), and [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) into your host's skills folder (such as `~/.claude/skills/manual-ops/` or `~/.codex/skills/manual-ops/`). The workflow and CLI work with any model that can run shell commands, and you can also invoke `manual-ops` directly from the terminal without an agent for screenshot callouts, Markdown-to-DOCX builds, and release checks.

### 2. Install the local Python CLI (required)

The skill relies on the local `manual-ops` CLI for SQLite progress tracking, read-only capture, red-box annotation, and Word generation:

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

### 3. Install 7-event lifecycle hooks (recommended for Codex and Claude Code)

Install absolute-path hooks for your project or external workspace (preview with `--dry-run` first):

```bash
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws --dry-run
manual-ops install-hooks --host codex --scope project --project-dir /tmp/manual-ops-ws

# For Claude Code
manual-ops install-hooks --host claude --scope project --project-dir /tmp/manual-ops-ws
```

## Usage

Once the skill, CLI, and hooks are installed, ask your agent to document a web app directly in chat.

**1. Explore a web app read-only and build a Word manual**

```text
Use manual-ops to explore https://staging.example.com and write an English user manual.
Store the external workspace in /tmp/manual-ops-ws and use the built-in modern-saas template (en-US).
Keep access_mode as read_only, register the scope first, capture field-level red-box screenshots, and build the section .docx.
```

**2. Combine a module PRD with a custom company Word template**

```text
Use manual-ops to build the Risk Management section manual for https://staging.example.com in /tmp/manual-ops-ws.
Import /tmp/risk-prd.md for that module as reference clues (live UI wins on any conflict),
and run template inspect on /tmp/company-template.docx to keep our headers, footers, and placeholders.
```

**3. Document an app that requires manual SSO or QR login**

```text
Document https://staging.example.com using manual-ops with workspace /tmp/manual-ops-ws.
The site requires SSO login, so run capture login first so I can sign in manually and save the external profile,
then proceed with read_only exploration and DOCX generation.
```

All SQLite state, raw screenshots, PRDs, and Word deliverables stay inside the external workspace outside this repository. Under `read_only` mode, write buttons and non-GET requests are blocked, each annotated image draws at most two red boxes, and every completed feature rebuilds the full section `.docx` from Markdown.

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

## Offline verification and CLI walkthrough

To test the CLI directly from an empty directory without an agent, expand the 5-step walkthrough below to initialize a workspace, capture or copy a screenshot, build an editable `.docx`, and export a sanitized bundle.

<details>
<summary>5-step walkthrough: empty /tmp/manual-ops-demo workspace to editable Word</summary>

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

</details>

## Where it fits

Use `manual-ops` when documenting multi-module web applications (SaaS products, admin consoles, risk, operations, or finance tools) into editable Word manuals where missed pages and read-only safety matter. For a small static site, hand-writing or plain `app-docs` is simpler; for developer API or SDK references, OpenAPI, Sphinx, or TypeDoc are better tools.

## CLI command groups and exit codes

All 16 command groups are declared in [`contracts/cli.yaml`](contracts/cli.yaml) and validated against Draft 2020-12 JSON Schemas in [`contracts/`](contracts/):

- Diagnostics and hooks: `doctor`, `validate`, `sanitize-check`, `hook`, `install-hooks`
- Workspace state and policy: `init`, `scope`, `state`, `policy`
- Browser capture and red-box annotation: `capture` (`live` / `login`), `image`
- Optional PRD index and Word templates: `prd`, `template` (`list` / `show` / `extract` / `inspect`)
- Document build, QA, and release: `doc`, `qa`, `release`

Exit codes: `0` (OK), `2` (invalid arguments), `10` (contract error), `11` (policy blocked), `12` (integrity or capture error), `13` (optional capability missing), `14` (sanitization violation).

Notes: Lifecycle hooks are implemented in stdlib-only `scripts/hook_entry.py` and `scripts/manual_ops_core/hooks.py` (`PreToolUse` / `PostToolUse` match both `manual-ops` and `manual_ops.py`). `capture live` accepts repeatable `--allow-readonly-post-pattern REGEX` rules for verified read-only `POST` endpoints and reports whether blocked requests fired during `page_load` or `post_click`.

## Tests and build checks

```bash
# Lint Python sources (matches CI; requires .[dev])
ruff check scripts tests examples

# Standard library unittest suite (skips live Playwright tests if browser extra is not installed)
python3 -m unittest discover -s tests -v

# Full suite including live Chromium HiDPI capture against examples/demo/app.py
python3 -m pytest tests -v

# Wheel build check (matches CI; packages manual_ops_core to avoid top-level name collisions)
python3 -m pip wheel . --no-deps -w dist

# Scan for private IPs, local paths, credentials, and sensitive filenames
python3 scripts/manual_ops.py sanitize-check .
```

## License and credits

Released under the [MIT License](LICENSE).

The exploration baseline in [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) is vendored verbatim from `jezweb/claude-skills` (MIT License). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for attribution details.

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, testing, and sanitization rules.
