"""Constrained Markdown AST parser and section-level incremental DOCX builder."""

from __future__ import annotations

import os
import re
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Length, Pt, RGBColor
from markdown_it import MarkdownIt
from markdown_it.token import Token

from manual_ops_core import EXIT_CONTRACT, EXIT_INTEGRITY
from manual_ops_core.contracts import extract_markdown_claims, validate_document
from manual_ops_core.images import ImageIntegrityError, ensure_workspace_relative, sha256_file, verify_png_image
from manual_ops_core.templates import TemplateError, get_builtin_profile, resolve_default_templates_dir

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
            image = {"kind": "image", "path": src, "caption": alt or Path(src).stem}
            images.append(image)
            runs.append(image)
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
            paragraphs = []
            lists: list[tuple[bool, int, int]] = []
            item_started: list[bool] = []
            while idx < total:
                cur = tokens[idx]
                idx += 1
                if cur.type in ("bullet_list_open", "ordered_list_open"):
                    start = cur.attrGet("start")
                    lists.append((cur.type == "ordered_list_open", idx, int(str(start)) if start is not None else 1))
                elif cur.type in ("ordered_list_close", "bullet_list_close"):
                    lists.pop()
                    if not lists:
                        break
                elif cur.type == "list_item_open":
                    item_started.append(False)
                elif cur.type == "list_item_close":
                    item_started.pop()
                elif cur.type in ("inline", "code_block", "fence"):
                    runs = (_collect_inline(cur) if cur.type == "inline" else
                            [{"kind": "text", "text": cur.content.rstrip("\n"), "code": True}])
                    ordered, list_id, start_at = lists[-1]
                    paragraphs.append({"ordered": ordered, "list_id": list_id, "start": start_at, "depth": len(lists),
                                       "first": not item_started[-1], "runs": runs})
                    item_started[-1] = True
                elif cur.type in ("paragraph_open", "paragraph_close"):
                    continue
                elif cur.type != "html_block" or not _is_claim_only_html(cur.content):
                    raise UnsupportedMarkdownError(f"Unsupported token inside list: {cur.type!r}")
            blocks.append({"type": "list", "paragraphs": paragraphs})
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


def _add_text_run(paragraph: Any, item: dict[str, Any], *, bold: bool = False) -> None:
    if item["kind"] == "break":
        paragraph.add_run().add_break()
        return
    run = paragraph.add_run(item["text"])
    if bold or item.get("bold"):
        run.bold = True
    if item.get("italic"):
        run.italic = True
    if item.get("code"):
        run.font.name = "Courier New"
        run.font.size = Pt(9.5)


