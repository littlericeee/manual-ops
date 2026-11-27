"""Constrained Markdown AST parser and section-level incremental DOCX builder."""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor
from markdown_it import MarkdownIt
from markdown_it.token import Token

from ops import EXIT_CONTRACT, EXIT_INTEGRITY
from ops.contracts import extract_markdown_claims
from ops.images import ImageIntegrityError, ensure_workspace_relative, sha256_file, verify_png_image

MAX_IMAGE_WIDTH_INCHES = 6.0
_CLAIM_ONLY_COMMENT_RE = re.compile(r"^\s*<!--\s*claim:[^>]*-->\s*$")


class DocumentBuildError(Exception):
    """Raised when DOCX assembly or image/evidence integrity verification fails."""

    exit_code = EXIT_INTEGRITY


class UnsupportedMarkdownError(DocumentBuildError):
    """Raised when Markdown uses unsupported raw HTML or invalid/duplicate claim anchors."""

    exit_code = EXIT_CONTRACT


def _is_claim_only_html(content: str) -> bool:
    lines = [line for line in content.splitlines() if line.strip()]
    return bool(lines) and all(_CLAIM_ONLY_COMMENT_RE.match(line) for line in lines)


def _parse_inline_tokens(children: list[Token] | None, images: list[dict[str, str]]) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    bold = False
    italic = False
    link_href: str | None = None

    for child in children or []:
        t = child.type
        if t == "text":
            runs.append({"kind": "text", "text": child.content, "bold": bold, "italic": italic, "code": False})
        elif t == "code_inline":
            runs.append({"kind": "text", "text": child.content, "bold": bold, "italic": italic, "code": True})
        elif t == "strong_open":
            bold = True
        elif t == "strong_close":
            bold = False
        elif t == "em_open":
            italic = True
        elif t == "em_close":
            italic = False
        elif t == "softbreak":
            runs.append({"kind": "text", "text": " ", "bold": bold, "italic": italic, "code": False})
        elif t == "hardbreak":
            runs.append({"kind": "break"})
        elif t == "link_open":
            link_href = str(child.attrGet("href") or "")
        elif t == "link_close":
            if link_href:
                runs.append({"kind": "text", "text": f" ({link_href})", "bold": False, "italic": False, "code": False})
            link_href = None
        elif t == "image":
            src = str(child.attrGet("src") or "").strip()
            alt = child.content.strip()
            if not alt and child.children:
                alt = "".join(c.content for c in child.children if c.type in ("text", "code_inline")).strip()
            if not src:
                raise UnsupportedMarkdownError("Image markdown token is missing src path.")
            images.append({"path": src, "caption": alt or Path(src).stem})
            runs.append({"kind": "image", "path": src, "caption": alt or Path(src).stem})
        elif t == "html_inline":
            if not _is_claim_only_html(child.content):
                raise UnsupportedMarkdownError(
                    f"Unsupported inline raw HTML in Markdown: {child.content.strip()!r}"
                )
        else:
            raise UnsupportedMarkdownError(f"Unsupported inline Markdown token: {t!r}")
    return runs


