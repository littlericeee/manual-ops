"""Contract schema and semantic invariant tests."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core.contracts import extract_markdown_claims, validate_cross_references, validate_document

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
SHA_DOCX = "d" * 64
TS = "2026-11-27T10:00:00+08:00"


def make_scope(**overrides):
    data = {
        "contract_version": "1.0.0",
        "scope_id": "SCP-0001",
        "scope_version": 1,
        "project_name": "Demo Manual",
        "target_system_alias": "demo-erp",
        "access_mode": "read_only",
        "role_alias": "read_only_auditor",
        "authorization_ref": "auth-ticket-001",
        "navigation_discovery": "in_progress",
        "allowed_actions": ["query", "detail", "navigation"],
        "forbidden_actions": ["create", "update", "delete", "import_export", "approval"],
        "modules": [
            {
                "module_id": "MOD-0001",
                "title": "Risk Management",
                "entry_routes": ["#/risk/limits"],
                "expected_page_states": ["list", "detail", "tab"],
            }
        ],
        "created_at": TS,
        "updated_at": TS,
    }
    data.update(overrides)
    return data


def make_operation(**overrides):
    data = {
        "contract_version": "1.0.0",
        "operation_id": "OP-000001",
        "scope_id": "SCP-0001",
        "scope_version": 1,
        "module_id": "MOD-0001",
        "page_id": "PG-000001",
        "page_title": "Counterparty Limits",
        "route": "#/risk/limits",
        "page_state": "list",
        "action_category": "query",
        "requires_write": False,
        "title": "Query counterparty limits",
        "preconditions": ["Signed in as read_only_auditor"],
        "task_status": "completed",
        "verification_level": "ui_observed",
        "na_reason": None,
        "gaps": [],
        "blocker": None,
        "evidence_ids": ["EV-000001"],
        "section_id": "SEC-000001",
        "updated_at": TS,
    }
    data.update(overrides)
    return data


def make_evidence(**overrides):
    data = {
        "contract_version": "1.0.0",
        "evidence_id": "EV-000001",
        "capture_id": "CAP-000001",
        "session_id": "sess-001",
        "page_id": "PG-000001",
        "operation_id": "OP-000001",
        "captured_at": TS,
        "evidence_type": "visible_ui",
        "supports_claim": "Filter bar displays counterparty search input and Query button.",
        "scale_mode": "css",
        "viewport": {"width": 1600, "height": 900, "device_scale_factor": 1},
        "raw_image": {
            "path": "screenshots/risk/ev-000001-raw.png",
            "sha256": SHA_A,
            "width": 1600,
            "height": 900,
        },
        "derived_images": [
            {
                "kind": "annotated",
                "path": "screenshots/risk/ev-000001-marked.png",
                "sha256": SHA_B,
                "parent_sha256": SHA_A,
                "redactions": [],
                "crop": None,
                "annotations": [
                    {
                        "bbox": {"x": 120, "y": 140, "width": 220, "height": 36},
                        "label": "Counterparty Filter",
                        "stroke_px": 3,
                    }
                ],
                "width": 1600,
                "height": 900,
            }
        ],
        "dom_boxes": [
            {
                "selector": "[data-testid='filter-counterparty']",
                "label": "Counterparty Filter",
                "bbox": {"x": 120, "y": 140, "width": 220, "height": 36},
                "stability_verified": True,
            }
        ],
        "status": "active",
        "superseded_by": None,
    }
    data.update(overrides)
    return data


def make_qa(**overrides):
    data = {
        "contract_version": "1.0.0",
        "qa_id": "QA-000001",
        "release_id": "REL-20261127-0001",
        "artifact_path": "releases/REL-20261127-0001/risk-management.docx",
        "artifact_sha256": SHA_DOCX,
        "renderer": {
            "engine": "libreoffice",
            "version": "24.2",
            "os_platform": "Linux",
            "fonts_note": "Noto Sans CJK",
        },
        "page_count": 1,
        "verdict": "passed",
        "pages": [
            {
                "page_number": 1,
                "rendered_image_path": "releases/REL-20261127-0001/qa/page-001.png",
                "status": "pass",
                "notes": "Layout and callout legible",
            }
        ],
        "checked_at": TS,
    }
    data.update(overrides)
    return data


def make_release(**overrides):
    data = {
        "contract_version": "1.0.0",
        "release_id": "REL-20261127-0001",
        "scope_id": "SCP-0001",
        "scope_version": 1,
        "lifecycle": "current",
        "release_dir": "releases/REL-20261127-0001",
        "created_at": TS,
        "supersedes": None,
        "coverage_summary": {
            "total_operations": 1,
            "completed_operations": 1,
            "outcome_verified_operations": 0,
            "unresolved_gaps": 0,
            "blocked_operations": 0,
            "navigation_discovery": "complete",
        },
        "explicit_gaps": [],
        "sources": [
            {
                "path": "manuals/risk-management.md",
                "sha256": SHA_C,
            }
        ],
        "artifacts": [
            {
                "format": "docx",
                "path": "releases/REL-20261127-0001/risk-management.docx",
                "sha256": SHA_DOCX,
            }
        ],
        "qa_ref": {
            "qa_id": "QA-000001",
            "artifact_sha256": SHA_DOCX,
            "verdict": "passed",
        },
        "allow_with_gaps": False,
    }
    data.update(overrides)
    return data


class ContractValidationTests(unittest.TestCase):
    def test_valid_documents_pass(self) -> None:
        self.assertEqual(validate_document("scope", make_scope()), [])
        self.assertEqual(validate_document("operation", make_operation()), [])
        self.assertEqual(validate_document("evidence", make_evidence()), [])
        self.assertEqual(validate_document("qa", make_qa()), [])
        self.assertEqual(validate_document("release", make_release()), [])

    def test_schema_rejects_bad_version_extra_field_and_path_traversal(self) -> None:
        bad_ver = make_scope(contract_version="9.9.9")
        self.assertTrue(validate_document("scope", bad_ver))

        extra = make_scope(unexpected="boom")
        self.assertTrue(validate_document("scope", extra))

        bad_id = make_operation(operation_id="OP-1")
        self.assertTrue(validate_document("operation", bad_id))

        for bad_path in ("../leak.png", "/abs/path.png", "dir\\file.png"):
            ev = make_evidence()
            ev["raw_image"]["path"] = bad_path
            errs = validate_document("evidence", ev)
            self.assertTrue(errs, msg=f"Expected rejection for path {bad_path!r}")

    def test_scope_semantics(self) -> None:
        ro_write = make_scope(access_mode="read_only", allowed_actions=["query", "create"])
        codes = {e.code for e in validate_document("scope", ro_write)}
        self.assertIn("SCOPE_READ_ONLY_WRITE_ACTION", codes)

        overlap = make_scope(allowed_actions=["query"], forbidden_actions=["query", "delete"])
        codes = {e.code for e in validate_document("scope", overlap)}
        self.assertIn("SCOPE_ACTION_OVERLAP", codes)

    def test_operation_semantics(self) -> None:
        blocker = {
            "type": "authorization",
            "reason": "Write disabled",
            "attempts": ["Inspected button"],
            "resume_when": "Granted QA role",
        }
        completed_blocker = make_operation(task_status="completed", blocker=blocker)
        self.assertIn("OP_COMPLETED_WITH_BLOCKER", {e.code for e in validate_document("operation", completed_blocker)})

        blocked_no_obj = make_operation(task_status="blocked", blocker=None)
        self.assertIn("OP_BLOCKED_WITHOUT_BLOCKER", {e.code for e in validate_document("operation", blocked_no_obj)})

        no_ev = make_operation(verification_level="ui_observed", evidence_ids=[])
        self.assertIn("OP_VERIFIED_WITHOUT_EVIDENCE", {e.code for e in validate_document("operation", no_ev)})

        na_no_reason = make_operation(task_status="not_applicable", verification_level="unverified", evidence_ids=[], na_reason=None)
        self.assertIn("OP_NA_WITHOUT_REASON", {e.code for e in validate_document("operation", na_no_reason)})

    def test_evidence_red_box_and_integrity_rules(self) -> None:
        # Three annotations (>2) must be rejected.
        ev3 = make_evidence()
        box = {"bbox": {"x": 10, "y": 10, "width": 50, "height": 20}, "label": "F", "stroke_px": 2}
        ev3["derived_images"][0]["annotations"] = [copy.deepcopy(box), copy.deepcopy(box), copy.deepcopy(box)]
        self.assertIn("EV_TOO_MANY_ANNOTATIONS", {e.code for e in validate_document("evidence", ev3)})

        # Full-page or oversized single box (>60% area) must be rejected.
        ev_big = make_evidence()
        ev_big["derived_images"][0]["annotations"] = [
            {"bbox": {"x": 0, "y": 0, "width": 1400, "height": 700}, "label": "Whole Page", "stroke_px": 3}
        ]
        self.assertIn("EV_ANNOTATION_TOO_LARGE", {e.code for e in validate_document("evidence", ev_big)})

        # Two boxes individually <=60% but combined >70% must be rejected.
        ev_combo = make_evidence()
        ev_combo["derived_images"][0]["annotations"] = [
            {"bbox": {"x": 0, "y": 0, "width": 1600, "height": 350}, "label": "Top", "stroke_px": 3},
            {"bbox": {"x": 0, "y": 400, "width": 1600, "height": 350}, "label": "Bottom", "stroke_px": 3},
        ]
        self.assertIn("EV_ANNOTATIONS_TOTAL_TOO_LARGE", {e.code for e in validate_document("evidence", ev_combo)})

        # Out-of-bounds box must be rejected.
        ev_oob = make_evidence()
        ev_oob["derived_images"][0]["annotations"] = [
            {"bbox": {"x": 1500, "y": 10, "width": 200, "height": 40}, "label": "Clipped", "stroke_px": 2}
        ]
        self.assertIn("EV_ANNOTATION_OUT_OF_BOUNDS", {e.code for e in validate_document("evidence", ev_oob)})

        # Overwriting raw_image.path or broken parent hash must be rejected.
        ev_same = make_evidence()
        ev_same["derived_images"][0]["path"] = ev_same["raw_image"]["path"]
        self.assertIn("EV_DERIVED_OVERWRITES_RAW", {e.code for e in validate_document("evidence", ev_same)})

        ev_bad_sha = make_evidence()
        ev_bad_sha["derived_images"][0]["parent_sha256"] = "f" * 64
        self.assertIn("EV_BROKEN_PARENT_SHA", {e.code for e in validate_document("evidence", ev_bad_sha)})

    def test_qa_and_release_gates(self) -> None:
        qa_no_ren_bad = make_qa(
            renderer={"engine": "none", "version": None, "os_platform": "Linux", "fonts_note": None},
            page_count=0,
            pages=[],
            verdict="passed",
        )
        self.assertIn("QA_NO_RENDERER_VERDICT", {e.code for e in validate_document("qa", qa_no_ren_bad)})

        qa_no_ren_ok = make_qa(
            renderer={"engine": "none", "version": None, "os_platform": "Linux", "fonts_note": None},
            page_count=0,
            pages=[],
            verdict="pending_render",
        )
        self.assertEqual(validate_document("qa", qa_no_ren_ok), [])

        rel_no_qa = make_release(lifecycle="current", qa_ref=None)
        self.assertIn("REL_CURRENT_WITHOUT_PASSED_QA", {e.code for e in validate_document("release", rel_no_qa)})

        rel_gaps = make_release(
            lifecycle="current",
            coverage_summary={
                "total_operations": 2,
                "completed_operations": 1,
                "outcome_verified_operations": 0,
                "unresolved_gaps": 1,
                "blocked_operations": 1,
                "navigation_discovery": "complete",
            },
            explicit_gaps=[{"operation_id": "OP-000002", "gap": "Delete disabled in read-only mode"}],
            allow_with_gaps=False,
        )
        self.assertIn("REL_CURRENT_WITH_UNAPPROVED_GAPS", {e.code for e in validate_document("release", rel_gaps)})

    def test_only_matching_active_evidence_verifies_an_operation(self):
        for change in ({"status": "superseded", "superseded_by": "EV-000002"},
                       {"operation_id": "OP-000002"}, {"page_id": "PG-000002"}):
            errors = validate_cross_references(make_scope(), [make_operation()], [make_evidence(**change)], [], [])
            self.assertEqual({e.code for e in errors}, {"XREF_EVIDENCE_MISMATCH", "XREF_INSUFFICIENT_EVIDENCE_TYPE"})

    def test_cross_references_and_markdown_claims(self) -> None:
        scope = make_scope()
        op = make_operation()
        ev = make_evidence()
        qa = make_qa()
        rel = make_release()
        self.assertEqual(validate_cross_references(scope, [op], [ev], [qa], [rel]), [])

        ext_only = make_evidence(evidence_type="external_doc")
        errs = validate_cross_references(scope, [op], [ext_only], [qa], [rel])
        self.assertIn("XREF_INSUFFICIENT_EVIDENCE_TYPE", {e.code for e in errs})

        write_op = make_operation(
            operation_id="OP-000002",
            action_category="create",
            requires_write=True,
            verification_level="outcome_verified",
        )
        errs_w = validate_cross_references(scope, [write_op], [ev], [qa], [rel])
        self.assertIn("XREF_UNAUTHORIZED_WRITE_VERIFICATION", {e.code for e in errs_w})

        disguised_write_op = make_operation(
            operation_id="OP-000003",
            action_category="create",
            requires_write=False,
            verification_level="outcome_verified",
        )
        errs_dw = validate_cross_references(scope, [disguised_write_op], [ev], [qa], [rel])
        self.assertIn("XREF_UNAUTHORIZED_WRITE_VERIFICATION", {e.code for e in errs_dw})

        md = (
            "# Risk Limits\n"
            "Enter counterparty name. <!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->\n"
        )
        claims, cerrs = extract_markdown_claims(md)
        self.assertEqual(cerrs, [])
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["evidence_ids"], ["EV-000001"])

        bad_md = md + "Duplicate. <!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->\n<!-- claim:BAD -->\n"
        _, bad_cerrs = extract_markdown_claims(bad_md)
        codes = {e.code for e in bad_cerrs}
        self.assertIn("CLAIM_DUPLICATE_ID", codes)
        self.assertIn("CLAIM_MALFORMED_ANCHOR", codes)


if __name__ == "__main__":
    unittest.main()
