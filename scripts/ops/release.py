"""Immutable release staging, layout QA recording, atomic current.json promotion, recovery, and sanitized export."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import tempfile
from typing import Any

from ops import CONTRACT_VERSION, EXIT_CAPABILITY, EXIT_CONTRACT, EXIT_INTEGRITY
from ops.contracts import validate_document
from ops.images import ImageIntegrityError, ensure_workspace_relative, sha256_file
from ops.sanitize import scan_directory_detailed


class ReleaseError(Exception):
    """Raised when release integrity, immutability, or export checks fail."""

    exit_code = EXIT_INTEGRITY


class ReleaseContractError(ReleaseError):
    """Raised when a release or QA document violates contract schemas or promotion gates."""

    exit_code = EXIT_CONTRACT


class RendererUnavailableError(ReleaseError):
    """Raised when optional external DOCX/PDF layout renderers are unavailable."""

    exit_code = EXIT_CAPABILITY


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(_json_dumps(payload))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _sync_sqlite(
    workspace_dir: Path,
    *,
    releases: list[dict[str, Any]] | None = None,
    qa_doc: dict[str, Any] | None = None,
    audit_events: list[tuple[str, str, dict[str, Any]]] | None = None,
) -> None:
    db_path = workspace_dir / "state.sqlite"
    if not db_path.is_file():
        return
    with closing(
        sqlite3.connect(db_path.resolve().as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=5.0)
    ) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 5000")
        db.execute("BEGIN IMMEDIATE")
        try:
            if qa_doc is not None:
                db.execute(
                    "INSERT INTO qa_records(qa_id, document) VALUES (?, ?) "
                    "ON CONFLICT(qa_id) DO UPDATE SET document=excluded.document",
                    (qa_doc["qa_id"], json.dumps(qa_doc, ensure_ascii=False, sort_keys=True)),
                )
            for rel in releases or []:
                db.execute(
                    "INSERT INTO releases(release_id, document) VALUES (?, ?) "
                    "ON CONFLICT(release_id) DO UPDATE SET document=excluded.document",
                    (rel["release_id"], json.dumps(rel, ensure_ascii=False, sort_keys=True)),
                )
            for event_type, entity_id, payload in audit_events or []:
                db.execute(
                    "INSERT INTO audit_events(timestamp, event_type, entity_id, payload) VALUES (?, ?, ?, ?)",
                    (_utc_now(), event_type, entity_id, json.dumps(payload, ensure_ascii=False, sort_keys=True)),
                )
            db.execute("COMMIT")
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise


def _validate_or_raise(kind: str, payload: dict[str, Any]) -> None:
    errors = validate_document(kind, payload)
    if errors:
        raise ReleaseContractError("; ".join(f"{e.code} {e.path}: {e.message}" for e in errors))


def _load_release_json(workspace_dir: Path, release_id: str) -> tuple[Path, dict[str, Any]]:
    rel_file = workspace_dir / "releases" / release_id / "release.json"
    if not rel_file.is_file():
        raise ReleaseError(f"Release manifest not found: {rel_file}")
    try:
        loaded = json.loads(rel_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"Failed to read release manifest {rel_file}: {exc}") from exc
    return rel_file, loaded


def stage_candidate_release(
    workspace_dir: Path,
    *,
    release_id: str,
    scope: dict[str, Any],
    coverage_summary: dict[str, Any],
    explicit_gaps: list[dict[str, str]],
    sources: list[dict[str, str]],
    artifact_files: list[tuple[str, Path]],
    allow_with_gaps: bool = False,
) -> dict[str, Any]:
    """Create an immutable candidate release directory and verify copied artifact hashes."""
    ws = workspace_dir.resolve()
    if not ws.is_dir():
        raise ReleaseError(f"Workspace directory not found: {ws}")
    if not artifact_files:
        raise ReleaseContractError("artifact_files must contain at least one artifact.")

    release_dir = ws / "releases" / release_id
    if release_dir.exists():
        raise ReleaseError(f"Release directory already exists and is immutable: {release_dir}")

    release_dir.mkdir(parents=True, exist_ok=False)
    try:
        artifacts: list[dict[str, str]] = []
        seen_names: set[str] = set()
        for fmt, src_path in artifact_files:
            try:
                ensure_workspace_relative(ws, src_path)
            except ImageIntegrityError as exc:
                raise ReleaseError(f"Artifact source escapes workspace: {src_path}") from exc
            src_abs = src_path.resolve()
            if not src_abs.is_file():
                raise ReleaseError(f"Artifact file not found: {src_abs}")
            if src_abs.name in seen_names:
                raise ReleaseError(f"Duplicate artifact filename in release: {src_abs.name}")
            seen_names.add(src_abs.name)

            expected_sha = sha256_file(src_abs)
            dest = release_dir / src_abs.name
            shutil.copy2(src_abs, dest)
            actual_sha = sha256_file(dest)
            if actual_sha != expected_sha:
                raise ReleaseError(f"Copied artifact SHA256 mismatch for {src_abs.name}.")
            artifacts.append(
                {
                    "format": fmt,
                    "path": f"releases/{release_id}/{src_abs.name}",
                    "sha256": actual_sha,
                }
            )

        projected_cov = {
            "total_operations": int(coverage_summary["total_operations"]),
            "completed_operations": int(coverage_summary["completed_operations"]),
            "outcome_verified_operations": int(coverage_summary["outcome_verified_operations"]),
            "unresolved_gaps": int(coverage_summary["unresolved_gaps"]),
            "blocked_operations": int(coverage_summary["blocked_operations"]),
            "navigation_discovery": str(coverage_summary["navigation_discovery"]),
        }

        release_doc: dict[str, Any] = {
            "contract_version": CONTRACT_VERSION,
            "release_id": release_id,
            "scope_id": scope["scope_id"],
            "scope_version": int(scope["scope_version"]),
            "lifecycle": "candidate",
            "release_dir": f"releases/{release_id}",
            "created_at": _utc_now(),
            "supersedes": None,
            "coverage_summary": projected_cov,
            "explicit_gaps": list(explicit_gaps),
            "sources": list(sources),
            "artifacts": artifacts,
            "qa_ref": None,
            "allow_with_gaps": bool(allow_with_gaps),
        }
        _validate_or_raise("release", release_doc)
        _atomic_write_json(release_dir / "release.json", release_doc)
        _sync_sqlite(
            ws,
            releases=[release_doc],
            audit_events=[("release_staged", release_id, release_doc)],
        )
        return release_doc
    except Exception:
        shutil.rmtree(release_dir, ignore_errors=True)
        raise


def render_docx_pages(docx_path: Path, output_dir: Path) -> dict[str, Any]:
    """Render DOCX pages to PNGs via optional LibreOffice + pdftoppm/PyMuPDF."""
    soffice = shutil.which("libreoffice") or shutil.which("soffice")
    pdftoppm = shutil.which("pdftoppm")
    has_fitz = importlib.util.find_spec("fitz") is not None

    if not soffice or (not pdftoppm and not has_fitz):
        raise RendererUnavailableError(
            "Layout renderer unavailable: requires libreoffice/soffice plus pdftoppm or PyMuPDF."
        )
    if not docx_path.is_file():
        raise ReleaseError(f"DOCX artifact not found for rendering: {docx_path}")

    output_dir.mkdir(parents=True, exist_ok=True)
    ver_proc = subprocess.run([soffice, "--version"], capture_output=True, text=True, check=False)
    renderer_version = (ver_proc.stdout or ver_proc.stderr).strip() or None

    with tempfile.TemporaryDirectory() as tmp_pdf_dir:
        conv = subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp_pdf_dir, str(docx_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if conv.returncode != 0:
            raise ReleaseError(f"LibreOffice conversion failed: {conv.stderr.strip()}")
        pdf_path = Path(tmp_pdf_dir) / f"{docx_path.stem}.pdf"
        if not pdf_path.is_file():
            raise ReleaseError(f"Expected rendered PDF missing: {pdf_path}")

        rendered_pngs: list[Path] = []
        if pdftoppm:
            prefix = output_dir / "page"
            ppm = subprocess.run(
                [pdftoppm, "-png", "-r", "150", str(pdf_path), str(prefix)],
                capture_output=True,
                text=True,
                check=False,
            )
            if ppm.returncode != 0:
                raise ReleaseError(f"pdftoppm failed: {ppm.stderr.strip()}")
            rendered_pngs = sorted(output_dir.glob("page-*.png"))
        else:
            import fitz  # type: ignore[import-not-found]

            with fitz.open(str(pdf_path)) as pdf_doc:
                for idx, page in enumerate(pdf_doc, start=1):
                    out_png = output_dir / f"page-{idx:03d}.png"
                    pix = page.get_pixmap(dpi=150)
                    pix.save(str(out_png))
                    rendered_pngs.append(out_png)

    return {
        "engine": "libreoffice",
        "version": renderer_version,
        "os_platform": platform.platform(),
        "page_count": len(rendered_pngs),
        "rendered_images": [str(p) for p in rendered_pngs],
    }


def record_layout_qa(
    workspace_dir: Path,
    *,
    qa_id: str,
    release_id: str,
    artifact_path: Path,
    renderer_engine: str,
    renderer_version: str | None,
    os_platform: str,
    fonts_note: str | None,
    pages: list[dict[str, Any]],
    verdict: str,
) -> dict[str, Any]:
    """Record layout QA verdict for a candidate release and link qa_ref."""
    ws = workspace_dir.resolve()
    rel_file, release_doc = _load_release_json(ws, release_id)
    release_dir = (ws / "releases" / release_id).resolve()

    art_abs = artifact_path.resolve()
    try:
        art_abs.relative_to(release_dir)
        art_rel = ensure_workspace_relative(ws, art_abs)
    except (ValueError, ImageIntegrityError) as exc:
        raise ReleaseError(f"QA artifact must reside inside releases/{release_id}/: {artifact_path}") from exc
    if not art_abs.is_file():
        raise ReleaseError(f"QA artifact file not found: {art_abs}")

    artifact_sha = sha256_file(art_abs)
    qa_doc: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "qa_id": qa_id,
        "release_id": release_id,
        "artifact_path": art_rel,
        "artifact_sha256": artifact_sha,
        "renderer": {
            "engine": renderer_engine,
            "version": renderer_version,
            "os_platform": os_platform,
            "fonts_note": fonts_note,
        },
        "page_count": len(pages),
        "verdict": verdict,
        "pages": list(pages),
        "checked_at": _utc_now(),
    }
    _validate_or_raise("qa", qa_doc)

    updated_release = dict(release_doc)
    updated_release["qa_ref"] = {
        "qa_id": qa_id,
        "artifact_sha256": artifact_sha,
        "verdict": verdict,
    }
    _validate_or_raise("release", updated_release)

    _atomic_write_json(release_dir / "qa.json", qa_doc)
    _atomic_write_json(rel_file, updated_release)
    _sync_sqlite(
        ws,
        releases=[updated_release],
        qa_doc=qa_doc,
        audit_events=[("qa_recorded", qa_id, qa_doc)],
    )
    return qa_doc


def promote_release(workspace_dir: Path, *, release_id: str) -> dict[str, Any]:
    """Verify all release gates and atomically switch current.json to release_id."""
    ws = workspace_dir.resolve()
    rel_file, release_doc = _load_release_json(ws, release_id)

    if release_doc.get("lifecycle") != "candidate":
        raise ReleaseContractError(
            f"Only candidate releases can be promoted; {release_id} has lifecycle {release_doc.get('lifecycle')!r}."
        )

    # Verify sources on disk have not changed
    for src in release_doc["sources"]:
        src_abs = (ws / src["path"]).resolve()
        try:
            ensure_workspace_relative(ws, src_abs)
        except ImageIntegrityError as exc:
            raise ReleaseError(f"Source path escapes workspace: {src['path']}") from exc
        if not src_abs.is_file() or sha256_file(src_abs) != src["sha256"]:
            raise ReleaseError(f"Source changed or missing since candidate staging: {src['path']}")

    # Verify artifacts on disk have not been tampered with
    live_artifact_hashes: set[str] = set()
    for art in release_doc["artifacts"]:
        art_abs = (ws / art["path"]).resolve()
        try:
            ensure_workspace_relative(ws, art_abs)
        except ImageIntegrityError as exc:
            raise ReleaseError(f"Artifact path escapes workspace: {art['path']}") from exc
        if not art_abs.is_file() or sha256_file(art_abs) != art["sha256"]:
            raise ReleaseError(f"Release artifact tampered or missing: {art['path']}")
        live_artifact_hashes.add(art["sha256"])

    # Verify QA gate
    qa_ref = release_doc.get("qa_ref")
    if not isinstance(qa_ref, dict) or qa_ref.get("verdict") != "passed":
        raise ReleaseContractError(
            f"Cannot promote {release_id}: requires qa_ref with verdict 'passed'."
        )
    qa_file = ws / "releases" / release_id / "qa.json"
    if not qa_file.is_file():
        raise ReleaseError(f"Cannot promote {release_id}: qa.json is missing.")
    qa_doc = json.loads(qa_file.read_text(encoding="utf-8"))
    _validate_or_raise("qa", qa_doc)
    if (
        qa_doc["qa_id"] != qa_ref["qa_id"]
        or qa_doc["verdict"] != "passed"
        or qa_doc["artifact_sha256"] != qa_ref["artifact_sha256"]
        or qa_doc["artifact_sha256"] not in live_artifact_hashes
    ):
        raise ReleaseContractError(f"QA record mismatch for {release_id}; promotion rejected.")

    cov = release_doc["coverage_summary"]
    if cov["unresolved_gaps"] > 0 and (not release_doc["allow_with_gaps"] or not release_doc["explicit_gaps"]):
        raise ReleaseContractError(
            f"Cannot promote {release_id} with unresolved_gaps > 0 without allow_with_gaps=True and explicit_gaps."
        )

    current_ptr_file = ws / "current.json"
    previous_release_id: str | None = None
    if current_ptr_file.is_file():
        prev_ptr = json.loads(current_ptr_file.read_text(encoding="utf-8"))
        prev_id = prev_ptr.get("release_id")
        if isinstance(prev_id, str) and prev_id != release_id:
            previous_release_id = prev_id

    promoted_doc = dict(release_doc)
    promoted_doc["lifecycle"] = "current"
    promoted_doc["supersedes"] = previous_release_id
    _validate_or_raise("release", promoted_doc)

    pointer_payload = {
        "contract_version": CONTRACT_VERSION,
        "release_id": release_id,
        "scope_id": promoted_doc["scope_id"],
        "scope_version": promoted_doc["scope_version"],
        "release_dir": promoted_doc["release_dir"],
        "switched_at": _utc_now(),
        "previous_release_id": previous_release_id,
    }
    _atomic_write_json(current_ptr_file, pointer_payload)

    updated_releases: list[dict[str, Any]] = []
    if previous_release_id is not None:
        prev_file, prev_doc = _load_release_json(ws, previous_release_id)
        if prev_doc.get("lifecycle") != "archived":
            prev_archived = dict(prev_doc)
            prev_archived["lifecycle"] = "archived"
            _validate_or_raise("release", prev_archived)
            _atomic_write_json(prev_file, prev_archived)
            updated_releases.append(prev_archived)

    _atomic_write_json(rel_file, promoted_doc)
    updated_releases.append(promoted_doc)
    _sync_sqlite(
        ws,
        releases=updated_releases,
        audit_events=[("release_promoted", release_id, pointer_payload)],
    )
    return promoted_doc


def recover_release_state(workspace_dir: Path) -> dict[str, Any]:
    """Reconcile release manifests using current.json as the single visibility source of truth."""
    ws = workspace_dir.resolve()
    current_ptr_file = ws / "current.json"
    active_release_id: str | None = None
    previous_release_id: str | None = None
    if current_ptr_file.is_file():
        ptr = json.loads(current_ptr_file.read_text(encoding="utf-8"))
        active_release_id = ptr.get("release_id")
        previous_release_id = ptr.get("previous_release_id")

    releases_root = ws / "releases"
    reconciled_ids: list[str] = []
    reconciled_docs: list[dict[str, Any]] = []
    candidates: list[str] = []

    if releases_root.is_dir():
        for rel_file in sorted(releases_root.glob("*/release.json")):
            rel_doc = json.loads(rel_file.read_text(encoding="utf-8"))
            rid = rel_doc["release_id"]
            lifecycle = rel_doc["lifecycle"]

            if active_release_id is not None and rid == active_release_id:
                if lifecycle != "current":
                    fixed = dict(rel_doc)
                    fixed["lifecycle"] = "current"
                    if fixed.get("supersedes") is None and previous_release_id and previous_release_id != rid:
                        fixed["supersedes"] = previous_release_id
                    _validate_or_raise("release", fixed)
                    _atomic_write_json(rel_file, fixed)
                    reconciled_ids.append(rid)
                    reconciled_docs.append(fixed)
            elif active_release_id is not None and (lifecycle == "current" or rid == previous_release_id):
                if lifecycle != "archived":
                    fixed = dict(rel_doc)
                    fixed["lifecycle"] = "archived"
                    _validate_or_raise("release", fixed)
                    _atomic_write_json(rel_file, fixed)
                    reconciled_ids.append(rid)
                    reconciled_docs.append(fixed)
            elif lifecycle == "candidate":
                candidates.append(rid)

    if reconciled_docs:
        _sync_sqlite(
            ws,
            releases=reconciled_docs,
            audit_events=[
                (
                    "release_recovered",
                    active_release_id or "none",
                    {"active_release_id": active_release_id, "reconciled_releases": reconciled_ids},
                )
            ],
        )

    return {
        "active_release_id": active_release_id,
        "reconciled_releases": reconciled_ids,
        "candidates": candidates,
    }


def export_public_bundle(workspace_dir: Path, *, release_id: str, export_dir: Path) -> dict[str, Any]:
    """Allowlist-copy registered release artifacts + manifests and enforce sanitize-check."""
    ws = workspace_dir.resolve()
    rel_file, release_doc = _load_release_json(ws, release_id)
    dest_root = export_dir.resolve()
    if dest_root.exists():
        if not dest_root.is_dir():
            raise ReleaseError(f"Export path exists and is not a directory: {dest_root}")
        if any(dest_root.iterdir()):
            raise ReleaseError(f"Export directory already exists and is non-empty: {dest_root}")
    dest_root.parent.mkdir(parents=True, exist_ok=True)
    tmp_root = Path(tempfile.mkdtemp(prefix=".manual-ops-export-", dir=dest_root.parent))

    exported_files: list[dict[str, str]] = []
    copy_specs: list[tuple[Path, str | None]] = [(rel_file, None)]
    qa_file = ws / "releases" / release_id / "qa.json"
    if qa_file.is_file():
        copy_specs.append((qa_file, None))
    for art in release_doc["artifacts"]:
        copy_specs.append(((ws / art["path"]).resolve(), art["sha256"]))

    try:
        for src_abs, expected_sha in copy_specs:
            if not src_abs.is_file():
                raise ReleaseError(f"Release file missing during export: {src_abs}")
            actual_src_sha = sha256_file(src_abs)
            if expected_sha is not None and actual_src_sha != expected_sha:
                raise ReleaseError(f"Artifact SHA256 mismatch during export: {src_abs.name}")
            dst = tmp_root / src_abs.name
            shutil.copy2(src_abs, dst)
            copied_sha = sha256_file(dst)
            if copied_sha != actual_src_sha:
                raise ReleaseError(f"Copied file SHA256 mismatch: {dst.name}")
            exported_files.append({"path": dst.name, "sha256": copied_sha})

        scan_result = scan_directory_detailed(tmp_root)
        findings = scan_result["findings"]
        if findings:
            summary = "; ".join(f"{f.rule} ({f.path})" for f in findings[:5])
            raise ReleaseError(f"Export bundle failed sanitization check: {summary}")

        if dest_root.exists():
            dest_root.rmdir()
        os.replace(tmp_root, dest_root)
    except Exception:
        shutil.rmtree(tmp_root, ignore_errors=True)
        raise

    manual_review_required = scan_result["manual_review_required"]
    return {
        "release_id": release_id,
        "export_dir": str(dest_root),
        "exported_files": exported_files,
        "text_sanitized": True,
        "manual_review_required": manual_review_required,
        "sanitized": not manual_review_required,
    }
