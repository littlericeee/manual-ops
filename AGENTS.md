# Repository Engineering & Safety Guidelines

## Security & Sanitization Baseline
- Never read, print, or echo `.env`, `.env.local`, `.env.production`, credential files, cookies, or browser profile/storage-state files. Automated tests may only use committed `.env.test` files, sanitized fixtures, or public demo environments.
- Never include real company names, internal product names, intranet IP addresses/URLs, real user accounts, or unsanitized business data anywhere in code, documentation, test fixtures, or examples.
- Keep target-system exploration strictly read-only by default unless explicit authorization is provided for a controlled test environment.

## Contracts & Deterministic Checks
- Shared contracts (JSON Schemas and CLI specifications) are the single source of truth shared between documentation (`SKILL.md`, `references/`) and scripts (`scripts/`).
- Rely on deterministic tooling first: catch structural, formatting, typing, and sanitization issues via type checks, linters, unit tests, and sanitization guard tests rather than manual memory.
- Keep changes focused on the stated goal; avoid unrequested features or obsolete compatibility layers.

## Completeness & Verification
- Before modifying a field, status enum, or CLI flag, search across the entire repository with `git grep` to locate every reference in code, schemas, documentation, and tests, and update them together.
- After completing changes, search for old terms or flags to verify no stale references remain.
- **Scope priority for isolated workers**: When operating inside a file-allowlisted isolated task (such as a dedicated worker worktree), the explicit file allowlist takes precedence over repository-wide edits. Do not modify files outside the allowlist; list any needed follow-up changes in the final report for the coordinator.

## Factuality
- Every technical claim, test result, and behavioral description must be grounded in actual repository code, configuration, or observed command output. Explicitly mark any unverified inference with `【推测】`.
