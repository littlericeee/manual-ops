#!/usr/bin/env python3
"""Fail-open standard-library entrypoint for manual-ops lifecycle hooks."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core.hooks import normalize_event, resolve_workspace, run_hook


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
    with suppress(Exception):  # Optional view refresh must not interrupt a host lifecycle event.
        from manual_ops_core.state import export_readable_views
        export_readable_views(workspace)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hook_entry.py")
    parser.add_argument("event")
    parser.add_argument("--workspace", default=None)
    args = parser.parse_args(argv)
    with suppress(Exception):  # Lifecycle hooks fail open even if a callback or dependency fails.
        payload = _read_payload()
        event = normalize_event(args.event)
        explicit = Path(args.workspace) if args.workspace else None
        workspace = resolve_workspace(explicit, payload=payload)
        if event in {"pre-compact", "session-end"}:
            _refresh_views(workspace)
        output = run_hook(event, workspace=workspace, payload=payload)
        if output:
            print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
