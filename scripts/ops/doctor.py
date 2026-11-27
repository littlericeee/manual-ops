"""Read-only environment capability probe (never reads secrets or browser profiles)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import platform
import shutil
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_MODULES = ("PIL", "docx", "jsonschema", "yaml", "markdown_it", "sqlite3")
OPTIONAL_MODULES = ("playwright", "pymupdf", "pytest", "ruff")
EXTERNAL_EXECUTABLES = ("libreoffice", "soffice", "pdftoppm", "mutool", "pandoc")


def collect_capabilities(
    repo_root: Path | None = None,
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """Probe Python modules, external tools, and vendored skills without exposing secrets."""
    root = repo_root or REPO_ROOT
    sdir = skills_dir or (root / "vendor" / "skills")

    core = {mod: importlib.util.find_spec(mod) is not None for mod in CORE_MODULES}
    optional = {mod: importlib.util.find_spec(mod) is not None for mod in OPTIONAL_MODULES}
    executables = {exe: shutil.which(exe) is not None for exe in EXTERNAL_EXECUTABLES}

    app_docs_dir = sdir / "app-docs"
    app_docs_skill = app_docs_dir / "SKILL.md"
    app_docs_license = app_docs_dir / "LICENSE"

    return {
        "python_version": platform.python_version(),
        "os_platform": platform.system(),
        "core_modules": core,
        "core_ready": all(core.values()),
        "optional_modules": optional,
        "executables": executables,
        "layout_qa_renderer_ready": executables["libreoffice"] or executables["soffice"],
        "vendored_skills": {
            "app-docs": {
                "present": app_docs_skill.is_file(),
                "license_present": app_docs_license.is_file(),
            }
        },
    }