def parse_constrained_markdown(markdown_text: str) -> dict[str, Any]:
    """Parse constrained Markdown AST and validate embedded evidence claim anchors."""
    claims, claim_errors = extract_markdown_claims(markdown_text)
    if claim_errors:
        raise UnsupportedMarkdownError(
            "; ".join(f"{e.code}: {e.message}" for e in claim_errors)
        )

    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(markdown_text)

    blocks: list[dict[str, Any]] = []
    images: list[dict[str, str]] = []
    idx = 0
    total = len(tokens)

    def _collect_inline(inline_tok: Token) -> list[dict[str, Any]]:
        return _parse_inline_tokens(inline_tok.children, images)

    while idx < total:
        tok = tokens[idx]
        t = tok.type

        if t == "heading_open":
            level = int(tok.tag[1]) if tok.tag.startswith("h") and tok.tag[1:].isdigit() else 9
            if level < 1 or level > 4:
                raise UnsupportedMarkdownError(f"Only heading levels h1-h4 are supported, got {tok.tag!r}.")
            inline_tok = tokens[idx + 1]
            blocks.append({"type": "heading", "level": level, "runs": _collect_inline(inline_tok)})
            idx += 3
        elif t == "paragraph_open":
            inline_tok = tokens[idx + 1]
            runs = _collect_inline(inline_tok)
            if runs:
                blocks.append({"type": "paragraph", "runs": runs})
            idx += 3
        elif t in ("bullet_list_open", "ordered_list_open"):
            ordered = t == "ordered_list_open"
            close_type = "ordered_list_close" if ordered else "bullet_list_close"
            items: list[list[dict[str, Any]]] = []
            idx += 1
            depth = 1
            current_item: list[dict[str, Any]] = []
            while idx < total and depth > 0:
                cur = tokens[idx]
                if cur.type == t:
                    depth += 1
                elif cur.type == close_type:
                    depth -= 1
                elif cur.type == "list_item_open":
                    current_item = []
                elif cur.type == "list_item_close":
                    items.append(current_item)
                    current_item = []
                elif cur.type == "inline":
                    current_item.extend(_collect_inline(cur))
                elif cur.type == "html_block":
                    if not _is_claim_only_html(cur.content):
                        raise UnsupportedMarkdownError(
                            f"Unsupported raw HTML block inside list: {cur.content.strip()!r}"
                        )
                elif cur.type in ("paragraph_open", "paragraph_close"):
                    pass
                elif cur.type in ("fence", "code_block"):
                    current_item.append({"kind": "text", "text": cur.content.strip(), "bold": False, "italic": False, "code": True})
                else:
                    raise UnsupportedMarkdownError(f"Unsupported token inside list: {cur.type!r}")
                idx += 1
            blocks.append({"type": "list", "ordered": ordered, "items": items})
        elif t == "table_open":
            headers: list[list[dict[str, Any]]] = []
            rows: list[list[list[dict[str, Any]]]] = []
            in_head = False
            current_row: list[list[dict[str, Any]]] = []
            idx += 1
            while idx < total and tokens[idx].type != "table_close":
                cur = tokens[idx]
                if cur.type == "thead_open":
                    in_head = True
                elif cur.type == "thead_close":
                    in_head = False
                elif cur.type == "tr_open":
                    current_row = []
                elif cur.type == "tr_close":
                    if in_head:
                        headers = current_row
                    else:
                        rows.append(current_row)
                elif cur.type == "inline":
                    current_row.append(_collect_inline(cur))
                idx += 1
            idx += 1  # consume table_close
            blocks.append({"type": "table", "headers": headers, "rows": rows})
        elif t in ("fence", "code_block"):
            blocks.append({"type": "code", "info": tok.info.strip(), "content": tok.content.rstrip("\n")})
            idx += 1
        elif t == "blockquote_open":
            quote_runs: list[list[dict[str, Any]]] = []
            idx += 1
            while idx < total and tokens[idx].type != "blockquote_close":
                cur = tokens[idx]
                if cur.type == "inline":
                    runs = _collect_inline(cur)
                    if runs:
                        quote_runs.append(runs)
                elif cur.type == "html_block":
                    if not _is_claim_only_html(cur.content):
                        raise UnsupportedMarkdownError(
                            f"Unsupported raw HTML block inside blockquote: {cur.content.strip()!r}"
                        )
                elif cur.type in ("paragraph_open", "paragraph_close"):
                    pass
                else:
                    raise UnsupportedMarkdownError(f"Unsupported token inside blockquote: {cur.type!r}")
                idx += 1
            idx += 1  # consume blockquote_close
            blocks.append({"type": "blockquote", "paragraphs": quote_runs})
        elif t == "hr":
            blocks.append({"type": "hr"})
            idx += 1
        elif t == "html_block":
            if not _is_claim_only_html(tok.content):
                raise UnsupportedMarkdownError(
                    f"Unsupported raw HTML block in Markdown: {tok.content.strip()!r}"
                )
            idx += 1
        else:
            raise UnsupportedMarkdownError(f"Unsupported top-level Markdown token: {t!r}")

    return {"blocks": blocks, "claims": claims, "images": images}


def _resolve_image_in_workspace(workspace_dir: Path, md_file: Path, raw_src: str) -> tuple[Path, str]:
    ws = workspace_dir.resolve()
    candidate = (ws / raw_src).resolve()
    if not candidate.is_file():
        candidate = (md_file.resolve().parent / raw_src).resolve()
    try:
        rel = ensure_workspace_relative(ws, candidate)
    except ImageIntegrityError as exc:
        raise DocumentBuildError(f"Referenced image escapes workspace: {raw_src!r}") from exc
    if not candidate.is_file():
        raise DocumentBuildError(f"Referenced image not found: {raw_src!r}")
    return candidate, rel


