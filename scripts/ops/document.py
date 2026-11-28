"""Constrained Markdown AST parser and section-level incremental DOCX builder."""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
from datetime import date
from typing import Any

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor
from markdown_it import MarkdownIt
from markdown_it.token import Token

from ops import EXIT_CONTRACT, EXIT_INTEGRITY
from ops.contracts import extract_markdown_claims, validate_document
from ops.images import ImageIntegrityError, ensure_workspace_relative, sha256_file, verify_png_image
from ops.templates import TemplateError, get_builtin_profile, resolve_default_templates_dir

MAX_IMAGE_WIDTH_INCHES = 6.0
_CLAIM_ONLY_COMMENT_RE = re.compile(r"^\s*<!--\s*claim:[^>]*-->\s*$")
PROSE_WARNING_TERMS = (
    "经过分析", "AI 已识别", "AI已识别", "尚未验证", "未查看", "未核验", "TODO:", "TBD",
)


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


def _rgb(hex_value: str) -> RGBColor:
    return RGBColor.from_string(hex_value.lstrip("#"))


def _set_font(target: Any, latin: str, cjk: str, size: float | None = None) -> None:
    target.font.name = latin
    if size is not None:
        target.font.size = Pt(size)
    fonts = target._element.get_or_add_rPr().get_or_add_rFonts()
    fonts.set(qn("w:ascii"), latin)
    fonts.set(qn("w:hAnsi"), latin)
    fonts.set(qn("w:eastAsia"), cjk)


def _shade_cell(cell: Any, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    old = tc_pr.find(qn("w:shd"))
    if old is not None:
        tc_pr.remove(old)
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), fill.lstrip("#"))
    tc_pr.append(shading)


def _replace_text_in_paragraph(paragraph: Any, replacements: dict[str, str]) -> None:
    if not any(key in paragraph.text for key in replacements):
        return
    for run in paragraph.runs:
        value = run.text
        for key, replacement in replacements.items():
            value = value.replace(key, replacement)
        run.text = value
    # Placeholders can span runs; collapse only when a token remains after run-wise replacement.
    if any(key in paragraph.text for key in replacements):
        value = paragraph.text
        for key, replacement in replacements.items():
            value = value.replace(key, replacement)
        paragraph.clear().add_run(value)


def _replace_placeholders(doc: Any, replacements: dict[str, str]) -> None:
    stories: list[Any] = [doc]
    for section in doc.sections:
        stories.extend((section.header, section.footer))
    for story in stories:
        for paragraph in story.paragraphs:
            _replace_text_in_paragraph(paragraph, replacements)
        for table in story.tables:
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        _replace_text_in_paragraph(paragraph, replacements)


def _move_elements_to_document_start(doc: Any, elements: list[Any]) -> None:
    body = doc._body._element
    for index, element in enumerate(elements):
        body.remove(element)
        body.insert(index, element)


def _resolve_profile_template(workspace: Path, raw_path: str) -> Path:
    candidates = [workspace / raw_path]
    templates_dir = resolve_default_templates_dir()
    if templates_dir is not None:
        candidates.extend((templates_dir / raw_path, templates_dir.parent / raw_path))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise DocumentBuildError(f"Template DOCX not found for profile base_docx_path: {raw_path}")


def _apply_profile(doc: Any, profile: dict[str, Any]) -> None:
    page = profile["page_setup"]
    typography = profile["typography"]
    for section in doc.sections:
        section.orientation = WD_ORIENT.LANDSCAPE if page["orientation"] == "landscape" else WD_ORIENT.PORTRAIT
        if page["paper_size"] == "A4":
            width, height = Cm(21.0), Cm(29.7)
        else:
            width, height = Inches(8.5), Inches(11.0)
        if section.orientation == WD_ORIENT.LANDSCAPE:
            width, height = height, width
        section.page_width, section.page_height = width, height
        margins = page["margins_cm"]
        section.top_margin = Cm(margins["top"])
        section.bottom_margin = Cm(margins["bottom"])
        section.left_margin = Cm(margins["left"])
        section.right_margin = Cm(margins["right"])
        if page.get("header_text"):
            section.header.paragraphs[0].text = page["header_text"]
        if page.get("show_page_numbers"):
            footer = section.footer.paragraphs[0]
            footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
            footer.text = ""
            run = footer.add_run()
            fld = OxmlElement("w:fldSimple")
            fld.set(qn("w:instr"), "PAGE")
            run._r.addnext(fld)

    latin, cjk = typography["latin_font"], typography["cjk_font"]
    body_style = doc.styles[profile["style_mapping"]["body"]]
    _set_font(body_style, latin, cjk, typography["body_size_pt"])
    body_style.paragraph_format.line_spacing = typography["line_spacing"]
    for level in range(1, 5):
        style_name = profile["style_mapping"][f"h{level}"]
        style = doc.styles[style_name]
        _set_font(style, latin, cjk)
        style.font.color.rgb = _rgb(typography["heading_color_hex"])


