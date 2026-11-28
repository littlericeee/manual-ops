# Dual-Track State, SQLite Persistence, and Recovery Protocol

## 1. Dual-Track Operation State

Keep **workflow progress** separate from **verification strength** so an inspected-but-unsubmitted form is never misreported as an end-to-end verified feature:

- **`task_status`**: `pending` | `in_progress` | `completed` | `blocked` | `not_applicable`
- **`verification_level`**: `unverified` | `ui_observed` | `outcome_verified`

Key invariants enforced by `contracts.py`:
- `completed` requires `blocker == null`.
- `blocked` requires a structured `blocker` (`type`, `reason`, `attempts`, `resume_when`).
- `ui_observed` and `outcome_verified` require non-empty `evidence_ids` backed by `visible_ui` or `observed_action` evidence.
- `not_applicable` requires a non-empty `na_reason`.

## 2. Single-Writer SQLite + Readable Views

- **Authoritative store**: A single-writer SQLite database in the external workspace tracks `scope`, `operations`, `evidences`, `qa_records`, `releases`, and append-only audit events in atomic transactions.
- **Readable views**: Tooling exports `progress-summary.md` and JSON snapshots from SQLite for human review and Lifecycle Hooks. Markdown manuals remain the authoring source for user-facing content, never the progress database.
- **Stable IDs**: `SCP-xxxx`, `PG-xxxxxx`, `OP-xxxxxx`, `EV-xxxxxx`, `CAP-xxxxxx`, `CLM-xxxxxx`, `QA-xxxxxx`, `REL-YYYYMMDD-xxxx`. Never renumber existing IDs for cosmetic reasons.

## 3. Lifecycle Hooks & Context Drift Prevention

`SKILL.md` wires lightweight lifecycle hooks to `scripts/manual_ops.py hook`:
- **`user-prompt`**: Injects read-only guardrails and top lines of `progress-summary.md` when an active workspace exists.
- **`post-write`**: Reminds the agent to persist state/evidence, validate contracts, and rebuild the section DOCX candidate after completing a feature.
- **`stop`**: Warns if `progress-summary.md` still has `in_progress` or `pending` work without a saved checkpoint.

When running in a host that does not execute `hooks` frontmatter, run `python3 scripts/manual_ops.py hook <event> --workspace <dir>` manually at session boundaries.

## 4. Five-Step Crash & Session Recovery

1. **Re-verify scope & open work**: Read active `scope`, incomplete `OP-xxxxxx` items, and unresolved evidence references from the workspace store.
2. **Audit interrupted operations**: For any `in_progress` operation, check whether expected artifacts or UI changes actually occurred.
3. **Never auto-retry unknown writes**: If an interrupted write action has an uncertain outcome, set `blocker.type = "unknown_write_outcome"` and halt automatic retry until human verification.
4. **Re-establish browser session safely**: Start a fresh Playwright session (manual login if needed) without reading or copying cookie stores.
5. **Reconcile orphan captures**: If a `raw_image` exists on disk with a valid `capture_id`/SHA256 but is missing from the evidence table, reconcile or quarantine it before continuing.
