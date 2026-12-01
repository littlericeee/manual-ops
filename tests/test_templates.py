from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops.contracts import validate_document  # noqa: E402
from ops.templates import (  # noqa: E402
    BUILTIN_PRESETS,
    extract_reference_profile,
    get_builtin_profile,
    inspect_custom_template,
    list_builtin_presets,
)


def _set_east_asia_font(style, name: str) -> None:
    fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
    fonts.set(qn("w:eastAsia"), name)


def _shade_cell(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), fill)
    tc_pr.append(shading)


def _make_reference_docx(path: Path, *, zh: bool, text_box: bool = False) -> None:
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(2.1)
    section.left_margin = Cm(2.2)
    section.right_margin = Cm(2.3)
    if not zh:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = section.page_height, section.page_width
    section.header.paragraphs[0].text = "操作手册" if zh else "Operations Manual"

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    _set_east_asia_font(normal, "Microsoft YaHei" if zh else "Calibri")
    normal.font.size = Pt(10.5 if zh else 11)
    normal.paragraph_format.line_spacing = 1.4 if zh else 1.2
    heading = doc.styles["Heading 1"]
    heading.font.name = "Calibri"
    _set_east_asia_font(heading, "Microsoft YaHei" if zh else "Calibri")
    heading.font.color.rgb = RGBColor(0x12, 0x34, 0x56)

    doc.add_heading("第一章 操作说明" if zh else "1. Operating Guide", level=1)
    subsection = "功能配置" if zh else "Feature setup"
    doc.add_heading(subsection, level=2)
    doc.add_paragraph("这是用于语言识别的中文正文，包含操作步骤、注意事项和结果说明。" if zh else "This reference manual explains configuration, procedures, expected results, and troubleshooting guidance.")
    doc.add_heading(subsection, level=3)
    doc.add_paragraph("图 1：主界面" if zh else "Figure 1: Main screen")

    table = doc.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    table.cell(0, 0).text = "字段" if zh else "Field"
    table.cell(0, 1).text = "说明" if zh else "Description"
    for cell in table.rows[0].cells:
        _shade_cell(cell, "445566")
        for run in cell.paragraphs[0].runs:
            run.font.color.rgb = RGBColor(0xFF, 0xEE, 0xDD)
    doc.save(path)

    if text_box:
        with zipfile.ZipFile(path, "r") as source:
            entries = {name: source.read(name) for name in source.namelist()}
        xml = entries["word/document.xml"].replace(b"</w:body>", b"<w:p><w:r><w:txbxContent><w:p/></w:txbxContent></w:r></w:p></w:body>")
        entries["word/document.xml"] = xml
        replacement = path.with_suffix(".replacement.docx")
        with zipfile.ZipFile(replacement, "w") as target:
            for name in sorted(entries):
                target.writestr(name, entries[name])
        replacement.replace(path)


class BuiltinTemplateTests(unittest.TestCase):
    def test_all_presets_and_locales_are_valid_and_localized(self) -> None:
        self.assertEqual([item["preset_name"] for item in list_builtin_presets()], list(BUILTIN_PRESETS))
        for preset in BUILTIN_PRESETS:
            zh = get_builtin_profile(preset, locale="zh-CN")
            en = get_builtin_profile(preset, locale="en-US")
            with self.subTest(preset=preset, locale="zh-CN"):
                self.assertEqual(validate_document("template-profile", zh), [])
                self.assertEqual(zh["typography"]["cjk_font"], "Microsoft YaHei")
                self.assertEqual(zh["typography"]["latin_font"], "Calibri")
                self.assertEqual(zh["typography"]["line_spacing"], 1.35)
                self.assertEqual(zh["figure_rules"]["caption_template"], "图 {n}：{caption}")
            with self.subTest(preset=preset, locale="en-US"):
                self.assertEqual(validate_document("template-profile", en), [])
                self.assertEqual(en["typography"]["cjk_font"], "Calibri")
                self.assertEqual(en["typography"]["line_spacing"], 1.15)
                self.assertEqual(en["figure_rules"]["caption_template"], "Figure {n}: {caption}")


