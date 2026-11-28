"""Generate the original built-in Manual Ops DOCX template assets."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from ops import CONTRACT_VERSION  # noqa: E402
from ops.contracts import validate_document  # noqa: E402


PRESETS: dict[str, dict[str, Any]] = {
    "modern-saas": {"color": "1E3A8A", "margin": 2.3, "cover": True, "revision": False, "toc": False, "numbering_zh": "none", "numbering_en": "decimal", "header": None, "gaps": False},
    "enterprise-sop": {"color": "0F2942", "margin": 2.54, "cover": True, "revision": True, "toc": True, "numbering_zh": "chapter_zh", "numbering_en": "decimal", "header": "{{SECTION_TITLE}} | {{VERSION}}", "gaps": False},
    "quickstart-guide": {"color": "0369A1", "margin": 1.8, "cover": False, "revision": False, "toc": False, "numbering_zh": "none", "numbering_en": "none", "header": None, "gaps": False},
    "compliance-audit": {"color": "1E293B", "margin": 2.54, "cover": True, "revision": True, "toc": True, "numbering_zh": "chapter_zh", "numbering_en": "decimal", "header": "适用环境 / Environment | {{VERSION}}", "gaps": True},
}

SUBSECTIONS = {
    "modern-saas": {"zh-CN": ["概述", "操作步骤", "常见问题"], "en-US": ["Overview", "Procedure", "Troubleshooting"]},
    "enterprise-sop": {"zh-CN": ["目的", "职责", "操作程序"], "en-US": ["Purpose", "Responsibilities", "Procedure"]},
    "quickstart-guide": {"zh-CN": ["准备工作", "快速开始", "下一步"], "en-US": ["Prerequisites", "Quickstart", "Next steps"]},
    "compliance-audit": {"zh-CN": ["控制目标", "操作记录", "已知差距"], "en-US": ["Control objective", "Operating records", "Known gaps"]},
}


def _set_style_font(style: Any, latin: str, cjk: str, size: float | None = None) -> None:
    style.font.name = latin
    if size is not None:
        style.font.size = Pt(size)
    fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
    fonts.set(qn("w:ascii"), latin)
    fonts.set(qn("w:hAnsi"), latin)
    fonts.set(qn("w:eastAsia"), cjk)


def _add_page_field(paragraph: Any) -> None:
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    paragraph._p.append(field)


def _create_docx(path: Path, config: dict[str, Any]) -> None:
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(config["margin"])
    section.bottom_margin = Cm(config["margin"])
    section.left_margin = Cm(config["margin"])
    section.right_margin = Cm(config["margin"])
    if config["header"]:
        section.header.paragraphs[0].text = config["header"]
    footer = section.footer.paragraphs[0]
    footer.alignment = 1
    _add_page_field(footer)
    normal = doc.styles["Normal"]
    _set_style_font(normal, "Calibri", "Microsoft YaHei", 11)
    normal.paragraph_format.line_spacing = 1.35
    for level in range(1, 5):
        heading = doc.styles[f"Heading {level}"]
        _set_style_font(heading, "Calibri", "Microsoft YaHei")
        heading.font.color.rgb = RGBColor.from_string(config["color"])
    doc.core_properties.title = "Manual Ops Original Template"
    doc.core_properties.author = "Manual Ops"
    doc.save(path)


def _profile(preset: str, locale: str, config: dict[str, Any], index: int) -> dict[str, Any]:
    zh = locale == "zh-CN"
    return {
        "contract_version": CONTRACT_VERSION,
        "profile_id": f"TPL-{index:03d}{1 if zh else 2:03d}",
        "locale": locale,
        "mode": "builtin",
        "preset_name": preset,
        "base_docx_path": f"templates/{preset}/template.docx",
        "page_setup": {"paper_size": "A4" if zh else "Letter", "orientation": "portrait", "margins_cm": {key: config["margin"] for key in ("top", "bottom", "left", "right")}, "header_text": config["header"], "show_page_numbers": bool(config["header"])},
        "typography": {"latin_font": "Calibri", "cjk_font": "Microsoft YaHei" if zh else "Calibri", "body_size_pt": 11.0, "line_spacing": 1.35 if zh else 1.15, "heading_color_hex": f"#{config['color']}", "heading_numbering": config["numbering_zh" if zh else "numbering_en"]},
        "document_structure": {"include_cover": config["cover"], "include_revision_table": config["revision"], "include_toc_placeholder": config["toc"], "required_feature_subsections": SUBSECTIONS[preset][locale], "include_known_gaps_section": config["gaps"]},
        "figure_rules": {"max_width_inches": 6.0 if preset != "quickstart-guide" else 5.8, "alignment": "center", "caption_position": "below", "caption_template": "图 {n}：{caption}" if zh else "Figure {n}: {caption}"},
        "table_rules": {"header_fill_hex": f"#{config['color']}", "header_text_hex": "#FFFFFF", "zebra_fill_hex": "#E8EEF7" if preset != "compliance-audit" else "#E2E8F0"},
        "style_mapping": {"h1": "Heading 1", "h2": "Heading 2", "h3": "Heading 3", "h4": "Heading 4", "body": "Normal", "list_ordered": "List Number", "list_bullet": "List Bullet", "table": "Table Grid"},
        "placeholders": ["{{SECTION_TITLE}}", "{{VERSION}}"] if config["header"] else [],
        "source_metadata": {"source_path": None, "source_sha256": None, "untrusted_reference_data": False, "extraction_warnings": []},
    }


def _spec(preset: str, locale: str) -> str:
    headings = SUBSECTIONS[preset][locale]
    if locale == "zh-CN":
        return f"# {preset} 填写规范\n\n适用于结构化操作文档。推荐章节：背景、功能说明、操作步骤、验证结果。\n\n单功能必须包含：{'、'.join(headings)}。图题使用“图 N：说明”，术语首次出现时给出全称，后续保持一致。\n"
    return f"# {preset} authoring guide\n\nUse for structured operating documentation. Recommended flow: context, feature description, procedure, and verification.\n\nEach feature must include: {', '.join(headings)}. Use “Figure N: caption” and define a term on first use, then keep it consistent.\n"


def main() -> int:
    root = REPO_ROOT / "templates"
    for index, (preset, config) in enumerate(PRESETS.items(), start=1):
        directory = root / preset
        directory.mkdir(parents=True, exist_ok=True)
        _create_docx(directory / "template.docx", config)
        for locale in ("zh-CN", "en-US"):
            profile = _profile(preset, locale, config, index)
            errors = validate_document("template-profile", profile)
            if errors:
                raise RuntimeError(f"Invalid generated profile {preset}/{locale}: {errors}")
            (directory / f"profile.{locale}.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (directory / f"spec.{locale}.md").write_text(_spec(preset, locale), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
