"""CLI, sanitization, hook, vendoring notice, and .gitignore hygiene guard tests."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core import EXIT_CONTRACT, EXIT_OK, EXIT_SANITIZE

try:
    from tests.test_contracts import make_scope
except ImportError:
    from test_contracts import make_scope


REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = REPO_ROOT / "scripts" / "manual_ops.py"


class CliAndHygieneTests(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI_PATH), *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_doctor_json_reports_capabilities_and_vendored_app_docs(self) -> None:
        res = self._run_cli("doctor", "--json")
        self.assertEqual(res.returncode, EXIT_OK, msg=res.stderr)
        payload = json.loads(res.stdout)
        self.assertTrue(payload["core_ready"])
        self.assertTrue(payload["vendored_skills"]["app-docs"]["present"])
        self.assertTrue(payload["vendored_skills"]["app-docs"]["license_present"])

    def test_renderer_requires_both_conversion_stages(self):
        from manual_ops_core.doctor import collect_capabilities
        for programs, pymupdf, ready in (({"soffice"}, False, False), ({"pdftoppm"}, True, False),
                                         ({"soffice"}, True, True), ({"libreoffice", "pdftoppm"}, False, True)):
            with (
                patch("manual_ops_core.doctor.shutil.which", side_effect={name: name for name in programs}.get),
                patch("manual_ops_core.doctor.importlib.util.find_spec", side_effect={"pymupdf": pymupdf or None}.get),
            ):
                self.assertEqual(collect_capabilities()["layout_qa_renderer_ready"], ready)

    def test_validate_cli_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            good_file = tmp_dir / "good-scope.json"
            bad_file = tmp_dir / "bad-scope.json"
            good_file.write_text(json.dumps(make_scope()), encoding="utf-8")
            bad_file.write_text(json.dumps(make_scope(allowed_actions=["create"])), encoding="utf-8")

            ok = self._run_cli("validate", "--kind", "scope", str(good_file))
            self.assertEqual(ok.returncode, EXIT_OK, msg=ok.stderr)

            bad = self._run_cli("validate", "--kind", "scope", str(bad_file))
            self.assertEqual(bad.returncode, EXIT_CONTRACT)
            self.assertIn("SCOPE_READ_ONLY_WRITE_ACTION", bad.stderr)

    def test_hook_cli_resolution_fallback_env_cwd_and_flag(self) -> None:
        # Unbound: user-prompt emits guardrail reminder and stop stays silent.
        unbound_prompt = self._run_cli("hook", "user-prompt")
        self.assertEqual(unbound_prompt.returncode, EXIT_OK)
        self.assertIn("[manual-ops]", unbound_prompt.stdout)
        self.assertIn("MANUAL_OPS_WORKSPACE", unbound_prompt.stdout)
        unbound_stop = self._run_cli("hook", "stop")
        self.assertEqual(unbound_stop.returncode, EXIT_OK)
        self.assertEqual(unbound_stop.stdout.strip(), "")

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "progress-summary.md").write_text("OP-000001 in_progress\n", encoding="utf-8")

            # Explicit --workspace
            r1 = self._run_cli("hook", "user-prompt", "--workspace", str(ws))
            self.assertEqual(r1.returncode, EXIT_OK)
            self.assertIn("OP-000001 in_progress", r1.stdout)

            r2 = self._run_cli("hook", "post-tool-use", "--workspace", str(ws))
            self.assertEqual(r2.returncode, EXIT_OK)
            self.assertIn("section-level Word", r2.stdout)

            r3 = self._run_cli("hook", "stop", "--workspace", str(ws))
            self.assertEqual(r3.returncode, EXIT_OK)
            self.assertEqual(json.loads(r3.stdout)["decision"], "block")

            # Automatic binding via MANUAL_OPS_WORKSPACE env var (matches SKILL.md hooks)
            env_res = subprocess.run(
                [sys.executable, str(CLI_PATH), "hook", "stop"],
                cwd=str(REPO_ROOT),
                env={**dict(__import__("os").environ), "MANUAL_OPS_WORKSPACE": str(ws)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(env_res.returncode, EXIT_OK)
            self.assertEqual(json.loads(env_res.stdout)["decision"], "block")

            # Automatic binding via cwd when running inside external workspace
            cwd_res = subprocess.run(
                [sys.executable, str(CLI_PATH), "hook", "user-prompt"],
                cwd=str(ws),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cwd_res.returncode, EXIT_OK)
            self.assertIn("OP-000001 in_progress", cwd_res.stdout)

    def test_sanitize_check_clean_on_repo_and_flags_dirty_temp_dir(self) -> None:
        clean = self._run_cli("sanitize-check", str(REPO_ROOT))
        self.assertEqual(clean.returncode, EXIT_OK, msg=clean.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            dirty = Path(tmp)
            # Build synthetic dirty samples dynamically so this test file stays clean.
            sample_ip = "192." + "168.10.25"
            sample_path = "/Users/" + "alice/projects/secret"
            sample_key = "-----BEGIN RSA " + "PRIVATE KEY-----"
            (dirty / "leak.txt").write_text(
                f"host={sample_ip}\npath={sample_path}\n{sample_key}\ninternal_codename_x\n",
                encoding="utf-8",
            )
            (dirty / ".env.local").write_text("SECRET=1\n", encoding="utf-8")
            blocklist = dirty / "blocklist.txt"
            blocklist.write_text("# comment\ninternal_codename_x\n", encoding="utf-8")

            bad = self._run_cli("sanitize-check", str(dirty), "--blocklist-file", str(blocklist))
            self.assertEqual(bad.returncode, EXIT_SANITIZE)
            self.assertIn("PRIVATE_IPV4", bad.stderr)
            self.assertIn("PERSONAL_LOCAL_PATH", bad.stderr)
            self.assertIn("PRIVATE_KEY_HEADER", bad.stderr)
            self.assertIn("SENSITIVE_FILENAME", bad.stderr)
            self.assertIn("BLOCKLIST_TERM", bad.stderr)

    def test_gitignore_does_not_ignore_authorization_contracts(self) -> None:
        not_ignored = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "contracts/authorization.schema.json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(not_ignored.returncode, 0)

        for secret_path in (
            ".env",
            ".env.local",
            "auth.json",
            "playwright-auth-state.json",
            "user-profile/cookies.json",
        ):
            ignored = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "check-ignore", secret_path],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ignored.returncode, 0, msg=f"Expected {secret_path} to be gitignored")

    def test_cli_yaml_matches_implemented_subcommands_and_notices_exist(self) -> None:
        cli_spec = yaml.safe_load((REPO_ROOT / "contracts" / "cli.yaml").read_text(encoding="utf-8"))
        implemented = [
            name for name, meta in cli_spec["commands"].items() if meta.get("status") == "implemented"
        ]
        help_res = self._run_cli("--help")
        self.assertEqual(help_res.returncode, EXIT_OK)
        for cmd in implemented:
            self.assertIn(cmd, help_res.stdout)

        self.assertTrue((REPO_ROOT / "THIRD_PARTY_NOTICES.md").is_file())
        self.assertTrue((REPO_ROOT / "vendor" / "skills" / "app-docs" / "LICENSE").is_file())


if __name__ == "__main__":
    unittest.main()