def _numbered_heading_text(text: str, level: int, counters: list[int], mode: str) -> str:
    if mode == "none":
        return text
    counters[level - 1] += 1
    for index in range(level, len(counters)):
        counters[index] = 0
    if mode == "chapter_zh" and level == 1:
        numerals = "零一二三四五六七八九十"
        number = counters[0]
        label = numerals[number] if number <= 10 else str(number)
        return f"第{label}章 {text}"
    prefix = ".".join(str(value) for value in counters[:level] if value)
    return f"{prefix} {text}"


def _heading_plain_text(runs: list[dict[str, Any]]) -> str:
    return "".join(item.get("text", "") for item in runs if item.get("kind") == "text").strip()


def _structure_warnings(parsed_files: list[tuple[Path, dict[str, Any]]], profile: dict[str, Any]) -> list[str]:
    headings = {
        _heading_plain_text(block["runs"]).casefold()
        for _, parsed in parsed_files
        for block in parsed["blocks"]
        if block["type"] == "heading"
    }
    return [
        f"Missing required feature subsection: {required}"
        for required in profile["document_structure"]["required_feature_subsections"]
        if required.strip().casefold() not in headings
    ]


def _prose_warnings(markdown_sources: list[tuple[Path, str]]) -> list[str]:
    return [
        f"Potential internal process wording {term!r} in {path.name}"
        for path, markdown_text in markdown_sources
        for term in PROSE_WARNING_TERMS
        if term in markdown_text
    ]


def _style_table(table: Any, rules: dict[str, Any]) -> None:
    if not table.rows:
        return
    for cell in table.rows[0].cells:
        _shade_cell(cell, rules["header_fill_hex"])
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True
                run.font.color.rgb = _rgb(rules["header_text_hex"])
    zebra = rules.get("zebra_fill_hex")
    if zebra:
        for row_index, row in enumerate(table.rows[1:], start=1):
            if row_index % 2 == 0:
                for cell in row.cells:
                    _shade_cell(cell, zebra)


