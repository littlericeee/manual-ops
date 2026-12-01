"""Contract schema loading, semantic invariant checks, and Markdown claim parsing."""

from __future__ import annotations

import json
import re
import site
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from jsonschema import Draft202012Validator

try:
    from referencing import Registry, Resource  # type: ignore[import-not-found]
    HAS_REFERENCING = True
except ImportError:  # pragma: no cover - fallback for jsonschema < 4.18
    from jsonschema import RefResolver  # type: ignore[attr-defined]
    HAS_REFERENCING = False


REPO_ROOT = Path(__file__).resolve().parents[2]


def resolve_default_contracts_dir() -> Path:
    """Locate contract assets in a source checkout or installed wheel."""
    candidates = (
        REPO_ROOT / "contracts",
        Path(sys.prefix) / "share" / "manual-ops" / "contracts",
        Path(site.getuserbase()) / "share" / "manual-ops" / "contracts",
    )
    for candidate in candidates:
        if (candidate / "scope.schema.json").is_file():
            return candidate
    searched = ", ".join(str(candidate) for candidate in candidates)
    raise FileNotFoundError(f"Manual-ops contract assets not found; searched: {searched}")

SCHEMA_FILES: dict[str, str] = {
    "scope": "scope.schema.json",
    "operation": "operation.schema.json",
    "evidence": "evidence.schema.json",
    "prd": "prd.schema.json",
    "qa": "qa.schema.json",
    "release": "release.schema.json",
    "template-profile": "template-profile.schema.json",
}

WRITE_ACTIONS = frozenset({"create", "update", "delete", "import_export", "approval"})
MAX_ANNOTATIONS_PER_IMAGE = 2
MAX_SINGLE_ANNOTATION_RATIO = 0.60
MAX_TOTAL_ANNOTATION_RATIO = 0.70

_CLAIM_COMMENT_RE = re.compile(r"<!--\s*claim:[^>]*-->")
_CLAIM_STRICT_RE = re.compile(
    r"^<!--\s*claim:(?P<claim_id>CLM-[0-9]{6,})\s+"
    r"evidence:(?P<evidence>[A-Za-z0-9_,-]+)\s+"
    r"type:(?P<claim_type>[a-z_]+)\s*-->$"
)
_EVIDENCE_ID_RE = re.compile(r"^EV-[0-9]{6,}$")
_VALID_CLAIM_TYPES = frozenset({"ui_observed", "outcome_verified", "external_doc"})


@dataclass(frozen=True)
class ValidationErrorItem:
    """Structured contract or semantic validation finding."""

    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _format_json_path(parts: Any) -> str:
    tokens = [str(p) for p in parts]
    return "/" + "/".join(tokens) if tokens else "/"


