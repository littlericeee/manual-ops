#!/usr/bin/env python3
"""Unified CLI entrypoint for enterprise-manual-ops."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from ops import (  # noqa: E402
    EXIT_CAPABILITY,
    EXIT_CONTRACT,
    EXIT_INTEGRITY,
    EXIT_INVALID_ARGS,
    EXIT_OK,
    EXIT_POLICY,
    EXIT_SANITIZE,
)
from ops.capture import (  # noqa: E402
    CaptureError,
    CapturePolicyError,
    MissingCapabilityError,
    capture_live_url,
)
from ops.contracts import SCHEMA_FILES, validate_document  # noqa: E402
from ops.doctor import collect_capabilities  # noqa: E402
from ops.hooks import VALID_EVENTS, run_hook  # noqa: E402
from ops.images import ImageIntegrityError, attach_derived_image, process_image_pipeline  # noqa: E402
from ops.policy import evaluate_action  # noqa: E402
from ops.prd import PrdError, import_prd, list_prds, read_prd_section  # noqa: E402
from ops.sanitize import scan_directory  # noqa: E402
from ops.state import (  # noqa: E402
    ContractValidationError,
    PolicyBlockedError,
    StateError,
    claim_next_operation,
    compute_coverage,
    get_active_scope,
    get_operation,
    init_workspace,
    next_id,
    record_operation_outcome,
    record_policy_block,
    recover_workspace,
    register_evidence,
    register_scope,
    upsert_operation,
)


def _read_json_file(path_str: str) -> tuple[Any | None, int]:
    file_path = Path(path_str)
    if not file_path.is_file():
        print(f"Error: file not found: {file_path}", file=sys.stderr)
        return None, EXIT_INVALID_ARGS
    try:
        return json.loads(file_path.read_text(encoding="utf-8")), EXIT_OK
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {file_path}: {exc}", file=sys.stderr)
        return None, EXIT_CONTRACT


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _handle_state_error(exc: StateError) -> int:
    if isinstance(exc, PolicyBlockedError):
        print(f"[POLICY_BLOCKED] {exc}", file=sys.stderr)
        return EXIT_POLICY
    if isinstance(exc, ContractValidationError):
        for err in exc.errors:
            print(f"[{err.code}] {err.path}: {err.message}", file=sys.stderr)
        return EXIT_CONTRACT
    print(f"[STATE_ERROR] {exc}", file=sys.stderr)
    return EXIT_CONTRACT


def _cmd_doctor(args: argparse.Namespace) -> int:
    skills_dir = Path(args.skills_dir) if args.skills_dir else None
    report = collect_capabilities(skills_dir=skills_dir)
    if args.json:
        _print_json(report)
    else:
        print(f"Python: {report['python_version']} ({report['os_platform']})")
        print(f"Core ready: {report['core_ready']}")
        print(f"Renderer ready: {report['layout_qa_renderer_ready']}")
        print(f"Vendored app-docs: {report['vendored_skills']['app-docs']['present']}")
    return EXIT_OK


def _cmd_validate(args: argparse.Namespace) -> int:
    data, code = _read_json_file(args.file)
    if code != EXIT_OK:
        return code

    errors = validate_document(args.kind, data)
    if errors:
        for err in errors:
            print(f"[{err.code}] {err.path}: {err.message}", file=sys.stderr)
        return EXIT_CONTRACT
    print(f"OK: {args.file} passed {args.kind} contract and semantic validation.")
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


def _cmd_init(args: argparse.Namespace) -> int:
    ws = Path(args.workspace)
    db_path = init_workspace(ws)
    _print_json({"workspace": str(ws.resolve()), "db_path": str(db_path.resolve())})
    return EXIT_OK


def _cmd_scope_register(args: argparse.Namespace) -> int:
    data, code = _read_json_file(args.file)
    if code != EXIT_OK:
        return code
    try:
        stored = register_scope(Path(args.workspace), data)
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(stored)
    return EXIT_OK


def _cmd_scope_show(args: argparse.Namespace) -> int:
    try:
        scope = get_active_scope(Path(args.workspace), scope_id=args.scope_id)
    except StateError as exc:
        return _handle_state_error(exc)
    if scope is None:
        print("Error: no active scope registered in workspace.", file=sys.stderr)
        return EXIT_CONTRACT
    _print_json(scope)
    return EXIT_OK


def _cmd_state_next_id(args: argparse.Namespace) -> int:
    try:
        identifier = next_id(Path(args.workspace), args.kind)
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json({"kind": args.kind, "id": identifier})
    return EXIT_OK


def _cmd_state_upsert_op(args: argparse.Namespace) -> int:
    data, code = _read_json_file(args.file)
    if code != EXIT_OK:
        return code
    try:
        op = upsert_operation(Path(args.workspace), data)
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(op)
    return EXIT_OK


def _cmd_state_register_evidence(args: argparse.Namespace) -> int:
    data, code = _read_json_file(args.file)
    if code != EXIT_OK:
        return code
    try:
        ev = register_evidence(Path(args.workspace), data)
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(ev)
    return EXIT_OK


def _cmd_state_claim(args: argparse.Namespace) -> int:
    try:
        claimed = claim_next_operation(
            Path(args.workspace),
            scope_id=args.scope_id,
            module_id=args.module_id,
        )
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json({"claimed": claimed})
    return EXIT_OK


def _cmd_state_record(args: argparse.Namespace) -> int:
    blocker_obj = None
    if args.blocker_json:
        blocker_obj, code = _read_json_file(args.blocker_json)
        if code != EXIT_OK:
            return code
    try:
        updated = record_operation_outcome(
            Path(args.workspace),
            args.operation_id,
            task_status=args.task_status,
            verification_level=args.verification_level,
            gaps=args.gap,
            blocker=blocker_obj,
            evidence_ids=args.evidence_id,
            na_reason=args.na_reason,
            section_id=args.section_id,
        )
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(updated)
    return EXIT_OK


def _cmd_state_recover(args: argparse.Namespace) -> int:
    try:
        report = recover_workspace(Path(args.workspace))
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(report)
    return EXIT_OK


def _cmd_state_summary(args: argparse.Namespace) -> int:
    try:
        coverage = compute_coverage(Path(args.workspace), scope_id=args.scope_id)
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(coverage)
    return EXIT_OK


def _cmd_policy_check(args: argparse.Namespace) -> int:
    ws = Path(args.workspace)
    try:
        scope = get_active_scope(ws, scope_id=args.scope_id)
    except StateError as exc:
        return _handle_state_error(exc)
    if scope is None:
        print("Error: no active scope registered in workspace.", file=sys.stderr)
        return EXIT_CONTRACT

    decision = evaluate_action(
        scope,
        action_category=args.action_category,
        requires_write=args.requires_write,
        action_known=not args.unknown_action,
        may_trigger_autosave=args.may_autosave,
    )
    if not decision.allowed and args.record_operation_id:
        try:
            record_policy_block(ws, args.record_operation_id, decision)
        except StateError as exc:
            return _handle_state_error(exc)

    _print_json(decision.to_dict())
    return decision.exit_code


def _parse_selectors(args: argparse.Namespace) -> tuple[list[dict[str, str]] | None, int]:
    if args.selectors_json:
        loaded, code = _read_json_file(args.selectors_json)
        if code != EXIT_OK:
            return None, code
        if not isinstance(loaded, list):
            print("Error: --selectors-json must contain a JSON array.", file=sys.stderr)
            return None, EXIT_INVALID_ARGS
        return loaded, EXIT_OK

    selectors: list[dict[str, str]] = []
    for pair in args.selector or []:
        if len(pair) != 2:
            print("Error: --selector requires SELECTOR LABEL.", file=sys.stderr)
            return None, EXIT_INVALID_ARGS
        selector, label = pair
        selectors.append({"selector": selector.strip(), "label": label.strip()})
    if not selectors:
        print("Error: provide at least one --selector or --selectors-json.", file=sys.stderr)
        return None, EXIT_INVALID_ARGS
    return selectors, EXIT_OK


def _cmd_capture_live(args: argparse.Namespace) -> int:
    ws = Path(args.workspace)
    selectors, code = _parse_selectors(args)
    if code != EXIT_OK or selectors is None:
        return code

    scope = None
    operation = None
    if (ws / "state.sqlite").is_file():
        try:
            scope = get_active_scope(ws)
            operation = get_operation(ws, args.operation_id)
        except StateError as exc:
            return _handle_state_error(exc)

    ev_id = args.evidence_id
    cap_id = args.capture_id
    if (ws / "state.sqlite").is_file():
        try:
            if not ev_id:
                ev_id = next_id(ws, "evidence")
            if not cap_id:
                cap_id = next_id(ws, "capture")
        except StateError as exc:
            return _handle_state_error(exc)
    if not ev_id or not cap_id:
        print("Error: --evidence-id and --capture-id are required when workspace is not initialized.", file=sys.stderr)
        return EXIT_INVALID_ARGS

    try:
        doc = capture_live_url(
            ws,
            url=args.url,
            output_raw_path=Path(args.output_raw),
            selectors=selectors,
            evidence_id=ev_id,
            capture_id=cap_id,
            session_id=args.session_id,
            page_id=args.page_id,
            operation_id=args.operation_id,
            evidence_type=args.evidence_type,
            supports_claim=args.supports_claim,
            viewport_width=args.viewport_width,
            viewport_height=args.viewport_height,
            device_scale_factor=args.device_scale_factor,
            profile_dir=Path(args.profile_dir) if args.profile_dir else None,
            click_selectors=args.click,
            scope=scope,
            operation=operation,
            action_category=args.action_category,
            requires_write=args.requires_write,
        )
    except CapturePolicyError as exc:
        print(f"[CAPTURE_POLICY_BLOCKED] {exc}", file=sys.stderr)
        return EXIT_POLICY
    except MissingCapabilityError as exc:
        print(f"[MISSING_CAPABILITY] {exc}", file=sys.stderr)
        return EXIT_CAPABILITY
    except CaptureError as exc:
        print(f"[CAPTURE_ERROR] {exc}", file=sys.stderr)
        return EXIT_INTEGRITY

    if args.register:
        try:
            register_evidence(ws, doc)
        except StateError as exc:
            return _handle_state_error(exc)

    if args.out_json:
        Path(args.out_json).write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print_json(doc)
    return EXIT_OK


def _cmd_image_annotate(args: argparse.Namespace) -> int:
    ws = Path(args.workspace)
    evidence_doc = None
    if args.from_evidence_json:
        evidence_doc, code = _read_json_file(args.from_evidence_json)
        if code != EXIT_OK:
            return code

    raw_path_str = args.raw_path
    if not raw_path_str:
        if evidence_doc and isinstance(evidence_doc, dict) and "raw_image" in evidence_doc:
            raw_path_str = str(ws / evidence_doc["raw_image"]["path"])
        else:
            print("Error: --raw-path is required unless --from-evidence-json is provided.", file=sys.stderr)
            return EXIT_INVALID_ARGS

    if args.annotations_json:
        annotations, code = _read_json_file(args.annotations_json)
        if code != EXIT_OK:
            return code
    elif evidence_doc is not None:
        annotations = [
            {"bbox": box["bbox"], "label": box["label"]}
            for box in evidence_doc.get("dom_boxes", [])
        ]
    else:
        print("Error: provide --annotations-json or --from-evidence-json.", file=sys.stderr)
        return EXIT_INVALID_ARGS

    redactions = None
    if args.redactions_json:
        redactions, code = _read_json_file(args.redactions_json)
        if code != EXIT_OK:
            return code

    crop = None
    if args.crop_json:
        crop, code = _read_json_file(args.crop_json)
        if code != EXIT_OK:
            return code

    try:
        derived = process_image_pipeline(
            ws,
            raw_path=Path(raw_path_str),
            output_path=Path(args.output_path),
            annotations=annotations,
            redactions=redactions,
            crop=crop,
            pad_px=args.pad_px,
            stroke_px=args.stroke_px,
        )
        if evidence_doc is not None and args.attach_evidence_json:
            updated = attach_derived_image(evidence_doc, derived)
            Path(args.attach_evidence_json).write_text(
                json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    except ImageIntegrityError as exc:
        print(f"[IMAGE_INTEGRITY_ERROR] {exc}", file=sys.stderr)
        return EXIT_INTEGRITY

    _print_json(derived)
    return EXIT_OK


def _cmd_prd_import(args: argparse.Namespace) -> int:
    try:
        record = import_prd(
            Path(args.workspace),
            module_id=args.module_id,
            title=args.title,
            source_file=Path(args.file),
            doc_version=args.version,
        )
    except PrdError as exc:
        print(f"[PRD_ERROR] {exc}", file=sys.stderr)
        return EXIT_CONTRACT
    _print_json(record)
    return EXIT_OK


def _cmd_prd_list(args: argparse.Namespace) -> int:
    try:
        items = list_prds(Path(args.workspace), module_id=args.module_id)
    except PrdError as exc:
        print(f"[PRD_ERROR] {exc}", file=sys.stderr)
        return EXIT_CONTRACT
    _print_json(items)
    return EXIT_OK


def _cmd_prd_read(args: argparse.Namespace) -> int:
    try:
        payload = read_prd_section(
            Path(args.workspace),
            prd_id=args.prd_id,
            section_index=args.section_index,
            query=args.query,
            max_chars=args.max_chars,
        )
    except PrdError as exc:
        print(f"[PRD_ERROR] {exc}", file=sys.stderr)
        return EXIT_CONTRACT
    _print_json(payload)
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

    p_init = sub.add_parser("init", help="Initialize an external workspace and SQLite state DB.")
    p_init.add_argument("workspace", help="External workspace directory.")
    p_init.set_defaults(func=_cmd_init)

    p_scope = sub.add_parser("scope", help="Register or inspect documentation scopes.")
    scope_sub = p_scope.add_subparsers(dest="scope_cmd", required=True)

    p_scope_reg = scope_sub.add_parser("register", help="Register a validated scope JSON document.")
    p_scope_reg.add_argument("--workspace", required=True)
    p_scope_reg.add_argument("file", help="Path to scope JSON file.")
    p_scope_reg.set_defaults(func=_cmd_scope_register)

    p_scope_show = scope_sub.add_parser("show", help="Show the active scope JSON.")
    p_scope_show.add_argument("--workspace", required=True)
    p_scope_show.add_argument("--scope-id", default=None)
    p_scope_show.set_defaults(func=_cmd_scope_show)

    p_state = sub.add_parser("state", help="Manage workspace operations, evidence, coverage, and recovery.")
    state_sub = p_state.add_subparsers(dest="state_cmd", required=True)

    p_st_id = state_sub.add_parser("next-id", help="Allocate a monotonic stable ID.")
    p_st_id.add_argument("--workspace", required=True)
    p_st_id.add_argument("--kind", required=True)
    p_st_id.set_defaults(func=_cmd_state_next_id)

    p_st_up = state_sub.add_parser("upsert-op", help="Upsert a validated operation JSON document.")
    p_st_up.add_argument("--workspace", required=True)
    p_st_up.add_argument("file", help="Path to operation JSON file.")
    p_st_up.set_defaults(func=_cmd_state_upsert_op)

    p_st_ev = state_sub.add_parser("register-evidence", help="Register a validated evidence JSON document.")
    p_st_ev.add_argument("--workspace", required=True)
    p_st_ev.add_argument("file", help="Path to evidence JSON file.")
    p_st_ev.set_defaults(func=_cmd_state_register_evidence)

    p_st_cl = state_sub.add_parser("claim", help="Claim the next pending operation.")
    p_st_cl.add_argument("--workspace", required=True)
    p_st_cl.add_argument("--scope-id", default=None)
    p_st_cl.add_argument("--module-id", default=None)
    p_st_cl.set_defaults(func=_cmd_state_claim)

    p_st_rec = state_sub.add_parser("record", help="Record outcome for an operation.")
    p_st_rec.add_argument("--workspace", required=True)
    p_st_rec.add_argument("--operation-id", required=True)
    p_st_rec.add_argument("--task-status", required=True)
    p_st_rec.add_argument("--verification-level", required=True)
    p_st_rec.add_argument("--gap", action="append", default=None)
    p_st_rec.add_argument("--evidence-id", action="append", default=None)
    p_st_rec.add_argument("--na-reason", default=None)
    p_st_rec.add_argument("--section-id", default=None)
    p_st_rec.add_argument("--blocker-json", default=None)
    p_st_rec.set_defaults(func=_cmd_state_record)

    p_st_rv = state_sub.add_parser("recover", help="Run 5-step workspace crash recovery.")
    p_st_rv.add_argument("--workspace", required=True)
    p_st_rv.set_defaults(func=_cmd_state_recover)

    p_st_sum = state_sub.add_parser("summary", help="Compute coverage metrics from SQLite.")
    p_st_sum.add_argument("--workspace", required=True)
    p_st_sum.add_argument("--scope-id", default=None)
    p_st_sum.set_defaults(func=_cmd_state_summary)

    p_pol = sub.add_parser("policy", help="Evaluate read-only vs controlled-write authorization.")
    pol_sub = p_pol.add_subparsers(dest="policy_cmd", required=True)

    p_pol_chk = pol_sub.add_parser("check", help="Evaluate an action against active scope policy.")
    p_pol_chk.add_argument("--workspace", required=True)
    p_pol_chk.add_argument("--action-category", required=True)
    p_pol_chk.add_argument("--requires-write", action="store_true")
    p_pol_chk.add_argument("--unknown-action", action="store_true")
    p_pol_chk.add_argument("--may-autosave", action="store_true")
    p_pol_chk.add_argument("--scope-id", default=None)
    p_pol_chk.add_argument("--record-operation-id", default=None)
    p_pol_chk.set_defaults(func=_cmd_policy_check)

    p_cap = sub.add_parser("capture", help="Capture same-session Playwright screenshots and DOM boxes.")
    cap_sub = p_cap.add_subparsers(dest="capture_cmd", required=True)

    p_cap_live = cap_sub.add_parser("live", help="Capture a live page via Playwright scale='css'.")
    p_cap_live.add_argument("--workspace", required=True)
    p_cap_live.add_argument("--url", required=True)
    p_cap_live.add_argument("--output-raw", required=True)
    p_cap_live.add_argument(
        "--selector",
        nargs=2,
        metavar=("SELECTOR", "LABEL"),
        action="append",
        default=None,
        help="CSS/Playwright selector and human label (two arguments).",
    )
    p_cap_live.add_argument("--selectors-json", default=None)
    p_cap_live.add_argument("--evidence-id", default=None)
    p_cap_live.add_argument("--capture-id", default=None)
    p_cap_live.add_argument("--session-id", default="cli-session")
    p_cap_live.add_argument("--page-id", required=True)
    p_cap_live.add_argument("--operation-id", required=True)
    p_cap_live.add_argument("--evidence-type", default="visible_ui")
    p_cap_live.add_argument("--supports-claim", default="Observed UI controls")
    p_cap_live.add_argument("--viewport-width", type=int, default=1280)
    p_cap_live.add_argument("--viewport-height", type=int, default=720)
    p_cap_live.add_argument("--device-scale-factor", type=float, default=1.0)
    p_cap_live.add_argument("--profile-dir", default=None)
    p_cap_live.add_argument("--click", action="append", default=None)
    p_cap_live.add_argument("--action-category", default="query")
    p_cap_live.add_argument("--requires-write", action="store_true")
    p_cap_live.add_argument("--register", action="store_true")
    p_cap_live.add_argument("--out-json", default=None)
    p_cap_live.set_defaults(func=_cmd_capture_live)

    p_img = sub.add_parser("image", help="Process field-level red-box annotations and optional redaction/crop.")
    img_sub = p_img.add_subparsers(dest="image_cmd", required=True)

    p_img_ann = img_sub.add_parser("annotate", help="Annotate a raw PNG with field-level red boxes.")
    p_img_ann.add_argument("--workspace", required=True)
    p_img_ann.add_argument("--raw-path", default=None)
    p_img_ann.add_argument("--output-path", required=True)
    p_img_ann.add_argument("--annotations-json", default=None)
    p_img_ann.add_argument("--from-evidence-json", default=None)
    p_img_ann.add_argument("--redactions-json", default=None)
    p_img_ann.add_argument("--crop-json", default=None)
    p_img_ann.add_argument("--pad-px", type=int, default=2)
    p_img_ann.add_argument("--stroke-px", type=int, default=3)
    p_img_ann.add_argument("--attach-evidence-json", default=None)
    p_img_ann.set_defaults(func=_cmd_image_annotate)

    p_prd = sub.add_parser("prd", help="Import, list, and boundedly read optional per-module PRDs.")
    prd_sub = p_prd.add_subparsers(dest="prd_cmd", required=True)

    p_prd_imp = prd_sub.add_parser("import", help="Import an optional module PRD (.md, .txt, or .docx).")
    p_prd_imp.add_argument("--workspace", required=True)
    p_prd_imp.add_argument("--module-id", required=True)
    p_prd_imp.add_argument("--title", required=True)
    p_prd_imp.add_argument("--file", required=True)
    p_prd_imp.add_argument("--version", default=None)
    p_prd_imp.set_defaults(func=_cmd_prd_import)

    p_prd_lst = prd_sub.add_parser("list", help="List imported PRD metadata and section headings.")
    p_prd_lst.add_argument("--workspace", required=True)
    p_prd_lst.add_argument("--module-id", default=None)
    p_prd_lst.set_defaults(func=_cmd_prd_list)

    p_prd_rd = prd_sub.add_parser("read", help="Read bounded sections from an imported PRD on demand.")
    p_prd_rd.add_argument("--workspace", required=True)
    p_prd_rd.add_argument("--prd-id", required=True)
    p_prd_rd.add_argument("--section-index", type=int, default=None)
    p_prd_rd.add_argument("--query", default=None)
    p_prd_rd.add_argument("--max-chars", type=int, default=4000)
    p_prd_rd.set_defaults(func=_cmd_prd_read)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
