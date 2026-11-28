# Section-Based Incremental Assembly, Layout QA, and Atomic Releases

## 1. Section-Based Incremental Word Assembly

- Organize manuals by **business section** (e.g., `risk-management`, `trade-entry`, `reference-data`), keeping one complete Markdown source and corresponding `.docx` manual per section.
- **Incremental workflow**: As soon as a single feature (`OP-xxxxxx` group) within the section is explored, evidenced, and written in Markdown:
  1. Validate evidence links and `<!-- claim:... -->` anchors;
  2. Deterministically **rebuild the complete section `.docx` candidate** from all completed Markdown sections so far.
- Never open and mutate an existing binary `.docx` in place to append chapters—rebuilding from validated Markdown prevents broken list numbering, drifting styles, and orphan image relationships.

## 2. Constrained Markdown -> Native DOCX

- Parse section Markdown via `markdown-it-py` into native Word headings, ordered steps, tables, callouts, and embedded images with captions.
- Unsupported Markdown constructs must fail loudly rather than silently dropping content.
- Missing image references or hash mismatches against `evidence` records must block the build (`EXIT_INTEGRITY`).

## 3. Rendering QA Gate (`DOCX Built != Visually Verified`)

- `python-docx` constructs OOXML packages; it has **no layout or pagination engine**.
- Official layout QA (`qa.schema.json`) requires rendering the exact `.docx` artifact to page images (for example, via LibreOffice + PDF rasterization) and recording per-page visual inspection results bound to `artifact_sha256` and renderer metadata.
- **Graceful degradation**: When no layout renderer is installed (`renderer.engine == "none"`), the workflow still delivers a usable `.docx` **candidate**, records `verdict: "pending_render"`, and blocks promotion to `current`.

## 4. Immutable Release Directories & Atomic `current.json`

- Every build/QA bundle writes into a new immutable directory: `releases/REL-YYYYMMDD-xxxx/`. Existing releases are never overwritten or deleted automatically.
- **Promotion preconditions**:
  - `qa_ref.verdict == "passed"` and `qa_ref.artifact_sha256` matches the released artifact;
  - All `sources` SHA256 hashes still match disk;
  - If `coverage_summary.unresolved_gaps > 0`, `explicit_gaps` must enumerate every gap and `allow_with_gaps` must be `true`.
- **Atomic pointer switch**: Write the updated pointer to a temporary file in the same filesystem and atomically swap `current.json` via `os.replace()`.
- **Interrupted release recovery**: `current.json` is the sole truth for the active version. Interruptions before `os.replace()` leave the previous `current` intact; interruptions after `os.replace()` complete the remaining manifest/audit metadata using the already-active `current.json` target.
