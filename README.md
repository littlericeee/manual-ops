# Manual Ops

**English** | [简体中文](README.zh-CN.md)

> Production-grade Agent Skill and deterministic CLI guardrails for turning complex web applications into auditable, editable Word (`.docx`) user manuals — without missing pages, inflating progress, triggering accidental writes, or shipping unverified layouts.

[![CI](https://github.com/OWNER/manual-ops/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## Why This Exists

Whether you are documenting an internal admin console, a SaaS workspace, a multi-module dashboard, or an enterprise risk/ERP system, **prompting a browser agent alone breaks down in six predictable ways**:

| Failure Mode | How `manual-ops` Solves It Deterministically |
| :--- | :--- |
| **Long-context drift & missed pages** | Single-writer SQLite state (`state.sqlite`) + atomic readable projections (`progress-summary.md`, `pages-snapshot.json`) + 5-step crash recovery. |
| **False 100% completion** | Fixed denominator anchored to declared `scope.modules` and `expected_page_states`; any unregistered module forces `system_completion_pct = null`. |
| **Accidental writes in live environments** | Default `read_only` scope + 3-layer guard: SQLite operation-type cross-check, pre-click DOM write-intent inspection, and browser-context HTTP interception (`POST`/`PUT`/`PATCH`/`DELETE`). |
| **Cluttered or full-page red boxes** | Same-session Playwright `scale="css"` capture with 3-sample DOM geometry stability verification; hard cap of **<= 2 red boxes**, single box `<= 60%`, combined `<= 70%` image area; immutable `raw_image` SHA256. |
| **Corrupted binary `.docx` patching** | Constrained Markdown AST -> deterministic **section-level full `.docx` rebuild** whenever a feature completes, verifying claim anchors and image SHA256 on every build. |
| **Unverified release & broken rollback** | `python-docx` != layout QA. Without LibreOffice + `pdftoppm`/PyMuPDF, releases remain honestly in `candidate` (`pending_render`). Promotion requires `passed` QA, source/artifact hash checks, immutable `releases/REL-.../`, and atomic `os.replace()` on `current.json`. |

---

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

### Upstream Composition & Vendoring
- **Vendored exploration baseline**: [vendor/skills/app-docs/](vendor/skills/app-docs/SKILL.md) (MIT License, verbatim snapshot from `jezweb/claude-skills`, attributed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) provides route discovery and end-user writing clarity.
- **Production engineering layer**: `SKILL.md`, `contracts/`, `references/`, `scripts/manual_ops.py`, and `scripts/ops/` add machine-enforced contracts, crash-recoverable state, read-only enforcement, optional per-module PRD indexing, section-level DOCX assembly, and immutable releases.

---

## Sample Output Preview

See [`examples/demo/sample_output/`](examples/demo/sample_output/) for a 100% synthetic deliverable generated for the bundled **Meridian Risk Desk** demo app (`examples/demo/app.py`):

- Field-level red-box screenshot (`<= 2` boxes, zero full-page framing):
  ![Synthetic Counterparty Review Queue](examples/demo/sample_output/meridian-risk-desk-annotated.png)
- Section Markdown source with claim anchor: [`meridian-risk-desk.md`](examples/demo/sample_output/meridian-risk-desk.md)
- Rebuilt editable Word deliverable: [`meridian-risk-desk.docx`](examples/demo/sample_output/releases/REL-20261127-0001/meridian-risk-desk.docx)
- Honest `candidate` release & `pending_render` QA manifests: [`release.json`](examples/demo/sample_output/release.json), [`qa.json`](examples/demo/sample_output/qa.json)

---

## Quickstart

### 1. Install Core Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Optional: enable live browser capture (Playwright + Chromium)
pip install playwright
playwright install chromium

# Probe runtime capabilities & vendored skills
python3 scripts/manual_ops.py doctor --json
```

### 2. Initialize an External Workspace

All target-system SQLite state, screenshots, optional PRDs, Word builds, and releases **must live outside this repository**:

```bash
export MANUAL_OPS_WORKSPACE=/tmp/manual-ops-ws
python3 scripts/manual_ops.py init "$MANUAL_OPS_WORKSPACE"
```

Setting `MANUAL_OPS_WORKSPACE` (or running inside the workspace directory) automatically binds the lifecycle hooks declared in [`SKILL.md`](SKILL.md) (`user-prompt`, `post-write`, `stop`).

### 3. (Optional) Import a Module PRD

Zero real PRDs are committed to this repository. For any module where a PRD exists, import it into the external workspace so the agent can inspect section headings (`prd list`) and read bounded slices on demand (`prd read`). Modules without a PRD fall back seamlessly to autonomous UI exploration.

```bash
python3 scripts/manual_ops.py prd import \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --module-id MOD-RISK \
  --title "Counterparty Risk PRD" \
  --file /path/to/risk-prd.md

python3 scripts/manual_ops.py prd list --workspace "$MANUAL_OPS_WORKSPACE" --module-id MOD-RISK
python3 scripts/manual_ops.py prd read --workspace "$MANUAL_OPS_WORKSPACE" --prd-id PRD-000001 --query "Threshold" --max-chars 2000
```

> Imported PRDs are strictly tagged `evidence_role: "external_doc"` and `untrusted_reference_data: true`. They can surface clues for hidden tabs or business rules, but **never** expand write permissions or override observed live UI behavior.

### 4. Run the Bundled Dual-Path Demo App

```bash
# Read-only demo (default) or controlled_write demo
python3 examples/demo/app.py --host 127.0.0.1 --port 8765 --mode read_only
```

### 5. Build, Stage, QA, Promote & Export

```bash
# Build section-level DOCX candidate from one or more feature Markdown files
python3 scripts/manual_ops.py doc build \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --section-title "Risk Management" \
  --md "$MANUAL_OPS_WORKSPACE/manuals/01-limits.md" \
  --output-docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx" \
  --out-json "$MANUAL_OPS_WORKSPACE/manuals/build.json"

# Stage immutable candidate release
python3 scripts/manual_ops.py release stage \
  --workspace "$MANUAL_OPS_WORKSPACE" \
  --release-id REL-20261127-0001 \
  --sources-json "$MANUAL_OPS_WORKSPACE/manuals/build.json" \
  --artifact docx "$MANUAL_OPS_WORKSPACE/manuals/risk-management.docx"

# Attempt layout rendering (exits 13 if LibreOffice/pdftoppm is unavailable)
python3 scripts/manual_ops.py qa render \
  --docx "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/risk-management.docx" \
  --output-dir "$MANUAL_OPS_WORKSPACE/releases/REL-20261127-0001/rendered"

# Promote once layout QA passes, and export allowlisted sanitized bundle
python3 scripts/manual_ops.py release promote --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001
python3 scripts/manual_ops.py release export --workspace "$MANUAL_OPS_WORKSPACE" --release-id REL-20261127-0001 --export-dir /tmp/public-bundle
```

---

## CLI Reference & Contracts

All 14 CLI command groups are implemented and machine-verified against [`contracts/cli.yaml`](contracts/cli.yaml) and Draft 2020-12 JSON Schemas under [`contracts/`](contracts/):

- **Diagnostics & Hygiene**: `doctor`, `validate`, `sanitize-check`, `hook`
- **State & Safety**: `init`, `scope`, `state`, `policy`
- **Capture & Imagery**: `capture`, `image`
- **Reference Context**: `prd`
- **Delivery & Release**: `doc`, `qa`, `release`

Deterministic exit codes: `0` (OK), `2` (invalid args), `10` (contract error), `11` (policy blocked), `12` (integrity/capture error), `13` (optional capability missing), `14` (sanitization violation).

---

## Testing & Verification

```bash
# Standard library unittest suite (Playwright optional; live browser tests skip cleanly if absent)
python3 -m unittest discover -s tests -v

# Full suite including live Chromium HiDPI capture against examples/demo/app.py
.venv/bin/pytest tests -v

# Repository hygiene & leak scan (private IPs, local paths, credentials, sensitive filenames)
python3 scripts/manual_ops.py sanitize-check .
```

## License

MIT License. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
