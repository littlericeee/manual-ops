from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops import EXIT_CAPABILITY, EXIT_CONTRACT, EXIT_INTEGRITY  # noqa: E402
from ops.document import build_section_docx  # noqa: E402
from ops.release import (  # noqa: E402
    ReleaseContractError,
    ReleaseError,
    RendererUnavailableError,
    export_public_bundle,
    promote_release,
    record_layout_qa,
    recover_release_state,
    render_docx_pages,
    stage_candidate_release,
)
from ops.state import init_workspace, list_audit_events, register_scope  # noqa: E402
try:
    from tests.test_contracts import make_scope
except ImportError:
    from test_contracts import make_scope


class ReleaseEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        init_workspace(self.ws)
        self.scope = make_scope(navigation_discovery="complete")
        register_scope(self.ws, self.scope)

        self.md_file = self.ws / "manuals" / "01-limits.md"
        self.md_file.parent.mkdir(parents=True, exist_ok=True)
        self.md_file.write_text("# Counterparty Limits\n\nQuery counterparty limits.\n", encoding="utf-8")
        self.docx_file = self.ws / "manuals" / "risk.docx"
        self.build_meta = build_section_docx(
            self.ws,
            section_title="Risk Management",
            markdown_files=[self.md_file],
            output_docx_path=self.docx_file,
        )
        self.cov = {
            "total_operations": 1,
            "completed_operations": 1,
            "outcome_verified_operations": 1,
            "unresolved_gaps": 0,
            "blocked_operations": 0,
            "navigation_discovery": "complete",
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _stage(self, release_id: str) -> dict:
        return stage_candidate_release(
            self.ws,
            release_id=release_id,
            scope=self.scope,
            coverage_summary=self.cov,
            explicit_gaps=[],
            sources=self.build_meta["sources"],
            artifact_files=[("docx", self.docx_file)],
        )

    def _pass_qa(self, release_id: str, qa_id: str = "QA-000001") -> dict:
        art = self.ws / "releases" / release_id / "risk.docx"
        return record_layout_qa(
            self.ws,
            qa_id=qa_id,
            release_id=release_id,
            artifact_path=art,
            renderer_engine="libreoffice",
            renderer_version="7.6",
            os_platform="linux",
            fonts_note="Noto Sans",
            pages=[{"page_number": 1, "rendered_image_path": f"releases/{release_id}/page-001.png", "status": "pass", "notes": "ok"}],
            verdict="passed",
        )

    def test_immutable_release_dir_and_pending_render_gate(self) -> None:
        rel = self._stage("REL-20261127-0001")
        self.assertEqual(rel["lifecycle"], "candidate")

        with self.assertRaises(ReleaseError) as dup_err:
            self._stage("REL-20261127-0001")
        self.assertEqual(dup_err.exception.exit_code, EXIT_INTEGRITY)

        with patch("ops.release.shutil.which", return_value=None):
            with self.assertRaises(RendererUnavailableError) as ren_err:
                render_docx_pages(self.docx_file, self.ws / "rendered")
            self.assertEqual(ren_err.exception.exit_code, EXIT_CAPABILITY)

        art = self.ws / "releases" / "REL-20261127-0001" / "risk.docx"
        qa = record_layout_qa(
            self.ws,
            qa_id="QA-000001",
            release_id="REL-20261127-0001",
            artifact_path=art,
            renderer_engine="none",
            renderer_version=None,
            os_platform="linux",
            fonts_note=None,
            pages=[],
            verdict="pending_render",
        )
        self.assertEqual(qa["verdict"], "pending_render")

        with self.assertRaises(ReleaseContractError) as prom_err:
            promote_release(self.ws, release_id="REL-20261127-0001")
        self.assertEqual(prom_err.exception.exit_code, EXIT_CONTRACT)
        self.assertFalse((self.ws / "current.json").exists())

    def test_source_or_artifact_tampering_blocks_promotion(self) -> None:
        self._stage("REL-20261127-0001")
        self._pass_qa("REL-20261127-0001")

        # Tamper source markdown after staging
        self.md_file.write_text("# Counterparty Limits\n\nEdited after build.\n", encoding="utf-8")
        with self.assertRaisesRegex(ReleaseError, "Source changed"):
            promote_release(self.ws, release_id="REL-20261127-0001")

        # Rebuild & restage, then tamper staged artifact
        self.build_meta = build_section_docx(
            self.ws, section_title="Risk Management",
            markdown_files=[self.md_file], output_docx_path=self.docx_file,
        )
        self._stage("REL-20261127-0002")
        self._pass_qa("REL-20261127-0002", qa_id="QA-000002")
        (self.ws / "releases" / "REL-20261127-0002" / "risk.docx").write_bytes(b"corrupted")
        with self.assertRaisesRegex(ReleaseError, "tampered"):
            promote_release(self.ws, release_id="REL-20261127-0002")

    def test_atomic_promotion_archival_and_crash_recovery(self) -> None:
        self._stage("REL-20261127-0001")
        self._pass_qa("REL-20261127-0001", qa_id="QA-000001")
        r1 = promote_release(self.ws, release_id="REL-20261127-0001")
        self.assertEqual(r1["lifecycle"], "current")
        self.assertEqual(json.loads((self.ws / "current.json").read_text(encoding="utf-8"))["release_id"], "REL-20261127-0001")

        # Pre-switch crash: os.replace fails on current.json -> old current stays intact
        self._stage("REL-20261127-0002")
        self._pass_qa("REL-20261127-0002", qa_id="QA-000002")
        real_replace = os.replace

        def fail_current(src, dst):
            if Path(dst).name == "current.json":
                raise OSError("Simulated crash before pointer switch")
            return real_replace(src, dst)

        with patch("ops.release.os.replace", side_effect=fail_current):
            with self.assertRaises(OSError):
                promote_release(self.ws, release_id="REL-20261127-0002")

        rec1 = recover_release_state(self.ws)
        self.assertEqual(rec1["active_release_id"], "REL-20261127-0001")
        self.assertEqual(rec1["reconciled_releases"], [])
        self.assertIn("REL-20261127-0002", rec1["candidates"])

        # Post-switch crash: current.json switched to REL-0002, but release.json still says candidate
        (self.ws / "current.json").write_text(
            json.dumps({
                "contract_version": "1.0.0",
                "release_id": "REL-20261127-0002",
                "scope_id": "SCP-0001",
                "scope_version": 1,
                "release_dir": "releases/REL-20261127-0002",
                "switched_at": "2026-11-27T13:00:00Z",
                "previous_release_id": "REL-20261127-0001",
            }),
            encoding="utf-8",
        )
        rec2 = recover_release_state(self.ws)
        self.assertEqual(rec2["active_release_id"], "REL-20261127-0002")
        self.assertEqual(set(rec2["reconciled_releases"]), {"REL-20261127-0001", "REL-20261127-0002"})
        r1_after = json.loads((self.ws / "releases" / "REL-20261127-0001" / "release.json").read_text(encoding="utf-8"))
        r2_after = json.loads((self.ws / "releases" / "REL-20261127-0002" / "release.json").read_text(encoding="utf-8"))
        self.assertEqual(r1_after["lifecycle"], "archived")
        self.assertEqual(r2_after["lifecycle"], "current")
        self.assertTrue((self.ws / "releases" / "REL-20261127-0001" / "risk.docx").is_file())
        self.assertTrue(any(ev["event_type"] == "release_recovered" for ev in list_audit_events(self.ws)))

    def test_export_public_bundle_allowlist_and_sanitization(self) -> None:
        self._stage("REL-20261127-0001")
        self._pass_qa("REL-20261127-0001")
        # Plant an unregistered file inside release dir to verify allowlist skips it
        (self.ws / "releases" / "REL-20261127-0001" / "debug-unregistered.log").write_text("internal", encoding="utf-8")

        export_ok = Path(self.tmp.name) / "export-ok"
        res = export_public_bundle(self.ws, release_id="REL-20261127-0001", export_dir=export_ok)
        self.assertTrue(res["sanitized"])
        self.assertTrue(res["text_sanitized"])
        self.assertEqual(res["manual_review_required"], [])
        exported_names = {p.name for p in export_ok.iterdir()}
        self.assertEqual(exported_names, {"risk.docx", "release.json", "qa.json"})
        self.assertNotIn("state.sqlite", exported_names)

        # Dirty markdown artifact containing private IP must fail sanitization and clean up export dir
        dirty_md = self.ws / "manuals" / "dirty.md"
        dirty_ip = "192." + "168.99.10"
        dirty_md.write_text(f"# Dirty\n\nHost {dirty_ip}\n", encoding="utf-8")
        stage_candidate_release(
            self.ws,
            release_id="REL-20261127-0009",
            scope=self.scope,
            coverage_summary=self.cov,
            explicit_gaps=[],
            sources=self.build_meta["sources"],
            artifact_files=[("md", dirty_md)],
        )
        export_bad = Path(self.tmp.name) / "export-bad"
        with self.assertRaisesRegex(ReleaseError, "sanitization"):
            export_public_bundle(self.ws, release_id="REL-20261127-0009", export_dir=export_bad)
        self.assertFalse(export_bad.exists())

    def test_export_rejects_existing_nonempty_directory_without_changes(self) -> None:
        self._stage("REL-20261127-0001")
        export_dir = Path(self.tmp.name) / "existing"
        export_dir.mkdir()
        existing = export_dir / "keep.bin"
        existing.write_bytes(b"preserve exactly")

        with self.assertRaisesRegex(ReleaseError, "non-empty"):
            export_public_bundle(self.ws, release_id="REL-20261127-0001", export_dir=export_dir)

        self.assertEqual(existing.read_bytes(), b"preserve exactly")
        self.assertEqual([path.name for path in export_dir.iterdir()], ["keep.bin"])

    def test_export_failure_cleans_only_temporary_directory(self) -> None:
        self._stage("REL-20261127-0001")
        export_dir = Path(self.tmp.name) / "existing-empty"
        export_dir.mkdir()
        real_rmtree = shutil.rmtree
        removed: list[Path] = []

        def record_rmtree(path, *args, **kwargs):
            removed.append(Path(path))
            return real_rmtree(path, *args, **kwargs)

        with patch("ops.release.scan_directory_detailed", side_effect=RuntimeError("scan failed")), \
             patch("ops.release.shutil.rmtree", side_effect=record_rmtree):
            with self.assertRaisesRegex(RuntimeError, "scan failed"):
                export_public_bundle(self.ws, release_id="REL-20261127-0001", export_dir=export_dir)

        self.assertTrue(export_dir.is_dir())
        self.assertEqual(list(export_dir.iterdir()), [])
        self.assertNotIn(export_dir, removed)
        self.assertEqual(len(removed), 1)
        self.assertFalse(removed[0].exists())


if __name__ == "__main__":
    unittest.main()
