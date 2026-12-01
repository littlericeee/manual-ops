from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image
from PIL.PngImagePlugin import PngInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core.sanitize import scan_directory, scan_directory_detailed


class BinarySanitizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_docx_body_text_is_scanned(self) -> None:
        dirty_term = "restricted" + "-sample-name"
        document = Document()
        document.add_paragraph(f"Do not publish {dirty_term}.")
        document.save(self.root / "manual.docx")
        blocklist = self.root / "blocklist.txt"
        blocklist.write_text(dirty_term, encoding="utf-8")

        findings = scan_directory(self.root, blocklist_file=blocklist)

        self.assertTrue(any(f.rule == "BLOCKLIST_TERM" and f.path == "manual.docx" for f in findings))

    def test_png_text_metadata_is_scanned_and_requires_manual_review(self) -> None:
        dirty_ip = "192." + "168.50.7"
        metadata = PngInfo()
        metadata.add_text("Comment", f"Server {dirty_ip}")
        with Image.new("RGB", (8, 8), "white") as image:
            image.save(self.root / "annotated.png", pnginfo=metadata)

        result = scan_directory_detailed(self.root)

        self.assertTrue(any(f.rule == "PRIVATE_IPV4" for f in result["findings"]))
        self.assertEqual(result["manual_review_required"][0]["path"], "annotated.png")

    def test_plain_png_requires_manual_review_for_pixel_text(self) -> None:
        with Image.new("RGB", (8, 8), "white") as image:
            image.save(self.root / "plain.png")

        result = scan_directory_detailed(self.root)

        self.assertEqual(result["findings"], [])
        self.assertEqual(result["manual_review_required"][0]["path"], "plain.png")
        self.assertIn("pixel", result["manual_review_required"][0]["reason"].lower())

    def test_pdf_requires_manual_review_without_pymupdf(self) -> None:
        (self.root / "manual.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")

        with patch("manual_ops_core.sanitize.importlib.util.find_spec", return_value=None):
            result = scan_directory_detailed(self.root)

        self.assertEqual(result["findings"], [])
        self.assertEqual(result["manual_review_required"][0]["path"], "manual.pdf")
        self.assertIn("pymupdf", result["manual_review_required"][0]["reason"].lower())


if __name__ == "__main__":
    unittest.main()
