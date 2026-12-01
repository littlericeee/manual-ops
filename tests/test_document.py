from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core import EXIT_CONTRACT, EXIT_INTEGRITY
from manual_ops_core.document import (
    DocumentBuildError,
    UnsupportedMarkdownError,
    build_section_docx,
    parse_constrained_markdown,
)
from manual_ops_core.images import sha256_file
from manual_ops_core.templates import extract_reference_profile, get_builtin_profile, inspect_custom_template

try:
    from tests.test_contracts import make_evidence
except ImportError:
    from test_contracts import make_evidence


class DocumentBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "images").mkdir(parents=True, exist_ok=True)
        (self.ws / "manuals").mkdir(parents=True, exist_ok=True)

        self.img1 = self.ws / "images" / "limits-list.png"
        Image.new("RGB", (640, 360), color=(240, 245, 250)).save(self.img1, format="PNG")
        self.img1_sha = sha256_file(self.img1)

        self.ev1 = make_evidence(
            evidence_id="EV-000001",
            raw_image={
                "path": "images/limits-list.png",
                "sha256": self.img1_sha,
                "width": 640,
                "height": 360,
            },
            derived_images=[],
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_constrained_markdown_to_native_docx_defaults_to_clean_user_body(self) -> None:
        md1 = self.ws / "manuals" / "01-limits.md"
        md1.write_text(
            "# Counterparty Limits\n\n"
            "<!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->\n"
            "Use the **Counterparty** filter and click `Query`.\n\n"
            "1. Open the Risk Management menu.\n"
            "2. Enter counterparty name.\n\n"
            "- Supports *Tier-1* and *Tier-2* filters.\n\n"
            "| Field | Description |\n"
            "| --- | --- |\n"
            "| Counterparty | Legal entity name |\n"
            "| Limit USD | Approved credit ceiling |\n\n"
            "```text\nGET /api/limits?tier=Tier-1\n```\n\n"
            "> Read-only accounts cannot modify approved ceilings.\n\n"
            "---\n\n"
            "![Counterparty Limits List](images/limits-list.png)\n",
            encoding="utf-8",
        )

        out_docx = self.ws / "manuals" / "risk-management-v1.docx"
        result = build_section_docx(
            self.ws,
            section_title="Risk Management User Manual",
            markdown_files=[md1],
            output_docx_path=out_docx,
            evidences=[self.ev1],
            explicit_gaps=[{"operation_id": "OP-000009", "gap": "Create limit blocked in read_only mode"}],
        )
        self.assertEqual(result["output_path"], "manuals/risk-management-v1.docx")
        self.assertEqual(result["output_sha256"], sha256_file(out_docx))
        self.assertEqual(len(result["claims"]), 1)
        self.assertEqual(len(result["embedded_images"]), 1)
        self.assertEqual(result["gap_count"], 1)

        # Round-trip inspect native Word content
        doc = Document(str(out_docx))
        full_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Risk Management User Manual", full_text)
        self.assertIn("Counterparty Limits", full_text)
        self.assertIn("Figure 1: Counterparty Limits List", full_text)
        self.assertNotIn("Section sources", full_text)
        self.assertNotIn("Verified claims", full_text)
        self.assertNotIn("Known Scope Gaps", full_text)
        self.assertEqual(len(doc.tables), 1)
        self.assertEqual(len(doc.inline_shapes), 1)

    def test_explicit_and_compliance_gap_appendices_and_prose_warnings(self) -> None:
        markdown = self.ws / "manuals" / "warnings.md"
        markdown.write_text("# Review\n\n经过分析，此操作尚未验证。\n", encoding="utf-8")
        gaps = [{"operation_id": "OP-000009", "gap": "Synthetic gap"}]

        explicit_output = self.ws / "manuals" / "explicit-gaps.docx"
        explicit = build_section_docx(
            self.ws,
            section_title="Explicit Gaps",
            markdown_files=[markdown],
            output_docx_path=explicit_output,
            explicit_gaps=gaps,
            include_gaps_appendix=True,
            locale="zh-CN",
        )
        explicit_text = "\n".join(p.text for p in Document(explicit_output).paragraphs)
        self.assertIn("已知范围缺口与未验证操作", explicit_text)
        self.assertGreaterEqual(len(explicit["prose_warnings"]), 2)

        compliance_output = self.ws / "manuals" / "compliance-gaps.docx"
        build_section_docx(
            self.ws,
            section_title="Compliance Gaps",
            markdown_files=[markdown],
            output_docx_path=compliance_output,
            explicit_gaps=gaps,
            template_preset="compliance-audit",
            locale="en-US",
        )
        compliance_text = "\n".join(p.text for p in Document(compliance_output).paragraphs)
        self.assertIn("Known Scope Gaps & Unverified Operations", compliance_text)

    def test_blockquote_revision_and_gap_labels_follow_locale(self) -> None:
        markdown = self.ws / "note.md"
        markdown.write_text("> Example\n", encoding="utf-8")
        for locale, quote, revision, headers in (
            ("zh-CN", "说明：Example", "初始版本", ["操作 ID", "缺口说明"]),
            ("en-US", "Note: Example", "Initial release", ["Operation ID", "Gap Description"]),
        ):
            with self.subTest(locale=locale):
                output = self.ws / f"note-{locale}.docx"
                build_section_docx(
                    self.ws, section_title="Example", markdown_files=[markdown], output_docx_path=output,
                    template_preset="compliance-audit", locale=locale,
                    explicit_gaps=[{"operation_id": "OP-000009", "gap": "Example gap"}],
                )
                doc = Document(output)
                self.assertIn(quote, [p.text for p in doc.paragraphs])
                revision_table, gap_table = doc.tables
                self.assertEqual(revision_table.cell(1, 3).text, revision)
                self.assertEqual([cell.text for cell in gap_table.rows[0].cells], headers)

    def test_incremental_section_rebuild_preserves_previous_docx(self) -> None:
        md1 = self.ws / "manuals" / "01-limits.md"
        md1.write_text("# Limits\n\n<!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->\nFeature 1 steps.\n", encoding="utf-8")
        v1 = self.ws / "manuals" / "risk-v1.docx"
        build_section_docx(self.ws, section_title="Risk Section", markdown_files=[md1], output_docx_path=v1, evidences=[self.ev1])
        v1_bytes = v1.read_bytes()

        md2 = self.ws / "manuals" / "02-alerts.md"
        md2.write_text("# Alerts\n\n<!-- claim:CLM-000002 evidence:EV-000001 type:ui_observed -->\nFeature 2 steps.\n", encoding="utf-8")
        v2 = self.ws / "manuals" / "risk-v2.docx"
        build_section_docx(self.ws, section_title="Risk Section", markdown_files=[md1, md2], output_docx_path=v2, evidences=[self.ev1])

        self.assertEqual(v1.read_bytes(), v1_bytes)
        v2_text = "\n".join(p.text for p in Document(str(v2)).paragraphs)
        self.assertIn("Feature 1 steps.", v2_text)
        self.assertIn("Feature 2 steps.", v2_text)

    def test_rejects_raw_html_missing_or_tampered_images_and_bad_claims(self) -> None:
        with self.assertRaises(UnsupportedMarkdownError) as html_err:
            parse_constrained_markdown("# Bad\n\n<div>raw html</div>\n")
        self.assertEqual(html_err.exception.exit_code, EXIT_CONTRACT)

        # Missing image
        md_missing = self.ws / "manuals" / "missing.md"
        md_missing.write_text("# Missing\n\n![Missing](images/does-not-exist.png)\n", encoding="utf-8")
        with self.assertRaises(DocumentBuildError) as img_err:
            build_section_docx(self.ws, section_title="Risk", markdown_files=[md_missing], output_docx_path=self.ws / "out.docx")
        self.assertEqual(img_err.exception.exit_code, EXIT_INTEGRITY)

        # Tampered image SHA256
        md_tamper = self.ws / "manuals" / "tamper.md"
        md_tamper.write_text("# Tamper\n\n![Img](images/limits-list.png)\n", encoding="utf-8")
        Image.new("RGB", (640, 360), color=(10, 20, 30)).save(self.img1, format="PNG")
        with self.assertRaisesRegex(DocumentBuildError, "SHA256 mismatch"):
            build_section_docx(
                self.ws, section_title="Risk", markdown_files=[md_tamper],
                output_docx_path=self.ws / "out2.docx", evidences=[self.ev1],
            )

        # Unregistered evidence_id in claim
        md_bad_ev = self.ws / "manuals" / "bad-ev.md"
        md_bad_ev.write_text("# Bad Ev\n\n<!-- claim:CLM-000010 evidence:EV-999999 type:ui_observed -->\nText.\n", encoding="utf-8")
        with self.assertRaisesRegex(DocumentBuildError, "EV-999999"):
            build_section_docx(
                self.ws, section_title="Risk", markdown_files=[md_bad_ev],
                output_docx_path=self.ws / "out3.docx", evidences=[self.ev1],
            )

        # Cross-file duplicate claim_id
        md_a = self.ws / "manuals" / "a.md"
        md_b = self.ws / "manuals" / "b.md"
        md_a.write_text("# A\n\n<!-- claim:CLM-000020 evidence:EV-000001 type:ui_observed -->\nA.\n", encoding="utf-8")
        md_b.write_text("# B\n\n<!-- claim:CLM-000020 evidence:EV-000001 type:ui_observed -->\nB.\n", encoding="utf-8")
        with self.assertRaises(UnsupportedMarkdownError):
            build_section_docx(
                self.ws, section_title="Risk", markdown_files=[md_a, md_b],
                output_docx_path=self.ws / "out4.docx", evidences=[self.ev1],
            )

    def test_builtin_enterprise_profiles_render_localized_structure_and_styles(self) -> None:
        for locale in ("zh-CN", "en-US"):
            headings = (["目的", "职责", "操作程序"] if locale == "zh-CN" else ["Purpose", "Responsibilities", "Procedure"])
            md = self.ws / "manuals" / f"enterprise-{locale}.md"
            md.write_text(
                ("# 功能说明\n\n" if locale == "zh-CN" else "# Feature Guide\n\n")
                + "\n\n".join(f"## {heading}\nContent for {heading}." for heading in headings)
                + "\n\n| Field | Value |\n| --- | --- |\n| Mode | Read only |\n\n"
                + "![Main view](images/limits-list.png)\n",
                encoding="utf-8",
            )
            output = self.ws / "manuals" / f"enterprise-{locale}.docx"
            result = build_section_docx(
                self.ws, section_title="Operations Guide", markdown_files=[md], output_docx_path=output,
                evidences=[self.ev1], template_preset="enterprise-sop", locale=locale,
            )
            self.assertEqual(result["template_mode"], "builtin")
            self.assertEqual(result["locale"], locale)
            self.assertEqual(result["structure_warnings"], [])
            doc = Document(output)
            text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("修订记录" if locale == "zh-CN" else "Revision History", text)
            self.assertIn("图 1：Main view" if locale == "zh-CN" else "Figure 1: Main view", text)
            self.assertTrue(any(p.text.startswith("1.1 ") for p in doc.paragraphs), text)
            header_cell = doc.tables[-1].cell(0, 0)
            shading = header_cell._tc.get_or_add_tcPr().find(qn("w:shd"))
            self.assertEqual(shading.get(qn("w:fill")), "0F2942")

    def test_reference_profile_and_custom_template_modes(self) -> None:
        reference = self.ws / "reference.docx"
        ref_doc = Document()
        ref_doc.add_heading("1. Feature setup", level=2)
        ref_doc.add_paragraph("Reference body")
        ref_doc.save(reference)
        reference_profile = extract_reference_profile(
            self.ws, reference_docx=reference, locale="en-US", profile_id="TPL-300001"
        )
        md = self.ws / "manuals" / "reference.md"
        md.write_text("## Feature setup\n\nConfigured safely.\n", encoding="utf-8")
        reference_result = build_section_docx(
            self.ws, section_title="Reference Mode", markdown_files=[md],
            output_docx_path=self.ws / "manuals" / "reference-mode.docx", template_profile=reference_profile,
        )
        self.assertEqual(reference_result["template_mode"], "reference_extracted")

        custom_source = self.ws / "custom.docx"
        custom_doc = Document()
        custom_doc.add_paragraph("{{SECTION_TITLE}} / {{VERSION}}")
        header = custom_doc.sections[0].header.paragraphs[0]
        run = header.add_run("{{SECTION")
        run.add_picture(str(self.img1))
        header.add_run("_TITLE}}")
        custom_doc.sections[0].footer.paragraphs[0].text = "Template footer {{VERSION}}"
        table = custom_doc.add_table(rows=1, cols=1)
        table.cell(0, 0).text = "{{VERSION}}"
        custom_doc.save(custom_source)
        original = custom_source.read_bytes()
        custom_profile = inspect_custom_template(
            self.ws, template_docx=custom_source, locale="en-US", profile_id="TPL-300002"
        )
        custom_profile["page_setup"]["show_page_numbers"] = True
        custom_result = build_section_docx(
            self.ws, section_title="Custom Mode", markdown_files=[md],
            output_docx_path=self.ws / "manuals" / "custom-mode.docx",
            template_profile=custom_profile, doc_version="v2.4",
        )
        rendered = Document(self.ws / "manuals" / "custom-mode.docx")
        rendered_text = "\n".join(p.text for p in rendered.paragraphs)
        self.assertIn("Custom Mode / v2.4", rendered_text)
        self.assertEqual(rendered.tables[0].cell(0, 0).text, "v2.4")
        self.assertEqual(rendered.sections[0].header.paragraphs[0].text, "Custom Mode")
        self.assertEqual(len(rendered.sections[0].header._element.xpath(".//w:drawing")), 1)
        self.assertEqual(rendered.sections[0].footer.paragraphs[0].text, "Template footer v2.4")
        self.assertEqual(len(rendered.sections[0].footer._element.xpath(".//w:fldSimple")), 1)
        self.assertEqual(custom_source.read_bytes(), original)
        self.assertEqual(custom_result["template_mode"], "custom_template")

    def test_nested_lists_mixed_images_and_per_source_paths(self):
        sources = []
        for name, color in (("first", "red"), ("second", "blue")):
            folder = self.ws / name
            folder.mkdir()
            Image.new("RGB", (20, 20), color).save(folder / "item.png")
            sources.append(folder / "source.md")
        sources[0].write_text(
            "1. Parent\n\n   Parent continuation\n\n"
            "   1. Child\n      - Leaf ![List](item.png) tail\n2. Sibling\n\n"
            "| Header |\n| --- |\n| Cell ![Table](item.png) |\n", encoding="utf-8")
        sources[1].write_text("> Quote ![Quoted](item.png) after\n", encoding="utf-8")
        profile = get_builtin_profile("modern-saas", locale="en-US")
        profile["figure_rules"]["caption_position"] = "above"
        output = self.ws / "out.docx"
        result = build_section_docx(self.ws, section_title="Mixed", markdown_files=sources,
                                    output_docx_path=output, template_profile=profile)
        doc = Document(output)
        images = doc._element.body.xpath(".//w:drawing")
        self.assertEqual(len(images), 3)
        for n, (drawing, caption) in enumerate(zip(images, ["List", "Table", "Quoted"]), 1):
            p = drawing.xpath("ancestor::w:p")[0]
            self.assertEqual("".join(p.getprevious().itertext(qn("w:t"))), f"Figure {n}: {caption}")
        self.assertEqual(len(doc.tables[-1].cell(1, 0)._tc.xpath(".//w:drawing")), 1)
        self.assertEqual(result["embedded_images"], [
            {"path": f"{name}/item.png", "sha256": sha256_file(self.ws / name / "item.png")}
            for name in ("first", "second")])
        numbers = {p.text: p._p.xpath("./w:pPr/w:numPr/w:numId/@w:val")[0] for p in doc.paragraphs
                   if p.text in {"Parent", "Child", "Sibling"}}
        self.assertEqual(numbers["Parent"], numbers["Sibling"])
        self.assertNotEqual(numbers["Child"], numbers["Parent"])
        levels = [p.paragraph_format.left_indent.inches for p in doc.paragraphs
                  if p.text.strip() in {"Parent", "Parent continuation", "Child", "Leaf"}]
        self.assertEqual(levels, [0.25, 0.25, 0.5, 0.75])

    def test_structure_warnings_and_strict_structure(self) -> None:
        md = self.ws / "manuals" / "incomplete.md"
        md.write_text("## Purpose\n\nOnly one required subsection.\n", encoding="utf-8")
        result = build_section_docx(
            self.ws, section_title="Incomplete", markdown_files=[md],
            output_docx_path=self.ws / "manuals" / "incomplete.docx",
            template_preset="enterprise-sop", locale="en-US",
        )
        self.assertEqual(len(result["structure_warnings"]), 2)
        with self.assertRaisesRegex(UnsupportedMarkdownError, "Responsibilities"):
            build_section_docx(
                self.ws, section_title="Incomplete", markdown_files=[md],
                output_docx_path=self.ws / "manuals" / "strict.docx",
                template_preset="enterprise-sop", locale="en-US", strict_structure=True,
            )


if __name__ == "__main__":
    unittest.main()
