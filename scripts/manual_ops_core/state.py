"""Single-writer SQLite authority, recoverable operation state, and atomic views.

Mutations use BEGIN IMMEDIATE and commit their audit event with their data.
Readable files are individually atomic projections, never the authority; a failed
export does not undo an already committed mutation. Recovery rebuilds both files.
"""

import hashlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from manual_ops_core.contracts import (
    WRITE_ACTIONS,
    ValidationErrorItem,
    validate_cross_references,
    validate_document,
)
from manual_ops_core.policy import PolicyDecision, evaluate_action


class StateError(Exception):
    """Workspace persistence or operation-state failure."""


class ContractValidationError(StateError):
    def __init__(self, errors: list[ValidationErrorItem]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"{item.code} {item.path}: {item.message}" for item in errors))


class PolicyBlockedError(StateError):
    def __init__(self, decision: PolicyDecision) -> None:
        self.decision = decision
        super().__init__(decision.reason)


_ID_FORMATS = {
    "scope": ("SCP", 4), "page": ("PG", 6), "operation": ("OP", 6),
    "evidence": ("EV", 6), "capture": ("CAP", 6), "claim": ("CLM", 6),
    "qa": ("QA", 6), "section": ("SEC", 6),
}

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS id_sequences (kind TEXT PRIMARY KEY, value INTEGER NOT NULL CHECK(value >= 0))",
    ("CREATE TABLE IF NOT EXISTS scopes (scope_id TEXT NOT NULL, scope_version INTEGER NOT NULL, "
    "document TEXT NOT NULL, PRIMARY KEY(scope_id, scope_version))"),
    ("CREATE TABLE IF NOT EXISTS operations (operation_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, "
    "scope_version INTEGER NOT NULL, module_id TEXT NOT NULL, task_status TEXT NOT NULL, document TEXT NOT NULL, "
    "FOREIGN KEY(scope_id, scope_version) REFERENCES scopes(scope_id, scope_version))"),
    ("CREATE UNIQUE INDEX IF NOT EXISTS one_active_operation ON operations(task_status) "
    "WHERE task_status = 'in_progress'"),
    "CREATE TABLE IF NOT EXISTS evidences (evidence_id TEXT PRIMARY KEY, document TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS qa_records (qa_id TEXT PRIMARY KEY, document TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS releases (release_id TEXT PRIMARY KEY, document TEXT NOT NULL)",
    ("CREATE TABLE IF NOT EXISTS audit_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "timestamp TEXT NOT NULL, event_type TEXT NOT NULL, entity_id TEXT NOT NULL, payload TEXT NOT NULL)"),
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)


@contextmanager
def _transaction(
    workspace_dir: Path, *, write: bool = False, create: bool = False,
) -> Iterator[sqlite3.Connection]:
    path = workspace_dir / "state.sqlite"
    if not create and not path.is_file():
        raise StateError("Workspace is not initialized; call init_workspace first.")
    try:
        with closing(sqlite3.connect(
            path.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw"),
            uri=True, isolation_level=None, timeout=5.0,
        )) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA busy_timeout = 5000")
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
    except sqlite3.Error as exc:
        raise StateError(f"SQLite state error: {exc}") from exc


def _audit(db: sqlite3.Connection, event: str, entity: str, payload: dict[str, Any]) -> None:
    db.execute(
        "INSERT INTO audit_events(timestamp, event_type, entity_id, payload) VALUES (?, ?, ?, ?)",
        (_now(), event, entity, _json(payload)),
    )


def _validate(kind: str, document: dict[str, Any]) -> None:
    errors = validate_document(kind, document)
    if errors:
        raise ContractValidationError(errors)


def _reserve_ids(db: sqlite3.Connection, document: dict[str, Any]) -> None:
    # Imported documents reserve their IDs too, so generated IDs cannot collide.
    for kind in _ID_FORMATS:
        identifier = document.get(f"{kind}_id")
        if identifier is not None:
            db.execute(
                "INSERT INTO id_sequences(kind, value) VALUES (?, ?) "
                "ON CONFLICT(kind) DO UPDATE SET value = MAX(value, excluded.value)",
                (kind, int(identifier.rsplit("-", 1)[1])),
            )