def build_section_docx(
    workspace_dir: Path,
    *,
    section_title: str,
    markdown_files: list[Path],
    output_docx_path: Path,
    evidences: list[dict[str, Any]] | None = None,
    explicit_gaps: list[dict[str, str]] | None = None,
    include_gaps_appendix: bool | None = None,
    template_docx_path: Path | None = None,
    template_profile: dict[str, Any] | None = None,
    template_preset: str | None = None,
    locale: str = "zh-CN",
    strict_structure: bool = False,
    doc_version: str = "v1.0",
    role_alias: str | None = None,
) -> dict[str, Any]:
    """Deterministically rebuild a complete section-level DOCX candidate from Markdown sources."""
    ws = workspace_dir.resolve()
    if not ws.is_dir():
        raise DocumentBuildError(f"Workspace directory not found: {ws}")
    if not section_title.strip():
        raise DocumentBuildError("section_title must not be empty.")
    if not markdown_files:
        raise DocumentBuildError("markdown_files must contain at least one Markdown file.")

    profile = template_profile
    if profile is not None:
        errors = validate_document("template-profile", profile)
        if errors:
            details = "; ".join(f"{item.code} {item.path}: {item.message}" for item in errors)
            raise UnsupportedMarkdownError(f"Invalid template profile: {details}")
        locale = profile["locale"]
    elif template_preset is not None:
        try:
            profile = get_builtin_profile(template_preset, locale=locale)
        except TemplateError as exc:
            raise UnsupportedMarkdownError(str(exc)) from exc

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
    markdown_sources: list[tuple[Path, str]] = []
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
        markdown_sources.append((md_abs, text))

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

    resolved_template = template_docx_path
    if resolved_template is None and profile is not None and profile.get("base_docx_path"):
        resolved_template = _resolve_profile_template(ws, profile["base_docx_path"])
    if resolved_template is not None:
        if not resolved_template.is_file():
            raise DocumentBuildError(f"Template DOCX not found: {resolved_template}")
        doc = Document(str(resolved_template))
    else:
        doc = Document()

    if profile is not None:
        _apply_profile(doc, profile)

    warnings = _structure_warnings(parsed_files, profile) if profile is not None else []
    prose_warnings = _prose_warnings(markdown_sources)
    if strict_structure and warnings:
        raise UnsupportedMarkdownError("; ".join(warnings))

    replacements = {
        "{{SECTION_TITLE}}": section_title.strip(),
        "{{VERSION}}": doc_version,
        "{{DATE}}": date.today().isoformat(),
        "{{ROLE_ALIAS}}": role_alias or "",
    }
    _replace_placeholders(doc, replacements)

    structure = profile["document_structure"] if profile is not None else {}
    preamble_elements: list[Any] = []
    if structure.get("include_cover"):
        cover = doc.add_paragraph()
        preamble_elements.append(cover._p)
        cover.alignment = WD_ALIGN_PARAGRAPH.CENTER
        cover.paragraph_format.space_before = Pt(120)
        run = cover.add_run(section_title.strip())
        run.bold = True
        run.font.size = Pt(26)
        cover_meta = doc.add_paragraph(f"{doc_version} | {date.today().isoformat()}")
        cover_meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
        preamble_elements.append(cover_meta._p)
        page_break = doc.add_page_break()
        preamble_elements.append(page_break._p)
    if structure.get("include_revision_table"):
        is_audit = profile is not None and profile.get("preset_name") == "compliance-audit"
        if locale == "zh-CN":
            revision_title = "修订审批" if is_audit else "修订记录"
        else:
            revision_title = "Revision and Approval" if is_audit else "Revision History"
        revision_heading = doc.add_heading(revision_title, level=1)
        preamble_elements.append(revision_heading._p)
        revision = doc.add_table(rows=2, cols=4)
        preamble_elements.append(revision._tbl)
        revision.style = profile["style_mapping"]["table"]
        headers = ["版本", "日期", "角色", "说明"] if locale == "zh-CN" else ["Version", "Date", "Role", "Description"]
        for index, value in enumerate(headers):
            revision.cell(0, index).text = value
        values = [doc_version, date.today().isoformat(), role_alias or "-", "Initial release"]
        for index, value in enumerate(values):
            revision.cell(1, index).text = value
        _style_table(revision, profile["table_rules"])
    if structure.get("include_toc_placeholder"):
        toc_heading = doc.add_heading("目录" if locale == "zh-CN" else "Table of Contents", level=1)
        toc_placeholder = doc.add_paragraph("[目录将在 Word 中更新]" if locale == "zh-CN" else "[Update this table of contents in Word]")
        preamble_elements.extend((toc_heading._p, toc_placeholder._p))
    if preamble_elements:
        _move_elements_to_document_start(doc, preamble_elements)

    title_p = doc.add_heading(section_title.strip(), level=0)
    title_p.alignment = WD_ALIGN_PARAGRAPH.LEFT

    embedded_images: list[dict[str, str]] = []
    seen_embedded: set[str] = set()
    figure_counter = 0
    heading_counters = [0, 0, 0, 0]

    for md_abs, parsed in parsed_files:
        for block in parsed["blocks"]:
            btype = block["type"]
            if btype == "heading":
                level = block["level"]
                if profile is not None:
                    heading_text = _numbered_heading_text(
                        _heading_plain_text(block["runs"]), level, heading_counters,
                        profile["typography"]["heading_numbering"],
                    )
                    h = doc.add_paragraph(style=profile["style_mapping"][f"h{level}"])
                    h.add_run(heading_text)
                else:
                    h = doc.add_heading("", level=level)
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
                        configured_width = profile["figure_rules"]["max_width_inches"] if profile is not None else MAX_IMAGE_WIDTH_INCHES
                        width_in = min(configured_width, 6.5, max(1.0, width_px / 96.0))
                        pic_p = doc.add_paragraph()
                        figure_counter += 1
                        figure_rules = profile["figure_rules"] if profile is not None else {
                            "alignment": "center", "caption_position": "below", "caption_template": "Figure {n}: {caption}"
                        }
                        alignment = WD_ALIGN_PARAGRAPH.CENTER if figure_rules["alignment"] == "center" else WD_ALIGN_PARAGRAPH.LEFT
                        caption = figure_rules["caption_template"].format(n=figure_counter, caption=item["caption"])
                        if figure_rules["caption_position"] == "above":
                            cap_p = doc.add_paragraph(caption)
                            cap_p.alignment = alignment
                        pic_p.alignment = alignment
                        pic_p.add_run().add_picture(str(img_abs), width=Inches(width_in))
                        if figure_rules["caption_position"] == "below":
                            cap_p = doc.add_paragraph(caption)
                            cap_p.alignment = alignment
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
                style = (
                    profile["style_mapping"]["list_ordered" if block["ordered"] else "list_bullet"]
                    if profile is not None else ("List Number" if block["ordered"] else "List Bullet")
                )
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
                    table.style = profile["style_mapping"]["table"] if profile is not None else "Table Grid"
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
                    if profile is not None:
                        _style_table(table, profile["table_rules"])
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
    template_includes_gaps = bool(structure.get("include_known_gaps_section"))
    if gaps and (include_gaps_appendix is True or (
        include_gaps_appendix is None and template_includes_gaps
    )):
        doc.add_heading(
            "已知范围缺口与未验证操作"
            if locale == "zh-CN"
            else "Known Scope Gaps & Unverified Operations",
            level=2,
        )
        gap_table = doc.add_table(rows=1, cols=2)
        gap_table.style = "Table Grid"
        hdr = gap_table.rows[0].cells
        hdr[0].paragraphs[0].add_run("Operation ID").bold = True
        hdr[1].paragraphs[0].add_run("Gap Description").bold = True
        for entry in gaps:
            row_cells = gap_table.add_row().cells
            row_cells[0].paragraphs[0].add_run(str(entry.get("operation_id", "")))
            row_cells[1].paragraphs[0].add_run(str(entry.get("gap", "")))
        if profile is not None:
            _style_table(gap_table, profile["table_rules"])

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
        "template_profile_id": profile["profile_id"] if profile is not None else None,
        "template_mode": profile["mode"] if profile is not None else None,
        "locale": locale,
        "structure_warnings": warnings,
        "prose_warnings": prose_warnings,
    }
