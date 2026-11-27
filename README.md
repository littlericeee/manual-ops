# Manual Ops

**English** | [简体中文](README.zh-CN.md)

An Agent Skill and CLI toolset for documenting complex web applications as editable Word (`.docx`) user manuals.

[![CI](https://github.com/OWNER/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## Why this exists

When you ask a browser agent to explore a multi-module web app and write a user manual, prompts alone tend to fail in the same six places:

| Problem | What `manual-ops` does instead |
| :--- | :--- |
| Long sessions lose track of pages and modals | Stores state in a single-writer SQLite database (`state.sqlite`), writes atomic readable views (`progress-summary.md`, `pages-snapshot.json`), and recovers interrupted runs in 5 steps. |
| Progress reports 100% even when whole modules are missing | Anchors the denominator to declared `scope.modules` and `expected_page_states`. If any declared module has zero registered operations, `system_completion_pct` stays `null`. |
| Read-only runs accidentally click Save, Submit, or Delete | Defaults to `read_only` mode with three layers of protection: cross-checking the operation record in SQLite, inspecting target DOM elements for write intent before clicking, and aborting `POST`, `PUT`, `PATCH`, and `DELETE` requests in the browser context. |
| Screenshots get full-page frames or too many callout boxes | Captures viewport screenshots (`scale="css"`) and DOM `bounding_box()` coordinates in the same Playwright session after checking geometry stability across three samples. Caps callouts at 2 red boxes per image (at most 60% area for one box, 70% combined) and leaves `raw_image` SHA256 untouched. |
| Hand-editing `.docx` binaries breaks formatting over time | Parses a constrained Markdown subset and rebuilds the full section `.docx` from scratch whenever a feature finishes, checking claim anchors and image SHA256 on every build. |
| Generated files get treated as verified releases | `python-docx` only checks file structure, not visual pagination. Without LibreOffice plus `pdftoppm` or PyMuPDF, releases stay in `candidate` status with a `pending_render` QA verdict. Promotion requires a `passed` QA record, matching source and artifact hashes, immutable `releases/REL-.../` directories, and an atomic `os.replace()` on `current.json`. |

## Architecture

```mermaid
flowchart LR
    S["Scope Contract<br/>(modules & expected states)"] --> L["Operation Loop<br/>(SQLite + Hooks)"]
    P["Optional Module PRD<br/>(prd import/list/read)<br/>external_doc only"] -. on-demand clues .-> L
    A["Vendored app-docs<br/>(UI Exploration Baseline)"] --> L
    L --> C["Same-Session Capture<br/>(scale='css' + 3-Layer Read-Only Guard)"]
    C --> I["Field-Level Red Box<br/>(<=2 boxes, raw SHA256 locked)"]
    I --> D["Constrained Markdown<br/>--> Section DOCX Rebuild"]
    D --> R["Immutable Release<br/>(releases/REL-.../)"]
    R --> Q{"Layout QA Gate<br/>(Renderer Ready?)"}
    Q -- No --> Cand["Stay candidate<br/>(pending_render)"]
    Q -- Yes & Passed --> Cur["Atomic current.json Switch<br/>& Sanitized Public Export"]
```

This repo vendors [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) verbatim from `jezweb/claude-skills` (MIT License, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) for route discovery and end-user writing habits. On top of that baseline, `SKILL.md`, `contracts/`, `references/`, `scripts/manual_ops.py`, and `scripts/ops/` add JSON Schema validation, crash-recoverable state, read-only enforcement, optional per-module PRD lookup, section-level DOCX builds, and immutable releases.

## Sample output

[`examples/demo/sample_output/`](examples/demo/sample_output/) holds a synthetic deliverable generated against the demo app in `examples/demo/app.py` (Meridian Risk Desk):

- Annotated screenshot with two field-level red boxes and no full-page framing:
  ![Synthetic Counterparty Review Queue](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- Section Markdown source with a claim anchor: [`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- Rebuilt editable Word file: [`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- Release and QA manifests in `candidate` and `pending_render` state: [`release.json`](examples/demo/sample_output/release.json), [`qa.json`](examples/demo/sample_output/qa.json)

## Quickstart

### 1. Install dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Optional: enable live browser capture (Playwright + Chromium)
pip install playwright
playwright install chromium

# Check runtime capabilities and vendored skills
python3 scripts/manual_ops.py doctor --json
```

### 2. Initialize an external workspace

Keep all target-system SQLite databases, screenshots, optional PRDs, Word builds, and releases outside this repository:

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-ws
python3 scripts/manual_ops.py init "$MANUAL_OPS_WORKSPACE"
```

When `MANUAL_OPS_WORKSPACE` is set (or when you run commands from inside the workspace), the lifecycle hooks in [`SKILL.md`](SKILL.md) (`user-prompt`, `post-write`, `stop`) bind to that workspace automatically.

### 3. Import a module PRD (optional)

This repository does not include any real PRDs. If you have a PRD for a specific module, import it into the external workspace so the agent can check section headings (`prd list`) and read bounded excerpts on demand (`prd read`). Modules without a PRD fall back to exploring the live UI directly.

```bash
python3 scripts/manual_ops.py prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

python3 scripts/manual_ops.py prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
python3 scripts/manual_ops.py prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

> Imported PRDs carry `evidence_role: "external_doc"` and `untrusted_reference_data: true`. They can point the agent toward hidden tabs or rules, but they never grant write permissions or override what appears in the live UI.

### 4. Run the demo app

```bash
# Read-only mode (default) or controlled_write mode
python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only
```

### 5. Build, stage, check QA, promote, and export

```bash
# Rebuild a section-level DOCX candidate from one or more feature Markdown files
python3 scripts/manual_ops.py doc build \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --section-title "Risk Management" \
  --md "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" \
  --output-docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx" \
  --out-json "$MANUAL_OPS_WORKSPACE/manuals/build.json"

# Stage an immutable candidate release
python3 scripts/manual_ops.py release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# Render pages for layout QA (exits 13 if LibreOffice or pdftoppm is missing)
python3 scripts/manual_ops.py qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered"

# Promote once layout QA passes, then export an allowlisted sanitized bundle
python3 scripts/manual_ops.py release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001
python3 scripts/manual_ops.py release export --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001 --export-dir /tmp/public-bundle
```

## CLI reference and contracts

All 14 command groups are implemented and checked against [`contracts/cli.yaml`](contracts/cli.yaml) and the Draft 2020-12 JSON Schemas in [`contracts/`](contracts/):

- Diagnostics and hygiene: `doctor`, `validate`, `sanitize-check`, `hook`
- State and safety: `init`, `scope`, `state`, `policy`
- Capture and images: `capture`, `image`
- Reference context: `prd`
- Delivery and release: `doc`, `qa`, `release`

Exit codes: `0` (OK), `2` (invalid arguments), `10` (contract error), `11` (policy blocked), `12` (integrity or capture error), `13` (optional capability missing), `14` (sanitization violation).

## Tests and hygiene

```bash
# Standard library unittest suite (live browser tests skip cleanly if Playwright is not installed)
python3 -m unittest discover -s tests -v

# Full suite including live Chromium HiDPI capture against examples/demo/app.py
.venv/bin/pytest tests -v

# Check for private IPs, local paths, credentials, and sensitive filenames
python3 scripts/manual_ops.py sanitize-check .
```

## License

MIT License. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
