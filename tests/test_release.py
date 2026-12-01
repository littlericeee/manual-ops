from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core import EXIT_CAPABILITY, EXIT_CONTRACT, EXIT_INTEGRITY
from manual_ops_core.document import build_section_docx
from manual_ops_core.release import (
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
from manual_ops_core.state import init_workspace, list_audit_events, next_id, register_scope, upsert_operation

try:
    from tests.test_contracts import make_operation, make_scope
except ImportError:
    from test_contracts import make_operation, make_scope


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
        Image.new("RGB", (10, 10)).save(art.with_name("page-001.png"))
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

    def test_qa_lifecycle_explicit_id_and_recovery_of_sqlite_only_drift(self):
        r1, r2 = "REL-20261127-0001", "REL-20261127-0002"
        self._stage(r1)
        self._stage(r2)
        self._pass_qa(r1, "QA-000075")
        self.assertEqual(next_id(self.ws, "qa"), "QA-000076")
        with self.assertRaises(ReleaseContractError):
            self._pass_qa(r2, "QA-000075")
        self.assertFalse((self.ws / "releases" / r2 / "qa.json").exists())
        current = promote_release(self.ws, release_id=r1)
        before = (self.ws / "releases" / r1 / "qa.json").read_bytes()
        with self.assertRaises(ReleaseContractError):
            self._pass_qa(r1, "QA-000077")
        self.assertEqual((self.ws / "releases" / r1 / "qa.json").read_bytes(), before)
        with sqlite3.connect(self.ws / "state.sqlite") as db:
            db.execute("UPDATE releases SET document='{}' WHERE release_id=?", (r1,))
            db.execute("DELETE FROM releases WHERE release_id=?", (r2,))
        recover_release_state(self.ws)
        with sqlite3.connect(self.ws / "state.sqlite") as db:
            rows = dict(db.execute("SELECT release_id, document FROM releases"))
        self.assertEqual(json.loads(rows[r1]), current)
        self.assertEqual(json.loads(rows[r2])["lifecycle"], "candidate")

    def test_passed_qa_validates_all_page_numbers_and_files(self):
        rid = "REL-20261127-0001"
        self._stage(rid)
        art = self.ws / "releases" / rid / "risk.docx"
        img = self.ws / "page.png"
        Image.new("RGB", (5, 5)).save(img)
        outside = self.ws.parent / "outside.png"
        Image.new("RGB", (5, 5)).save(outside)
        (self.ws / "linked.png").symlink_to(outside)
        page = {"page_number": 1, "rendered_image_path": "page.png", "status": "pass", "notes": ""}
        for pages in ([page, page], [{**page, "page_number": 2}],
                      [{**page, "rendered_image_path": "missing.png"}],
                      [{**page, "rendered_image_path": "linked.png"}],
                      [{**page, "rendered_image_path": art.relative_to(self.ws).as_posix()}]):
            with self.subTest(pages=pages), self.assertRaises(ReleaseContractError):
                record_layout_qa(self.ws, release_id=rid, qa_id="QA-000001", artifact_path=art,
                                 renderer_engine="demo", renderer_version=None, os_platform="test",
                                 fonts_note=None, pages=pages, verdict="passed")
        self.assertFalse(art.with_name("qa.json").exists())

    def test_promotion_checks_each_live_gap_in_release_scope(self):
        rid = "REL-20261127-0001"
        self._stage(rid)
        self._pass_qa(rid)
        op = make_operation(gaps=["First gap", "Second gap"], verification_level="unverified",
                            task_status="pending", evidence_ids=[])
        upsert_operation(self.ws, op)
        path = self.ws / "releases" / rid / "release.json"
        doc = json.loads(path.read_text())
        doc["allow_with_gaps"] = True
        doc["coverage_summary"]["unresolved_gaps"] = 2
        doc["explicit_gaps"] = [{"operation_id": op["operation_id"], "gap": "First gap"}]
        for extra in ([], [{"operation_id": op["operation_id"], "gap": "Unrelated gap"}]):
            path.write_text(json.dumps({**doc, "explicit_gaps": doc["explicit_gaps"] + extra}))
            with self.assertRaises(ReleaseContractError):
                promote_release(self.ws, release_id=rid)
        doc["explicit_gaps"].append({"operation_id": op["operation_id"], "gap": "Second gap"})
        path.write_text(json.dumps(doc))
        self.assertEqual(promote_release(self.ws, release_id=rid)["lifecycle"], "current")

    def test_export_requires_valid_manifest_and_all_sources_inside_release(self):
        rid = "REL-20261127-0001"
        manifest = self._stage(rid)
        root = self.ws / "releases" / rid
        rel_file = root / "release.json"
        target = self.ws.parent / "export"
        for change in ({"scope_id": "invalid"}, {"release_id": "REL-20261127-0002"},
                       {"artifacts": [{**manifest["artifacts"][0], "path": "manuals/risk.docx"}]}):
            rel_file.write_text(json.dumps({**manifest, **change}))
            with self.assertRaises(ReleaseError):
                export_public_bundle(self.ws, release_id=rid, export_dir=target)
            self.assertFalse(target.exists())
        rel_file.write_text(json.dumps(manifest))
        (root / "qa.json").symlink_to(self.md_file)
        with self.assertRaises(ReleaseError):
            export_public_bundle(self.ws, release_id=rid, export_dir=target)
        self.assertFalse(target.exists())

    def test_immutable_release_dir_and_pending_render_gate(self) -> None:
        rel = self._stage("REL-20261127-0001")
        self.assertEqual(rel["lifecycle"], "candidate")

        with self.assertRaises(ReleaseError) as dup_err:
            self._stage("REL-20261127-0001")
        self.assertEqual(dup_err.exception.exit_code, EXIT_INTEGRITY)

        with patch("manual_ops_core.release.shutil.which", return_value=None):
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

        with patch("manual_ops_core.release.os.replace", side_effect=fail_current), self.assertRaises(OSError):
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

        with (
            patch("manual_ops_core.release.scan_directory_detailed", side_effect=RuntimeError("scan failed")),
            patch("manual_ops_core.release.shutil.rmtree", side_effect=record_rmtree),
            self.assertRaisesRegex(RuntimeError, "scan failed"),
        ):
            export_public_bundle(self.ws, release_id="REL-20261127-0001", export_dir=export_dir)

        self.assertTrue(export_dir.is_dir())
        self.assertEqual(list(export_dir.iterdir()), [])
        self.assertNotIn(export_dir, removed)
        self.assertEqual(len(removed), 1)
        self.assertFalse(removed[0].exists())


if __name__ == "__main__":
    unittest.main()
