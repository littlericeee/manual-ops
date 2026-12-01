"""Integration tests for Step 2 CLI wiring, hook guard, and dual-path demo server."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from manual_ops_core import EXIT_OK, EXIT_POLICY
from manual_ops_core.capture import has_playwright

from examples.demo.app import create_server

try:
    from tests.test_contracts import make_evidence, make_operation, make_scope
except ImportError:
    from test_contracts import make_evidence, make_operation, make_scope


CLI_PATH = REPO_ROOT / "scripts" / "manual_ops.py"


class Step2CliAndDemoTests(unittest.TestCase):
    @unittest.skipUnless(has_playwright(), "playwright not installed")
    def test_limit_table_and_detail_display_literal_text(self):
        from playwright.sync_api import sync_playwright

        from examples.demo.app import _HTML_PAGE, INITIAL_LIMITS

        row = {**INITIAL_LIMITS[0], "id": "sample's-limit", "counterparty": "Demo <b>group</b>",
               "notes": "Notes <i>draft</i>"}
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            try:
                page = browser.new_page()
                page.route("**/*", lambda route: route.fulfill(
                    content_type="application/json", body=json.dumps({"items": [row]}))
                    if "/api/" in route.request.url else route.fulfill(content_type="text/html", body=_HTML_PAGE))
                page.goto("https://example.test/")
                cells = page.locator("#limits-tbody tr").first.locator("td")
                self.assertEqual(cells.nth(1).text_content(), row["counterparty"])
                page.get_by_role("button", name="View Detail").click()
                self.assertIn(row["notes"], page.locator("#detail-body").text_content())
                self.assertEqual(page.locator("#detail-body i, #limits-tbody b").count(), 0)
            finally:
                browser.close()

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI_PATH), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_empty_workspace_stop_hook_does_not_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            init_res = self._run_cli("init", str(ws))
            self.assertEqual(init_res.returncode, EXIT_OK, msg=init_res.stderr)

            stop_res = self._run_cli("hook", "stop", "--workspace", str(ws))
            self.assertEqual(stop_res.returncode, EXIT_OK, msg=stop_res.stderr)
            self.assertEqual(stop_res.stdout.strip(), "")

    def test_cli_end_to_end_state_and_policy_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ws = tmp_dir / "ws"
            self.assertEqual(self._run_cli("init", str(ws)).returncode, EXIT_OK)

            scope_file = tmp_dir / "scope.json"
            scope_file.write_text(json.dumps(make_scope()), encoding="utf-8")
            self.assertEqual(
                self._run_cli("scope", "register", "--workspace", str(ws), str(scope_file)).returncode,
                EXIT_OK,
            )
            show_res = self._run_cli("scope", "show", "--workspace", str(ws))
            self.assertEqual(show_res.returncode, EXIT_OK)
            self.assertEqual(json.loads(show_res.stdout)["scope_id"], "SCP-0001")

            id_res = self._run_cli("state", "next-id", "--workspace", str(ws), "--kind", "operation")
            self.assertEqual(id_res.returncode, EXIT_OK)
            self.assertEqual(json.loads(id_res.stdout)["id"], "OP-000001")

            op1_file = tmp_dir / "op1.json"
            op1_file.write_text(
                json.dumps(
                    make_operation(
                        operation_id="OP-000001",
                        task_status="pending",
                        verification_level="unverified",
                        evidence_ids=[],
                        section_id=None,
                    )
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                self._run_cli("state", "upsert-op", "--workspace", str(ws), str(op1_file)).returncode,
                EXIT_OK,
            )

            op2_file = tmp_dir / "op2.json"
            op2_file.write_text(
                json.dumps(
                    make_operation(
                        operation_id="OP-000002",
                        action_category="create",
                        requires_write=True,
                        title="Submit new counterparty limit",
                        task_status="pending",
                        verification_level="unverified",
                        evidence_ids=[],
                        section_id=None,
                    )
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                self._run_cli("state", "upsert-op", "--workspace", str(ws), str(op2_file)).returncode,
                EXIT_OK,
            )

            claim_res = self._run_cli("state", "claim", "--workspace", str(ws))
            self.assertEqual(claim_res.returncode, EXIT_OK)
            self.assertEqual(json.loads(claim_res.stdout)["claimed"]["operation_id"], "OP-000001")

            ev_file = tmp_dir / "ev1.json"
            ev_file.write_text(json.dumps(make_evidence()), encoding="utf-8")
            self.assertEqual(
                self._run_cli("state", "register-evidence", "--workspace", str(ws), str(ev_file)).returncode,
                EXIT_OK,
            )

            rec_res = self._run_cli(
                "state",
                "record",
                "--workspace",
                str(ws),
                "--operation-id",
                "OP-000001",
                "--task-status",
                "completed",
                "--verification-level",
                "ui_observed",
                "--evidence-id",
                "EV-000001",
                "--section-id",
                "SEC-000001",
            )
            self.assertEqual(rec_res.returncode, EXIT_OK, msg=rec_res.stderr)

            pol_res = self._run_cli(
                "policy",
                "check",
                "--workspace",
                str(ws),
                "--action-category",
                "create",
                "--requires-write",
                "--record-operation-id",
                "OP-000002",
            )
            self.assertEqual(pol_res.returncode, EXIT_POLICY)
            self.assertFalse(json.loads(pol_res.stdout)["allowed"])

            sum_res = self._run_cli("state", "summary", "--workspace", str(ws))
            self.assertEqual(sum_res.returncode, EXIT_OK)
            summary = json.loads(sum_res.stdout)
            self.assertEqual(summary["completed_operations"], 1)
            self.assertEqual(summary["blocked_operations"], 1)
            self.assertEqual(summary["unresolved_gaps"], 1)
            self.assertIsNone(summary["system_completion_pct"])

            recov_res = self._run_cli("state", "recover", "--workspace", str(ws))
            self.assertEqual(recov_res.returncode, EXIT_OK)
            self.assertEqual(len(json.loads(recov_res.stdout)["unfinished_operations"]), 1)

    def test_dual_path_demo_server_read_only_and_controlled_write(self) -> None:
        server = create_server(host="127.0.0.1", port=0, default_mode="read_only")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            opener = build_opener(ProxyHandler({}))

            with opener.open(base + "/") as resp:
                self.assertEqual(resp.status, 200)
                html = resp.read().decode("utf-8")
            for testid in (
                'data-testid="tab-limits"',
                'data-testid="tab-alerts"',
                'data-testid="tab-approvals"',
                'data-testid="filter-counterparty"',
                'data-testid="filter-tier"',
                'data-testid="limits-table"',
                'data-testid="modal-detail"',
                'data-testid="modal-create"',
                'data-testid="modal-edit"',
            ):
                self.assertIn(testid, html)

            with opener.open(base + "/api/limits") as resp:
                items = json.loads(resp.read().decode("utf-8"))["items"]
            self.assertEqual(len(items), 4)

            # Read-only path blocks POST.
            ro_req = Request(
                base + "/api/limits",
                data=json.dumps(
                    {
                        "counterparty": "Crestline Partners",
                        "risk_tier": "Tier-1",
                        "credit_limit_usd": 3000000,
                        "expiry_date": "2027-12-31",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                opener.open(ro_req)
            self.assertEqual(ctx.exception.code, 403)

            # Controlled-write path allows create, update, and delete.
            cw_headers = {
                "Content-Type": "application/json",
                "X-Demo-Mode": "controlled_write",
            }
            create_req = Request(
                base + "/api/limits",
                data=json.dumps(
                    {
                        "counterparty": "Crestline Partners",
                        "risk_tier": "Tier-1",
                        "credit_limit_usd": 3000000,
                        "expiry_date": "2027-12-31",
                    }
                ).encode("utf-8"),
                headers=cw_headers,
                method="POST",
            )
            with opener.open(create_req) as resp:
                self.assertEqual(resp.status, 201)
                created = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(created["id"], "LIM-1005")

            put_req = Request(
                base + f"/api/limits/{created['id']}",
                data=json.dumps(
                    {
                        "risk_tier": "Tier-2",
                        "credit_limit_usd": 3500000,
                        "revision_reason": "Annual adjustment",
                    }
                ).encode("utf-8"),
                headers=cw_headers,
                method="PUT",
            )
            with opener.open(put_req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read().decode("utf-8"))["credit_limit_usd"], 3500000)

            del_req = Request(
                base + f"/api/limits/{created['id']}",
                headers=cw_headers,
                method="DELETE",
            )
            with opener.open(del_req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read().decode("utf-8"))["deleted"], "LIM-1005")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
