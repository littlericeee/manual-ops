# Third-Party Notices

This repository vendors one upstream open-source agent skill in isolated form under `vendor/` and acknowledges inspirational open-source workflows.

## Vendored Components

### `app-docs`
- **Location:** `vendor/skills/app-docs/`
- **Upstream Repository:** https://github.com/jezweb/claude-skills
- **Upstream Subpath:** `plugins/dev-tools/skills/app-docs/`
- **Pinned Commit SHA:** `1260fa7439b36b18dbf16648ccc7fb44783f6c23`
- **License:** MIT License (`Copyright (c) 2025 Jeremy Dawes (Jezweb)`)
- **Modifications:** None — included verbatim alongside the upstream [LICENSE](vendor/skills/app-docs/LICENSE).

## Inspirations & Optional Companion Workflows (Not Vendored)

- **`planning-with-files`**: Inspired the file-backed cross-session memory pattern and lifecycle hook ergonomics; implemented natively via `scripts/manual_ops.py hook` and SQLite-backed summaries.
- **`documentation-strategy`**: Inspired the reader-facing manual organization and release traceability conventions.