def _active_scope(db: sqlite3.Connection, scope_id: str | None = None) -> dict[str, Any] | None:
    if scope_id is not None:
        row = db.execute(
            "SELECT document FROM scopes WHERE scope_id=? ORDER BY scope_version DESC LIMIT 1", (scope_id,),
        ).fetchone()
    else:
        active = db.execute("SELECT value FROM meta WHERE key='active_scope'").fetchone()
        if active is None:
            return None
        key = json.loads(active["value"])
        row = db.execute(
            "SELECT document FROM scopes WHERE scope_id=? AND scope_version=?", tuple(key),
        ).fetchone()
    return json.loads(row["document"]) if row else None


def _documents(db: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    # Only fixed table names from this module are passed, never user input.
    return [json.loads(row["document"]) for row in db.execute(f"SELECT document FROM {table} ORDER BY rowid")]


def _load_operation(db: sqlite3.Connection, operation_id: str) -> dict[str, Any]:
    row = db.execute("SELECT document FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
    if row is None:
        raise StateError(f"Operation {operation_id} does not exist.")
    return json.loads(row["document"])


def _validate_operation(db: sqlite3.Connection, document: dict[str, Any]) -> None:
    _validate("operation", document)
    row = db.execute(
        "SELECT document FROM scopes WHERE scope_id=? AND scope_version=?",
        (document["scope_id"], document["scope_version"]),
    ).fetchone()
    if row is None:
        raise ContractValidationError([ValidationErrorItem(
            "XREF_SCOPE_MISMATCH", "/scope_id", "Operation must reference a registered scope ID and version.",
        )])
    scope = json.loads(row["document"])
    if document["verification_level"] == "outcome_verified" and (
        document["requires_write"] or document["action_category"] in WRITE_ACTIONS
    ):
        decision = evaluate_action(scope, action_category=document["action_category"], requires_write=True)
        if not decision.allowed:
            raise PolicyBlockedError(decision)
    evidences = _documents(db, "evidences")
    errors = validate_cross_references(scope, [document], evidences, [], [])
    if errors:
        raise ContractValidationError(errors)
    if document["verification_level"] == "outcome_verified" and (
        document["requires_write"] or document["action_category"] in WRITE_ACTIONS
    ):
        # The contract checks the explicit flag; categories must not bypass it.
        evidence_ids = set(document["evidence_ids"])
        if not any(ev["evidence_id"] in evidence_ids and ev["evidence_type"] == "observed_action"
                   for ev in evidences):
            raise ContractValidationError([ValidationErrorItem(
                "XREF_OUTCOME_NEEDS_OBSERVED_ACTION", "/evidence_ids",
                "Write outcome verification requires observed_action evidence.",
            )])


def _check_idle(db: sqlite3.Connection, except_id: str | None = None) -> None:
    row = db.execute("SELECT operation_id FROM operations WHERE task_status='in_progress'").fetchone()
    if row is not None and row["operation_id"] != except_id:
        raise StateError(f"Operation {row['operation_id']} is already in_progress; finish or recover it first.")


def _save_operation(db: sqlite3.Connection, document: dict[str, Any], event: str) -> None:
    if document["task_status"] == "in_progress":
        _check_idle(db, document["operation_id"])
    db.execute(
        "INSERT INTO operations(operation_id, scope_id, scope_version, module_id, task_status, document) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(operation_id) DO UPDATE SET "
        "scope_id=excluded.scope_id, scope_version=excluded.scope_version, module_id=excluded.module_id, "
        "task_status=excluded.task_status, document=excluded.document",
        (document["operation_id"], document["scope_id"], document["scope_version"],
         document["module_id"], document["task_status"], _json(document)),
    )
    _reserve_ids(db, document)
    _audit(db, event, document["operation_id"], document)


def init_workspace(workspace_dir: Path) -> Path:
    """Initialize an external workspace without resetting data or sequences."""
    workspace_dir.mkdir(parents=True, exist_ok=True)
    for name in ("manuals", "screenshots", "releases", "exports"):
        (workspace_dir / name).mkdir(exist_ok=True)
    with _transaction(workspace_dir, write=True, create=True) as db:
        for statement in _SCHEMA:
            db.execute(statement)
        version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if version is None:
            db.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '1')")
            _audit(db, "workspace_initialized", "workspace", {"schema_version": 1})
        elif version["value"] != "1":
            raise StateError("Unsupported workspace schema version.")
    export_readable_views(workspace_dir)
    return workspace_dir / "state.sqlite"


def next_id(workspace_dir: Path, kind: str) -> str:
    if kind not in _ID_FORMATS:
        raise StateError(f"Unsupported ID kind: {kind!r}")
    with _transaction(workspace_dir, write=True) as db:
        db.execute("INSERT INTO id_sequences(kind, value) VALUES (?, 1) "
                   "ON CONFLICT(kind) DO UPDATE SET value=value+1", (kind,))
        value = db.execute("SELECT value FROM id_sequences WHERE kind=?", (kind,)).fetchone()[0]
        prefix, width = _ID_FORMATS[kind]
        identifier = f"{prefix}-{value:0{width}d}"
        _audit(db, "id_allocated", identifier, {"kind": kind, "value": value})
    return identifier


def register_scope(workspace_dir: Path, scope_doc: dict[str, Any]) -> dict[str, Any]:
    _validate("scope", scope_doc)
    with _transaction(workspace_dir, write=True) as db:
        db.execute("INSERT INTO scopes(scope_id, scope_version, document) VALUES (?, ?, ?)",
                   (scope_doc["scope_id"], scope_doc["scope_version"], _json(scope_doc)))
        db.execute("INSERT INTO meta(key, value) VALUES ('active_scope', ?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (_json([scope_doc["scope_id"], scope_doc["scope_version"]]),))
        _reserve_ids(db, scope_doc)
        _audit(db, "scope_registered", scope_doc["scope_id"], scope_doc)
    export_readable_views(workspace_dir)
    return json.loads(_json(scope_doc))


def get_active_scope(workspace_dir: Path, scope_id: str | None = None) -> dict[str, Any] | None:
    with _transaction(workspace_dir) as db:
        return _active_scope(db, scope_id)


def list_evidences(workspace_dir: Path) -> list[dict[str, Any]]:
    with _transaction(workspace_dir) as db:
        return _documents(db, "evidences")


def register_evidence(workspace_dir: Path, evidence_doc: dict[str, Any], *,
                      existing_only: bool = False) -> dict[str, Any]:
    _validate("evidence", evidence_doc)
    with _transaction(workspace_dir, write=True) as db:
        eid = evidence_doc["evidence_id"]
        row = db.execute("SELECT document FROM evidences WHERE evidence_id=?", (eid,)).fetchone()
        if row is None:
            if existing_only:
                return json.loads(_json(evidence_doc))
            db.execute("INSERT INTO evidences(evidence_id, document) VALUES (?, ?)", (eid, _json(evidence_doc)))
            _reserve_ids(db, evidence_doc)
            event = "evidence_registered"
        else:
            original = json.loads(row["document"])
            prior = original["derived_images"]
            updated = evidence_doc["derived_images"]
            if (original != {**evidence_doc, "derived_images": prior}
                    or len(updated) <= len(prior) or updated[:len(prior)] != prior
                    or len({img["path"] for img in updated}) != len(updated)):
                raise StateError(f"Evidence {eid} only accepts appended, distinct derived images.")
            db.execute("UPDATE evidences SET document=? WHERE evidence_id=?", (_json(evidence_doc), eid))
            event = "evidence_images_appended"
        _audit(db, event, eid, evidence_doc)
    export_readable_views(workspace_dir)
    return json.loads(_json(evidence_doc))


def upsert_operation(workspace_dir: Path, op_doc: dict[str, Any]) -> dict[str, Any]:
    with _transaction(workspace_dir, write=True) as db:
        _validate_operation(db, op_doc)
        _save_operation(db, op_doc, "operation_upserted")
    export_readable_views(workspace_dir)
    return json.loads(_json(op_doc))


def get_operation(workspace_dir: Path, operation_id: str) -> dict[str, Any] | None:
    with _transaction(workspace_dir) as db:
        row = db.execute("SELECT document FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
        return json.loads(row["document"]) if row is not None else None


def claim_next_operation(
    workspace_dir: Path, scope_id: str | None = None, module_id: str | None = None,
) -> dict[str, Any] | None:
    with _transaction(workspace_dir, write=True) as db:
        _check_idle(db)
        scope = _active_scope(db, scope_id)
        if scope is None:
            return None
        row = db.execute(
            "SELECT document FROM operations WHERE scope_id=? AND scope_version=? AND task_status='pending' "
            "AND (? IS NULL OR module_id=?) ORDER BY rowid LIMIT 1",
            (scope["scope_id"], scope["scope_version"], module_id, module_id),
        ).fetchone()
        if row is None:
            return None
        document = json.loads(row["document"])
        document.update(task_status="in_progress", updated_at=_now())
        _validate_operation(db, document)
        _save_operation(db, document, "operation_claimed")
    export_readable_views(workspace_dir)
    return document


def record_operation_outcome(
    workspace_dir: Path,
    operation_id: str,
    *,
    task_status: str,
    verification_level: str,
    gaps: list[str] | None = None,
    blocker: dict[str, Any] | None = None,
    evidence_ids: list[str] | None = None,
    na_reason: str | None = None,
    section_id: str | None = None,
) -> dict[str, Any]:
    """Replace outcome fields; omitted gaps/evidence/section retain saved values.

    blocker and na_reason describe the new status and default to null, allowing
    a previously blocked operation to be explicitly resolved by its caller.
    """
    with _transaction(workspace_dir, write=True) as db:
        document = _load_operation(db, operation_id)
        document.update(task_status=task_status, verification_level=verification_level,
                        blocker=blocker, na_reason=na_reason, updated_at=_now())
        for name, value in (("gaps", gaps), ("evidence_ids", evidence_ids), ("section_id", section_id)):
            if value is not None:
                document[name] = value
        _validate_operation(db, document)
        _save_operation(db, document, "operation_outcome_recorded")
    export_readable_views(workspace_dir)
    return document


def record_policy_block(
    workspace_dir: Path, operation_id: str, decision: PolicyDecision,
) -> dict[str, Any]:
    if decision.allowed:
        raise StateError("An allowed policy decision cannot be recorded as a block.")
    with _transaction(workspace_dir, write=True) as db:
        document = _load_operation(db, operation_id)
        document.update(task_status="blocked", blocker=decision.blocker_suggestion, updated_at=_now())
        gap = decision.gap_suggestion
        if gap and gap not in document["gaps"]:
            document["gaps"].append(gap)
        _validate_operation(db, document)
        _save_operation(db, document, "operation_policy_blocked")
    export_readable_views(workspace_dir)
    return document


def _coverage(db: sqlite3.Connection, scope_id: str | None = None) -> dict[str, Any]:
    scope = _active_scope(db, scope_id)
    operations = [] if scope is None else [
        json.loads(row["document"]) for row in db.execute(
            "SELECT document FROM operations WHERE scope_id=? AND scope_version=? ORDER BY rowid",
            (scope["scope_id"], scope["scope_version"]),
        )
    ]
    total = len(operations)
    declared_modules = scope["modules"] if scope is not None else []
    ops_by_module: dict[str, list[dict[str, Any]]] = {}
    observed_module_states: set[tuple[str, str]] = set()
    for op in operations:
        ops_by_module.setdefault(op["module_id"], []).append(op)
        observed_module_states.add((op["module_id"], op["page_state"]))

    registered_modules: list[str] = []
    unregistered_modules: list[str] = []
    missing_expected_page_states: list[dict[str, str]] = []
    module_coverage: dict[str, dict[str, Any]] = {}

    for mod in declared_modules:
        mod_id = mod["module_id"]
        mod_ops = ops_by_module.get(mod_id, [])
        if mod_ops:
            registered_modules.append(mod_id)
        else:
            unregistered_modules.append(mod_id)
        mod_missing_states = [
            ps for ps in mod["expected_page_states"] if (mod_id, ps) not in observed_module_states
        ]
        for ps in mod_missing_states:
            missing_expected_page_states.append({"module_id": mod_id, "page_state": ps})
        module_coverage[mod_id] = {
            "total_operations": len(mod_ops),
            "completed_operations": sum(op["task_status"] == "completed" for op in mod_ops),
            "registered": bool(mod_ops),
            "missing_expected_page_states": mod_missing_states,
        }

    denominator = total + len(missing_expected_page_states)
    result: dict[str, Any] = {
        "scope_id": scope["scope_id"] if scope else None,
        "scope_version": scope["scope_version"] if scope else None,
        "navigation_discovery": scope["navigation_discovery"] if scope else "not_started",
        "declared_modules_count": len(declared_modules),
        "registered_modules_count": len(registered_modules),
        "unregistered_modules": unregistered_modules,
        "missing_expected_page_states": missing_expected_page_states,
        "module_coverage": module_coverage,
        "total_operations": total,
        "denominator_operations": denominator,
    }
    for status in ("completed", "in_progress", "pending", "blocked", "not_applicable"):
        result[f"{status}_operations"] = sum(op["task_status"] == status for op in operations)
    for level in ("ui_observed", "outcome_verified"):
        result[f"{level}_operations"] = sum(op["verification_level"] == level for op in operations)
    result["unresolved_gaps"] = sum(len(op["gaps"]) for op in operations)
    # Rates use all operation units plus undeclared/missing expected page states in declared modules.
    result["page_inspection_rate"] = (
        (result["ui_observed_operations"] + result["outcome_verified_operations"]) / denominator
        if denominator else 0.0
    )
    result["outcome_verification_rate"] = (
        result["outcome_verified_operations"] / denominator if denominator else 0.0
    )
    if result["navigation_discovery"] != "complete" or unregistered_modules:
        result["system_completion_pct"] = None
    else:
        result["system_completion_pct"] = (
            100.0 * result["completed_operations"] / denominator if denominator else 0.0
        )
    return result


def compute_coverage(workspace_dir: Path, scope_id: str | None = None) -> dict[str, Any]:
    with _transaction(workspace_dir) as db:
        return _coverage(db, scope_id)


def _atomic_write(path: Path, text: str) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def export_readable_views(workspace_dir: Path) -> tuple[Path, Path]:
    """Serialize exporters with writers; each file is replaced atomically.

    The two replacements are not a multi-file transaction. SQLite remains the
    authority when a crash falls between replacements; recovery regenerates both.
    """
    summary = workspace_dir / "progress-summary.md"
    snapshot = workspace_dir / "pages-snapshot.json"
    with _transaction(workspace_dir, write=True) as db:
        coverage = _coverage(db)
        data = {
            "active_scope": _active_scope(db), "coverage": coverage,
            "scopes": _documents(db, "scopes"), "operations": _documents(db, "operations"),
            "evidences": _documents(db, "evidences"), "qa_records": _documents(db, "qa_records"),
            "releases": _documents(db, "releases"),
        }
        lines = ["# Workspace progress", "", "Source: state.sqlite", ""]
        lines.extend(f"{key}: {value}" for key, value in coverage.items())
        _atomic_write(summary, "\n".join(lines) + "\n")
        _atomic_write(snapshot, json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    return summary, snapshot


def recover_workspace(workspace_dir: Path) -> dict[str, Any]:
    """Reconcile interruptions without executing actions or deleting captures."""
    with _transaction(workspace_dir, write=True) as db:
        scope = _active_scope(db)
        operations = _documents(db, "operations")
        evidences = _documents(db, "evidences")
        blocked_writes = []
        resumable_reads = []
        for operation in operations:
            if operation["task_status"] != "in_progress":
                continue
            if operation["requires_write"] or operation["action_category"] in WRITE_ACTIONS:
                reason = "Interrupted write has an unknown outcome; automatic retry is prohibited."
                operation.update(task_status="blocked", updated_at=_now(), blocker={
                    "type": "unknown_write_outcome", "reason": reason, "attempts": [],
                    "resume_when": "Human verification establishes the prior write outcome and authorizes the next step.",
                })
                if reason not in operation["gaps"]:
                    operation["gaps"].append(reason)
                # Dangling evidence is reported below rather than preventing safe blocking.
                _validate("operation", operation)
                _save_operation(db, operation, "interrupted_write_blocked")
                blocked_writes.append(operation)
            else:
                resumable_reads.append(operation)
        evidence_ids = {ev["evidence_id"] for ev in evidences}
        dangling = [
            {"operation_id": op["operation_id"], "evidence_id": evidence_id}
            for op in operations for evidence_id in op["evidence_ids"] if evidence_id not in evidence_ids
        ]
        registered_paths = {
            (workspace_dir / image["path"]).resolve()
            for evidence in evidences for image in [evidence["raw_image"], *evidence["derived_images"]]
        }
        orphans = []
        for path in sorted((workspace_dir / "screenshots").rglob("*")):
            if (path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg"}
                    and path.resolve() not in registered_paths):
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                orphans.append({"path": path.relative_to(workspace_dir).as_posix(), "sha256": digest})
        report = {
            "active_scope": scope,
            "unfinished_operations": [op for op in operations if op["task_status"] not in {"completed", "not_applicable"}],
            "blocked_write_operations": blocked_writes,
            "resumable_read_only_operations": resumable_reads,
            "dangling_evidence_refs": dangling, "orphan_captures": orphans,
        }
    export_readable_views(workspace_dir)
    return report


def list_audit_events(workspace_dir: Path) -> list[dict[str, Any]]:
    with _transaction(workspace_dir) as db:
        return [
            {**dict(row), "payload": json.loads(row["payload"])}
            for row in db.execute("SELECT * FROM audit_events ORDER BY event_id")
        ]
