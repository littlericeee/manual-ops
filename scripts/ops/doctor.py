"""Read-only environment capability probe (never reads secrets or browser profiles)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import platform
import site
import shutil
import sys
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_MODULES = ("PIL", "docx", "jsonschema", "yaml", "markdown_it", "sqlite3")
OPTIONAL_MODULES = ("playwright", "pymupdf", "pytest", "ruff")
EXTERNAL_EXECUTABLES = ("libreoffice", "soffice", "pdftoppm", "mutool", "pandoc")


def resolve_default_skills_dir() -> Path:
    """Locate vendored skills in a source checkout or installed wheel."""
    candidates = (
        REPO_ROOT / "vendor" / "skills",
        Path(sys.prefix) / "share" / "manual-ops" / "vendor" / "skills",
        Path(site.getuserbase()) / "share" / "manual-ops" / "vendor" / "skills",
    )
    for candidate in candidates:
        if (candidate / "app-docs" / "SKILL.md").is_file():
            return candidate
    searched = ", ".join(str(candidate) for candidate in candidates)
    raise FileNotFoundError(f"Manual-ops vendored skills not found; searched: {searched}")


def collect_capabilities(
    repo_root: Path | None = None,
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """Probe Python modules, external tools, and vendored skills without exposing secrets."""
    sdir = skills_dir or (
        repo_root / "vendor" / "skills" if repo_root is not None else resolve_default_skills_dir()
    )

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
        "layout_qa_renderer_ready": (executables["libreoffice"] or executables["soffice"])
        and (executables["pdftoppm"] or optional["pymupdf"]),
        "vendored_skills": {
            "app-docs": {
                "present": app_docs_skill.is_file(),
                "license_present": app_docs_license.is_file(),
            }
        },
    }
