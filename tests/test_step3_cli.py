"""End-to-end CLI tests for capture and image subcommands."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for import_dir in (SCRIPTS_DIR, REPO_ROOT):
    if str(import_dir) not in sys.path:
        sys.path.insert(0, str(import_dir))

from examples.demo.app import create_server
from ops import EXIT_INTEGRITY, EXIT_OK, EXIT_POLICY
from ops.capture import has_playwright
from ops.images import sha256_file
try:
    from tests.test_contracts import make_scope
except ImportError:
    from test_contracts import make_scope


CLI_PATH = REPO_ROOT / "scripts" / "manual_ops.py"

from manual_ops import build_parser  # noqa: E402


class Step3CliTests(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI_PATH), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_image_annotate_cli_valid_and_rejects_full_page_box(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            raw = ws / "raw.png"
            with Image.new("RGB", (200, 100), (245, 245, 245)) as im:
                im.save(raw)
            raw_sha = sha256_file(raw)

            good_ann = ws / "good.json"
            good_ann.write_text(
                json.dumps([{"bbox": {"x": 20, "y": 20, "width": 50, "height": 20}, "label": "Query"}]),
                encoding="utf-8",
            )
            out_ok = ws / "marked.png"
            ok = self._run_cli(
                "image", "annotate",
                "--workspace", str(ws),
                "--raw-path", str(raw),
                "--output-path", str(out_ok),
                "--annotations-json", str(good_ann),
            )
            self.assertEqual(ok.returncode, EXIT_OK, msg=ok.stderr)
            self.assertEqual(sha256_file(raw), raw_sha)
            self.assertTrue(out_ok.is_file())

            bad_ann = ws / "bad.json"
            bad_ann.write_text(
                json.dumps([{"bbox": {"x": 0, "y": 0, "width": 190, "height": 90}, "label": "Whole Page"}]),
                encoding="utf-8",
            )
            bad = self._run_cli(
                "image", "annotate",
                "--workspace", str(ws),
                "--raw-path", str(raw),
                "--output-path", str(ws / "bad-marked.png"),
                "--annotations-json", str(bad_ann),
            )
            self.assertEqual(bad.returncode, EXIT_INTEGRITY)

    def test_capture_live_cli_blocks_write_action_under_read_only_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            self.assertEqual(self._run_cli("init", str(ws)).returncode, EXIT_OK)
            scope_file = Path(tmp) / "scope.json"
            scope_file.write_text(json.dumps(make_scope()), encoding="utf-8")
            self.assertEqual(
                self._run_cli("scope", "register", "--workspace", str(ws), str(scope_file)).returncode,
                EXIT_OK,
            )
            blocked = self._run_cli(
                "capture", "live",
                "--workspace", str(ws),
                "--url", "http://127.0.0.1:9999/",
                "--output-raw", str(ws / "screenshots" / "blocked.png"),
                "--selector", "[data-testid='btn-query']", "Query",
                "--page-id", "PG-000001",
                "--operation-id", "OP-000001",
                "--action-category", "create",
                "--requires-write",
            )
            self.assertEqual(blocked.returncode, EXIT_POLICY)

    def test_capture_live_and_login_parser_options(self) -> None:
        parser = build_parser()
        live = parser.parse_args([
            "capture", "live", "--workspace", "/tmp/ws", "--url", "https://example.test",
            "--output-raw", "/tmp/ws/raw.png", "--selector", "#field", "Field",
            "--page-id", "PG-000001", "--operation-id", "OP-000001",
            "--headed", "--channel", "chrome", "--scroll-to", "#field", "--full-page",
        ])
        self.assertTrue(live.headed)
        self.assertEqual(live.channel, "chrome")
        self.assertEqual(live.scroll_to, "#field")
        self.assertTrue(live.full_page)

        login = parser.parse_args([
            "capture", "login", "--profile-dir", "/tmp/profile",
            "--url", "https://example.test/login", "--channel", "msedge",
        ])
        self.assertEqual(login.viewport_width, 1280)
        self.assertEqual(login.viewport_height, 720)
        self.assertEqual(login.channel, "msedge")

    @unittest.skipUnless(has_playwright(), "playwright not installed")
    def test_capture_and_image_cli_end_to_end_with_live_demo(self) -> None:
        server = create_server(host="127.0.0.1", port=0, default_mode="read_only")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp) / "ws"
                self.assertEqual(self._run_cli("init", str(ws)).returncode, EXIT_OK)
                scope_file = Path(tmp) / "scope.json"
                scope_file.write_text(json.dumps(make_scope()), encoding="utf-8")
                self.assertEqual(
                    self._run_cli("scope", "register", "--workspace", str(ws), str(scope_file)).returncode,
                    EXIT_OK,
                )

                ev_json = Path(tmp) / "nested-capture" / "ev.json"
                raw_path = ws / "screenshots" / "limits-raw.png"
                cap_res = self._run_cli(
                    "capture", "live",
                    "--workspace", str(ws),
                    "--url", f"http://127.0.0.1:{server.server_port}/",
                    "--output-raw", str(raw_path),
                    "--selector", "[data-testid='filter-counterparty']", "Counterparty Filter",
                    "--selector", "[data-testid='btn-query']", "Query Button",
                    "--page-id", "PG-000001",
                    "--operation-id", "OP-000001",
                    "--device-scale-factor", "2",
                    "--register",
                    "--out-json", str(ev_json),
                )
                self.assertEqual(cap_res.returncode, EXIT_OK, msg=cap_res.stderr)
                raw_sha = sha256_file(raw_path)

                marked_path = ws / "screenshots" / "limits-marked.png"
                attached_json = Path(tmp) / "nested-annotation" / "ev-attached.json"
                img_res = self._run_cli(
                    "image", "annotate",
                    "--workspace", str(ws),
                    "--output-path", str(marked_path),
                    "--from-evidence-json", str(ev_json),
                    "--attach-evidence-json", str(attached_json),
                )
                self.assertEqual(img_res.returncode, EXIT_OK, msg=img_res.stderr)
                self.assertEqual(sha256_file(raw_path), raw_sha)
                attached = json.loads(attached_json.read_text(encoding="utf-8"))
                from ops.state import list_evidences
                self.assertEqual(list_evidences(ws), [attached])
                self.assertEqual(len(attached["derived_images"]), 1)
                self.assertEqual(attached["derived_images"][0]["parent_sha256"], raw_sha)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