class ReferenceExtractionTests(unittest.TestCase):
    def test_fixed_line_spacing_and_missing_template_properties(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = Document()
            style = doc.styles["Normal"]
            style.name = "Body custom"
            style.font.size = Pt(12)
            style.paragraph_format.line_spacing = Pt(18)
            doc.styles["Heading 1"].delete()
            for style in list(doc.styles):
                if style.type == 3:
                    style.delete()
            section = doc.sections[0]
            section.page_width = section.page_height = section.top_margin = None
            path = root / "sparse.docx"
            doc.save(path)
            profile = inspect_custom_template(root, template_docx=path)
            self.assertEqual(validate_document("template-profile", profile), [])
            self.assertEqual(profile["typography"]["line_spacing"], 1.5)
            self.assertTrue(any("18 pt" in warning for warning in profile["source_metadata"]["extraction_warnings"]))
            self.assertEqual(profile["page_setup"]["margins_cm"]["top"], 2.54)
            self.assertEqual(profile["style_mapping"]["table"], "Table Grid")

    def test_extracts_zh_and_en_reference_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for zh, pid in ((True, "TPL-100001"), (False, "TPL-100002")):
                source = root / ("zh.docx" if zh else "en.docx")
                _make_reference_docx(source, zh=zh, text_box=zh)
                original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
                profile = extract_reference_profile(root, reference_docx=source, profile_id=pid)
                with self.subTest(locale=profile["locale"]):
                    self.assertEqual(validate_document("template-profile", profile), [])
                    self.assertEqual(profile["locale"], "zh-CN" if zh else "en-US")
                    self.assertEqual(profile["typography"]["cjk_font"], "Microsoft YaHei" if zh else "Calibri")
                    self.assertEqual(profile["typography"]["heading_color_hex"], "#123456")
                    self.assertEqual(profile["typography"]["heading_numbering"], "chapter_zh" if zh else "decimal")
                    self.assertEqual(profile["table_rules"]["header_fill_hex"], "#445566")
                    self.assertEqual(profile["table_rules"]["header_text_hex"], "#FFEEDD")
                    self.assertEqual(profile["figure_rules"]["caption_template"], "图 {n}：{caption}" if zh else "Figure {n}: {caption}")
                    self.assertIn("功能配置" if zh else "Feature setup", profile["document_structure"]["required_feature_subsections"])
                    self.assertTrue(profile["source_metadata"]["untrusted_reference_data"])
                    self.assertEqual(profile["source_metadata"]["source_sha256"], original_hash)
                    self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), original_hash)
                if zh:
                    self.assertTrue(any("text boxes" in warning for warning in profile["source_metadata"]["extraction_warnings"]))


class CustomTemplateTests(unittest.TestCase):
    def test_extracts_placeholders_and_preserves_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "custom.docx"
            doc = Document()
            doc.add_heading("{{SECTION_TITLE}}", level=1)
            doc.add_paragraph("Version {{VERSION}} and {{SECTION_TITLE}}")
            table = doc.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "{{TABLE_VALUE}}"
            doc.sections[0].header.paragraphs[0].text = "{{HEADER_TEXT}}"
            doc.save(source)
            original = source.read_bytes()

            profile = inspect_custom_template(root, template_docx=source, profile_id="TPL-200001")

            self.assertEqual(validate_document("template-profile", profile), [])
            self.assertEqual(profile["base_docx_path"], "references/templates/TPL-200001-template.docx")
            self.assertEqual(profile["placeholders"], ["{{HEADER_TEXT}}", "{{SECTION_TITLE}}", "{{TABLE_VALUE}}", "{{VERSION}}"])
            self.assertEqual(source.read_bytes(), original)
            self.assertTrue((root / profile["base_docx_path"]).is_file())


class TemplateSemanticTests(unittest.TestCase):
    def test_rejects_invalid_mode_combinations(self) -> None:
        base = get_builtin_profile("modern-saas")
        missing_preset = copy.deepcopy(base)
        missing_preset["preset_name"] = None
        self.assertIn("TPL_BUILTIN_MISSING_PRESET", {error.code for error in validate_document("template-profile", missing_preset)})

        custom = copy.deepcopy(base)
        custom.update({"mode": "custom_template", "preset_name": None, "base_docx_path": None})
        custom["source_metadata"].update({"source_sha256": "a" * 64, "untrusted_reference_data": True})
        self.assertIn("TPL_CUSTOM_MISSING_BASE_DOCX", {error.code for error in validate_document("template-profile", custom)})

        reference = copy.deepcopy(base)
        reference.update({"mode": "reference_extracted", "preset_name": None})
        reference["source_metadata"].update({"source_sha256": "a" * 64, "untrusted_reference_data": False})
        self.assertIn("TPL_REFERENCE_UNTRUSTED_REQUIRED", {error.code for error in validate_document("template-profile", reference)})


if __name__ == "__main__":
    unittest.main()
