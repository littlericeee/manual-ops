"""Optional per-module PRD import, indexing, and on-demand reference reading."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from ops import CONTRACT_VERSION, EXIT_CONTRACT, workspace_locked
from ops.contracts import validate_document

MODULE_ID_RE = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9._-]+$")
PRD_ID_RE = re.compile(r"^PRD-([0-9]{6,})$")
HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
DOCX_HEADING_STYLE_RE = re.compile(r"^Heading\s+([1-6])$", re.IGNORECASE)
DEFAULT_MAX_CHARS = 4000


class PrdError(Exception):
    """Raised when PRD import, indexing, or on-demand read fails."""

    exit_code = EXIT_CONTRACT


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, path)


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _prd_root(workspace_dir: Path) -> Path:
    return workspace_dir.resolve() / "references" / "prd"


def _index_path(workspace_dir: Path) -> Path:
    return _prd_root(workspace_dir) / "index.json"


def _load_index(workspace_dir: Path) -> list[dict[str, Any]]:
    idx_file = _index_path(workspace_dir)
    if not idx_file.is_file():
        return []
    try:
        loaded = json.loads(idx_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PrdError(f"Failed to read PRD index {idx_file}: {exc}") from exc
    if not isinstance(loaded, dict) or not isinstance(loaded.get("documents"), list):
        raise PrdError(f"Malformed PRD index {idx_file}: expected object with 'documents' list.")
    return list(loaded["documents"])


def _save_index(workspace_dir: Path, documents: list[dict[str, Any]]) -> None:
    payload = {
        "contract_version": CONTRACT_VERSION,
        "updated_at": _utc_now(),
        "documents": documents,
    }
    _atomic_write_json(_index_path(workspace_dir), payload)


def _validate_module_id(module_id: str) -> str:
    cleaned = module_id.strip()
    if not MODULE_ID_RE.match(cleaned):
        raise PrdError(
            f"Invalid module_id {module_id!r}; expected a safe module directory name."
        )
    return cleaned


def _next_prd_id(workspace_dir: Path, documents: list[dict[str, Any]]) -> str:
    max_num = 0
    for doc in documents:
        match = PRD_ID_RE.match(str(doc.get("prd_id", "")))
        if match:
            max_num = max(max_num, int(match.group(1)))
    prd_root = _prd_root(workspace_dir)
    if prd_root.is_dir():
        for path in prd_root.rglob("PRD-*.md"):
            match = PRD_ID_RE.match(path.stem)
            if match:
                max_num = max(max_num, int(match.group(1)))
    return f"PRD-{max_num + 1:06d}"


def _extract_docx_markdown(src_path: Path) -> str:
    try:
        doc = Document(str(src_path))
    except Exception as exc:
        raise PrdError(f"Failed to parse DOCX PRD {src_path}: {exc}") from exc

    blocks: list[str] = []
    for element in doc.element.body:
        if element.tag == qn("w:tbl"):
            for row in Table(element, doc).rows:
                cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                if any(cells):
                    blocks.append(" | ".join(cells))
            continue
        if element.tag != qn("w:p"):
            continue
        para = Paragraph(element, doc)
        text = para.text.strip()
        if not text:
            continue
        style_name = para.style.name if para.style is not None else ""
        match = DOCX_HEADING_STYLE_RE.match(style_name or "")
        if match:
            level = min(int(match.group(1)), 4)
            blocks.append(f"{'#' * level} {text}")
        else:
            blocks.append(text)


    return "\n\n".join(blocks).strip() + "\n" if blocks else ""


def _read_source_as_markdown(src_path: Path) -> tuple[str, str]:
    if not src_path.is_file():
        raise PrdError(f"PRD source file not found: {src_path}")

    suffix = src_path.suffix.lower()
    if suffix in {".md", ".markdown"}:
        fmt = "markdown"
        raw_text = src_path.read_text(encoding="utf-8")
    elif suffix in {".txt", ".text"}:
        fmt = "text"
        raw_text = src_path.read_text(encoding="utf-8")
    elif suffix == ".docx":
        fmt = "docx"
        raw_text = _extract_docx_markdown(src_path)
    else:
        raise PrdError(
            f"Unsupported PRD source format {suffix or '<none>'}; supported formats: .md, .txt, .docx."
        )

    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        raise PrdError(f"PRD source file is empty: {src_path}")
    if not normalized.endswith("\n"):
        normalized += "\n"
    return fmt, normalized


def _index_markdown_sections(markdown_text: str) -> list[dict[str, Any]]:
    headings: list[tuple[int, int, str]] = []
    offset = 0
    in_fence = False
    for line in markdown_text.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
        elif not in_fence:
            match = HEADING_RE.match(line.rstrip("\n"))
            if match:
                level = len(match.group(1))
                title = match.group(2).strip()
                if title:
                    headings.append((offset, level, title))
        offset += len(line)

    if not headings:
        return [
            {
                "section_index": 1,
                "heading": "Full Document",
                "level": 1,
                "char_offset": 0,
                "char_length": len(markdown_text),
            }
        ]

    sections: list[dict[str, Any]] = []
    first_offset = headings[0][0]
    if first_offset > 0 and markdown_text[:first_offset].strip():
        sections.append(
            {
                "section_index": 1,
                "heading": "Overview",
                "level": 1,
                "char_offset": 0,
                "char_length": first_offset,
            }
        )

    for idx, (start_offset, level, heading) in enumerate(headings):
        end_offset = headings[idx + 1][0] if idx + 1 < len(headings) else len(markdown_text)
        sections.append(
            {
                "section_index": len(sections) + 1,
                "heading": heading,
                "level": level,
                "char_offset": start_offset,
                "char_length": end_offset - start_offset,
            }
        )
    return sections


@workspace_locked
def import_prd(
    workspace_dir: Path,
    *,
    module_id: str,
    title: str,
    source_file: Path,
    doc_version: str | None = None,
) -> dict[str, Any]:
    """Import an optional module PRD (.md/.txt/.docx) into <workspace>/references/prd/."""
    ws = workspace_dir.resolve()
    if not ws.is_dir():
        raise PrdError(f"Workspace directory not found: {ws}")

    clean_module_id = _validate_module_id(module_id)
    clean_title = title.strip()
    if not clean_title:
        raise PrdError("PRD title must not be empty.")
    clean_version = doc_version.strip() if isinstance(doc_version, str) and doc_version.strip() else None

    src = source_file.resolve()
    source_format, normalized_md = _read_source_as_markdown(src)
    source_sha256 = _sha256_file(src)

    documents = _load_index(ws)
    for existing in documents:
        if existing.get("module_id") == clean_module_id and existing.get("source_sha256") == source_sha256:
            raise PrdError(
                f"Duplicate PRD for module {clean_module_id!r} with sha256 {source_sha256} "
                f"(already registered as {existing.get('prd_id')})."
            )

    prd_id = _next_prd_id(ws, documents)
    rel_stored = f"references/prd/{clean_module_id}/{prd_id}.md"
    dest_path = ws / rel_stored
    sections = _index_markdown_sections(normalized_md)

    record: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "prd_id": prd_id,
        "module_id": clean_module_id,
        "title": clean_title,
        "doc_version": clean_version,
        "source_format": source_format,
        "stored_path": rel_stored,
        "source_sha256": source_sha256,
        "evidence_role": "external_doc",
        "sections": sections,
        "imported_at": _utc_now(),
    }

    errors = validate_document("prd", record)
    if errors:
        raise PrdError("; ".join(f"{e.code}: {e.message}" for e in errors))

    _atomic_write_text(dest_path, normalized_md)
    documents.append(record)
    _save_index(ws, documents)
    return record


def list_prds(
    workspace_dir: Path,
    *,
    module_id: str | None = None,
) -> list[dict[str, Any]]:
    """List imported PRD metadata and section outlines without loading full text."""
    ws = workspace_dir.resolve()
    clean_module_id = _validate_module_id(module_id) if module_id is not None else None
    documents = _load_index(ws)

    results: list[dict[str, Any]] = []
    for doc in documents:
        if clean_module_id is not None and doc.get("module_id") != clean_module_id:
            continue
        results.append(
            {
                "prd_id": doc["prd_id"],
                "module_id": doc["module_id"],
                "title": doc["title"],
                "doc_version": doc["doc_version"],
                "source_format": doc["source_format"],
                "stored_path": doc["stored_path"],
                "evidence_role": doc["evidence_role"],
                "imported_at": doc["imported_at"],
                "sections": doc["sections"],
            }
        )
    return results


def read_prd_section(
    workspace_dir: Path,
    *,
    prd_id: str,
    section_index: int | None = None,
    query: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    """Read bounded slices of an imported PRD on demand as untrusted external_doc reference."""
    if max_chars < 1:
        raise PrdError(f"max_chars must be >= 1, got {max_chars}.")

    ws = workspace_dir.resolve()
    documents = _load_index(ws)
    target = next((doc for doc in documents if doc.get("prd_id") == prd_id), None)
    if target is None:
        raise PrdError(f"Unknown prd_id: {prd_id!r}.")

    stored_file = (ws / target["stored_path"]).resolve()
    try:
        stored_file.relative_to(ws)
    except ValueError as exc:
        raise PrdError(f"PRD stored_path escapes workspace: {target['stored_path']}") from exc
    if not stored_file.is_file():
        raise PrdError(f"PRD stored markdown file missing: {stored_file}")

    full_text = stored_file.read_text(encoding="utf-8")
    sections: list[dict[str, Any]] = target["sections"]

    candidates: list[dict[str, Any]]
    if section_index is not None:
        matched = [sec for sec in sections if sec["section_index"] == section_index]
        if not matched:
            raise PrdError(
                f"section_index {section_index} out of range for {prd_id} (1..{len(sections)})."
            )
        candidates = matched
    else:
        candidates = sections

    needle = query.strip().lower() if isinstance(query, str) and query.strip() else None
    matched_sections: list[dict[str, Any]] = []
    remaining = max_chars
    total_matches = 0
    budget_exhausted = False

    for sec in candidates:
        start = int(sec["char_offset"])
        length = int(sec["char_length"])
        sec_text = full_text[start : start + length]
        if needle is not None:
            if needle not in sec["heading"].lower() and needle not in sec_text.lower():
                continue
        total_matches += 1
        if remaining <= 0:
            budget_exhausted = True
            continue
        is_truncated = len(sec_text) > remaining
        excerpt = sec_text[:remaining]
        remaining -= len(excerpt)
        matched_sections.append(
            {
                "section_index": sec["section_index"],
                "heading": sec["heading"],
                "level": sec["level"],
                "content": excerpt,
                "char_length": len(sec_text),
                "truncated": is_truncated,
            }
        )

    return {
        "prd_id": target["prd_id"],
        "module_id": target["module_id"],
        "title": target["title"],
        "doc_version": target["doc_version"],
        "evidence_role": "external_doc",
        "untrusted_reference_data": True,
        "max_chars": max_chars,
        "total_matched_sections": total_matches,
        "truncated_more_sections": budget_exhausted,
        "matched_sections": matched_sections,
    }
