from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from docx import Document

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops import EXIT_CONTRACT  # noqa: E402
from ops.contracts import validate_document  # noqa: E402
from ops.prd import PrdError, import_prd, list_prds, read_prd_section  # noqa: E402
from ops.state import init_workspace  # noqa: E402


class PrdTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        init_workspace(self.ws)
        self.src_dir = Path(self.tmp.name) / "src"
        self.src_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "manual_ops.py"), *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_empty_module_returns_empty_list(self) -> None:
        self.assertEqual(list_prds(self.ws), [])
        self.assertEqual(list_prds(self.ws, module_id="MOD-UNLISTED"), [])

    def test_import_markdown_list_read_and_validate(self) -> None:
        md_file = self.src_dir / "counterparty_prd.md"
        md_file.write_text(
            "# Counterparty Risk Overview\n"
            "Intro paragraph for risk desk.\n\n"
            "## Filter Rules\n"
            "Filter by counterparty ID and date range.\n"
            + ("Detail line for quota check.\n" * 10)
            + "\n### Threshold Matrix\n"
            "Threshold table description.\n",
            encoding="utf-8",
        )

        record = import_prd(
            self.ws,
            module_id="MOD-RISK",
            title="Counterparty Risk PRD",
            source_file=md_file,
            doc_version="v1.2",
        )
        self.assertEqual(record["prd_id"], "PRD-000001")
        self.assertEqual(record["evidence_role"], "external_doc")
        self.assertEqual(record["source_format"], "markdown")
        self.assertEqual(len(record["sections"]), 3)
        self.assertEqual(validate_document("prd", record), [])

        # Duplicate import with same sha256 + module_id is rejected
        with self.assertRaises(PrdError):
            import_prd(
                self.ws,
                module_id="MOD-RISK",
                title="Counterparty Risk PRD Duplicate",
                source_file=md_file,
            )

        listed = list_prds(self.ws, module_id="MOD-RISK")
        self.assertEqual(len(listed), 1)
        self.assertNotIn("content", json.dumps(listed))
        self.assertEqual(list_prds(self.ws, module_id="MOD-OTHER"), [])

        # On-demand section_index + max_chars truncation
        sec2 = read_prd_section(self.ws, prd_id="PRD-000001", section_index=2, max_chars=45)
        self.assertEqual(sec2["evidence_role"], "external_doc")
        self.assertTrue(sec2["untrusted_reference_data"])
        self.assertEqual(len(sec2["matched_sections"]), 1)
        self.assertEqual(sec2["matched_sections"][0]["section_index"], 2)
        self.assertTrue(sec2["matched_sections"][0]["truncated"])
        self.assertLessEqual(len(sec2["matched_sections"][0]["content"]), 45)

        # Query filtering
        q_res = read_prd_section(self.ws, prd_id="PRD-000001", query="Threshold")
        self.assertEqual([s["section_index"] for s in q_res["matched_sections"]], [3])

    def test_import_docx_and_reject_bad_module_id(self) -> None:
        docx_path = self.src_dir / "limits_prd.docx"
        doc = Document()
        doc.add_heading("Limit Rules", level=1)
        doc.add_paragraph("Read-only exposure check rules.")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "Rule table"
        doc.add_heading("Export Format", level=2)
        doc.add_paragraph("CSV columns include Limit ID and Status.")
        doc.save(str(docx_path))

        with self.assertRaises(PrdError):
            import_prd(
                self.ws,
                module_id="../bad",
                title="Invalid Module",
                source_file=docx_path,
            )

        for bad in (".", ".."):
            with self.subTest(bad=bad), self.assertRaises(PrdError):
                import_prd(self.ws, module_id=bad, title="Invalid Module", source_file=docx_path)
        rec = import_prd(
            self.ws,
            module_id="MOD-LIMIT",
            title="Limit PRD",
            source_file=docx_path,
        )
        self.assertEqual(rec["source_format"], "docx")
        self.assertEqual([s["heading"] for s in rec["sections"]], ["Limit Rules", "Export Format"])
        loaded = read_prd_section(self.ws, prd_id=rec["prd_id"], section_index=2)
        self.assertIn("CSV columns include Limit ID", loaded["matched_sections"][0]["content"])
        self.assertNotIn("Rule table", loaded["matched_sections"][0]["content"])
        first = read_prd_section(self.ws, prd_id=rec["prd_id"], section_index=1)
        self.assertIn("Rule table", first["matched_sections"][0]["content"])

    def test_concurrent_imports_preserve_both_records(self):
        source = self.src_dir / "prd.md"
        source.write_text("# Rules\n", encoding="utf-8")
        command = [sys.executable, str(SCRIPTS_DIR / "manual_ops.py"), "prd", "import",
                   "--workspace", str(self.ws), "--file", str(source), "--title", "Rules", "--module-id"]
        processes = [subprocess.Popen([*command, module], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True) for module in ("first", "second", "third")]
        ids = []
        for process in processes:
            output, error = process.communicate(timeout=40)
            self.assertEqual(process.returncode, 0, error)
            ids.append(json.loads(output)["prd_id"])
        self.assertEqual(sorted(ids), ["PRD-000001", "PRD-000002", "PRD-000003"])
        self.assertEqual({record["prd_id"] for record in list_prds(self.ws)}, set(ids))

    def test_cli_prd_import_list_read_and_validate(self) -> None:
        txt_file = self.src_dir / "plain_notes.txt"
        txt_file.write_text("Plain fallback notes without markdown headings.\n", encoding="utf-8")

        imp = self._run_cli(
            "prd",
            "import",
            "--workspace",
            str(self.ws),
            "--module-id",
            "MOD-PLAIN",
            "--title",
            "Plain Notes PRD",
            "--file",
            str(txt_file),
        )
        self.assertEqual(imp.returncode, 0, msg=imp.stderr)
        rec = json.loads(imp.stdout)
        self.assertEqual(rec["sections"][0]["heading"], "Full Document")

        record_file = Path(self.tmp.name) / "prd_record.json"
        record_file.write_text(imp.stdout, encoding="utf-8")
        val = self._run_cli("validate", "--kind", "prd", str(record_file))
        self.assertEqual(val.returncode, 0, msg=val.stderr)

        lst = self._run_cli("prd", "list", "--workspace", str(self.ws), "--module-id", "MOD-PLAIN")
        self.assertEqual(lst.returncode, 0, msg=lst.stderr)
        self.assertEqual(len(json.loads(lst.stdout)), 1)

        rd = self._run_cli(
            "prd",
            "read",
            "--workspace",
            str(self.ws),
            "--prd-id",
            rec["prd_id"],
            "--query",
            "fallback",
            "--max-chars",
            "200",
        )
        self.assertEqual(rd.returncode, 0, msg=rd.stderr)
        payload = json.loads(rd.stdout)
        self.assertEqual(payload["evidence_role"], "external_doc")
        self.assertTrue(payload["untrusted_reference_data"])
        self.assertEqual(len(payload["matched_sections"]), 1)

        bad_rd = self._run_cli("prd", "read", "--workspace", str(self.ws), "--prd-id", "PRD-999999")
        self.assertEqual(bad_rd.returncode, EXIT_CONTRACT)


if __name__ == "__main__":
    unittest.main()
