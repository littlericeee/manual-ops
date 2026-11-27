#!/usr/bin/env python3
"""Unified CLI entrypoint for enterprise-manual-ops."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops import EXIT_CONTRACT, EXIT_INVALID_ARGS, EXIT_OK, EXIT_SANITIZE  # noqa: E402
from ops.contracts import SCHEMA_FILES, validate_document  # noqa: E402
from ops.doctor import collect_capabilities  # noqa: E402
from ops.hooks import VALID_EVENTS, run_hook  # noqa: E402
from ops.sanitize import scan_directory  # noqa: E402


def _cmd_doctor(args: argparse.Namespace) -> int:
    skills_dir = Path(args.skills_dir) if args.skills_dir else None
    report = collect_capabilities(skills_dir=skills_dir)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Python: {report['python_version']} ({report['os_platform']})")
        print(f"Core ready: {report['core_ready']}")
        print(f"Renderer ready: {report['layout_qa_renderer_ready']}")
        print(f"Vendored app-docs: {report['vendored_skills']['app-docs']['present']}")
    return EXIT_OK


def _cmd_validate(args: argparse.Namespace) -> int:
    json_path = Path(args.file)
    if not json_path.is_file():
        print(f"Error: file not found: {json_path}", file=sys.stderr)
        return EXIT_INVALID_ARGS
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {json_path}: {exc}", file=sys.stderr)
        return EXIT_CONTRACT

    errors = validate_document(args.kind, data)
    if errors:
        for err in errors:
            print(f"[{err.code}] {err.path}: {err.message}", file=sys.stderr)
        return EXIT_CONTRACT
    print(f"OK: {json_path} passed {args.kind} contract and semantic validation.")
    return EXIT_OK


def _cmd_sanitize_check(args: argparse.Namespace) -> int:
    target_dir = Path(args.target_dir)
    if not target_dir.is_dir():
        print(f"Error: directory not found: {target_dir}", file=sys.stderr)
        return EXIT_INVALID_ARGS
    blocklist = Path(args.blocklist_file) if args.blocklist_file else None
    if blocklist is not None and not blocklist.is_file():
        print(f"Error: blocklist file not found: {blocklist}", file=sys.stderr)
        return EXIT_INVALID_ARGS

    findings = scan_directory(target_dir, blocklist_file=blocklist)
    if findings:
        for item in findings:
            print(f"[{item.rule}] {item.path}:{item.line} - {item.detail}", file=sys.stderr)
        return EXIT_SANITIZE
    print(f"OK: {target_dir} passed sanitization checks.")
    return EXIT_OK


def _cmd_hook(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace) if args.workspace else None
    output = run_hook(args.event, workspace=workspace)
    if output:
        print(output)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manual_ops.py",
        description="Deterministic CLI for enterprise-manual-ops.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check runtime modules, optional renderers, and vendored skills.")
    p_doc.add_argument("--json", action="store_true", help="Output capability report as JSON.")
    p_doc.add_argument("--skills-dir", default=None, help="Override vendored skills directory.")
    p_doc.set_defaults(func=_cmd_doctor)

    p_val = sub.add_parser("validate", help="Validate a JSON document against contract schemas and invariants.")
    p_val.add_argument("--kind", required=True, choices=sorted(SCHEMA_FILES.keys()))
    p_val.add_argument("file", help="Path to JSON file.")
    p_val.set_defaults(func=_cmd_validate)

    p_san = sub.add_parser("sanitize-check", help="Scan a directory for leaks, private IPs, and sensitive files.")
    p_san.add_argument("target_dir", help="Directory to scan.")
    p_san.add_argument("--blocklist-file", default=None, help="Optional blocklist file (one term per line).")
    p_san.set_defaults(func=_cmd_sanitize_check)

    p_hook = sub.add_parser("hook", help="Run a lightweight lifecycle hook event.")
    p_hook.add_argument("event", choices=list(VALID_EVENTS))
    p_hook.add_argument("--workspace", default=None, help="Optional external workspace directory.")
    p_hook.set_defaults(func=_cmd_hook)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
