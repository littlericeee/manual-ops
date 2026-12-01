#!/usr/bin/env python3
"""Unified CLI entrypoint for manual-ops."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core import (
    EXIT_CAPABILITY,
    EXIT_CONTRACT,
    EXIT_INTEGRITY,
    EXIT_INVALID_ARGS,
    EXIT_OK,
    EXIT_POLICY,
    EXIT_SANITIZE,
)
from manual_ops_core.hooks import VALID_EVENTS, run_hook

SCHEMA_KINDS = ("scope", "operation", "evidence", "qa", "release", "prd", "template-profile")
TEMPLATE_PRESETS = ("modern-saas", "enterprise-sop", "quickstart-guide", "compliance-audit")
TEMPLATE_LOCALES = ("zh-CN", "en-US")


def _read_json_file(path_str: str) -> tuple[Any, int]:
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


def _handle_state_error(exc: Exception) -> int:
    from manual_ops_core.state import ContractValidationError, PolicyBlockedError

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
    from manual_ops_core.doctor import collect_capabilities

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
    from manual_ops_core.contracts import validate_document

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
    from manual_ops_core.sanitize import scan_directory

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
    payload = {"tool_name": "Write"} if args.event in {"post-tool-use", "post-write"} else {}
    output = run_hook(args.event, workspace=workspace, payload=payload)
    if output:
        print(output)
    return EXIT_OK


def _cmd_init(args: argparse.Namespace) -> int:
    from manual_ops_core.state import init_workspace

    ws = Path(args.workspace)
    db_path = init_workspace(ws)
    _print_json({"workspace": str(ws.resolve()), "db_path": str(db_path.resolve())})
    return EXIT_OK


def _cmd_scope_register(args: argparse.Namespace) -> int:
    from manual_ops_core.state import StateError, register_scope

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
    from manual_ops_core.state import StateError, get_active_scope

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
    from manual_ops_core.state import StateError, next_id

    try:
        identifier = next_id(Path(args.workspace), args.kind)
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json({"kind": args.kind, "id": identifier})
    return EXIT_OK


def _cmd_state_upsert_op(args: argparse.Namespace) -> int:
    from manual_ops_core.state import StateError, upsert_operation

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
    from manual_ops_core.state import StateError, register_evidence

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
    from manual_ops_core.state import StateError, claim_next_operation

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
    from manual_ops_core.state import StateError, record_operation_outcome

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
    from manual_ops_core.state import StateError, recover_workspace

    try:
        report = recover_workspace(Path(args.workspace))
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(report)
    return EXIT_OK


def _cmd_state_summary(args: argparse.Namespace) -> int:
    from manual_ops_core.state import StateError, compute_coverage

    try:
        coverage = compute_coverage(Path(args.workspace), scope_id=args.scope_id)
    except StateError as exc:
        return _handle_state_error(exc)
    _print_json(coverage)
    return EXIT_OK


def _cmd_policy_check(args: argparse.Namespace) -> int:
    from manual_ops_core.policy import evaluate_action
    from manual_ops_core.state import StateError, get_active_scope, record_policy_block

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
    from manual_ops_core.capture import CaptureError, CapturePolicyError, MissingCapabilityError, capture_live_url
    from manual_ops_core.state import (
        StateError,
        get_active_scope,
        get_operation,
        list_evidences,
        next_id,
        register_evidence,
    )

    ws = Path(args.workspace)
    selectors, code = _parse_selectors(args)
    if code != EXIT_OK or selectors is None:
        return code

    if args.out_json:
        output_json = Path(args.out_json)
        if output_json.is_dir() or output_json.resolve() == Path(args.output_raw).resolve():
            print("Error: evidence JSON requires a separate file destination.", file=sys.stderr)
            return EXIT_INVALID_ARGS
        try:
            output_json.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"Error: cannot prepare evidence JSON directory: {exc}", file=sys.stderr)
            return EXIT_INVALID_ARGS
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
            if args.register and ev_id and any(ev["evidence_id"] == ev_id for ev in list_evidences(ws)):
                print(f"Error: evidence {ev_id} is already registered.", file=sys.stderr)
                return EXIT_CONTRACT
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
            headless=not args.headed,
            channel=args.channel,
            click_selectors=args.click,
            allow_readonly_post_patterns=args.allow_readonly_post_patterns,
            scroll_to_selector=args.scroll_to,
            full_page=args.full_page,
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
        return exc.exit_code

    try:
        if args.register:
            register_evidence(ws, doc)
        _write_optional_json(args.out_json, doc)
    except (StateError, OSError) as exc:
        if args.click:
            print("A click may already have triggered the operation. Verify its state before retrying.", file=sys.stderr)
        if isinstance(exc, StateError):
            return _handle_state_error(exc)
        print(f"Error: cannot write evidence JSON: {exc}", file=sys.stderr)
        return EXIT_INTEGRITY
    _print_json(doc)
    return EXIT_OK


def _cmd_capture_login(args: argparse.Namespace) -> int:
    from manual_ops_core.capture import CaptureError, MissingCapabilityError, open_manual_login_session

    try:
        result = open_manual_login_session(
            Path(args.profile_dir),
            url=args.url,
            channel=args.channel,
            viewport_width=args.viewport_width,
            viewport_height=args.viewport_height,
        )
    except MissingCapabilityError as exc:
        print(f"[MISSING_CAPABILITY] {exc}", file=sys.stderr)
        return EXIT_CAPABILITY
    except CaptureError as exc:
        print(f"[CAPTURE_ERROR] {exc}", file=sys.stderr)
        return EXIT_INTEGRITY
    _print_json(result)
    return EXIT_OK


def _cmd_image_annotate(args: argparse.Namespace) -> int:
    from manual_ops_core.images import ImageIntegrityError, attach_derived_image, process_image_pipeline
    from manual_ops_core.state import StateError, register_evidence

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

    if args.attach_evidence_json:
        if evidence_doc is None:
            print("Error: --attach-evidence-json requires --from-evidence-json.", file=sys.stderr)
            return EXIT_INVALID_ARGS
        if Path(args.attach_evidence_json).resolve() in {Path(raw_path_str).resolve(), Path(args.output_path).resolve()}:
            print("Error: attached evidence JSON must have a separate path from either image.", file=sys.stderr)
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
            if (ws / "state.sqlite").is_file():
                register_evidence(ws, updated, existing_only=True)
            _write_optional_json(args.attach_evidence_json, updated)
    except StateError as exc:
        return _handle_state_error(exc)
    except ImageIntegrityError as exc:
        print(f"[IMAGE_INTEGRITY_ERROR] {exc}", file=sys.stderr)
        return EXIT_INTEGRITY

    _print_json(derived)
    return EXIT_OK


def _cmd_prd_import(args: argparse.Namespace) -> int:
    from manual_ops_core.prd import PrdError, import_prd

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
    from manual_ops_core.prd import PrdError, list_prds

    try:
        items = list_prds(Path(args.workspace), module_id=args.module_id)
    except PrdError as exc:
        print(f"[PRD_ERROR] {exc}", file=sys.stderr)
        return EXIT_CONTRACT
    _print_json(items)
    return EXIT_OK


def _cmd_prd_read(args: argparse.Namespace) -> int:
    from manual_ops_core.prd import PrdError, read_prd_section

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


def _read_json_array(path_str: str | None, option: str) -> tuple[list[Any] | None, int]:
    if path_str is None:
        return [], EXIT_OK
    payload, code = _read_json_file(path_str)
    if code != EXIT_OK:
        return None, code
    if not isinstance(payload, list):
        print(f"Error: {option} must contain a JSON array.", file=sys.stderr)
        return None, EXIT_CONTRACT
    return payload, EXIT_OK


def _handle_document_error(exc: Exception) -> int:
    from manual_ops_core.document import UnsupportedMarkdownError

    label = "UNSUPPORTED_MARKDOWN" if isinstance(exc, UnsupportedMarkdownError) else "DOCUMENT_BUILD_ERROR"
    print(f"[{label}] {exc}", file=sys.stderr)
    return EXIT_CONTRACT if isinstance(exc, UnsupportedMarkdownError) else EXIT_INTEGRITY


def _handle_release_error(exc: Exception) -> int:
    from manual_ops_core.release import ReleaseContractError, RendererUnavailableError

    if isinstance(exc, RendererUnavailableError):
        label, code = "RENDERER_UNAVAILABLE", EXIT_CAPABILITY
    elif isinstance(exc, ReleaseContractError):
        label, code = "RELEASE_CONTRACT_ERROR", EXIT_CONTRACT
    else:
        label, code = "RELEASE_ERROR", EXIT_INTEGRITY
    print(f"[{label}] {exc}", file=sys.stderr)
    return code


def _cmd_doc_build(args: argparse.Namespace) -> int:
    from manual_ops_core.document import DocumentBuildError, build_section_docx

    evidences, code = _read_json_array(args.evidences_json, "--evidences-json")
    if code != EXIT_OK:
        return code
    ws = Path(args.workspace)
    if not args.evidences_json:
        from manual_ops_core.state import StateError, list_evidences
        try:
            evidences = list_evidences(ws) if (ws / "state.sqlite").is_file() else None
        except StateError as exc:
            return _handle_state_error(exc)
    gaps, code = _read_json_array(args.gaps_json, "--gaps-json")
    if code != EXIT_OK:
        return code
    template_profile = None
    if args.template_profile:
        template_profile, code = _read_json_file(args.template_profile)
        if code != EXIT_OK:
            return code
    try:
        result = build_section_docx(
            Path(args.workspace),
            section_title=args.section_title,
            markdown_files=[Path(path) for path in args.md],
            output_docx_path=Path(args.output_docx),
            evidences=evidences,
            explicit_gaps=gaps,
            include_gaps_appendix=args.include_gaps_appendix,
            template_docx_path=Path(args.template_docx) if args.template_docx else None,
            template_profile=template_profile,
            template_preset=args.template_preset,
            locale=args.locale,
            strict_structure=args.strict_structure,
            doc_version=args.doc_version,
            role_alias=args.role_alias,
        )
    except DocumentBuildError as exc:
        return _handle_document_error(exc)
    _write_optional_json(args.out_json, result)
    _print_json(result)
    return EXIT_OK


def _handle_template_error(exc: Exception) -> int:
    print(f"[TEMPLATE_ERROR] {exc}", file=sys.stderr)
    return EXIT_CONTRACT


def _write_optional_json(path_str: str | None, payload: Any) -> None:
    if path_str:
        path = Path(path_str)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


def _cmd_template_list(args: argparse.Namespace) -> int:
    from manual_ops_core.templates import list_builtin_presets

    _print_json(list_builtin_presets())
    return EXIT_OK


def _cmd_template_show(args: argparse.Namespace) -> int:
    from manual_ops_core.templates import TemplateError, get_builtin_profile

    try:
        profile = get_builtin_profile(args.preset, locale=args.locale)
    except TemplateError as exc:
        return _handle_template_error(exc)
    _print_json(profile)
    return EXIT_OK


def _cmd_template_extract(args: argparse.Namespace) -> int:
    from manual_ops_core.templates import TemplateError, extract_reference_profile

    try:
        profile = extract_reference_profile(
            Path(args.workspace),
            reference_docx=Path(args.reference),
            locale=args.locale,
            profile_id=args.profile_id,
        )
    except TemplateError as exc:
        return _handle_template_error(exc)
    _write_optional_json(args.out_json, profile)
    _print_json(profile)
    return EXIT_OK


def _cmd_template_inspect(args: argparse.Namespace) -> int:
    from manual_ops_core.templates import TemplateError, inspect_custom_template

    try:
        profile = inspect_custom_template(
            Path(args.workspace),
            template_docx=Path(args.template),
            locale=args.locale,
            profile_id=args.profile_id,
        )
    except TemplateError as exc:
        return _handle_template_error(exc)
    _write_optional_json(args.out_json, profile)
    _print_json(profile)
    return EXIT_OK


def _cmd_qa_render(args: argparse.Namespace) -> int:
    from manual_ops_core.release import ReleaseError, render_docx_pages

    try:
        result = render_docx_pages(Path(args.docx), Path(args.output_dir))
    except ReleaseError as exc:
        return _handle_release_error(exc)
    _print_json(result)
    return EXIT_OK


def _cmd_qa_record(args: argparse.Namespace) -> int:
    from manual_ops_core.release import ReleaseError, record_layout_qa
    from manual_ops_core.state import StateError, next_id

    ws = Path(args.workspace)
    pages, code = _read_json_array(args.pages_json, "--pages-json")
    if code != EXIT_OK:
        return code
    qa_id = args.qa_id
    if not qa_id and (ws / "state.sqlite").is_file():
        try:
            qa_id = next_id(ws, "qa")
        except StateError as exc:
            return _handle_state_error(exc)
    if not qa_id:
        print("Error: --qa-id is required when workspace is not initialized.", file=sys.stderr)
        return EXIT_INVALID_ARGS
    try:
        result = record_layout_qa(
            ws,
            qa_id=qa_id,
            release_id=args.release_id,
            artifact_path=Path(args.artifact),
            renderer_engine=args.engine,
            renderer_version=args.version,
            os_platform=args.os_platform,
            fonts_note=args.fonts_note,
            pages=pages or [],
            verdict=args.verdict,
        )
    except ReleaseError as exc:
        return _handle_release_error(exc)
    _print_json(result)
    return EXIT_OK


def _cmd_release_stage(args: argparse.Namespace) -> int:
    from manual_ops_core.release import ReleaseError, stage_candidate_release
    from manual_ops_core.state import StateError, compute_coverage, get_active_scope

    ws = Path(args.workspace)
    for fmt, _path in args.artifact:
        if fmt not in {"md", "docx", "pdf"}:
            print("Error: artifact FORMAT must be one of: md, docx, pdf.", file=sys.stderr)
            return EXIT_INVALID_ARGS

    if args.scope_json:
        scope, code = _read_json_file(args.scope_json)
        if code != EXIT_OK:
            return code
    elif (ws / "state.sqlite").is_file():
        try:
            scope = get_active_scope(ws, scope_id=args.scope_id)
        except StateError as exc:
            return _handle_state_error(exc)
        if scope is None:
            print("Error: no active scope registered in workspace.", file=sys.stderr)
            return EXIT_CONTRACT
    else:
        print("Error: --scope-json is required when workspace is not initialized.", file=sys.stderr)
        return EXIT_INVALID_ARGS

    if args.coverage_json:
        coverage, code = _read_json_file(args.coverage_json)
        if code != EXIT_OK:
            return code
    elif (ws / "state.sqlite").is_file():
        try:
            coverage = compute_coverage(ws, scope_id=args.scope_id or scope["scope_id"])
        except StateError as exc:
            return _handle_state_error(exc)
    else:
        print("Error: --coverage-json is required when workspace is not initialized.", file=sys.stderr)
        return EXIT_INVALID_ARGS

    gaps, code = _read_json_array(args.gaps_json, "--gaps-json")
    if code != EXIT_OK:
        return code
    sources_payload, code = _read_json_file(args.sources_json)
    if code != EXIT_OK:
        return code
    if isinstance(sources_payload, dict):
        sources = sources_payload.get("sources")
    else:
        sources = sources_payload
    if not isinstance(sources, list):
        print("Error: --sources-json must contain a sources array or an object with a sources field.", file=sys.stderr)
        return EXIT_CONTRACT

    try:
        result = stage_candidate_release(
            ws,
            release_id=args.release_id,
            scope=scope,
            coverage_summary=coverage,
            explicit_gaps=gaps or [],
            sources=sources,
            artifact_files=[(fmt, Path(path)) for fmt, path in args.artifact],
            allow_with_gaps=args.allow_with_gaps,
        )
    except ReleaseError as exc:
        return _handle_release_error(exc)
    _print_json(result)
    return EXIT_OK


def _cmd_release_promote(args: argparse.Namespace) -> int:
    from manual_ops_core.release import ReleaseError, promote_release

    try:
        result = promote_release(Path(args.workspace), release_id=args.release_id)
    except ReleaseError as exc:
        return _handle_release_error(exc)
    _print_json(result)
    return EXIT_OK


def _cmd_release_recover(args: argparse.Namespace) -> int:
    from manual_ops_core.release import ReleaseError, recover_release_state

    try:
        result = recover_release_state(Path(args.workspace))
    except ReleaseError as exc:
        return _handle_release_error(exc)
    _print_json(result)
    return EXIT_OK


def _cmd_release_export(args: argparse.Namespace) -> int:
    from manual_ops_core.release import ReleaseError, export_public_bundle

    try:
        result = export_public_bundle(
            Path(args.workspace),
            release_id=args.release_id,
            export_dir=Path(args.export_dir),
        )
    except ReleaseError as exc:
        return _handle_release_error(exc)
    _print_json(result)
    return EXIT_OK


_HOOK_EVENTS = {
    "SessionStart": ("session-start", None),
    "UserPromptSubmit": ("user-prompt", None),
    "PreToolUse": ("pre-tool-use", "Bash"),
    "PostToolUse": ("post-tool-use", "Write|Edit|MultiEdit|apply_patch|Bash"),
    "PreCompact": ("pre-compact", None),
    "Stop": ("stop", None),
    "SessionEnd": ("session-end", None),
}


def _absolute_executable(value: str) -> Path:
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        return candidate.resolve()
    located = shutil.which(value)
    if located is None:
        raise ValueError(f"Python interpreter not found: {value}")
    return Path(located).resolve()


def _installed_hook_entry(python: Path, event: str) -> dict[str, Any]:
    entrypoint = (SCRIPTS_DIR / "hook_entry.py").resolve()
    if not entrypoint.is_file():
        spec = importlib.util.find_spec("hook_entry")
        origin = Path(spec.origin).resolve() if spec is not None and spec.origin else None
        if origin is None or not origin.is_file():
            raise FileNotFoundError("Installed hook entrypoint hook_entry.py could not be located")
        entrypoint = origin
    command = (
        f"{json.dumps(str(python), ensure_ascii=False)} "
        f"{json.dumps(str(entrypoint), ensure_ascii=False)} {event}"
    )
    return {"type": "command", "command": command, "timeout": 30}


def _manual_ops_hook_group(python: Path, event: str, matcher: str | None) -> dict[str, Any]:
    group: dict[str, Any] = {"hooks": [_installed_hook_entry(python, event)]}
    if matcher is not None:
        group["matcher"] = matcher
    return group


def _is_installed_hook(item: Any, python: Path, entrypoint: str, event: str) -> bool:
    if not isinstance(item, dict) or item.get("type") != "command" or not isinstance(item.get("command"), str):
        return False
    try:
        args = shlex.split(item["command"])
    except ValueError:
        return False
    if len(args) != 3 or args[1] not in {entrypoint, "${MANUAL_OPS_HOME}/scripts/hook_entry.py"} or args[2] != event:
        return False
    return args[0] == str(python) or bool(re.fullmatch(r"(pythonw?|pypy)[\d.]*(?:\.exe)?", Path(args[0]).name, re.IGNORECASE))


def _merge_hook_config(existing: Any, python: Path) -> dict[str, Any]:
    config = dict(existing) if isinstance(existing, dict) else {}
    existing_hooks = config.get("hooks")
    hooks = dict(existing_hooks) if isinstance(existing_hooks, dict) else {}
    for host_event, (event, matcher) in _HOOK_EVENTS.items():
        current = hooks.get(host_event)
        groups = list(current) if isinstance(current, list) else []
        ours = _manual_ops_hook_group(python, event, matcher)
        entrypoint = shlex.split(ours["hooks"][0]["command"])[1]
        retained = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                retained.append(group)
                continue
            entries = [item for item in group["hooks"] if not _is_installed_hook(item, python, entrypoint, event)]
            if entries or not group["hooks"]:
                retained.append({**group, "hooks": entries})
        hooks[host_event] = [*retained, ours]
    config["hooks"] = hooks
    return config


def _hook_config_target(host: str, scope: str, project_dir: str | None) -> Path:
    filename = "hooks.json" if host == "codex" else "settings.json"
    if scope == "user":
        home = Path(os.environ.get("MANUAL_OPS_HOOKS_HOME", str(Path.home()))).expanduser()
        return home / f".{host}" / filename
    project = Path(project_dir).expanduser() if project_dir else Path.cwd()
    return project.resolve() / f".{host}" / filename


def _cmd_install_hooks(args: argparse.Namespace) -> int:
    try:
        python = _absolute_executable(args.python)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_INVALID_ARGS
    target = _hook_config_target(args.host, args.scope, args.project_dir)
    existing: Any = {}
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Error: cannot read existing hook config {target}: {exc}", file=sys.stderr)
            return EXIT_CONTRACT
    try:
        merged = _merge_hook_config(existing, python)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_INTEGRITY
    rendered = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
    if args.dry_run:
        print(rendered, end="")
        return EXIT_OK

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        shutil.copy2(target, target.with_name(target.name + ".bak"))
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.", delete=False
        ) as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
            temporary = Path(handle.name)
        os.replace(temporary, target)
    except OSError as exc:
        if temporary is not None and temporary.is_file():
            temporary.unlink()
        print(f"Error: cannot write hook config {target}: {exc}", file=sys.stderr)
        return EXIT_INTEGRITY
    print(f"Installed manual-ops hooks: {target}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manual_ops.py",
        description="Deterministic CLI for manual-ops.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check runtime modules, optional renderers, and vendored skills.")
    p_doc.add_argument("--json", action="store_true", help="Output capability report as JSON.")
    p_doc.add_argument("--skills-dir", default=None, help="Override vendored skills directory.")
    p_doc.set_defaults(func=_cmd_doctor)

    p_val = sub.add_parser("validate", help="Validate a JSON document against contract schemas and invariants.")
    p_val.add_argument("--kind", required=True, choices=SCHEMA_KINDS)
    p_val.add_argument("file", help="Path to JSON file.")
    p_val.set_defaults(func=_cmd_validate)

    p_san = sub.add_parser("sanitize-check", help="Scan a directory for leaks, private IPs, and sensitive files.")
    p_san.add_argument("target_dir", help="Directory to scan.")
    p_san.add_argument("--blocklist-file", default=None, help="Optional blocklist file (one term per line).")
    p_san.set_defaults(func=_cmd_sanitize_check)

    p_hook = sub.add_parser("hook", help="Run a lightweight lifecycle hook event.")
    p_hook.add_argument("event", choices=[*VALID_EVENTS, "post-write"])
    p_hook.add_argument("--workspace", default=None, help="Optional external workspace directory.")
    p_hook.set_defaults(func=_cmd_hook)

    p_install = sub.add_parser("install-hooks", help="Install lifecycle hooks for Codex or Claude Code.")
    p_install.add_argument("--host", required=True, choices=("codex", "claude"))
    p_install.add_argument("--scope", choices=("user", "project"), default="project")
    p_install.add_argument("--project-dir", default=None)
    p_install.add_argument("--dry-run", action="store_true")
    p_install.add_argument("--python", default=sys.executable)
    p_install.set_defaults(func=_cmd_install_hooks)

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
    p_cap_live.add_argument("--headed", action="store_true")
    p_cap_live.add_argument("--channel", default=None)
    p_cap_live.add_argument("--click", action="append", default=None)
    p_cap_live.add_argument(
        "--allow-readonly-post-pattern", action="append", dest="allow_readonly_post_patterns", metavar="REGEX",
        help="Allow POST to URLs matching this regex. Use only for known read-only endpoints. Repeatable.",
    )
    p_cap_live.add_argument("--scroll-to", default=None)
    p_cap_live.add_argument("--full-page", action="store_true")
    p_cap_live.add_argument("--action-category", default="query")
    p_cap_live.add_argument("--requires-write", action="store_true")
    p_cap_live.add_argument("--register", action="store_true")
    p_cap_live.add_argument("--out-json", default=None)
    p_cap_live.set_defaults(func=_cmd_capture_live)

    p_cap_login = cap_sub.add_parser("login", help="Open a visible browser for manual login.")
    p_cap_login.add_argument("--profile-dir", required=True)
    p_cap_login.add_argument("--url", required=True)
    p_cap_login.add_argument("--channel", default=None)
    p_cap_login.add_argument("--viewport-width", type=int, default=1280)
    p_cap_login.add_argument("--viewport-height", type=int, default=720)
    p_cap_login.set_defaults(func=_cmd_capture_login)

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

    p_template = sub.add_parser("template", help="List, inspect, or extract DOCX template profiles.")
    template_sub = p_template.add_subparsers(dest="template_cmd", required=True)

    p_template_list = template_sub.add_parser("list", help="List built-in template presets.")
    p_template_list.set_defaults(func=_cmd_template_list)

    p_template_show = template_sub.add_parser("show", help="Show a built-in template profile.")
    p_template_show.add_argument("--preset", required=True, choices=TEMPLATE_PRESETS)
    p_template_show.add_argument("--locale", choices=TEMPLATE_LOCALES, default="zh-CN")
    p_template_show.set_defaults(func=_cmd_template_show)

    p_template_extract = template_sub.add_parser(
        "extract", help="Extract a profile from a reference manual DOCX.",
    )
    p_template_extract.add_argument("--workspace", required=True)
    p_template_extract.add_argument("--reference", required=True)
    p_template_extract.add_argument("--locale", choices=TEMPLATE_LOCALES, default=None)
    p_template_extract.add_argument("--profile-id", default=None)
    p_template_extract.add_argument("--out-json", default=None)
    p_template_extract.set_defaults(func=_cmd_template_extract)

    p_template_inspect = template_sub.add_parser(
        "inspect", help="Inspect a custom DOCX template and create its profile.",
    )
    p_template_inspect.add_argument("--workspace", required=True)
    p_template_inspect.add_argument("--template", required=True)
    p_template_inspect.add_argument("--locale", choices=TEMPLATE_LOCALES, default="zh-CN")
    p_template_inspect.add_argument("--profile-id", default=None)
    p_template_inspect.add_argument("--out-json", default=None)
    p_template_inspect.set_defaults(func=_cmd_template_inspect)

    p_document = sub.add_parser("doc", help="Build native editable DOCX section candidates.")
    document_sub = p_document.add_subparsers(dest="doc_cmd", required=True)

    p_doc_build = document_sub.add_parser("build", help="Build a DOCX from constrained Markdown sources.")
    p_doc_build.add_argument("--workspace", required=True)
    p_doc_build.add_argument("--section-title", required=True)
    p_doc_build.add_argument("--md", action="append", required=True)
    p_doc_build.add_argument("--output-docx", required=True)
    p_doc_build.add_argument("--evidences-json", default=None)
    p_doc_build.add_argument("--gaps-json", default=None)
    p_doc_build.add_argument("--include-gaps-appendix", action="store_true", default=None)
    p_doc_build.add_argument("--template-docx", default=None)
    p_doc_build.add_argument("--template-preset", choices=TEMPLATE_PRESETS, default=None)
    p_doc_build.add_argument("--template-profile", default=None)
    p_doc_build.add_argument("--locale", choices=TEMPLATE_LOCALES, default="zh-CN")
    p_doc_build.add_argument("--strict-structure", action="store_true")
    p_doc_build.add_argument("--doc-version", default="v1.0")
    p_doc_build.add_argument("--role-alias", default=None)
    p_doc_build.add_argument("--out-json", default=None)
    p_doc_build.set_defaults(func=_cmd_doc_build)

    p_qa = sub.add_parser("qa", help="Render DOCX pages and record layout QA verdicts.")
    qa_sub = p_qa.add_subparsers(dest="qa_cmd", required=True)

    p_qa_render = qa_sub.add_parser("render", help="Render DOCX pages with optional system renderers.")
    p_qa_render.add_argument("--docx", required=True)
    p_qa_render.add_argument("--output-dir", required=True)
    p_qa_render.set_defaults(func=_cmd_qa_render)

    p_qa_record = qa_sub.add_parser("record", help="Record a layout QA verdict for a candidate release.")
    p_qa_record.add_argument("--workspace", required=True)
    p_qa_record.add_argument("--qa-id", default=None)
    p_qa_record.add_argument("--release-id", required=True)
    p_qa_record.add_argument("--artifact", required=True)
    p_qa_record.add_argument("--engine", required=True)
    p_qa_record.add_argument("--version", default=None)
    p_qa_record.add_argument("--os-platform", default=platform.platform())
    p_qa_record.add_argument("--fonts-note", default=None)
    p_qa_record.add_argument("--pages-json", default=None)
    p_qa_record.add_argument("--verdict", required=True, choices=("passed", "failed", "pending_render"))
    p_qa_record.set_defaults(func=_cmd_qa_record)

    p_release = sub.add_parser("release", help="Stage, promote, recover, and export immutable releases.")
    release_sub = p_release.add_subparsers(dest="release_cmd", required=True)

    p_rel_stage = release_sub.add_parser("stage", help="Stage an immutable candidate release.")
    p_rel_stage.add_argument("--workspace", required=True)
    p_rel_stage.add_argument("--release-id", required=True)
    p_rel_stage.add_argument("--scope-id", default=None)
    p_rel_stage.add_argument("--scope-json", default=None)
    p_rel_stage.add_argument("--coverage-json", default=None)
    p_rel_stage.add_argument("--gaps-json", default=None)
    p_rel_stage.add_argument("--sources-json", required=True)
    p_rel_stage.add_argument(
        "--artifact",
        nargs=2,
        metavar=("FORMAT", "PATH"),
        action="append",
        required=True,
    )
    p_rel_stage.add_argument("--allow-with-gaps", action="store_true")
    p_rel_stage.set_defaults(func=_cmd_release_stage)

    p_rel_promote = release_sub.add_parser("promote", help="Promote a QA-passed candidate atomically.")
    p_rel_promote.add_argument("--workspace", required=True)
    p_rel_promote.add_argument("--release-id", required=True)
    p_rel_promote.set_defaults(func=_cmd_release_promote)

    p_rel_recover = release_sub.add_parser("recover", help="Reconcile release state from current.json.")
    p_rel_recover.add_argument("--workspace", required=True)
    p_rel_recover.set_defaults(func=_cmd_release_recover)

    p_rel_export = release_sub.add_parser("export", help="Export a sanitized public release bundle.")
    p_rel_export.add_argument("--workspace", required=True)
    p_rel_export.add_argument("--release-id", required=True)
    p_rel_export.add_argument("--export-dir", required=True)
    p_rel_export.set_defaults(func=_cmd_release_export)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