def _add_runs(paragraph: Any, runs: list[dict[str, Any]]) -> None:
    for item in runs:
        if item["kind"] == "break":
            paragraph.add_run().add_break()
            continue
        if item["kind"] != "text":
            continue
        run = paragraph.add_run(item["text"])
        if item.get("bold"):
            run.bold = True
        if item.get("italic"):
            run.italic = True
        if item.get("code"):
            run.font.name = "Courier New"
            run.font.size = Pt(9.5)


def build_section_docx(
    workspace_dir: Path,
    *,
    section_title: str,
    markdown_files: list[Path],
    output_docx_path: Path,
    evidences: list[dict[str, Any]] | None = None,
    explicit_gaps: list[dict[str, str]] | None = None,
    template_docx_path: Path | None = None,
) -> dict[str, Any]:
    """Deterministically rebuild a complete section-level DOCX candidate from Markdown sources."""
    ws = workspace_dir.resolve()
    if not ws.is_dir():
        raise DocumentBuildError(f"Workspace directory not found: {ws}")
    if not section_title.strip():
        raise DocumentBuildError("section_title must not be empty.")
    if not markdown_files:
        raise DocumentBuildError("markdown_files must contain at least one Markdown file.")

    try:
        output_rel = ensure_workspace_relative(ws, output_docx_path)
    except ImageIntegrityError as exc:
        raise DocumentBuildError("output_docx_path must stay inside workspace_dir.") from exc

    ev_by_id: dict[str, dict[str, Any]] | None = None
    registered_image_shas: dict[str, str] | None = None
    if evidences is not None:
        ev_by_id = {ev["evidence_id"]: ev for ev in evidences}
        registered_image_shas = {}
        for ev in evidences:
            raw_img = ev["raw_image"]
            registered_image_shas[raw_img["path"]] = raw_img["sha256"]
            for derived in ev.get("derived_images", []):
                registered_image_shas[derived["path"]] = derived["sha256"]

    sources: list[dict[str, str]] = []
    parsed_files: list[tuple[Path, dict[str, Any]]] = []
    all_claims: list[dict[str, str]] = []
    seen_claim_ids: set[str] = set()
    verified_images: dict[str, tuple[Path, int, int, str]] = {}

    for md_path in markdown_files:
        try:
            md_rel = ensure_workspace_relative(ws, md_path)
        except ImageIntegrityError as exc:
            raise DocumentBuildError(f"Markdown file escapes workspace: {md_path}") from exc
        md_abs = md_path.resolve()
        if not md_abs.is_file():
            raise DocumentBuildError(f"Markdown file not found: {md_abs}")

        text = md_abs.read_text(encoding="utf-8")
        parsed = parse_constrained_markdown(text)

        for claim in parsed["claims"]:
            cid = claim["claim_id"]
            if cid in seen_claim_ids:
                raise UnsupportedMarkdownError(f"Duplicate claim_id across section files: {cid}")
            seen_claim_ids.add(cid)
            if ev_by_id is not None:
                for ev_id in claim.get("evidence_ids", []):
                    if ev_id not in ev_by_id:
                        raise DocumentBuildError(
                            f"Claim {cid} references unregistered evidence_id {ev_id!r}."
                        )
            all_claims.append(claim)

        for img in parsed["images"]:
            img_abs, img_rel = _resolve_image_in_workspace(ws, md_abs, img["path"])
            try:
                width, height, actual_sha = verify_png_image(img_abs)
            except ImageIntegrityError as exc:
                raise DocumentBuildError(f"Invalid PNG image {img_rel!r}: {exc}") from exc
            if registered_image_shas is not None:
                expected_sha = registered_image_shas.get(img_rel)
                if expected_sha is None:
                    raise DocumentBuildError(
                        f"Referenced image {img_rel!r} is not registered in provided evidences."
                    )
                if expected_sha != actual_sha:
                    raise DocumentBuildError(
                        f"Referenced image {img_rel!r} SHA256 mismatch (disk tampered)."
                    )
            verified_images[img["path"]] = (img_abs, width, height, actual_sha)
            img["resolved_rel"] = img_rel

        sources.append({"path": md_rel, "sha256": sha256_file(md_abs)})
        parsed_files.append((md_abs, parsed))

    if template_docx_path is not None:
        if not template_docx_path.is_file():
            raise DocumentBuildError(f"Template DOCX not found: {template_docx_path}")
        doc = Document(str(template_docx_path))
    else:
        doc = Document()

    title_p = doc.add_heading(section_title.strip(), level=0)
    title_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    meta_p = doc.add_paragraph(
        f"Section sources: {len(sources)} | Verified claims: {len(all_claims)}"
    )
    meta_p.runs[0].italic = True
    meta_p.runs[0].font.color.rgb = RGBColor(0x47, 0x55, 0x69)

    embedded_images: list[dict[str, str]] = []
    seen_embedded: set[str] = set()
    figure_counter = 0

    for md_abs, parsed in parsed_files:
        for block in parsed["blocks"]:
            btype = block["type"]
            if btype == "heading":
                h = doc.add_heading("", level=block["level"])
                _add_runs(h, block["runs"])
            elif btype == "paragraph":
                text_buf: list[dict[str, Any]] = []
                for item in block["runs"]:
                    if item["kind"] == "image":
                        if text_buf:
                            p = doc.add_paragraph()
                            _add_runs(p, text_buf)
                            text_buf = []
                        img_abs, width_px, _height_px, actual_sha = verified_images[item["path"]]
                        img_rel = ensure_workspace_relative(ws, img_abs)
                        width_in = min(MAX_IMAGE_WIDTH_INCHES, max(1.0, width_px / 96.0))
                        pic_p = doc.add_paragraph()
                        pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        pic_p.add_run().add_picture(str(img_abs), width=Inches(width_in))
                        figure_counter += 1
                        cap_p = doc.add_paragraph(f"Figure {figure_counter}: {item['caption']}")
                        cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        cap_p.runs[0].italic = True
                        cap_p.runs[0].font.size = Pt(9.5)
                        if img_rel not in seen_embedded:
                            seen_embedded.add(img_rel)
                            embedded_images.append({"path": img_rel, "sha256": actual_sha})
                    else:
                        text_buf.append(item)
                if text_buf:
                    p = doc.add_paragraph()
                    _add_runs(p, text_buf)
            elif btype == "list":
                style = "List Number" if block["ordered"] else "List Bullet"
                for item_runs in block["items"]:
                    p = doc.add_paragraph(style=style)
                    _add_runs(p, item_runs)
            elif btype == "table":
                col_count = max(
                    len(block["headers"]),
                    max((len(r) for r in block["rows"]), default=0),
                )
                if col_count > 0:
                    table = doc.add_table(rows=0, cols=col_count)
                    table.style = "Table Grid"
                    if block["headers"]:
                        hdr_cells = table.add_row().cells
                        for c_idx, cell_runs in enumerate(block["headers"][:col_count]):
                            p = hdr_cells[c_idx].paragraphs[0]
                            _add_runs(p, cell_runs)
                            for run in p.runs:
                                run.bold = True
                    for row in block["rows"]:
                        row_cells = table.add_row().cells
                        for c_idx, cell_runs in enumerate(row[:col_count]):
                            p = row_cells[c_idx].paragraphs[0]
                            _add_runs(p, cell_runs)
            elif btype == "code":
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Inches(0.3)
                run = p.add_run(block["content"])
                run.font.name = "Courier New"
                run.font.size = Pt(9.0)
            elif btype == "blockquote":
                for q_runs in block["paragraphs"]:
                    p = doc.add_paragraph()
                    p.paragraph_format.left_indent = Inches(0.35)
                    prefix = p.add_run("Note: ")
                    prefix.bold = True
                    _add_runs(p, q_runs)
            elif btype == "hr":
                p = doc.add_paragraph("─" * 48)
                p.runs[0].font.color.rgb = RGBColor(0x94, 0xA3, 0xB8)

    gaps = explicit_gaps or []
    if gaps:
        doc.add_heading("Known Scope Gaps & Unverified Operations", level=2)
        gap_table = doc.add_table(rows=1, cols=2)
        gap_table.style = "Table Grid"
        hdr = gap_table.rows[0].cells
        hdr[0].paragraphs[0].add_run("Operation ID").bold = True
        hdr[1].paragraphs[0].add_run("Gap Description").bold = True
        for entry in gaps:
            row_cells = gap_table.add_row().cells
            row_cells[0].paragraphs[0].add_run(str(entry.get("operation_id", "")))
            row_cells[1].paragraphs[0].add_run(str(entry.get("gap", "")))

    out_abs = output_docx_path.resolve()
    out_abs.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_abs.parent,
            prefix=f".{out_abs.name}.",
            suffix=".docx.tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            doc.save(tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, out_abs)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return {
        "output_path": output_rel,
        "output_sha256": sha256_file(out_abs),
        "section_title": section_title.strip(),
        "sources": sources,
        "claims": all_claims,
        "embedded_images": embedded_images,
        "gap_count": len(gaps),
    }
