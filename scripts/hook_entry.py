#!/usr/bin/env python3
"""Fail-open standard-library entrypoint for manual-ops lifecycle hooks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops.hooks import normalize_event, resolve_workspace, run_hook  # noqa: E402


def _read_payload() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        loaded = json.loads(raw) if raw.strip() else {}
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def _refresh_views(workspace: Path | None) -> None:
    if workspace is None:
        return
    try:
        from ops.state import export_readable_views
        export_readable_views(workspace)
    except Exception:
        return


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hook_entry.py")
    parser.add_argument("event")
    parser.add_argument("--workspace", default=None)
    args = parser.parse_args(argv)
    try:
        payload = _read_payload()
        event = normalize_event(args.event)
        explicit = Path(args.workspace) if args.workspace else None
        workspace = resolve_workspace(explicit, payload=payload)
        if event in {"pre-compact", "session-end"}:
            _refresh_views(workspace)
        output = run_hook(event, workspace=workspace, payload=payload)
        if output:
            print(output)
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
