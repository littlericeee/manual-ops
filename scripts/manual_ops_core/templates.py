"""Deterministic built-in, reference-derived, and custom DOCX template profiles."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import site
import sys
import tempfile
import zipfile
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
from docx.shared import Length

from manual_ops_core import CONTRACT_VERSION, EXIT_CONTRACT
from manual_ops_core.contracts import REPO_ROOT, validate_document

BUILTIN_PRESETS = ("modern-saas", "enterprise-sop", "quickstart-guide", "compliance-audit")
SUPPORTED_LOCALES = ("zh-CN", "en-US")
_PROFILE_ID_RE = re.compile(r"^TPL-[0-9]{6,}$")
_PLACEHOLDER_RE = re.compile(r"\{\{[A-Za-z][A-Za-z0-9_]*\}\}")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_DECIMAL_HEADING_RE = re.compile(r"^\s*\d+(?:\.\d+)*[.、]?\s+")
_ZH_HEADING_RE = re.compile(r"^\s*第[一二三四五六七八九十百零〇两\d]+章")


class TemplateError(Exception):
    """Raised when a template cannot be resolved or safely inspected."""

    exit_code = EXIT_CONTRACT


def resolve_default_templates_dir() -> Path | None:
    """Locate optional packaged template assets."""
    for candidate in (
        REPO_ROOT / "templates",
        Path(sys.prefix) / "share/manual-ops/templates",
        Path(site.getuserbase()) / "share/manual-ops/templates",
    ):
        if candidate.is_dir():
            return candidate
    return None


def list_builtin_presets() -> list[dict[str, Any]]:
    descriptions = {
        "modern-saas": "Product-led SaaS manual with task-oriented guidance.",
        "enterprise-sop": "Controlled enterprise standard operating procedure.",
        "quickstart-guide": "Concise onboarding and quickstart guide.",
        "compliance-audit": "Traceable operating manual for compliance review.",
    }
    standards = {
        "modern-saas": ["ISO/IEC/IEEE 26514", "Diátaxis"],
        "enterprise-sop": ["ISO/IEC/IEEE 26514", "GB/T 8567"],
        "quickstart-guide": ["ISO/IEC/IEEE 26514", "Diátaxis"],
        "compliance-audit": ["ISO/IEC/IEEE 26514", "compliance audit"],
    }
    return [
        {"preset_name": name, "locales": list(SUPPORTED_LOCALES), "description": descriptions[name], "standards": standards[name]}
        for name in BUILTIN_PRESETS
    ]


def _validate_choice(preset_name: str, locale: str) -> None:
    if preset_name not in BUILTIN_PRESETS:
        raise TemplateError(f"Unknown builtin preset: {preset_name!r}.")
    if locale not in SUPPORTED_LOCALES:
        raise TemplateError(f"Unsupported locale: {locale!r}.")


def _default_profile(*, profile_id: str, locale: str, mode: str, preset_name: str | None) -> dict[str, Any]:
    zh = locale == "zh-CN"
    structure_by_preset = {
        "modern-saas": ["概述", "操作步骤", "常见问题"] if zh else ["Overview", "Procedure", "Troubleshooting"],
        "enterprise-sop": ["目的", "职责", "操作程序"] if zh else ["Purpose", "Responsibilities", "Procedure"],
        "quickstart-guide": ["准备工作", "快速开始", "下一步"] if zh else ["Prerequisites", "Quickstart", "Next steps"],
        "compliance-audit": ["控制目标", "操作记录", "已知差距"] if zh else ["Control objective", "Operating records", "Known gaps"],
    }
    return {
        "contract_version": CONTRACT_VERSION,
        "profile_id": profile_id,
        "locale": locale,
        "mode": mode,
        "preset_name": preset_name,
        "base_docx_path": None,
        "page_setup": {"paper_size": "A4" if zh else "Letter", "orientation": "portrait", "margins_cm": {"top": 2.54, "bottom": 2.54, "left": 2.54, "right": 2.54}, "header_text": None, "show_page_numbers": False},
        "typography": {"latin_font": "Calibri", "cjk_font": "Microsoft YaHei" if zh else "Calibri", "body_size_pt": 11.0, "line_spacing": 1.35 if zh else 1.15, "heading_color_hex": "#1F4E79", "heading_numbering": "chapter_zh" if zh else "decimal"},
        "document_structure": {"include_cover": True, "include_revision_table": preset_name in {"enterprise-sop", "compliance-audit"}, "include_toc_placeholder": True, "required_feature_subsections": structure_by_preset.get(preset_name or "modern-saas", []), "include_known_gaps_section": preset_name == "compliance-audit"},
        "figure_rules": {"max_width_inches": 6.0, "alignment": "center", "caption_position": "below", "caption_template": "图 {n}：{caption}" if zh else "Figure {n}: {caption}"},
        "table_rules": {"header_fill_hex": "#1F4E79", "header_text_hex": "#FFFFFF", "zebra_fill_hex": "#D9EAF7"},
        "style_mapping": {"h1": "Heading 1", "h2": "Heading 2", "h3": "Heading 3", "h4": "Heading 4", "body": "Normal", "list_ordered": "List Number", "list_bullet": "List Bullet", "table": "Table Grid"},
        "placeholders": [],
        "source_metadata": {"source_path": None, "source_sha256": None, "untrusted_reference_data": False, "extraction_warnings": []},
    }


def _raise_if_invalid(profile: dict[str, Any]) -> None:
    errors = validate_document("template-profile", profile)
    if errors:
        details = "; ".join(f"{item.code} {item.path}: {item.message}" for item in errors)
        raise TemplateError(f"Invalid template profile: {details}")


def get_builtin_profile(preset_name: str, *, locale: str = "zh-CN") -> dict[str, Any]:
    _validate_choice(preset_name, locale)
    templates_dir = resolve_default_templates_dir()
    asset = templates_dir / preset_name / f"profile.{locale}.json" if templates_dir else None
    if asset is not None and asset.is_file():
        try:
            profile = json.loads(asset.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TemplateError(f"Failed to load builtin template profile {asset}: {exc}") from exc
    else:
        preset_index = BUILTIN_PRESETS.index(preset_name) + 1
        locale_index = SUPPORTED_LOCALES.index(locale) + 1
        profile = _default_profile(profile_id=f"TPL-{preset_index:03d}{locale_index:03d}", locale=locale, mode="builtin", preset_name=preset_name)
    _raise_if_invalid(profile)
    return profile


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _profile_id(requested: str | None, sha256: str) -> str:
    value = requested or f"TPL-{int(sha256[:15], 16):018d}"
    if not _PROFILE_ID_RE.fullmatch(value):
        raise TemplateError(f"Invalid profile_id {value!r}; expected TPL- followed by at least six digits.")
    return value


def _prepare_source(workspace_dir: Path, source: Path) -> tuple[Path, str]:
    workspace = workspace_dir.resolve()
    if not workspace.is_dir():
        raise TemplateError(f"Workspace directory does not exist: {workspace_dir}")
    source = source.resolve()
    if source.suffix.lower() != ".docx" or not source.is_file() or not zipfile.is_zipfile(source):
        raise TemplateError(f"Expected a valid .docx file: {source}")
    try:
        Document(str(source))
    except Exception as exc:
        raise TemplateError(f"Failed to parse DOCX file {source}: {exc}") from exc
    return source, _sha256_file(source)


def _atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(source, tmp_path)
        os.replace(tmp_path, destination)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    finally:
        tmp_path = Path(tmp_name)
        if tmp_path.exists():
            tmp_path.unlink()


def _relative_posix(path: Path, workspace: Path) -> str:
    return path.resolve().relative_to(workspace.resolve()).as_posix()


def _detect_locale(doc: Any) -> str:
    text = "".join(paragraph.text for paragraph in doc.paragraphs if paragraph.text)
    meaningful = [char for char in text if not char.isspace() and not char.isdigit() and not re.match(r"\W", char)]
    ratio = sum(bool(_CJK_RE.fullmatch(char)) for char in meaningful) / max(len(meaningful), 1)
    return "zh-CN" if ratio >= 0.15 else "en-US"


def _style_font(style: Any, default_size: float, warnings: list[str]) -> tuple[str | None, str | None, float | None, float | None, str | None]:
    if style is None:
        return None, None, None, None, None
    latin = style.font.name
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.rFonts
    east_asia = fonts.get(qn("w:eastAsia")) if fonts is not None else None
    size = style.font.size.pt if style.font.size is not None else None
    spacing = style.paragraph_format.line_spacing
    if isinstance(spacing, Length):
        line_spacing = round(max(1.0, min(2.5, spacing.pt / (size or default_size))), 2)
        warnings.append(f"Converted fixed line spacing of {spacing.pt:g} pt in {style.name} to {line_spacing:g} times font size.")
    else:
        line_spacing = float(spacing) if isinstance(spacing, (int, float)) else None
    color = style.font.color.rgb
    return latin, east_asia, size, line_spacing, f"#{color}" if color is not None else None


def _page_profile(doc: Any, xml_text: str, defaults: dict[str, Any]) -> dict[str, Any]:
    section = doc.sections[0]
    default_width, default_height = (21, 29.7) if defaults["paper_size"] == "A4" else (21.59, 27.94)
    if section.orientation == WD_ORIENT.LANDSCAPE:
        default_width, default_height = default_height, default_width
    width_cm = section.page_width.cm if section.page_width is not None else default_width
    height_cm = section.page_height.cm if section.page_height is not None else default_height
    short, long = sorted((width_cm, height_cm))
    paper = "A4" if abs(short - 21.0) + abs(long - 29.7) <= abs(short - 21.59) + abs(long - 27.94) else "Letter"
    header = "\n".join(p.text.strip() for p in section.header.paragraphs if p.text.strip()) or None
    return {
        "paper_size": paper,
        "orientation": "landscape" if section.orientation == WD_ORIENT.LANDSCAPE or width_cm > height_cm else "portrait",
        "margins_cm": {name: round(margin.cm, 2) if (margin := getattr(section, f"{name}_margin")) is not None else default
                       for name, default in defaults["margins_cm"].items()},
        "header_text": header,
        "show_page_numbers": bool(re.search(r"(?:PAGE|NUMPAGES)", xml_text)),
    }


def _heading_numbering(doc: Any) -> str:
    headings = [p.text for p in doc.paragraphs if p.style is not None and re.fullmatch(r"Heading [1-4]", p.style.name, re.IGNORECASE)]
    if any(_ZH_HEADING_RE.match(text) for text in headings):
        return "chapter_zh"
    if any(_DECIMAL_HEADING_RE.match(text) for text in headings):
        return "decimal"
    return "none"


def _caption_template(doc: Any, locale: str) -> str:
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if match := re.match(r"^图\s*\d+\s*([：:]?)\s*", text):
            separator = match.group(1) or " "
            return f"图 {{n}}{separator}{{caption}}"
        if match := re.match(r"^Figure\s+\d+\s*(:?)\s*", text, re.IGNORECASE):
            separator = ": " if match.group(1) else " "
            return f"Figure {{n}}{separator}{{caption}}"
    return "图 {n}：{caption}" if locale == "zh-CN" else "Figure {n}: {caption}"


def _cell_fill(cell: Any) -> str | None:
    shading = cell._tc.find(qn("w:tcPr"))
    shading = shading.find(qn("w:shd")) if shading is not None else None
    value = shading.get(qn("w:fill")) if shading is not None else None
    return f"#{value.upper()}" if value and value.lower() not in {"auto", "nil"} else None


def _cell_text_color(cell: Any) -> str | None:
    for paragraph in cell.paragraphs:
        for run in paragraph.runs:
            if run.font.color.rgb is not None:
                return f"#{run.font.color.rgb}"
    return None


def _table_profile(doc: Any) -> tuple[str, str]:
    if doc.tables and doc.tables[0].rows and doc.tables[0].rows[0].cells:
        cells = doc.tables[0].rows[0].cells
        return _cell_fill(cells[0]) or "#1F4E79", _cell_text_color(cells[0]) or "#FFFFFF"
    return "#1F4E79", "#FFFFFF"


def _frequent_subsections(doc: Any) -> list[str]:
    values = [p.text.strip() for p in doc.paragraphs if p.text.strip() and p.style is not None and p.style.name.lower() in {"heading 2", "heading 3"}]
    counts = Counter(values)
    first_seen = {value: index for index, value in enumerate(values)}
    return sorted(counts, key=lambda value: (-counts[value], first_seen[value]))[:6]


def _xml_payload(source: Path) -> str:
    with zipfile.ZipFile(source) as archive:
        return "\n".join(
            archive.read(name).decode("utf-8", errors="replace")
            for name in sorted(archive.namelist())
            if name.startswith("word/") and name.endswith(".xml")
        )


def _warnings(xml_text: str) -> list[str]:
    warnings = []
    if "txbxContent" in xml_text:
        warnings.append("Floating text boxes were detected and may not be fully represented.")
    if "dgm:" in xml_text or "diagrams/" in xml_text:
        warnings.append("SmartArt content was detected and may not be fully represented.")
    multi_column = False
    for fragment in re.findall(r"<\?xml[^>]*\?>.*?(?=<\?xml|\Z)", xml_text, re.DOTALL):
        try:
            root = ElementTree.fromstring(fragment)
        except ElementTree.ParseError:
            continue
        for columns in root.iter(qn("w:cols")):
            count = columns.get(qn("w:num"))
            if (count is not None and count.isdigit() and int(count) > 1) or any(child.tag == qn("w:col") for child in columns):
                multi_column = True
                break
        if multi_column:
            break
    if multi_column:
        warnings.append("Multi-column layout was detected and may not be fully represented.")
    return warnings


def _extracted_profile(doc: Any, source: Path, *, locale: str, profile_id: str, copied_path: Path, workspace: Path) -> dict[str, Any]:
    xml_text = _xml_payload(source)
    profile = _default_profile(profile_id=profile_id, locale=locale, mode="reference_extracted", preset_name=None)
    warnings = _warnings(xml_text)
    styles = {style.name: style for style in doc.styles if style.type == 1}
    normal = styles.get("Normal", next(iter(styles.values()), None))
    heading = styles.get("Heading 1", normal)
    default_size = profile["typography"]["body_size_pt"]
    latin, cjk, size, spacing, body_color = _style_font(normal, default_size, warnings)
    heading_latin, heading_cjk, heading_color = latin, cjk, body_color
    if heading is not normal:
        heading_latin, heading_cjk, _, _, heading_color = _style_font(heading, default_size, warnings)
    fill, text_color = _table_profile(doc)
    profile["page_setup"] = _page_profile(doc, xml_text, profile["page_setup"])
    profile["typography"].update({
        "latin_font": latin or heading_latin or profile["typography"]["latin_font"],
        "cjk_font": cjk or heading_cjk or profile["typography"]["cjk_font"],
        "body_size_pt": round(size or profile["typography"]["body_size_pt"], 2),
        "line_spacing": round(spacing or profile["typography"]["line_spacing"], 2),
        "heading_color_hex": heading_color or profile["typography"]["heading_color_hex"],
        "heading_numbering": _heading_numbering(doc),
    })
    profile["document_structure"]["required_feature_subsections"] = _frequent_subsections(doc)
    profile["figure_rules"]["caption_template"] = _caption_template(doc, locale)
    profile["table_rules"].update({"header_fill_hex": fill, "header_text_hex": text_color})
    profile["source_metadata"] = {"source_path": _relative_posix(copied_path, workspace), "source_sha256": _sha256_file(source), "untrusted_reference_data": True, "extraction_warnings": warnings}
    return profile


def extract_reference_profile(workspace_dir: Path, *, reference_docx: Path, locale: str | None = None, profile_id: str | None = None) -> dict[str, Any]:
    source, source_sha = _prepare_source(workspace_dir, reference_docx)
    if locale is not None and locale not in SUPPORTED_LOCALES:
        raise TemplateError(f"Unsupported locale: {locale!r}.")
    pid = _profile_id(profile_id, source_sha)
    workspace = workspace_dir.resolve()
    destination_root = workspace / "references/templates"
    copied = destination_root / f"{pid}-reference.docx"
    doc = Document(str(source))
    resolved_locale = locale or _detect_locale(doc)
    _atomic_copy(source, copied)
    profile = _extracted_profile(doc, source, locale=resolved_locale, profile_id=pid, copied_path=copied, workspace=workspace)
    _raise_if_invalid(profile)
    _atomic_write_json(destination_root / f"{pid}.json", profile)
    return profile


def _iter_story_text(doc: Any) -> Iterable[str]:
    for paragraph in doc.paragraphs:
        yield paragraph.text
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                yield cell.text
    for section in doc.sections:
        for story in (section.header, section.footer):
            for paragraph in story.paragraphs:
                yield paragraph.text
            for table in story.tables:
                for row in table.rows:
                    for cell in row.cells:
                        yield cell.text


def _custom_style_mapping(doc: Any) -> tuple[dict[str, str], list[str]]:
    paragraph_styles = {p.style.name for p in doc.paragraphs if p.style is not None}
    table_styles = {table.style.name for table in doc.tables if table.style is not None}
    all_paragraph_styles = {style.name for style in doc.styles if style.type == 1}
    all_table_styles = {style.name for style in doc.styles if style.type == 3}
    used_or_available = paragraph_styles | all_paragraph_styles
    warnings: list[str] = []
    fallback_body = "Normal" if "Normal" in used_or_available else min(used_or_available, default="Normal")

    def choose(expected: str, fallback: str) -> str:
        if expected in used_or_available:
            return expected
        warnings.append(f"Expected style {expected!r} was not available; using {fallback!r}.")
        return fallback

    available_tables = table_styles | all_table_styles
    table_fallback = "Table Grid" if "Table Grid" in available_tables else min(available_tables, default="Table Grid")
    if not available_tables:
        warnings.append("No table style was available; tables will use a default Table Grid style.")
    mapping = {
        "h1": choose("Heading 1", fallback_body), "h2": choose("Heading 2", fallback_body),
        "h3": choose("Heading 3", fallback_body), "h4": choose("Heading 4", fallback_body),
        "body": fallback_body, "list_ordered": choose("List Number", fallback_body),
        "list_bullet": choose("List Bullet", fallback_body), "table": table_fallback,
    }
    return mapping, warnings


def inspect_custom_template(workspace_dir: Path, *, template_docx: Path, locale: str = "zh-CN", profile_id: str | None = None) -> dict[str, Any]:
    if locale not in SUPPORTED_LOCALES:
        raise TemplateError(f"Unsupported locale: {locale!r}.")
    source, source_sha = _prepare_source(workspace_dir, template_docx)
    pid = _profile_id(profile_id, source_sha)
    workspace = workspace_dir.resolve()
    destination_root = workspace / "references/templates"
    copied = destination_root / f"{pid}-template.docx"
    _atomic_copy(source, copied)
    doc = Document(str(source))
    profile = _extracted_profile(doc, source, locale=locale, profile_id=pid, copied_path=copied, workspace=workspace)
    style_mapping, style_warnings = _custom_style_mapping(doc)
    profile.update({"mode": "custom_template", "base_docx_path": _relative_posix(copied, workspace), "style_mapping": style_mapping, "placeholders": sorted({match.group(0) for text in _iter_story_text(doc) for match in _PLACEHOLDER_RE.finditer(text)})})
    profile["source_metadata"]["extraction_warnings"].extend(style_warnings)
    _raise_if_invalid(profile)
    _atomic_write_json(destination_root / f"{pid}.json", profile)
    return profile
