"""Same-session browser evidence with CSS pixels and stable DOM geometry."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable
from urllib.parse import urlsplit

from ops import CONTRACT_VERSION, EXIT_CAPABILITY, EXIT_INTEGRITY, EXIT_POLICY
from ops.contracts import WRITE_ACTIONS, validate_document
from ops.images import ImageIntegrityError, ensure_workspace_relative, verify_png_image
from ops.policy import PolicyDecision, evaluate_action

LIVE_EVIDENCE_TYPES = frozenset({"visible_ui", "observed_action"})
MUTATING_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_WRITE_INTENT_RE = re.compile(
    r"(?:^|[\s_\-/])(submit|save|create|delete|remove|approve|reject|confirm|export|import)(?:$|[\s_\-/])"
    r"|提交|保存|新增|创建|删除|审批|驳回|确认|导出|导入",
    re.IGNORECASE,
)
_SAFE_CONTROL_RE = re.compile(
    r"(?:^|[\s_\-/])(cancel|close|query|search|filter|reset|tab|detail|view|inspect)(?:$|[\s_\-/])"
    r"|取消|关闭|查询|筛选|重置|详情|查看",
    re.IGNORECASE,
)


class CaptureError(Exception):
    """No valid evidence could be produced by this capture."""

    exit_code = EXIT_INTEGRITY


class MissingCapabilityError(CaptureError):
    """Live capture requires the optional Playwright package."""

    exit_code = EXIT_CAPABILITY


class CapturePolicyError(CaptureError):
    """Authorization rejected the requested browser action."""

    exit_code = EXIT_POLICY

    def __init__(self, decision: PolicyDecision) -> None:
        self.decision = decision
        super().__init__(decision.reason)


def has_playwright() -> bool:
    """Check availability without importing Playwright or launching a browser."""
    return importlib.util.find_spec("playwright") is not None


def _enforce_policy(scope: dict[str, Any] | None, action_category: str, requires_write: bool) -> None:
    if scope is not None:
        decision = evaluate_action(scope, action_category=action_category, requires_write=requires_write)
        if not decision.allowed:
            raise CapturePolicyError(decision)


def _enforce_operation_alignment(
    scope: dict[str, Any] | None,
    operation: dict[str, Any] | None,
    action_category: str,
    requires_write: bool,
) -> tuple[str, bool]:
    if operation is None:
        return action_category, requires_write
    op_cat = str(operation.get("action_category", action_category))
    op_write = bool(operation.get("requires_write", False)) or op_cat in WRITE_ACTIONS
    caller_write = bool(requires_write) or action_category in WRITE_ACTIONS
    if op_write and not caller_write:
        decision = PolicyDecision(
            allowed=False,
            exit_code=EXIT_POLICY,
            reason=(
                f"Operation {operation.get('operation_id')} is classified as write "
                f"(action_category={op_cat!r}); caller cannot downgrade it to {action_category!r}."
            ),
            blocker_suggestion={
                "type": "authorization",
                "reason": f"Attempted to downgrade write operation {operation.get('operation_id')} to read-only capture.",
                "attempts": [],
                "resume_when": "Execute with matching write classification under an authorized controlled_write scope.",
            },
            gap_suggestion=f"Write operation {operation.get('operation_id')} cannot be captured as read-only.",
        )
        raise CapturePolicyError(decision)
    effective_cat = op_cat if op_write else action_category
    effective_write = op_write or caller_write
    _enforce_policy(scope, effective_cat, effective_write)
    return effective_cat, effective_write


def _is_read_only_guarded(scope: dict[str, Any] | None, action_category: str, requires_write: bool) -> bool:
    if scope is None:
        return False
    return scope.get("access_mode") == "read_only" or (
        not requires_write and action_category not in WRITE_ACTIONS
    )


def _guard_click_element(locator: Any, selector: str) -> None:
    if not hasattr(locator, "evaluate"):
        return
    try:
        meta = locator.evaluate(
            """(el) => ({
                tag: (el.tagName || '').toLowerCase(),
                type: (el.getAttribute && (el.getAttribute('type') || '') || '').toLowerCase(),
                text: (el.innerText || el.textContent || '').trim(),
                aria: (el.getAttribute && (el.getAttribute('aria-label') || '') || '').trim(),
                testid: (el.getAttribute && (el.getAttribute('data-testid') || '') || '').trim(),
                action: (el.getAttribute && (el.getAttribute('data-action') || '') || '').trim(),
                name: (el.getAttribute && (el.getAttribute('name') || '') || '').trim(),
                id: (el.id || '').trim()
            })"""
        )
    except Exception:
        return
    if not isinstance(meta, dict):
        return
    is_submit = meta.get("type") == "submit"
    combined = " ".join(
        str(meta.get(k, "")) for k in ("text", "aria", "testid", "action", "name", "id")
    ).strip()
    looks_write = bool(_WRITE_INTENT_RE.search(combined)) and not bool(_SAFE_CONTROL_RE.search(combined))
    if is_submit or looks_write:
        decision = PolicyDecision(
            allowed=False,
            exit_code=EXIT_POLICY,
            reason=(
                f"Read-only guard blocked clicking write-intent control {selector!r} "
                f"(type={meta.get('type')!r}, text={meta.get('text')!r})."
            ),
            blocker_suggestion={
                "type": "authorization",
                "reason": f"Read-only guard blocked clicking write-intent control {selector!r}.",
                "attempts": [],
                "resume_when": "Explicit controlled_write authorization is granted in active scope.",
            },
            gap_suggestion=f"Read-only guard blocked clicking write-intent control {selector!r}.",
        )
        raise CapturePolicyError(decision)


def _output_path(workspace_dir: Path, path: Path) -> tuple[Path, str]:
    try:
        relative = ensure_workspace_relative(workspace_dir, path)
        if path.exists() or path.is_symlink():
            raise CaptureError("Raw capture path already exists; overwriting is forbidden.")
        return path.resolve(), relative
    except ImageIntegrityError as exc:
        raise CaptureError("Raw capture path must stay inside the workspace.") from exc


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate_viewport(viewport: dict[str, Any]) -> None:
    if any(type(viewport.get(key)) is not int or viewport[key] < 1 for key in ("width", "height")):
        raise CaptureError("Viewport dimensions must be positive integers.")
    scale = viewport.get("device_scale_factor")
    if not _finite_number(scale) or scale <= 0:
        raise CaptureError("Viewport device_scale_factor must be positive and finite.")


def _read_box(locator: Any, bounds: dict[str, Any] | None) -> dict[str, float]:
    box = locator.bounding_box()
    if not isinstance(box, dict):
        raise CaptureError("Visible selector has no bounding box.")
    values = {key: box.get(key) for key in ("x", "y", "width", "height")}
    if not all(_finite_number(value) for value in values.values()):
        raise CaptureError("Bounding box coordinates must be finite numbers.")
    x, y, width, height = (values[key] for key in ("x", "y", "width", "height"))
    if x < 0 or y < 0 or width <= 0 or height <= 0:
        raise CaptureError("Bounding box has invalid dimensions or position.")
    if bounds is not None and (x + width > bounds["width"] or y + height > bounds["height"]):
        raise CaptureError("Bounding box exceeds the capture viewport.")
    return values


def _check_stability(before: dict[str, float], after: dict[str, float], tolerance: float) -> None:
    def edges(box: dict[str, float]) -> tuple[float, float, float, float]:
        return box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]

    if any(abs(a - b) > tolerance for a, b in zip(edges(before), edges(after))):
        raise CaptureError("DOM geometry drifted; stability could not be verified.")


def _validate_evidence(doc: dict[str, Any]) -> None:
    errors = validate_document("evidence", doc)
    if errors:
        raise CaptureError("Evidence failed validation: " + "; ".join(error.code for error in errors))


def capture_from_page(
    page: Any,
    workspace_dir: Path,
    *,
    url: str | None = None,
    output_raw_path: Path,
    selectors: list[dict[str, str]],
    evidence_id: str,
    capture_id: str,
    session_id: str,
    page_id: str,
    operation_id: str,
    evidence_type: str = "visible_ui",
    supports_claim: str = "Observed UI controls",
    viewport: dict[str, Any],
    stability_wait_ms: int = 120,
    stability_tolerance_px: float = 1.0,
    scope: dict[str, Any] | None = None,
    action_category: str = "query",
    requires_write: bool = False,
    action_executed: bool = False,
    full_page: bool = False,
) -> dict[str, Any]:
    """Capture and measure through the same supplied synchronous Page.

    Rejected captures are removed and never returned as active evidence.
    Callers must serialize writers to each raw destination path.
    """
    _enforce_policy(scope, action_category, requires_write)
    if evidence_type not in LIVE_EVIDENCE_TYPES:
        raise CaptureError(
            f"Live browser capture only supports evidence_type in {sorted(LIVE_EVIDENCE_TYPES)}, got {evidence_type!r}."
        )
    if evidence_type == "observed_action" and not action_executed:
        raise CaptureError(
            "evidence_type='observed_action' requires an executed UI action in the same session."
        )
    output, relative_output = _output_path(workspace_dir, output_raw_path)
    viewport = deepcopy(viewport)
    _validate_viewport(viewport)
    if type(stability_wait_ms) is not int or stability_wait_ms < 0:
        raise CaptureError("Stability wait must be a nonnegative integer.")
    if not _finite_number(stability_tolerance_px) or stability_tolerance_px < 0:
        raise CaptureError("Stability tolerance must be nonnegative and finite.")
    for item in selectors:
        if any(not isinstance(item.get(key), str) or not item[key] for key in ("selector", "label")):
            raise CaptureError("Selectors require nonempty selector and label strings.")

    doc: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "evidence_id": evidence_id, "capture_id": capture_id, "session_id": session_id,
        "page_id": page_id, "operation_id": operation_id,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "evidence_type": evidence_type, "supports_claim": supports_claim, "scale_mode": "css",
        "viewport": viewport,
        "raw_image": {"path": relative_output, "sha256": "0" * 64,
                      "width": viewport["width"], "height": viewport["height"]},
        "derived_images": [], "dom_boxes": [], "status": "active", "superseded_by": None,
    }
    # Reject invalid identifiers and metadata before navigating or writing a file.
    _validate_evidence(doc)
    temporary_path = None
    published = False
    succeeded = False
    try:
        if url is not None:
            page.goto(url, wait_until="networkidle")
        observed = []
        for item in selectors:
            locator = page.locator(item["selector"]).first
            if not locator.is_visible():
                raise CaptureError("Selector is not visible in the capture session.")
            observed.append((item, locator, _read_box(locator, None if full_page else viewport)))
        page.wait_for_timeout(stability_wait_ms)
        stable = []
        for item, locator, box1 in observed:
            box2 = _read_box(locator, None if full_page else viewport)
            _check_stability(box1, box2, stability_tolerance_px)
            stable.append((locator, box2))
            doc["dom_boxes"].append({"selector": item["selector"], "label": item["label"],
                                     "bbox": box2, "stability_verified": True})
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".png", delete=False) as temporary:
            temporary_path = Path(temporary.name)
        page.screenshot(path=str(temporary_path), full_page=full_page, scale="css")
        # Check again after screenshotting, before publishing the immutable raw file.
        _output_path(workspace_dir, output)
        os.replace(temporary_path, output)
        published = True
        for locator, box2 in stable:
            box3 = _read_box(locator, None if full_page else viewport)
            _check_stability(box2, box3, stability_tolerance_px)
        width, height, digest = verify_png_image(output)
        if full_page:
            if width < viewport["width"] or height < viewport["height"]:
                raise CaptureError("Full-page screenshot dimensions are smaller than the CSS viewport.")
            for item in doc["dom_boxes"]:
                bbox = item["bbox"]
                if bbox["x"] + bbox["width"] > width or bbox["y"] + bbox["height"] > height:
                    raise CaptureError("Bounding box exceeds the full-page screenshot dimensions.")
        elif (width, height) != (viewport["width"], viewport["height"]):
            raise CaptureError("Screenshot dimensions differ from the CSS viewport.")
        doc["captured_at"] = datetime.now(timezone.utc).isoformat()
        doc["raw_image"].update(sha256=digest, width=width, height=height)
        _validate_evidence(doc)
        succeeded = True
        return doc
    except CaptureError:
        raise
    except Exception as exc:
        raise CaptureError("Page capture failed.") from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        if published and not succeeded:
            output.unlink(missing_ok=True)


def capture_live_url(
    workspace_dir: Path,
    *,
    url: str,
    output_raw_path: Path,
    selectors: list[dict[str, str]],
    evidence_id: str,
    capture_id: str,
    session_id: str,
    page_id: str,
    operation_id: str,
    evidence_type: str = "visible_ui",
    supports_claim: str = "Observed UI controls",
    viewport_width: int = 1280,
    viewport_height: int = 720,
    device_scale_factor: float = 1.0,
    profile_dir: Path | None = None,
    headless: bool = True,
    channel: str | None = None,
    click_selectors: list[str] | None = None,
    scroll_to_selector: str | None = None,
    full_page: bool = False,
    scope: dict[str, Any] | None = None,
    operation: dict[str, Any] | None = None,
    action_category: str = "query",
    requires_write: bool = False,
) -> dict[str, Any]:
    """Launch an isolated context or an explicitly supplied capture profile.

    Enforces scope policy, registered operation alignment, read-only DOM/HTTP guards,
    and requires an actual executed action before minting observed_action evidence.
    No cookie database or browser storage file is read by this module.
    """
    if scope is None and click_selectors:
        reason = "Automatic clicks require a valid scope; capture without scope is screenshot-only."
        raise CapturePolicyError(
            PolicyDecision(
                False,
                EXIT_POLICY,
                reason,
                reason,
                {
                    "type": "authorization",
                    "reason": reason,
                    "attempts": [],
                    "resume_when": "Provide a valid scope authorizing the requested click actions.",
                },
            )
        )
    action_category, requires_write = _enforce_operation_alignment(
        scope, operation, action_category, requires_write
    )
    _enforce_policy(scope, action_category, requires_write)
    if evidence_type not in LIVE_EVIDENCE_TYPES:
        raise CaptureError(
            f"Live browser capture only supports evidence_type in {sorted(LIVE_EVIDENCE_TYPES)}, got {evidence_type!r}."
        )
    if evidence_type == "observed_action" and not click_selectors:
        raise CaptureError(
            "evidence_type='observed_action' requires at least one click_selector executed in the same session."
        )
    if not has_playwright():
        raise MissingCapabilityError("Playwright is required for live capture.")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise MissingCapabilityError("Playwright sync API is unavailable.") from exc

    _output_path(workspace_dir, output_raw_path)
    viewport = {"width": viewport_width, "height": viewport_height, "device_scale_factor": device_scale_factor}
    _validate_viewport(viewport)
    launch_options: dict[str, Any] = {"headless": headless}
    if channel:
        launch_options["channel"] = channel
    if urlsplit(url).hostname in ("127.0.0.1", "localhost"):
        launch_options["args"] = ["--no-proxy-server"]
    context_options = {
        "viewport": {"width": viewport_width, "height": viewport_height},
        "device_scale_factor": device_scale_factor,
        "service_workers": "block",
    }
    read_only_guard = _is_read_only_guarded(scope, action_category, requires_write)
    blocked_requests: list[str] = []

    def _check_blocked_requests() -> None:
        if blocked_requests:
            decision = PolicyDecision(
                allowed=False,
                exit_code=EXIT_POLICY,
                reason=f"Read-only guard aborted mutating HTTP request(s): {', '.join(blocked_requests)}",
                blocker_suggestion={
                    "type": "authorization",
                    "reason": f"Mutating HTTP request blocked under read-only guard: {blocked_requests[0]}",
                    "attempts": [],
                    "resume_when": "Explicit controlled_write authorization is granted in active scope.",
                },
                gap_suggestion=f"Read-only guard aborted mutating request: {blocked_requests[0]}",
            )
            raise CapturePolicyError(decision)

    try:
        with sync_playwright() as driver:
            browser = None
            context = None
            try:
                if profile_dir is not None:
                    context = driver.chromium.launch_persistent_context(
                        user_data_dir=str(profile_dir), **launch_options, **context_options)
                else:
                    browser = driver.chromium.launch(**launch_options)
                    context = browser.new_context(**context_options)
                if read_only_guard and hasattr(context, "route"):
                    def _route_guard(route: Any) -> None:
                        method = str(route.request.method).upper()
                        if method in MUTATING_HTTP_METHODS:
                            blocked_requests.append(f"{method} {route.request.url}")
                            route.abort()
                        else:
                            route.continue_()

                    context.route("**/*", _route_guard)
                page = context.new_page()
                page.goto(url, wait_until="networkidle")
                _check_blocked_requests()
                executed_actions = False
                for selector in click_selectors or []:
                    locator = page.locator(selector).first
                    if read_only_guard:
                        _guard_click_element(locator, selector)
                    locator.click()
                    page.wait_for_timeout(120)
                    _check_blocked_requests()
                    executed_actions = True
                if scroll_to_selector:
                    page.locator(scroll_to_selector).first.scroll_into_view_if_needed()
                    page.wait_for_timeout(120)
                return capture_from_page(
                    page, workspace_dir, url=None, output_raw_path=output_raw_path, selectors=selectors,
                    evidence_id=evidence_id, capture_id=capture_id, session_id=session_id,
                    page_id=page_id, operation_id=operation_id, evidence_type=evidence_type,
                    supports_claim=supports_claim, viewport=viewport, scope=scope,
                    action_category=action_category, requires_write=requires_write,
                    action_executed=executed_actions,
                    full_page=full_page,
                )
            finally:
                try:
                    if context is not None:
                        context.close()
                finally:
                    if browser is not None:
                        browser.close()
    except CaptureError:
        raise
    except Exception as exc:
        raise CaptureError("Live browser capture failed.") from exc


def open_manual_login_session(
    profile_dir: Path,
    *,
    url: str,
    channel: str | None = None,
    viewport_width: int = 1280,
    viewport_height: int = 720,
    wait_callback: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Open a visible persistent browser so a human can save login state externally."""
    if not str(profile_dir).strip():
        raise CaptureError("profile_dir must not be empty.")
    resolved_profile = profile_dir.resolve()
    repository_root = Path(__file__).resolve().parents[2]
    if resolved_profile == repository_root or repository_root in resolved_profile.parents:
        raise CaptureError("Browser profile directory must be outside the code repository.")
    viewport = {"width": viewport_width, "height": viewport_height, "device_scale_factor": 1.0}
    _validate_viewport(viewport)
    if not has_playwright():
        raise MissingCapabilityError("Playwright is required for manual login.")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise MissingCapabilityError("Playwright sync API is unavailable.") from exc

    launch_options: dict[str, Any] = {
        "headless": False,
        "viewport": {"width": viewport_width, "height": viewport_height},
    }
    if channel:
        launch_options["channel"] = channel
    callback = wait_callback or (lambda: input("Complete login in the browser, then press Enter to save: "))
    try:
        with sync_playwright() as driver:
            context = None
            try:
                context = driver.chromium.launch_persistent_context(
                    user_data_dir=str(resolved_profile), **launch_options
                )
                page = context.new_page()
                page.goto(url, wait_until="networkidle")
                callback()
            finally:
                if context is not None:
                    context.close()
    except CaptureError:
        raise
    except Exception as exc:
        raise CaptureError("Manual login session failed.") from exc
    return {
        "profile_dir": str(resolved_profile),
        "url": url,
        "channel": channel,
        "status": "saved",
    }
