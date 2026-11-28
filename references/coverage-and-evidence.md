# Page Coverage, DOM Evidence, and Field-Level Red Boxes

## 1. Division of Responsibility with Vendored `app-docs`

- Follow [vendor/skills/app-docs/SKILL.md](../vendor/skills/app-docs/SKILL.md) for initial route discovery, waiting for loading spinners/skeletons to settle, and writing clear user-centric instructions.
- Apply the stricter enterprise coverage rules below so complex B2B views are never marked done after a single top-level overview screenshot.

## 2. Coverage Unit: Module -> Page -> Page State -> Operation

A single URL in a B2B web app often hosts multiple tabs, nested drawers, and conditional forms. Track progress at the **operation unit** (`OP-xxxxxx`) level across four explicit dimensions:

1. **CRUD separation**: Always separate *viewing a form* (`detail` / `ui_observed`) from *submitting and verifying a mutation* (`create` / `update` / `delete` with `outcome_verified`).
2. **6-Dimension B2B Page Checklist**:
   - **Navigation & entry points**: Menu path, breadcrumb, and deep links.
   - **Page structure**: Tabs, sub-tables, toolbars, pagination, and horizontally/vertically scrolled regions.
   - **Query & list view**: Filter fields, reset/search behavior, column headers, row actions.
   - **Detail & create/edit forms**: Field layout, required markers, validation messages, nested tabs (never assume edit matches create).
   - **Dropdowns & selectors**: Option groups, cascading selectors, search popovers.
   - **Flow & feedback**: Preconditions, observable UI state transitions, confirmation prompts, and unverified endpoints (`gaps`).

## 3. Evidence Types & Sufficiency

| `evidence_type` | Meaning | Can justify `ui_observed`? | Can justify `outcome_verified` write? |
|---|---|---|---|
| `observed_action` | Live session action executed + observed result | Yes | Yes (if authorized in scope) |
| `visible_ui` | Rendered UI text/layout/controls observed | Yes | No |
| `external_doc` | Legacy manual, design doc, or optional imported PRD clue (`references/prd/`) | No | No |
| `unconfirmed` | Unverified note or open question | No | No |

## 4. Image Pipeline & Field-Level Red-Box Rules

Pipeline: `raw_image (SHA256 locked) -> [optional redact/crop] -> field-level red-box annotation -> manual reference`

- **Raw image immutability**: Never overwrite `raw_image`. Every derived file gets a new path and records `parent_sha256` pointing back to `raw_image.sha256` or a preceding derived image.
- **Same-session `scale="css"` capture**: Capture viewport screenshots with `scale="css"` and collect Playwright `locator.bounding_box()` in the same session after verifying geometric stability. For long forms below the fold, use `--scroll-to <selector>` to bring the target section into the viewport cleanly; use `--full-page` only for traditional full-page scrolling views where full-image bounds are verified against the actual PNG size. Reject evidence if the element is off-screen, invisible, or coordinates exceed image bounds.
- **Strict red-box constraints** (enforced in `contracts.py`):
  - Purpose: Highlight **only** the specific UI field or control referenced in the user step.
  - Stroke: `2` to `3` px solid red outline, no fill, `2` px outward padding so button/input borders remain readable.
  - **At most 2 red boxes per image**.
  - **No full-page or oversized boxes**: A single box must cover `<= 60%` of image area, and combined boxes must cover `<= 70%` of image area.
- **Mandatory post-annotation visual review**: After generating any derived red-box PNG, open and inspect the rendered image visually (`read_file` / image viewer) before referencing it in Markdown to confirm the red box does not obscure text, sits cleanly around the intended control, and matches the written step.
- **Optional on-demand redaction**: Do not force artificial redaction on synthetic/demo data or non-sensitive internal screens. Apply redaction/cropping only when sensitive business values or public export require it.

## 5. Markdown Claim Anchors

Every factual UI or behavioral claim in section Markdown must link to registered evidence using an HTML comment anchor extracted directly by tooling (avoiding duplicate claim files):

```markdown
<!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->
```

Allowed `type` values: `ui_observed`, `outcome_verified`, `external_doc`. Duplicate `CLM-xxxxxx` IDs or malformed anchors fail validation.