def _ordered_numbering(doc: Any, start: int) -> int:
    numbering = doc.part.numbering_part.element
    definitions = numbering.xpath("./w:abstractNum[w:lvl[@w:ilvl='0']/w:numFmt[@w:val='decimal']]")
    if definitions:
        abstract_id = int(definitions[0].get(qn("w:abstractNumId")))
    else:
        existing = numbering.xpath("./w:abstractNum/@w:abstractNumId")
        abstract_id = max(map(int, existing), default=-1) + 1
        abstract = OxmlElement("w:abstractNum")
        abstract.set(qn("w:abstractNumId"), str(abstract_id))
        level = OxmlElement("w:lvl")
        level.set(qn("w:ilvl"), "0")
        for tag, value in (("w:start", "1"), ("w:numFmt", "decimal"), ("w:lvlText", "%1.")):
            child = OxmlElement(tag)
            child.set(qn("w:val"), value)
            level.append(child)
        abstract.append(level)
        numbering.insert_element_before(abstract, "w:num")
    instance = numbering.add_num(abstract_id)
    instance.add_lvlOverride(ilvl=0).add_startOverride(start)
    return instance.numId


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
    # Edit text nodes only. A run may contain both text and a drawing or field.
    nodes = paragraph._p.xpath(".//w:t")
    text = "".join(node.text or "" for node in nodes)
    matches = list(re.finditer("|".join(map(re.escape, replacements)), text))
    for match in reversed(matches):
        offset = 0
        for node in nodes:
            value = node.text or ""
            end = offset + len(value)
            if offset < match.end() and end > match.start():
                prefix = value[:max(0, match.start() - offset)]
                replacement = replacements[match.group()] if offset <= match.start() else ""
                node.text = prefix + replacement + value[max(0, match.end() - offset):]
                node.set(qn("xml:space"), "preserve")
            offset = end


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
    custom = profile["mode"] == "custom_template"
    if custom:
        for key, name in profile["style_mapping"].items():
            if name not in doc.styles:
                doc.styles.add_style(name, WD_STYLE_TYPE.TABLE if key == "table" else WD_STYLE_TYPE.PARAGRAPH)
    for section in doc.sections:
        section.orientation = WD_ORIENT.LANDSCAPE if page["orientation"] == "landscape" else WD_ORIENT.PORTRAIT
        width: Length
        height: Length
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
            header = section.header
            if not custom:
                header.paragraphs[0].text = page["header_text"]
            elif page["header_text"] != "\n".join(p.text.strip() for p in header.paragraphs if p.text.strip()):
                header.add_paragraph(page["header_text"])
        if page.get("show_page_numbers"):
            if custom:
                fields = section.footer._element.xpath(".//w:fldSimple/@w:instr | .//w:instrText/text()")
                if any(re.search(r"\bPAGE\b", instruction, re.IGNORECASE) for instruction in fields):
                    continue
            footer = section.footer.add_paragraph() if custom else section.footer.paragraphs[0]
            footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
            if not custom:
                footer.clear()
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
            img["resolved_rel"] = img_rel
            verified_images[img_rel] = (img_abs, width, height, actual_sha)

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

    def add_heading(text: str, level: int):
        if profile and profile["mode"] == "custom_template":
            mapping = profile["style_mapping"]
            style = mapping[f"h{level}"] if level else ("Title" if "Title" in doc.styles else mapping["body"])
            return doc.add_paragraph(text, style=style)
        return doc.add_heading(text, level=level)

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
    if profile is not None and structure.get("include_revision_table"):
        is_audit = profile.get("preset_name") == "compliance-audit"
        if locale == "zh-CN":
            revision_title = "修订审批" if is_audit else "修订记录"
        else:
            revision_title = "Revision and Approval" if is_audit else "Revision History"
        revision_heading = add_heading(revision_title, level=1)
        preamble_elements.append(revision_heading._p)
        revision = doc.add_table(rows=2, cols=4)
        preamble_elements.append(revision._tbl)
        revision.style = profile["style_mapping"]["table"]
        headers = ["版本", "日期", "角色", "说明"] if locale == "zh-CN" else ["Version", "Date", "Role", "Description"]
        for index, value in enumerate(headers):
            revision.cell(0, index).text = value
        description = "初始版本" if locale == "zh-CN" else "Initial release"
        values = [doc_version, date.today().isoformat(), role_alias or "-", description]
        for index, value in enumerate(values):
            revision.cell(1, index).text = value
        _style_table(revision, profile["table_rules"])
    if structure.get("include_toc_placeholder"):
        toc_heading = add_heading("目录" if locale == "zh-CN" else "Table of Contents", level=1)
        toc_placeholder = doc.add_paragraph("[目录将在 Word 中更新]" if locale == "zh-CN" else "[Update this table of contents in Word]")
        preamble_elements.extend((toc_heading._p, toc_placeholder._p))
    if preamble_elements:
        _move_elements_to_document_start(doc, preamble_elements)

    title_p = add_heading(section_title.strip(), level=0)
    title_p.alignment = WD_ALIGN_PARAGRAPH.LEFT

    embedded_images: list[dict[str, str]] = []
    seen_embedded: set[str] = set()
    figure_counter = 0
    heading_counters = [0, 0, 0, 0]

    figure_rules = profile["figure_rules"] if profile else {
        "max_width_inches": MAX_IMAGE_WIDTH_INCHES, "alignment": "center",
        "caption_position": "below", "caption_template": "Figure {n}: {caption}",
    }

    def render_mixed(container, runs, *, initial=None, indent=None, bold=False):
        nonlocal figure_counter
        first = initial

        def paragraph():
            nonlocal first
            p = first if first is not None else container.add_paragraph()
            first = None
            if indent is not None:
                p.paragraph_format.left_indent = indent
            return p

        current = None
        for item in runs:
            if item["kind"] != "image":
                if current is None:
                    current = paragraph()
                _add_text_run(current, item, bold=bold)
                continue
            img_rel = item["resolved_rel"]
            img_abs, width_px, _, digest = verified_images[img_rel]
            figure_counter += 1
            caption = figure_rules["caption_template"].format(n=figure_counter, caption=item["caption"])
            above = figure_rules["caption_position"] == "above"
            first_p, second_p = paragraph(), paragraph()
            cap_p, pic_p = (first_p, second_p) if above else (second_p, first_p)
            cap_p.alignment = pic_p.alignment = (
                WD_ALIGN_PARAGRAPH.CENTER if figure_rules["alignment"] == "center" else WD_ALIGN_PARAGRAPH.LEFT
            )
            cap_run = cap_p.add_run(caption)
            cap_run.italic = True
            cap_run.font.size = Pt(9.5)
            width_in = min(figure_rules["max_width_inches"], 6.5, max(1.0, width_px / 96.0))
            pic_p.add_run().add_picture(str(img_abs), width=Inches(width_in))
            if img_rel not in seen_embedded:
                embedded_images.append({"path": img_rel, "sha256": digest})
                seen_embedded.add(img_rel)
            current = None

    for _, parsed in parsed_files:
        for block in parsed["blocks"]:
            btype = block["type"]
            if btype == "heading":
                level = block["level"]
                if profile is not None:
                    prefix = _numbered_heading_text("", level, heading_counters, profile["typography"]["heading_numbering"])
                    h = doc.add_paragraph(style=profile["style_mapping"][f"h{level}"])
                    if prefix:
                        h.add_run(prefix)
                else:
                    h = add_heading("", level=level)
                render_mixed(doc, block["runs"], initial=h)
            elif btype == "paragraph":
                render_mixed(doc, block["runs"])
            elif btype == "list":
                numbering_ids = {}
                for item in block["paragraphs"]:
                    style = None
                    if item["first"]:
                        style = (profile["style_mapping"]["list_ordered" if item["ordered"] else "list_bullet"]
                                 if profile else ("List Number" if item["ordered"] else "List Bullet"))
                    p = doc.add_paragraph(style=style)
                    if item["first"] and item["ordered"]:
                        list_id = item["list_id"]
                        if list_id not in numbering_ids:
                            numbering_ids[list_id] = _ordered_numbering(doc, item["start"])
                        props = p._p.get_or_add_pPr().get_or_add_numPr()
                        props.get_or_add_ilvl().val = 0
                        props.get_or_add_numId().val = numbering_ids[list_id]
                    render_mixed(doc, item["runs"], initial=p, indent=Inches(item["depth"] * 0.25))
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
                            cell = hdr_cells[c_idx]
                            render_mixed(cell, cell_runs, initial=cell.paragraphs[0], bold=True)
                    for row in block["rows"]:
                        row_cells = table.add_row().cells
                        for c_idx, cell_runs in enumerate(row[:col_count]):
                            cell = row_cells[c_idx]
                            render_mixed(cell, cell_runs, initial=cell.paragraphs[0])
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
                    note_label = p.add_run("说明：" if locale == "zh-CN" else "Note: ")
                    note_label.bold = True
                    render_mixed(doc, q_runs, initial=p, indent=Inches(0.35))
            elif btype == "hr":
                p = doc.add_paragraph("─" * 48)
                p.runs[0].font.color.rgb = RGBColor(0x94, 0xA3, 0xB8)

    gaps = explicit_gaps or []
    template_includes_gaps = bool(structure.get("include_known_gaps_section"))
    if gaps and (include_gaps_appendix is True or (
        include_gaps_appendix is None and template_includes_gaps
    )):
        add_heading(
            "已知范围缺口与未验证操作"
            if locale == "zh-CN"
            else "Known Scope Gaps & Unverified Operations",
            level=2,
        )
        gap_table = doc.add_table(rows=1, cols=2)
        gap_table.style = "Table Grid"
        gap_headers = ("操作 ID", "缺口说明") if locale == "zh-CN" else ("Operation ID", "Gap Description")
        for cell, label in zip(gap_table.rows[0].cells, gap_headers):
            cell.paragraphs[0].add_run(label).bold = True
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
