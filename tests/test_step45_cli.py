"""End-to-end CLI coverage for document, QA, and release workflows."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from docx import Document
from manual_ops_core.state import register_evidence
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core import EXIT_CAPABILITY, EXIT_CONTRACT, EXIT_OK

try:
    from tests.test_contracts import make_evidence, make_scope
except ImportError:
    from test_contracts import make_evidence, make_scope


CLI_PATH = REPO_ROOT / "scripts" / "manual_ops.py"


class Step45CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / "workspace"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI_PATH), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )

    def _run_ok(self, *args: str) -> dict:
        result = self._run_cli(*args)
        self.assertEqual(result.returncode, EXIT_OK, msg=result.stderr)
        return json.loads(result.stdout)

    def test_document_qa_release_cli_lifecycle(self) -> None:
        self._run_ok("init", str(self.ws))

        scope_file = self.root / "scope.json"
        scope_file.write_text(
            json.dumps(make_scope(navigation_discovery="complete")),
            encoding="utf-8",
        )
        self._run_ok("scope", "register", "--workspace", str(self.ws), str(scope_file))

        markdown_file = self.ws / "manuals" / "risk.md"
        markdown_file.write_text(
            "# Counterparty Limits\n\n"
            "<!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->\n"
            "Use the **Counterparty** filter and select `Query`.\n\n"
            "| Field | Meaning |\n| --- | --- |\n| Counterparty | Synthetic legal entity |\n",
            encoding="utf-8",
        )
        docx_file = self.ws / "manuals" / "risk.docx"
        build_json = self.ws / "nested" / "build" / "risk.json"
        missing = self._run_cli("doc", "build", "--workspace", str(self.ws), "--section-title", "Risk",
                                "--md", str(markdown_file), "--output-docx", str(docx_file))
        self.assertNotEqual(missing.returncode, EXIT_OK)
        self.assertIn("unregistered evidence_id", missing.stderr)
        self.assertFalse(docx_file.exists())
        register_evidence(self.ws, make_evidence())
        built = self._run_ok(
            "doc", "build",
            "--workspace", str(self.ws),
            "--section-title", "Risk Management",
            "--md", str(markdown_file),
            "--output-docx", str(docx_file),
            "--include-gaps-appendix",
            "--out-json", str(build_json),
        )
        self.assertEqual(built["output_path"], "manuals/risk.docx")
        self.assertEqual(json.loads(build_json.read_text(encoding="utf-8")), built)

        release_id = "REL-20261127-0001"
        staged = self._run_ok(
            "release", "stage",
            "--workspace", str(self.ws),
            "--release-id", release_id,
            "--sources-json", str(build_json),
            "--artifact", "docx", str(docx_file),
        )
        self.assertEqual(staged["lifecycle"], "candidate")
        release_artifact = self.ws / "releases" / release_id / "risk.docx"

        rendered = self._run_cli(
            "qa", "render", "--docx", str(release_artifact),
            "--output-dir", str(self.ws / "releases" / release_id / "rendered"),
        )
        self.assertIn(rendered.returncode, (EXIT_OK, EXIT_CAPABILITY), msg=rendered.stderr)
        if rendered.returncode == EXIT_OK:
            self.assertGreaterEqual(json.loads(rendered.stdout)["page_count"], 1)

        pending = self._run_ok(
            "qa", "record",
            "--workspace", str(self.ws),
            "--release-id", release_id,
            "--artifact", str(release_artifact),
            "--engine", "none",
            "--pages-json", str(self._write_json("pending-pages.json", [])),
            "--verdict", "pending_render",
        )
        self.assertEqual(pending["qa_id"], "QA-000001")

        rejected = self._run_cli(
            "release", "promote", "--workspace", str(self.ws), "--release-id", release_id,
        )
        self.assertEqual(rejected.returncode, EXIT_CONTRACT)
        self.assertIn("requires qa_ref with verdict 'passed'", rejected.stderr)

        passed_pages = [{
            "page_number": 1,
            "rendered_image_path": f"releases/{release_id}/rendered/page-001.png",
            "status": "pass",
            "notes": "Synthetic layout QA passed.",
        }]
        image_path = self.ws / passed_pages[0]["rendered_image_path"]
        image_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (10, 10)).save(image_path)
        passed = self._run_ok(
            "qa", "record",
            "--workspace", str(self.ws),
            "--qa-id", "QA-000002",
            "--release-id", release_id,
            "--artifact", str(release_artifact),
            "--engine", "libreoffice",
            "--version", "synthetic-test",
            "--os-platform", "test-platform",
            "--fonts-note", "Bundled test fonts",
            "--pages-json", str(self._write_json("passed-pages.json", passed_pages)),
            "--verdict", "passed",
        )
        self.assertEqual(passed["verdict"], "passed")

        promoted = self._run_ok(
            "release", "promote", "--workspace", str(self.ws), "--release-id", release_id,
        )
        self.assertEqual(promoted["lifecycle"], "current")

        recovered = self._run_ok("release", "recover", "--workspace", str(self.ws))
        self.assertEqual(recovered["active_release_id"], release_id)

        export_dir = self.root / "public-export"
        exported = self._run_ok(
            "release", "export",
            "--workspace", str(self.ws),
            "--release-id", release_id,
            "--export-dir", str(export_dir),
        )
        self.assertTrue(exported["sanitized"])
        self.assertEqual(
            {path.name for path in export_dir.iterdir()},
            {"risk.docx", "release.json", "qa.json"},
        )
        self.assertFalse((export_dir / "state.sqlite").exists())

    def test_doc_build_checks_sqlite_image_hash_by_default(self):
        self._run_ok("init", str(self.ws))
        image = self.ws / "image.png"
        Image.new("RGB", (100, 100), "blue").save(image)
        from manual_ops_core.images import sha256_file
        evidence = make_evidence(raw_image={"path": "image.png", "sha256": sha256_file(image),
                                            "width": 100, "height": 100}, derived_images=[])
        register_evidence(self.ws, evidence)
        markdown = self.ws / "section.md"
        markdown.write_text("![Diagram](image.png)", encoding="utf-8")
        command = ["doc", "build", "--workspace", str(self.ws), "--section-title", "Demo",
                   "--md", str(markdown), "--output-docx", str(self.ws / "manual.docx")]
        self._run_ok(*command)
        Image.new("RGB", (100, 100), "red").save(image)
        rejected = self._run_cli(*command)
        self.assertIn("SHA256 mismatch", rejected.stderr)
        self.assertNotEqual(rejected.returncode, EXIT_OK)

    def test_template_modes_cli_and_doc_build(self) -> None:
        self.ws.mkdir()

        presets = self._run_ok("template", "list")
        self.assertEqual(
            [item["preset_name"] for item in presets],
            ["modern-saas", "enterprise-sop", "quickstart-guide", "compliance-audit"],
        )
        shown = self._run_ok(
            "template", "show", "--preset", "enterprise-sop", "--locale", "en-US",
        )
        self.assertEqual(shown["preset_name"], "enterprise-sop")
        self.assertEqual(shown["locale"], "en-US")

        preset_md = self.ws / "preset.md"
        preset_md.write_text("## 目的\n\n受控目标。\n", encoding="utf-8")
        preset_output = self.ws / "preset.docx"
        strict = self._run_cli(
            "doc", "build",
            "--workspace", str(self.ws),
            "--section-title", "企业操作规范",
            "--md", str(preset_md),
            "--output-docx", str(preset_output),
            "--template-preset", "enterprise-sop",
            "--locale", "zh-CN",
            "--strict-structure",
        )
        self.assertEqual(strict.returncode, EXIT_CONTRACT, msg=strict.stderr)
        self.assertIn("Missing required feature subsection", strict.stderr)
        preset_md.write_text(
            "## 目的\n\n受控目标。\n\n## 职责\n\n审阅职责。\n\n## 操作程序\n\n执行步骤。\n",
            encoding="utf-8",
        )
        preset_built = self._run_ok(
            "doc", "build",
            "--workspace", str(self.ws),
            "--section-title", "企业操作规范",
            "--md", str(preset_md),
            "--output-docx", str(preset_output),
            "--template-preset", "enterprise-sop",
            "--locale", "zh-CN",
            "--strict-structure",
        )
        self.assertEqual(preset_built["template_mode"], "builtin")
        self.assertTrue(preset_output.is_file())

        reference_docx = self.root / "reference.docx"
        reference = Document()
        reference.add_heading("1. Feature setup", level=2)
        reference.add_paragraph("Synthetic reference body.")
        reference.save(reference_docx)
        reference_profile = self.root / "reference-profile.json"
        extracted = self._run_ok(
            "template", "extract",
            "--workspace", str(self.ws),
            "--reference", str(reference_docx),
            "--locale", "en-US",
            "--out-json", str(reference_profile),
        )
        self.assertEqual(extracted["mode"], "reference_extracted")
        validated = self._run_cli(
            "validate", "--kind", "template-profile", str(reference_profile),
        )
        self.assertEqual(validated.returncode, EXIT_OK, msg=validated.stderr)
        reference_md = self.ws / "reference.md"
        reference_md.write_text("## Feature setup\n\nConfigured safely.\n", encoding="utf-8")
        reference_output = self.ws / "reference-mode.docx"
        reference_built = self._run_ok(
            "doc", "build",
            "--workspace", str(self.ws),
            "--section-title", "Reference Mode",
            "--md", str(reference_md),
            "--output-docx", str(reference_output),
            "--template-profile", str(reference_profile),
        )
        self.assertEqual(reference_built["template_mode"], "reference_extracted")
        self.assertTrue(reference_output.is_file())

        custom_docx = self.root / "custom.docx"
        custom = Document()
        custom.add_paragraph("{{SECTION_TITLE}} / {{VERSION}}")
        custom.sections[0].header.paragraphs[0].text = "{{SECTION_TITLE}}"
        custom.save(custom_docx)
        custom_profile = self.root / "custom-profile.json"
        inspected = self._run_ok(
            "template", "inspect",
            "--workspace", str(self.ws),
            "--template", str(custom_docx),
            "--out-json", str(custom_profile),
        )
        self.assertEqual(inspected["mode"], "custom_template")
        custom_output = self.ws / "custom-mode.docx"
        custom_built = self._run_ok(
            "doc", "build",
            "--workspace", str(self.ws),
            "--section-title", "Custom Mode",
            "--md", str(reference_md),
            "--output-docx", str(custom_output),
            "--template-profile", str(custom_profile),
            "--doc-version", "v2.0",
        )
        self.assertEqual(custom_built["template_mode"], "custom_template")
        rendered = Document(custom_output)
        rendered_text = "\n".join(paragraph.text for paragraph in rendered.paragraphs)
        self.assertIn("Custom Mode / v2.0", rendered_text)
        self.assertNotIn("{{SECTION_TITLE}}", rendered_text)
        self.assertNotIn("{{VERSION}}", rendered_text)
        self.assertEqual(rendered.sections[0].header.paragraphs[0].text, "Custom Mode")

    def _write_json(self, name: str, payload: object) -> Path:
        path = self.root / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