def _load_all_schemas(contracts_dir: Path) -> dict[str, dict[str, Any]]:
    schemas: dict[str, dict[str, Any]] = {}
    for path in sorted(contracts_dir.glob("*.schema.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        schemas[path.name] = data
    return schemas


def load_registry(contracts_dir: Path | None = None) -> tuple[dict[str, dict[str, Any]], Any]:
    """Load local JSON Schemas without making network requests."""
    cdir = contracts_dir or resolve_default_contracts_dir()
    schemas_by_file = _load_all_schemas(cdir)
    if HAS_REFERENCING:
        registry = Registry()
        for fname, schema in schemas_by_file.items():
            resource = Resource.from_contents(schema)
            schema_id = schema.get("$id")
            if schema_id:
                registry = registry.with_resource(schema_id, resource)
            registry = registry.with_resource(fname, resource)
        return schemas_by_file, registry

    store: dict[str, dict[str, Any]] = {}
    for fname, schema in schemas_by_file.items():
        schema_id = schema.get("$id")
        if schema_id:
            store[schema_id] = schema
        store[fname] = schema
    return schemas_by_file, store


def _build_validator(kind: str, contracts_dir: Path | None = None) -> Draft202012Validator:
    if kind not in SCHEMA_FILES:
        raise ValueError(f"Unsupported contract kind: {kind!r}")
    schemas_by_file, backing = load_registry(contracts_dir)
    fname = SCHEMA_FILES[kind]
    if fname not in schemas_by_file:
        raise FileNotFoundError(f"Missing contract schema: {fname}")
    schema = schemas_by_file[fname]
    if HAS_REFERENCING:
        return Draft202012Validator(schema, registry=backing)
    base_uri = schema.get("$id", fname)
    # Pre-populate relative URI aliases so RefResolver never goes to network.
    store = dict(backing)
    for other_name, other_schema in schemas_by_file.items():
        store[urljoin(base_uri, other_name)] = other_schema
    resolver = RefResolver(base_uri=base_uri, referrer=schema, store=store)
    return Draft202012Validator(schema, resolver=resolver)


def _check_scope_semantics(data: dict[str, Any]) -> list[ValidationErrorItem]:
    errors: list[ValidationErrorItem] = []
    allowed = set(data["allowed_actions"])
    forbidden = set(data["forbidden_actions"])
    if data["access_mode"] == "read_only":
        bad_writes = sorted(allowed & WRITE_ACTIONS)
        if bad_writes:
            errors.append(
                ValidationErrorItem(
                    code="SCOPE_READ_ONLY_WRITE_ACTION",
                    path="/allowed_actions",
                    message=f"read_only scope cannot allow write actions: {', '.join(bad_writes)}",
                )
            )
    overlap = sorted(allowed & forbidden)
    if overlap:
        errors.append(
            ValidationErrorItem(
                code="SCOPE_ACTION_OVERLAP",
                path="/allowed_actions",
                message=f"Actions appear in both allowed_actions and forbidden_actions: {', '.join(overlap)}",
            )
        )
    return errors


def _check_operation_semantics(data: dict[str, Any]) -> list[ValidationErrorItem]:
    errors: list[ValidationErrorItem] = []
    status = data["task_status"]
    blocker = data["blocker"]
    if status == "completed" and blocker is not None:
        errors.append(
            ValidationErrorItem(
                code="OP_COMPLETED_WITH_BLOCKER",
                path="/blocker",
                message="Completed operation cannot have a non-null blocker.",
            )
        )
    if status == "blocked" and blocker is None:
        errors.append(
            ValidationErrorItem(
                code="OP_BLOCKED_WITHOUT_BLOCKER",
                path="/blocker",
                message="Blocked operation must include a blocker object.",
            )
        )
    if data["verification_level"] in ("ui_observed", "outcome_verified") and not data["evidence_ids"]:
        errors.append(
            ValidationErrorItem(
                code="OP_VERIFIED_WITHOUT_EVIDENCE",
                path="/evidence_ids",
                message="ui_observed or outcome_verified operation requires at least one evidence_id.",
            )
        )
    if status == "not_applicable" and not data["na_reason"]:
        errors.append(
            ValidationErrorItem(
                code="OP_NA_WITHOUT_REASON",
                path="/na_reason",
                message="not_applicable operation requires a non-empty na_reason.",
            )
        )
    return errors


def _check_evidence_semantics(data: dict[str, Any]) -> list[ValidationErrorItem]:
    errors: list[ValidationErrorItem] = []
    raw = data["raw_image"]
    raw_path = raw["path"]
    known_shas = {raw["sha256"]}

    for idx, derived in enumerate(data["derived_images"]):
        base_path = f"/derived_images/{idx}"
        if derived["path"] == raw_path:
            errors.append(
                ValidationErrorItem(
                    code="EV_DERIVED_OVERWRITES_RAW",
                    path=f"{base_path}/path",
                    message="Derived image path must not equal raw_image.path.",
                )
            )
        if derived["parent_sha256"] not in known_shas:
            errors.append(
                ValidationErrorItem(
                    code="EV_BROKEN_PARENT_SHA",
                    path=f"{base_path}/parent_sha256",
                    message="parent_sha256 must reference raw_image.sha256 or a preceding derived image.",
                )
            )
        known_shas.add(derived["sha256"])

        annotations = derived["annotations"]
        if derived["kind"] == "annotated" and len(annotations) == 0:
            errors.append(
                ValidationErrorItem(
                    code="EV_ANNOTATED_EMPTY",
                    path=f"{base_path}/annotations",
                    message="Annotated image must contain 1 or 2 field-level annotations.",
                )
            )
        if len(annotations) > MAX_ANNOTATIONS_PER_IMAGE:
            errors.append(
                ValidationErrorItem(
                    code="EV_TOO_MANY_ANNOTATIONS",
                    path=f"{base_path}/annotations",
                    message=f"At most {MAX_ANNOTATIONS_PER_IMAGE} red-box annotations are allowed per image.",
                )
            )

        img_w = derived["width"]
        img_h = derived["height"]
        img_area = float(img_w * img_h)
        total_box_area = 0.0
        for a_idx, ann in enumerate(annotations):
            bbox = ann["bbox"]
            if bbox["x"] + bbox["width"] > img_w or bbox["y"] + bbox["height"] > img_h:
                errors.append(
                    ValidationErrorItem(
                        code="EV_ANNOTATION_OUT_OF_BOUNDS",
                        path=f"{base_path}/annotations/{a_idx}/bbox",
                        message="Annotation bounding box exceeds image dimensions.",
                    )
                )
            box_area = float(bbox["width"] * bbox["height"])
            total_box_area += box_area
            if box_area / img_area > MAX_SINGLE_ANNOTATION_RATIO:
                errors.append(
                    ValidationErrorItem(
                        code="EV_ANNOTATION_TOO_LARGE",
                        path=f"{base_path}/annotations/{a_idx}/bbox",
                        message="Single red box exceeds 60% of image area; full-page framing is forbidden.",
                    )
                )
        if annotations and (total_box_area / img_area > MAX_TOTAL_ANNOTATION_RATIO):
            errors.append(
                ValidationErrorItem(
                    code="EV_ANNOTATIONS_TOTAL_TOO_LARGE",
                    path=f"{base_path}/annotations",
                    message="Combined red-box area exceeds 70% of image area.",
                )
            )

    if data["status"] == "superseded" and data["superseded_by"] is None:
        errors.append(
            ValidationErrorItem(
                code="EV_SUPERSEDED_WITHOUT_TARGET",
                path="/superseded_by",
                message="Superseded evidence must set superseded_by.",
            )
        )
    return errors


def _check_qa_semantics(data: dict[str, Any]) -> list[ValidationErrorItem]:
    errors: list[ValidationErrorItem] = []
    engine = data["renderer"]["engine"]
    verdict = data["verdict"]
    if engine == "none" and verdict != "pending_render":
        errors.append(
            ValidationErrorItem(
                code="QA_NO_RENDERER_VERDICT",
                path="/verdict",
                message="QA record with renderer.engine == 'none' must have verdict 'pending_render'.",
            )
        )
    if verdict == "passed":
        if engine == "none":
            errors.append(
                ValidationErrorItem(
                    code="QA_PASSED_WITHOUT_RENDERER",
                    path="/renderer/engine",
                    message="QA verdict 'passed' requires a real layout renderer.",
                )
            )
        if data["page_count"] < 1 or len(data["pages"]) != data["page_count"]:
            errors.append(
                ValidationErrorItem(
                    code="QA_PAGE_COUNT_MISMATCH",
                    path="/pages",
                    message="QA verdict 'passed' requires page_count >= 1 and matching pages entries.",
                )
            )
        if sorted(p["page_number"] for p in data["pages"]) != list(range(1, len(data["pages"]) + 1)):
            errors.append(ValidationErrorItem("QA_PAGE_NUMBERS", "/pages",
                                              "Passed QA requires unique page numbers from 1 to page_count."))
        for idx, page in enumerate(data["pages"]):
            if page["status"] != "pass" or not page["rendered_image_path"]:
                errors.append(
                    ValidationErrorItem(
                        code="QA_PAGE_NOT_PASSED",
                        path=f"/pages/{idx}",
                        message="All pages must have status 'pass' and a rendered_image_path for verdict 'passed'.",
                    )
                )
    return errors


def _check_release_semantics(data: dict[str, Any]) -> list[ValidationErrorItem]:
    errors: list[ValidationErrorItem] = []
    cov = data["coverage_summary"]
    if len({(g["operation_id"], g["gap"]) for g in data["explicit_gaps"]}) < cov["unresolved_gaps"]:
        errors.append(
            ValidationErrorItem(
                code="REL_MISSING_EXPLICIT_GAPS",
                path="/explicit_gaps",
                message="Each unresolved gap requires a distinct explicit_gaps entry.",
            )
        )
    qa_ref = data["qa_ref"]
    artifact_hashes = {item["sha256"] for item in data["artifacts"]}
    if qa_ref is not None and qa_ref["artifact_sha256"] not in artifact_hashes:
        errors.append(
            ValidationErrorItem(
                code="REL_QA_HASH_MISMATCH",
                path="/qa_ref/artifact_sha256",
                message="qa_ref.artifact_sha256 must match one of the release artifacts.",
            )
        )
    if data["lifecycle"] == "current":
        if qa_ref is None or qa_ref["verdict"] != "passed":
            errors.append(
                ValidationErrorItem(
                    code="REL_CURRENT_WITHOUT_PASSED_QA",
                    path="/qa_ref",
                    message="Release with lifecycle 'current' requires qa_ref with verdict 'passed'.",
                )
            )
        if cov["unresolved_gaps"] > 0 and not data["allow_with_gaps"]:
            errors.append(
                ValidationErrorItem(
                    code="REL_CURRENT_WITH_UNAPPROVED_GAPS",
                    path="/allow_with_gaps",
                    message="Cannot promote release with unresolved_gaps unless allow_with_gaps is true.",
                )
            )
    return errors


def _check_prd_semantics(data: dict[str, Any]) -> list[ValidationErrorItem]:
    errors: list[ValidationErrorItem] = []
    if data.get("evidence_role") != "external_doc":
        errors.append(
            ValidationErrorItem(
                code="PRD_INVALID_EVIDENCE_ROLE",
                path="/evidence_role",
                message="Imported PRD must always carry evidence_role 'external_doc'.",
            )
        )
    sections = data.get("sections", [])
    for expected_idx, sec in enumerate(sections, start=1):
        if sec.get("section_index") != expected_idx:
            errors.append(
                ValidationErrorItem(
                    code="PRD_NON_SEQUENTIAL_SECTIONS",
                    path=f"/sections/{expected_idx - 1}/section_index",
                    message=f"Expected sequential section_index {expected_idx}, got {sec.get('section_index')}.",
                )
            )
            break
    return errors


def _check_template_profile_semantics(data: dict[str, Any]) -> list[ValidationErrorItem]:
    errors: list[ValidationErrorItem] = []
    mode = data["mode"]
    source = data["source_metadata"]
    if mode == "builtin" and data["preset_name"] is None:
        errors.append(ValidationErrorItem("TPL_BUILTIN_MISSING_PRESET", "/preset_name", "Builtin profiles require preset_name."))
    if mode == "reference_extracted" and (
        source["source_sha256"] is None or not source["untrusted_reference_data"]
    ):
        errors.append(ValidationErrorItem("TPL_REFERENCE_UNTRUSTED_REQUIRED", "/source_metadata", "Extracted references require a source hash and untrusted_reference_data=true."))
    if mode == "custom_template" and (
        data["base_docx_path"] is None or source["source_sha256"] is None
    ):
        errors.append(ValidationErrorItem("TPL_CUSTOM_MISSING_BASE_DOCX", "/base_docx_path", "Custom templates require base_docx_path and a source hash."))
    return errors


_SEMANTIC_CHECKS = {
    "scope": _check_scope_semantics,
    "operation": _check_operation_semantics,
    "evidence": _check_evidence_semantics,
    "prd": _check_prd_semantics,
    "qa": _check_qa_semantics,
    "release": _check_release_semantics,
    "template-profile": _check_template_profile_semantics,
}


def validate_document(
    kind: str,
    data: Any,
    contracts_dir: Path | None = None,
) -> list[ValidationErrorItem]:
    """Validate a JSON object against its schema and semantic invariants."""
    validator = _build_validator(kind, contracts_dir)
    schema_errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    if schema_errors:
        return [
            ValidationErrorItem(
                code="SCHEMA_VALIDATION_ERROR",
                path=_format_json_path(err.absolute_path),
                message=err.message,
            )
            for err in schema_errors
        ]
    return _SEMANTIC_CHECKS[kind](data)


def validate_cross_references(
    scope: dict[str, Any],
    operations: list[dict[str, Any]],
    evidences: list[dict[str, Any]],
    qa_records: list[dict[str, Any]],
    releases: list[dict[str, Any]],
) -> list[ValidationErrorItem]:
    """Verify cross-document references, evidence sufficiency, and QA hashes."""
    errors: list[ValidationErrorItem] = []
    ev_by_id = {ev["evidence_id"]: ev for ev in evidences}
    qa_by_id = {qa["qa_id"]: qa for qa in qa_records}
    allowed_actions = set(scope["allowed_actions"])
    access_mode = scope["access_mode"]

    for op in operations:
        op_id = op["operation_id"]
        if op["scope_id"] != scope["scope_id"] or op["scope_version"] != scope["scope_version"]:
            errors.append(
                ValidationErrorItem(
                    code="XREF_SCOPE_MISMATCH",
                    path=f"/operations/{op_id}/scope_id",
                    message="Operation scope_id/scope_version does not match active scope.",
                )
            )
        referenced_evs: list[dict[str, Any]] = []
        for eid in op["evidence_ids"]:
            if eid not in ev_by_id:
                errors.append(
                    ValidationErrorItem(
                        code="XREF_MISSING_EVIDENCE",
                        path=f"/operations/{op_id}/evidence_ids",
                        message=f"Referenced evidence {eid} does not exist.",
                    )
                )
            elif (ev_by_id[eid]["status"] != "active" or ev_by_id[eid]["operation_id"] != op_id
                  or ev_by_id[eid]["page_id"] != op["page_id"]):
                errors.append(ValidationErrorItem(
                    "XREF_EVIDENCE_MISMATCH", f"/operations/{op_id}/evidence_ids",
                    f"Evidence {eid} must be active and belong to this operation and page.",
                ))
            else:
                referenced_evs.append(ev_by_id[eid])

        vlevel = op["verification_level"]
        if vlevel in ("ui_observed", "outcome_verified"):
            ev_types = {ev["evidence_type"] for ev in referenced_evs}
            if not (ev_types & {"visible_ui", "observed_action"}):
                errors.append(
                    ValidationErrorItem(
                        code="XREF_INSUFFICIENT_EVIDENCE_TYPE",
                        path=f"/operations/{op_id}/verification_level",
                        message="ui_observed/outcome_verified requires visible_ui or observed_action evidence.",
                    )
                )
        if vlevel == "outcome_verified" and (
            op["requires_write"] or op["action_category"] in WRITE_ACTIONS
        ):
            if access_mode != "controlled_write" or op["action_category"] not in allowed_actions:
                errors.append(
                    ValidationErrorItem(
                        code="XREF_UNAUTHORIZED_WRITE_VERIFICATION",
                        path=f"/operations/{op_id}/verification_level",
                        message="Write outcome cannot be marked verified under unauthorized scope.",
                    )
                )
            if not any(ev["evidence_type"] == "observed_action" for ev in referenced_evs):
                errors.append(
                    ValidationErrorItem(
                        code="XREF_OUTCOME_NEEDS_OBSERVED_ACTION",
                        path=f"/operations/{op_id}/evidence_ids",
                        message="outcome_verified write operation requires observed_action evidence.",
                    )
                )

    for rel in releases:
        rel_id = rel["release_id"]
        qa_ref = rel["qa_ref"]
        if qa_ref is not None:
            qa_id = qa_ref["qa_id"]
            if qa_id not in qa_by_id:
                errors.append(
                    ValidationErrorItem(
                        code="XREF_MISSING_QA",
                        path=f"/releases/{rel_id}/qa_ref",
                        message=f"Referenced QA record {qa_id} does not exist.",
                    )
                )
            else:
                qa_rec = qa_by_id[qa_id]
                if (
                    qa_rec["release_id"] != rel_id
                    or qa_rec["artifact_sha256"] != qa_ref["artifact_sha256"]
                    or qa_rec["verdict"] != qa_ref["verdict"]
                ):
                    errors.append(
                        ValidationErrorItem(
                            code="XREF_QA_MISMATCH",
                            path=f"/releases/{rel_id}/qa_ref",
                            message="Release qa_ref does not match referenced QA record.",
                        )
                    )
    return errors


def extract_markdown_claims(markdown_text: str) -> tuple[list[dict[str, Any]], list[ValidationErrorItem]]:
    """Extract and validate <!-- claim:CLM-xxxxxx evidence:EV-xxxxxx type:... --> anchors."""
    claims: list[dict[str, Any]] = []
    errors: list[ValidationErrorItem] = []
    seen_ids: set[str] = set()

    for line_no, line in enumerate(markdown_text.splitlines(), start=1):
        for match in _CLAIM_COMMENT_RE.finditer(line):
            raw_comment = match.group(0)
            parsed = _CLAIM_STRICT_RE.match(raw_comment)
            if not parsed:
                errors.append(
                    ValidationErrorItem(
                        code="CLAIM_MALFORMED_ANCHOR",
                        path=f"line:{line_no}",
                        message=f"Malformed claim anchor: {raw_comment}",
                    )
                )
                continue
            claim_id = parsed.group("claim_id")
            if claim_id in seen_ids:
                errors.append(
                    ValidationErrorItem(
                        code="CLAIM_DUPLICATE_ID",
                        path=f"line:{line_no}",
                        message=f"Duplicate claim_id: {claim_id}",
                    )
                )
                continue
            seen_ids.add(claim_id)

            ev_ids = [item.strip() for item in parsed.group("evidence").split(",") if item.strip()]
            if not ev_ids or any(not _EVIDENCE_ID_RE.match(eid) for eid in ev_ids):
                errors.append(
                    ValidationErrorItem(
                        code="CLAIM_INVALID_EVIDENCE_ID",
                        path=f"line:{line_no}",
                        message=f"Invalid evidence ID list in claim {claim_id}",
                    )
                )
                continue

            claim_type = parsed.group("claim_type")
            if claim_type not in _VALID_CLAIM_TYPES:
                errors.append(
                    ValidationErrorItem(
                        code="CLAIM_INVALID_TYPE",
                        path=f"line:{line_no}",
                        message=f"Invalid claim type {claim_type!r} in claim {claim_id}",
                    )
                )
                continue

            claims.append(
                {
                    "claim_id": claim_id,
                    "evidence_ids": ev_ids,
                    "claim_type": claim_type,
                    "line": line_no,
                }
            )
    return claims, errors
