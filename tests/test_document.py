from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

from docx import Document
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops import EXIT_CONTRACT, EXIT_INTEGRITY  # noqa: E402
from ops.document import (  # noqa: E402
    DocumentBuildError,
    UnsupportedMarkdownError,
    build_section_docx,
    parse_constrained_markdown,
)
from ops.images import sha256_file  # noqa: E402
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

    def test_constrained_markdown_to_native_docx_with_gaps_and_roundtrip(self) -> None:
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
        self.assertIn("Known Scope Gaps & Unverified Operations", full_text)
        self.assertEqual(len(doc.tables), 2)
        self.assertEqual(len(doc.inline_shapes), 1)
        self.assertEqual(doc.tables[1].rows[1].cells[0].text, "OP-000009")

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


if __name__ == "__main__":
    unittest.main()
