"""Lifecycle hook entrypoint and installation integration tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_ENTRY = REPO_ROOT / "scripts" / "hook_entry.py"
CLI_PATH = REPO_ROOT / "scripts" / "manual_ops.py"
BLOCKED_IMPORTS = ("docx", "markdown_it", "PIL", "jsonschema", "yaml")


class HookTests(unittest.TestCase):
    def _workspace(self, root: Path, *, pending: int = 0, active_scope: bool = True) -> Path:
        workspace = root / "workspace"
        workspace.mkdir()
        (workspace / "progress-summary.md").write_text(
            "# Progress\n\npending_operations: %d\nin_progress_operations: 0\n" % pending,
            encoding="utf-8",
        )
        with sqlite3.connect(workspace / "state.sqlite") as db:
            db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE scopes (scope_id TEXT, scope_version INTEGER, document TEXT, "
                "PRIMARY KEY(scope_id, scope_version))"
            )
            db.execute(
                "CREATE TABLE operations (operation_id TEXT PRIMARY KEY, task_status TEXT NOT NULL)"
            )
            if active_scope:
                db.execute("INSERT INTO scopes VALUES ('SCP-0001', 1, '{}')")
                db.execute("INSERT INTO meta VALUES ('active_scope', ?)", ('["SCP-0001", 1]',))
            for index in range(pending):
                db.execute("INSERT INTO operations VALUES (?, 'pending')", (f"OP-{index + 1:06d}",))
        return workspace

    def _run_hook(
        self,
        event: str,
        payload: object = None,
        *,
        workspace: Path | None = None,
        cwd: Path | None = None,
        blocked: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        stdin = "" if payload is None else (payload if isinstance(payload, str) else json.dumps(payload))
        env = dict(os.environ)
        env.pop("MANUAL_OPS_WORKSPACE", None)
        if workspace is not None:
            env["MANUAL_OPS_WORKSPACE"] = str(workspace)
        if blocked:
            script = (
                "import builtins, runpy, sys; original = builtins.__import__; "
                f"blocked = {BLOCKED_IMPORTS!r}\n"
                "def guarded(name, *args, **kwargs):\n"
                "    if name.split('.')[0] in blocked: raise ImportError('blocked for test')\n"
                "    return original(name, *args, **kwargs)\n"
                "builtins.__import__ = guarded; sys.argv = [sys.argv[1], *sys.argv[2:]]; "
                "runpy.run_path(sys.argv[0], run_name='__main__')\n"
            )
            command = [sys.executable, "-B", "-c", script, str(HOOK_ENTRY), event]
        else:
            command = [sys.executable, "-B", str(HOOK_ENTRY), event]
        return subprocess.run(
            command,
            input=stdin,
            cwd=str(cwd or REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_seven_events_run_without_optional_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = self._workspace(Path(tmp))
            payloads = {
                "session-start": {},
                "user-prompt": {},
                "pre-tool-use": {"tool_name": "Bash", "tool_input": {"command": "echo ok"}},
                "post-tool-use": {"tool_name": "Write"},
                "pre-compact": {},
                "stop": {"stop_hook_active": True},
                "session-end": {},
            }
            for event, payload in payloads.items():
                with self.subTest(event=event):
                    result = self._run_hook(event, payload, workspace=workspace)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_event_outputs_and_stop_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = self._workspace(root, pending=1)
            for event, payload in (
                ("session-start", {}),
                ("post-tool-use", {"tool_name": "apply_patch"}),
                ("pre-compact", {}),
            ):
                result = self._run_hook(event, payload, workspace=workspace)
                output = json.loads(result.stdout)
                self.assertIn("additionalContext", output["hookSpecificOutput"])

            prompt = self._run_hook("user-prompt", {}, workspace=workspace)
            self.assertIn("[manual-ops]", prompt.stdout)
            with self.assertRaises(json.JSONDecodeError):
                json.loads(prompt.stdout)

            stop = self._run_hook("stop", {}, workspace=workspace)
            self.assertEqual(json.loads(stop.stdout)["decision"], "block")
            self.assertIn("1", json.loads(stop.stdout)["reason"])
            active = self._run_hook("stop", {"stop_hook_active": True}, workspace=workspace)
            self.assertEqual(active.stdout, "")

            with sqlite3.connect(workspace / "state.sqlite") as db:
                db.execute("UPDATE operations SET task_status='completed'")
            complete = self._run_hook("stop", {}, workspace=workspace)
            self.assertEqual(complete.stdout, "")

    def test_pre_tool_guard_and_irrelevant_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = self._workspace(Path(tmp), active_scope=False)
            denied = self._run_hook(
                "pre-tool-use",
                {"tool_name": "Bash", "tool_input": {"command": "python manual_ops.py capture live --click x"}},
                workspace=workspace,
            )
            payload = json.loads(denied.stdout)["hookSpecificOutput"]
            self.assertEqual(payload["permissionDecision"], "deny")
            for command in ("manual-ops capture live --click=x", '"/opt/demo/manual-ops" capture live --click x'):
                data = {"tool_name": "Bash", "tool_input": {"command": command}}
                pre = self._run_hook("pre-tool-use", data, workspace=workspace)
                self.assertEqual(json.loads(pre.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
                post = self._run_hook("post-tool-use", data, workspace=workspace)
                self.assertIn("additionalContext", json.loads(post.stdout)["hookSpecificOutput"])
            ordinary = self._run_hook(
                "pre-tool-use",
                {"tool_name": "Bash", "tool_input": {"command": "python -m unittest"}},
                workspace=workspace,
            )
            self.assertEqual(ordinary.stdout, "")

    def test_absolute_entrypoint_from_external_cwd_and_bad_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = self._workspace(Path(tmp))
            for payload in ({"cwd": str(workspace)}, "not-json", None):
                result = self._run_hook("SessionStart", payload, cwd=workspace, blocked=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("hookSpecificOutput", json.loads(result.stdout))

    def test_install_hooks_merges_replaces_and_backs_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {**os.environ, "MANUAL_OPS_HOOKS_HOME": str(root / "home")}
            for host in ("codex", "claude"):
                for scope in ("user", "project"):
                    with self.subTest(host=host, scope=scope):
                        project = root / f"{host}-{scope}"
                        project.mkdir()
                        command = [
                            sys.executable,
                            str(CLI_PATH),
                            "install-hooks",
                            "--host",
                            host,
                            "--scope",
                            scope,
                            "--project-dir",
                            str(project),
                            "--python",
                            sys.executable,
                        ]
                        first = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
                        self.assertEqual(first.returncode, 0, first.stderr)
                        target = (
                            (root / "home" / f".{host}" / ("hooks.json" if host == "codex" else "settings.json"))
                            if scope == "user"
                            else (project / f".{host}" / ("hooks.json" if host == "codex" else "settings.json"))
                        )
                        config = json.loads(target.read_text(encoding="utf-8"))
                        self.assertEqual(len(config["hooks"]), 7)
                        for entries in config["hooks"].values():
                            hook = entries[-1]["hooks"][0]
                            self.assertTrue(Path(hook["command"].split('"')[1]).is_absolute())
                            self.assertIn(str(HOOK_ENTRY), hook["command"])

                        other = {"type": "command", "command": "python /third-party/hook_entry.py session-start"}
                        config["hooks"]["SessionStart"][-1]["hooks"].append(other)
                        config["custom"] = True
                        config["hooks"]["SessionStart"].insert(
                            0, {"hooks": [{"type": "command", "command": "python other_hook.py"}]}
                        )
                        target.write_text(json.dumps(config), encoding="utf-8")
                        second = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
                        self.assertEqual(second.returncode, 0, second.stderr)
                        merged = json.loads(target.read_text(encoding="utf-8"))
                        self.assertTrue(merged["custom"])
                        entries = merged["hooks"]["SessionStart"]
                        self.assertEqual(sum(str(HOOK_ENTRY) in str(item) for item in entries), 1)
                        self.assertIn(other, [hook for group in entries for hook in group["hooks"]])
                        self.assertTrue(any("other_hook.py" in str(item) for item in entries))
                        self.assertTrue(target.with_name(target.name + ".bak").is_file())

    def test_install_hooks_dry_run_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            script = (
                "import builtins, runpy, sys; original = builtins.__import__; "
                f"blocked = {BLOCKED_IMPORTS!r}\n"
                "def guarded(name, *args, **kwargs):\n"
                "    if name.split('.')[0] in blocked: raise ImportError('blocked for test')\n"
                "    return original(name, *args, **kwargs)\n"
                "builtins.__import__ = guarded; sys.argv = [sys.argv[1], *sys.argv[2:]]; "
                "runpy.run_path(sys.argv[0], run_name='__main__')\n"
            )
            result = subprocess.run(
                [sys.executable, "-B", "-c", script, str(CLI_PATH), "install-hooks", "--host",
                 "codex", "--scope", "project", "--project-dir", str(project), "--dry-run"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(json.loads(result.stdout)["hooks"]), 7)
            self.assertFalse((project / ".codex" / "hooks.json").exists())


if __name__ == "__main__":
    unittest.main()
