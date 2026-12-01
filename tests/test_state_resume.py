"""SQLite persistence, crash recovery, and derived-view integrity."""

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core import state
from manual_ops_core.policy import evaluate_action

try:
    from tests.test_contracts import make_evidence, make_operation, make_scope
except ImportError:
    from test_contracts import make_evidence, make_operation, make_scope


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name) / "workspace"
        state.init_workspace(self.workspace)

    def scope(self, **overrides):
        return state.register_scope(self.workspace, make_scope(**overrides))

    def operation(self, **overrides):
        data = make_operation(
            task_status="pending", verification_level="unverified", evidence_ids=[], section_id=None
        )
        data.update(overrides)
        return state.upsert_operation(self.workspace, data)

    def snapshot(self):
        return json.loads((self.workspace / "pages-snapshot.json").read_text(encoding="utf-8"))

    def stored_operation(self, operation_id="OP-000001"):
        return next(op for op in self.snapshot()["operations"] if op["operation_id"] == operation_id)

    def test_init_is_idempotent_and_creates_schema_and_views(self):
        self.scope()
        self.operation()
        previous_events = state.list_audit_events(self.workspace)
        self.assertEqual(state.init_workspace(self.workspace), self.workspace / "state.sqlite")
        self.assertEqual(state.list_audit_events(self.workspace), previous_events)
        self.assertEqual(self.stored_operation()["task_status"], "pending")
        for name in ("manuals", "screenshots", "releases", "exports"):
            self.assertTrue((self.workspace / name).is_dir())
        with sqlite3.connect(self.workspace / "state.sqlite") as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"meta", "id_sequences", "scopes", "operations", "evidences",
                             "qa_records", "releases", "audit_events"} <= tables)
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_ids_all_kinds_monotonic_and_never_reset_by_init(self):
        for kind, prefix, width in (
            ("scope", "SCP", 4), ("page", "PG", 6), ("operation", "OP", 6),
            ("evidence", "EV", 6), ("capture", "CAP", 6), ("claim", "CLM", 6),
            ("qa", "QA", 6), ("section", "SEC", 6)
        ):
            with self.subTest(kind=kind):
                self.assertEqual(state.next_id(self.workspace, kind), f"{prefix}-{1:0{width}d}")
                state.init_workspace(self.workspace)
                self.assertEqual(state.next_id(self.workspace, kind), f"{prefix}-{2:0{width}d}")
        with self.assertRaises(state.StateError):
            state.next_id(self.workspace, "unsupported")

    def test_registered_ids_are_reserved(self):
        self.scope(scope_id="SCP-0012")
        self.operation(scope_id="SCP-0012", operation_id="OP-000050", page_id="PG-000080")
        state.register_evidence(self.workspace, make_evidence(evidence_id="EV-000090"))
        self.assertEqual(state.next_id(self.workspace, "scope"), "SCP-0013")
        self.assertEqual(state.next_id(self.workspace, "operation"), "OP-000051")
        self.assertEqual(state.next_id(self.workspace, "page"), "PG-000081")
        self.assertEqual(state.next_id(self.workspace, "evidence"), "EV-000091")

    def test_concurrent_ids_are_unique(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda _: state.next_id(self.workspace, "claim"), range(16)))
        self.assertEqual(set(ids), {f"CLM-{n:06d}" for n in range(1, 17)})

    def test_scope_validation_duplicate_and_latest_selection(self):
        self.assertIsNone(state.get_active_scope(self.workspace))
        with self.assertRaises(state.ContractValidationError) as raised:
            state.register_scope(self.workspace, {})
        self.assertTrue(raised.exception.errors)
        original = self.scope()
        with self.assertRaises(state.StateError):
            state.register_scope(self.workspace, original)
        latest = self.scope(scope_version=3)
        other = self.scope(scope_id="SCP-0002")
        self.assertEqual(state.get_active_scope(self.workspace), other)
        self.assertEqual(state.get_active_scope(self.workspace, "SCP-0001"), latest)
        self.assertIsNone(state.get_active_scope(self.workspace, "SCP-0999"))

    def test_evidence_registration_validation_duplicate_and_audit(self):
        evidence = make_evidence()
        self.assertEqual(state.register_evidence(self.workspace, evidence), evidence)
        before = state.list_audit_events(self.workspace)
        with self.assertRaises(state.StateError):
            state.register_evidence(self.workspace, evidence)
        with self.assertRaises(state.ContractValidationError):
            state.register_evidence(self.workspace, {})
        self.assertEqual(state.list_audit_events(self.workspace), before)
        self.assertEqual(self.snapshot()["evidences"], [evidence])

    def test_evidence_allows_only_append_with_unchanged_source(self):
        ev = make_evidence(derived_images=[])
        state.register_evidence(self.workspace, ev)
        appended = make_evidence()
        state.register_evidence(self.workspace, appended)
        self.assertEqual(self.snapshot()["evidences"], [appended])
        audit = state.list_audit_events(self.workspace)
        self.assertEqual(audit[-1]["event_type"], "evidence_images_appended")
        self.assertEqual(audit[-1]["payload"], appended)
        new_image = {**appended["derived_images"][0], "path": "second.png"}
        extended = {**appended, "derived_images": [*appended["derived_images"], new_image]}
        for changes in ({"derived_images": []}, {"derived_images": [new_image]},
                        {"operation_id": "OP-000004"}, {"session_id": "changed"},
                        {"raw_image": {**appended["raw_image"], "path": "another.png"}}):
            with self.subTest(changes=changes), self.assertRaises(state.StateError):
                state.register_evidence(self.workspace, {**extended, **changes})
        self.assertEqual(state.list_audit_events(self.workspace), audit)
        self.assertEqual(state.list_evidences(self.workspace), [appended])

    def test_upsert_requires_valid_matching_scope_and_evidence(self):
        with self.assertRaises(state.StateError):
            self.operation()
        self.scope()
        for changes in ({"scope_version": 2}, {"scope_id": "SCP-0002"},
                        {"task_status": "blocked"}, {"task_status": "invalid"},
                        {"evidence_ids": ["EV-000099"]}):
            with self.subTest(changes=changes), self.assertRaises(state.StateError):
                self.operation(**changes)
        op = self.operation()
        self.assertEqual(self.operation(title="Revised query")["operation_id"], op["operation_id"])
        self.assertEqual(len(self.snapshot()["operations"]), 1)
        state.register_evidence(self.workspace, make_evidence())
        verified = self.operation(verification_level="ui_observed", evidence_ids=["EV-000001"])
        self.assertEqual(verified["verification_level"], "ui_observed")

    def test_claim_oldest_pending_preserves_order_and_global_lock(self):
        self.scope()
        self.operation(operation_id="OP-000002")
        self.operation(operation_id="OP-000001")
        self.operation(operation_id="OP-000002", title="Updated first")
        claimed = state.claim_next_operation(self.workspace)
        self.assertEqual(claimed["operation_id"], "OP-000002")
        self.assertEqual(claimed["task_status"], "in_progress")
        with self.assertRaisesRegex(state.StateError, "OP-000002"):
            state.claim_next_operation(self.workspace, scope_id="SCP-0999", module_id="other")
        with self.assertRaisesRegex(state.StateError, "OP-000002"):
            self.operation(task_status="in_progress")
        state.record_operation_outcome(self.workspace, "OP-000002", task_status="completed",
                                       verification_level="unverified")
        self.assertIsNone(state.claim_next_operation(self.workspace, module_id="other"))
        self.assertEqual(state.claim_next_operation(self.workspace)["operation_id"], "OP-000001")

    def test_concurrent_claims_have_one_winner(self):
        self.scope()
        self.operation()
        self.operation(operation_id="OP-000002")

        def claim(_):
            try:
                return state.claim_next_operation(self.workspace)
            except state.StateError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, range(2)))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_claim_uses_active_version_and_optional_filters(self):
        self.scope()
        self.operation()
        self.scope(scope_version=2)
        self.assertIsNone(state.claim_next_operation(self.workspace))
        self.operation(operation_id="OP-000002", scope_version=2)
        self.assertEqual(state.claim_next_operation(self.workspace, "SCP-0001", "MOD-0001")
                         ["operation_id"], "OP-000002")

    def test_record_outcome_persists_all_fields_and_timezone(self):
        self.scope()
        self.operation(gaps=["Awaiting review"])
        state.register_evidence(self.workspace, make_evidence())
        result = state.record_operation_outcome(
            self.workspace, "OP-000001", task_status="completed", verification_level="ui_observed",
            gaps=[], evidence_ids=["EV-000001"], section_id="SEC-000002"
        )
        self.assertEqual(result, self.stored_operation())
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["section_id"], "SEC-000002")
        self.assertIsNotNone(datetime.fromisoformat(result["updated_at"]).tzinfo)
        state.record_operation_outcome(self.workspace, "OP-000001", task_status="not_applicable",
                                       verification_level="ui_observed", na_reason="Feature unavailable")
        self.assertEqual(self.stored_operation()["evidence_ids"], ["EV-000001"])
        with self.assertRaises(state.StateError):
            state.record_operation_outcome(self.workspace, "OP-999999", task_status="completed",
                                           verification_level="unverified")

    def test_invalid_outcome_rolls_back_state_and_audit(self):
        self.scope()
        original = self.operation()
        before = state.list_audit_events(self.workspace)
        with self.assertRaises(state.ContractValidationError):
            state.record_operation_outcome(self.workspace, "OP-000001", task_status="not_applicable",
                                           verification_level="unverified")
        self.assertEqual(self.stored_operation(), original)
        self.assertEqual(state.list_audit_events(self.workspace), before)

    def test_write_verification_needs_scope_authorization_and_observed_action(self):
        self.scope()
        self.operation(requires_write=True, action_category="create")
        state.register_evidence(self.workspace, make_evidence(evidence_type="observed_action"))
        with self.assertRaises(state.StateError):
            state.record_operation_outcome(self.workspace, "OP-000001", task_status="completed",
                                           verification_level="outcome_verified", evidence_ids=["EV-000001"])
        self.scope(scope_version=2, access_mode="controlled_write", allowed_actions=["create"],
                   forbidden_actions=[])
        self.operation(scope_version=2, requires_write=True, action_category="create")
        result = state.record_operation_outcome(
            self.workspace, "OP-000001", task_status="completed", verification_level="outcome_verified",
            evidence_ids=["EV-000001"]
        )
        self.assertEqual(result["verification_level"], "outcome_verified")
        state.register_evidence(self.workspace, make_evidence(evidence_id="EV-000002"))
        with self.assertRaises(state.ContractValidationError):
            state.record_operation_outcome(self.workspace, "OP-000001", task_status="completed",
                                           verification_level="outcome_verified", evidence_ids=["EV-000002"])

    def test_write_category_cannot_hide_behind_false_write_flag(self):
        self.scope()
        state.register_evidence(self.workspace, make_evidence(evidence_type="observed_action"))
        with self.assertRaises(state.PolicyBlockedError) as raised:
            self.operation(action_category="create", requires_write=False,
                           verification_level="outcome_verified", evidence_ids=["EV-000001"])
        self.assertFalse(raised.exception.decision.allowed)
        self.assertEqual(raised.exception.decision.blocker_suggestion["type"], "authorization")

    def test_authorized_write_category_still_needs_observed_action_when_flag_is_false(self):
        self.scope(access_mode="controlled_write", allowed_actions=["create"], forbidden_actions=[])
        state.register_evidence(self.workspace, make_evidence())
        with self.assertRaises(state.ContractValidationError) as raised:
            self.operation(action_category="create", requires_write=False,
                           verification_level="outcome_verified", evidence_ids=["EV-000001"])
        self.assertIn("XREF_OUTCOME_NEEDS_OBSERVED_ACTION", {item.code for item in raised.exception.errors})

    def test_policy_block_deduplicates_gap_and_rejects_allowed_decision(self):
        scope = self.scope()
        self.operation()
        decision = evaluate_action(scope, action_category="create", requires_write=True)
        result = state.record_policy_block(self.workspace, "OP-000001", decision)
        state.record_policy_block(self.workspace, "OP-000001", decision)
        self.assertEqual(self.stored_operation()["gaps"], [decision.gap_suggestion])
        self.assertEqual(result["blocker"], decision.blocker_suggestion)
        self.assertEqual(result["task_status"], "blocked")
        with self.assertRaises(state.StateError):
            state.record_policy_block(self.workspace, "OP-000001",
                                      evaluate_action(scope, action_category="query", requires_write=False))

    def test_coverage_keeps_blocked_pending_and_na_in_denominator(self):
        self.scope(modules=[{
            "module_id": "MOD-0001", "title": "Risk Management",
            "entry_routes": ["#/risk/limits"], "expected_page_states": ["list"],
        }])
        state.register_evidence(self.workspace, make_evidence())
        self.operation(task_status="completed", verification_level="ui_observed", evidence_ids=["EV-000001"])
        state.register_evidence(self.workspace, make_evidence(evidence_id="EV-000002", operation_id="OP-000002"))
        self.operation(operation_id="OP-000002", task_status="completed",
                       verification_level="outcome_verified", evidence_ids=["EV-000002"])
        self.operation(operation_id="OP-000003", task_status="in_progress")
        self.operation(operation_id="OP-000004")
        scope = state.get_active_scope(self.workspace)
        self.operation(operation_id="OP-000005")
        state.record_policy_block(self.workspace, "OP-000005",
                                  evaluate_action(scope, action_category="create", requires_write=True))
        self.operation(operation_id="OP-000006", task_status="not_applicable", na_reason="Unavailable")
        coverage = state.compute_coverage(self.workspace)
        self.assertEqual(coverage["total_operations"], 6)
        self.assertEqual(coverage["denominator_operations"], 6)
        for field, expected in {"completed_operations": 2, "in_progress_operations": 1,
                                "pending_operations": 1, "blocked_operations": 1,
                                "not_applicable_operations": 1, "ui_observed_operations": 1,
                                "outcome_verified_operations": 1, "unresolved_gaps": 1}.items():
            self.assertEqual(coverage[field], expected, field)
        self.assertAlmostEqual(coverage["page_inspection_rate"], 2 / 6)
        self.assertAlmostEqual(coverage["outcome_verification_rate"], 1 / 6)
        self.assertIsNone(coverage["system_completion_pct"])

    def test_coverage_navigation_gate_empty_and_scope_versions(self):
        empty = state.compute_coverage(self.workspace)
        self.assertEqual(empty["total_operations"], 0)
        self.assertIsNone(empty["system_completion_pct"])
        self.scope(
            navigation_discovery="complete",
            modules=[{
                "module_id": "MOD-0001", "title": "Risk Management",
                "entry_routes": ["#/risk/limits"], "expected_page_states": ["list"],
            }],
        )
        self.operation(task_status="completed")
        self.assertEqual(state.compute_coverage(self.workspace)["system_completion_pct"], 100.0)
        self.scope(scope_version=2, navigation_discovery="not_started")
        self.assertEqual(state.compute_coverage(self.workspace)["total_operations"], 0)
        self.assertIsNone(state.compute_coverage(self.workspace)["system_completion_pct"])
        self.operation(operation_id="OP-000002", scope_version=2)
        self.scope(scope_id="SCP-0002", navigation_discovery="complete")
        self.assertEqual(state.compute_coverage(self.workspace)["total_operations"], 0)
        self.assertIsNone(state.compute_coverage(self.workspace)["system_completion_pct"])
        self.assertEqual(state.compute_coverage(self.workspace, "SCP-0001")["total_operations"], 1)

    def test_coverage_counts_unregistered_modules_and_missing_expected_page_states(self):
        self.scope(
            navigation_discovery="complete",
            modules=[
                {
                    "module_id": "MOD-0001", "title": "Limits",
                    "entry_routes": ["#/risk/limits"], "expected_page_states": ["list"],
                },
                {
                    "module_id": "MOD-0002", "title": "Alerts",
                    "entry_routes": ["#/risk/alerts"], "expected_page_states": ["list", "detail"],
                },
            ],
        )
        state.register_evidence(self.workspace, make_evidence())
        self.operation(
            operation_id="OP-000001", module_id="MOD-0001", page_state="list",
            task_status="completed", verification_level="ui_observed", evidence_ids=["EV-000001"],
        )
        cov1 = state.compute_coverage(self.workspace)
        self.assertEqual(cov1["unregistered_modules"], ["MOD-0002"])
        self.assertEqual(cov1["denominator_operations"], 3)
        self.assertIsNone(cov1["system_completion_pct"])
        self.assertAlmostEqual(cov1["page_inspection_rate"], 1 / 3)

        # Registering only "list" for MOD-0002 leaves "detail" missing -> cannot be 100%
        state.register_evidence(self.workspace, make_evidence(
            evidence_id="EV-000002", operation_id="OP-000002", page_id="PG-000002"))
        self.operation(
            operation_id="OP-000002", module_id="MOD-0002", page_id="PG-000002", page_state="list",
            task_status="completed", verification_level="ui_observed", evidence_ids=["EV-000002"],
        )
        cov2 = state.compute_coverage(self.workspace)
        self.assertEqual(cov2["unregistered_modules"], [])
        self.assertEqual(len(cov2["missing_expected_page_states"]), 1)
        self.assertAlmostEqual(cov2["system_completion_pct"], 200.0 / 3.0)

        # Completing the remaining expected page state brings completion to 100%
        state.register_evidence(self.workspace, make_evidence(
            evidence_id="EV-000003", operation_id="OP-000003", page_id="PG-000003"))
        self.operation(
            operation_id="OP-000003", module_id="MOD-0002", page_id="PG-000003", page_state="detail",
            task_status="completed", verification_level="ui_observed", evidence_ids=["EV-000003"],
        )
        cov3 = state.compute_coverage(self.workspace)
        self.assertEqual(cov3["missing_expected_page_states"], [])
        self.assertEqual(cov3["system_completion_pct"], 100.0)

    def test_recovery_blocks_interrupted_write_and_never_requeues(self):
        self.scope(access_mode="controlled_write", allowed_actions=["create"], forbidden_actions=[])
        self.operation(requires_write=True, action_category="create")
        state.claim_next_operation(self.workspace)
        before = len(state.list_audit_events(self.workspace))
        report = state.recover_workspace(self.workspace)
        result = self.stored_operation()
        self.assertEqual(result["task_status"], "blocked")
        self.assertEqual(result["blocker"]["type"], "unknown_write_outcome")
        self.assertEqual(result["blocker"]["attempts"], [])
        self.assertTrue(result["blocker"]["resume_when"])
        self.assertEqual(len(report["blocked_write_operations"]), 1)
        self.assertEqual(len(state.list_audit_events(self.workspace)), before + 1)
        self.assertIsNone(state.claim_next_operation(self.workspace))
        state.recover_workspace(self.workspace)
        self.assertEqual(self.stored_operation(), result)
        self.assertEqual(len(state.list_audit_events(self.workspace)), before + 1)

    def test_recovery_preserves_interrupted_read_with_evidence(self):
        self.scope()
        state.register_evidence(self.workspace, make_evidence())
        self.operation(verification_level="ui_observed", evidence_ids=["EV-000001"])
        original = state.claim_next_operation(self.workspace)
        report = state.recover_workspace(self.workspace)
        self.assertEqual(report["resumable_read_only_operations"], [original])
        self.assertEqual(self.stored_operation(), original)

    def test_recovery_conservatively_blocks_write_category_even_if_flag_is_false(self):
        self.scope()
        self.operation(action_category="create", requires_write=False)
        state.claim_next_operation(self.workspace)
        report = state.recover_workspace(self.workspace)
        self.assertEqual(report["resumable_read_only_operations"], [])
        self.assertEqual(report["blocked_write_operations"][0]["blocker"]["type"], "unknown_write_outcome")

    def test_recovery_reports_dangling_refs_and_orphan_images(self):
        self.scope()
        self.operation()
        evidence = make_evidence()
        state.register_evidence(self.workspace, evidence)
        for image in [evidence["raw_image"], *evidence["derived_images"]]:
            path = self.workspace / image["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"registered demo capture")
        expected = []
        for filename in ("orphan.png", "nested/orphan.jpg", "orphan.jpeg", "upper.PNG"):
            path = self.workspace / "screenshots" / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            content = filename.encode()
            path.write_bytes(content)
            expected.append({"path": path.relative_to(self.workspace).as_posix(),
                             "sha256": hashlib.sha256(content).hexdigest()})
        (self.workspace / "screenshots" / "ignored.txt").write_text("demo", encoding="utf-8")
        with sqlite3.connect(self.workspace / "state.sqlite") as db:
            row = db.execute("SELECT document FROM operations WHERE operation_id='OP-000001'").fetchone()
            operation = json.loads(row[0])
            operation["evidence_ids"] = ["EV-000099"]
            db.execute("UPDATE operations SET document=? WHERE operation_id='OP-000001'",
                       (json.dumps(operation),))
        report = state.recover_workspace(self.workspace)
        self.assertEqual(report["dangling_evidence_refs"],
                         [{"operation_id": "OP-000001", "evidence_id": "EV-000099"}])
        self.assertEqual(report["orphan_captures"], sorted(expected, key=lambda item: item["path"]))
        self.assertTrue(all((self.workspace / item["path"]).is_file() for item in expected))

    def test_readable_views_are_atomic_and_rebuildable(self):
        self.scope()
        self.operation()
        real_replace = os.replace
        real_fsync = os.fsync
        replacements = []
        flushed = []

        def replace(source, destination):
            self.assertEqual(Path(source).parent, Path(destination).parent)
            self.assertNotEqual(Path(source), Path(destination))
            self.assertTrue(flushed)
            if Path(destination).suffix == ".json":
                json.loads(Path(source).read_text(encoding="utf-8"))
            replacements.append(Path(destination).name)
            real_replace(source, destination)

        def fsync(descriptor):
            flushed.append(descriptor)
            real_fsync(descriptor)

        with patch("manual_ops_core.state.os.replace", side_effect=replace), patch("manual_ops_core.state.os.fsync", side_effect=fsync):
            paths = state.export_readable_views(self.workspace)
        self.assertEqual(set(replacements), {"progress-summary.md", "pages-snapshot.json"})
        self.assertEqual(paths, (self.workspace / "progress-summary.md", self.workspace / "pages-snapshot.json"))
        original = {path: path.read_bytes() for path in paths}
        with (
            patch("manual_ops_core.state.os.replace", side_effect=OSError("simulated interruption")),
            self.assertRaises(OSError),
        ):
            state.export_readable_views(self.workspace)
        for path in paths:
            self.assertEqual(path.read_bytes(), original[path])
        self.assertEqual(list(self.workspace.glob("*.tmp")), [])
        paths[1].write_text("truncated", encoding="utf-8")
        state.recover_workspace(self.workspace)
        self.assertEqual(len(self.snapshot()["operations"]), 1)

    def test_audit_failure_rolls_back_operation_and_id_sequence(self):
        self.scope()
        before = state.list_audit_events(self.workspace)
        with sqlite3.connect(self.workspace / "state.sqlite") as db:
            db.execute("CREATE TRIGGER reject_audit BEFORE INSERT ON audit_events "
                       "BEGIN SELECT RAISE(ABORT, 'simulated audit failure'); END")
        with self.assertRaises(state.StateError):
            self.operation(operation_id="OP-000050")
        with self.assertRaises(state.StateError):
            state.next_id(self.workspace, "claim")
        with sqlite3.connect(self.workspace / "state.sqlite") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM operations").fetchone()[0], 0)
            db.execute("DROP TRIGGER reject_audit")
        self.assertEqual(state.list_audit_events(self.workspace), before)
        self.assertEqual(state.next_id(self.workspace, "operation"), "OP-000001")
        self.assertEqual(state.next_id(self.workspace, "claim"), "CLM-000001")

    def test_committed_mutation_survives_failed_export_and_recovery_rebuilds_views(self):
        self.scope()
        original = self.snapshot()
        real_replace = os.replace

        def interrupt_snapshot(source, destination):
            if Path(destination).name == "pages-snapshot.json":
                raise OSError("simulated interruption between view replacements")
            real_replace(source, destination)

        with patch("manual_ops_core.state.os.replace", side_effect=interrupt_snapshot), self.assertRaises(OSError):
            self.operation()
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(state.compute_coverage(self.workspace)["total_operations"], 1)
        self.assertEqual(state.list_audit_events(self.workspace)[-1]["event_type"], "operation_upserted")
        state.recover_workspace(self.workspace)
        self.assertEqual(self.stored_operation()["task_status"], "pending")
        self.assertEqual(list(self.workspace.glob("*.tmp")), [])

    def test_audit_is_ordered_complete_and_views_follow_state(self):
        self.scope()
        state.register_evidence(self.workspace, make_evidence())
        self.operation()
        state.claim_next_operation(self.workspace)
        state.record_operation_outcome(self.workspace, "OP-000001", task_status="completed",
                                       verification_level="ui_observed", evidence_ids=["EV-000001"])
        events = state.list_audit_events(self.workspace)
        self.assertEqual([event["event_type"] for event in events], [
            "workspace_initialized", "scope_registered", "evidence_registered", "operation_upserted",
            "operation_claimed", "operation_outcome_recorded"
        ])
        self.assertEqual([event["event_id"] for event in events], sorted(event["event_id"] for event in events))
        self.assertTrue(all(datetime.fromisoformat(event["timestamp"]).tzinfo is not None for event in events))
        self.assertEqual(events[-1]["payload"], self.stored_operation())
        self.assertEqual(self.snapshot()["coverage"], state.compute_coverage(self.workspace))
        self.assertIn("completed_operations: 1", (self.workspace / "progress-summary.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
