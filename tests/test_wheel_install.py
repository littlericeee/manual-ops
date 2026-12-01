"""Build and exercise the wheel from an isolated virtual environment."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
import zipfile
from pathlib import Path

from tests.test_contracts import make_scope

REPO_ROOT = Path(__file__).resolve().parents[1]


class WheelInstallTests(unittest.TestCase):
    def _run(
        self,
        command: list[str],
        *,
        cwd: Path,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            command,
            env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
            cwd=cwd,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"command failed: {command!r}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        return result

    def test_wheel_contains_assets_and_runs_outside_source_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheel_dir = root / "wheelhouse"
            wheel_dir.mkdir()
            wheel_cmd = [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                ".",
                "--no-deps",
                "-w",
                str(wheel_dir),
            ]
            if importlib.util.find_spec("setuptools") is not None:
                wheel_cmd.insert(-2, "--no-build-isolation")
            # Setuptools writes build/ and egg-info next to its inputs. Build the
            # working copy in a temporary source tree and test only installed code.
            source = root / "source"
            for pattern in ("pyproject.toml", "LICENSE", "README.md", "scripts/*.py", "scripts/*/*.py",
                            "contracts/*.json", "contracts/*.yaml", "templates/*/*.docx",
                            "templates/*/*.json", "templates/*/*.md", "vendor/skills/app-docs/SKILL.md",
                            "vendor/skills/app-docs/LICENSE"):
                for item in REPO_ROOT.glob(pattern):
                    target = source / item.relative_to(REPO_ROOT)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(item, target)
            self._run(wheel_cmd, cwd=source)
            wheels = list(wheel_dir.glob("*.whl"))
            self.assertEqual(len(wheels), 1, wheels)
            wheel = wheels[0]

            with zipfile.ZipFile(wheel) as archive:
                members = archive.namelist()
            assert not any(name.startswith("ops/") for name in members)
            self.assertIn("manual_ops_core/__init__.py", members)
            self.assertIn("manual_ops_core/sanitize.py", members)
            self.assertIn("manual_ops.py", members)
            self.assertIn("hook_entry.py", members)
            schema_members = [
                name
                for name in members
                if "/share/manual-ops/contracts/" in name and name.endswith(".schema.json")
            ]
            self.assertEqual(len(schema_members), 8, schema_members)
            for preset in ("modern-saas", "enterprise-sop", "quickstart-guide", "compliance-audit"):
                for asset in (
                    "template.docx", "profile.zh-CN.json", "profile.en-US.json",
                    "spec.zh-CN.md", "spec.en-US.md",
                ):
                    self.assertTrue(
                        any(name.endswith(f"/share/manual-ops/templates/{preset}/{asset}") for name in members),
                        (preset, asset, members),
                    )
            self.assertTrue(
                any(name.endswith("/share/manual-ops/contracts/cli.yaml") for name in members), members
            )
            self.assertTrue(
                any(
                    name.endswith("/share/manual-ops/vendor/skills/app-docs/SKILL.md")
                    for name in members
                ),
                members,
            )
            self.assertTrue(
                any(
                    name.endswith("/share/manual-ops/vendor/skills/app-docs/LICENSE")
                    for name in members
                ),
                members,
            )

            venv_dir = root / "venv"
            venv.EnvBuilder(with_pip=True, system_site_packages=True).create(venv_dir)
            bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
            python = bin_dir / ("python.exe" if os.name == "nt" else "python")
            manual_ops = bin_dir / ("manual-ops.exe" if os.name == "nt" else "manual-ops")
            self._run(
                [str(python), "-m", "pip", "install", "--no-deps", "--no-index", str(wheel)],
                cwd=root,
            )

            fallback = self._run(
                [
                    str(python),
                    "-c",
                    (
                        "import json, pathlib, sys; import manual_ops; "
                        "manual_ops.SCRIPTS_DIR = pathlib.Path('/missing-manual-ops-scripts'); "
                        "print(json.dumps(manual_ops._installed_hook_entry("
                        "pathlib.Path(sys.executable), 'session-start')))"
                    ),
                ],
                cwd=root,
            )
            fallback_command = json.loads(fallback.stdout)["command"]
            self.assertTrue(Path(shlex.split(fallback_command)[1]).is_file(), fallback_command)

            external_cwd = root / "external-cwd"
            external_cwd.mkdir()
            doctor = self._run([str(manual_ops), "doctor", "--json"], cwd=external_cwd)
            report = json.loads(doctor.stdout)
            self.assertTrue(report["core_ready"])
            self.assertTrue(report["vendored_skills"]["app-docs"]["present"])
            self.assertTrue(report["vendored_skills"]["app-docs"]["license_present"])

            scope_file = root / "scope.json"
            scope_file.write_text(json.dumps(make_scope()), encoding="utf-8")
            self._run(
                [str(manual_ops), "validate", "--kind", "scope", str(scope_file)],
                cwd=external_cwd,
            )

            workspace = root / "workspace"
            self._run([str(manual_ops), "init", str(workspace)], cwd=external_cwd)
            self._run(
                [
                    str(manual_ops),
                    "scope",
                    "register",
                    "--workspace",
                    str(workspace),
                    str(scope_file),
                ],
                cwd=external_cwd,
            )

            project = root / "项目"
            project.mkdir()
            self._run(
                [
                    str(manual_ops),
                    "install-hooks",
                    "--host",
                    "codex",
                    "--scope",
                    "project",
                    "--project-dir",
                    str(project),
                ],
                cwd=external_cwd,
            )
            hook_config = json.loads((project / ".codex" / "hooks.json").read_text(encoding="utf-8"))
            command = hook_config["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
            command_parts = shlex.split(command)
            self.assertTrue(Path(command_parts[1]).is_file(), command)
            hook = self._run(command_parts, cwd=external_cwd, input_text="{}")
            self.assertIsInstance(json.loads(hook.stdout), dict)

            second_venv = root / "template-venv"
            venv.EnvBuilder(with_pip=True, system_site_packages=True).create(second_venv)
            second_bin = second_venv / ("Scripts" if os.name == "nt" else "bin")
            second_python = second_bin / ("python.exe" if os.name == "nt" else "python")
            self._run(
                [str(second_python), "-m", "pip", "install", "--no-deps", "--no-index", str(wheel)],
                cwd=root,
            )
            template_smoke = (
                "from pathlib import Path; import sys; import manual_ops_core; "
                "from manual_ops_core.templates import get_builtin_profile; "
                "from manual_ops_core.document import build_section_docx; "
                "assert Path(manual_ops_core.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()); "
                "root=Path.cwd(); md=root/'section.md'; md.write_text('## Purpose\\n\\nText.\\n', encoding='utf-8'); "
                "profile=get_builtin_profile('enterprise-sop', locale='en-US'); "
                "result=build_section_docx(root, section_title='Installed Template', markdown_files=[md], "
                "output_docx_path=root/'output.docx', template_profile=profile); "
                "assert (root/'output.docx').is_file(); assert result['template_profile_id']==profile['profile_id']"
            )
            self._run([str(second_python), "-c", template_smoke], cwd=root)


if __name__ == "__main__":
    unittest.main()
