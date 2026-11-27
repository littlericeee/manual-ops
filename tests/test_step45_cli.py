"""End-to-end CLI coverage for document, QA, and release workflows."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops import EXIT_CAPABILITY, EXIT_CONTRACT, EXIT_OK  # noqa: E402
try:
    from tests.test_contracts import make_scope
except ImportError:
    from test_contracts import make_scope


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
        build_json = self.ws / "manuals" / "risk-build.json"
        built = self._run_ok(
            "doc", "build",
            "--workspace", str(self.ws),
            "--section-title", "Risk Management",
            "--md", str(markdown_file),
            "--output-docx", str(docx_file),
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

    def _write_json(self, name: str, payload: object) -> Path:
        path = self.root / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
