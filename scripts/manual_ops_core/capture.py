"""Same-session browser evidence with CSS pixels and stable DOM geometry."""

from __future__ import annotations

import importlib.util
import math
import re
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard
from urllib.parse import urlsplit

from manual_ops_core import CONTRACT_VERSION, EXIT_CAPABILITY, EXIT_CONTRACT, EXIT_INTEGRITY, EXIT_POLICY
from manual_ops_core.contracts import WRITE_ACTIONS, validate_document
from manual_ops_core.images import ImageIntegrityError, ensure_workspace_relative, publish_new_image, verify_png_image
from manual_ops_core.policy import PolicyDecision, evaluate_action

LIVE_EVIDENCE_TYPES = frozenset({"visible_ui", "observed_action"})
_WRITE_LABELS = {
    "create": r"\b(create|add)\b|创建|新增",
    "update": r"\b(update|edit|modify)\b|编辑|修改|更新",
    "delete": r"\b(delete|remove)\b|删除|移除",
    "approval": r"\b(approve|reject|approval)\b|审批|批准|驳回",
    "import_export": r"\b(import|export)\b|导入|导出",
}
_SUBMIT_LABEL = re.compile(r"\b(submit|save|confirm)\b|提交|保存|确认", re.IGNORECASE)
_WRITE_METHODS = {
    "create": {"POST"}, "update": {"PUT", "PATCH"}, "delete": {"DELETE"},
    "approval": {"POST"}, "import_export": {"POST"},
}


class CaptureError(Exception):
    """No valid evidence could be produced by this capture."""

    exit_code = EXIT_INTEGRITY


class MissingCapabilityError(CaptureError):
    """Live capture requires the optional Playwright package."""

    exit_code = EXIT_CAPABILITY


class CapturePatternError(CaptureError):
    """The read-only POST URL patterns could not be compiled."""

    exit_code = EXIT_CONTRACT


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
        return True
    return scope.get("access_mode") == "read_only" or (
        not requires_write and action_category not in WRITE_ACTIONS
    )


def _policy_block(reason: str) -> CapturePolicyError:
    return CapturePolicyError(PolicyDecision(False, EXIT_POLICY, reason, reason, {
        "type": "authorization", "reason": reason, "attempts": [],
        "resume_when": "Confirm the action and authorize it in scope.",
    }))


def _guard_click_element(locator: Any, selector: str, scope: dict[str, Any] | None,
                         category: str, read_only: bool) -> bool:
    """Return whether this control may issue writes for the registered category."""
    try:
        meta = locator.evaluate(
            """(target) => {
                const el = target.closest('button, input, a, [role="button"], [data-action]') || target;
                return {
                    opensDialog: el.getAttribute('aria-haspopup') === 'dialog',
                    type: (el.getAttribute('type') || (el.form && el.type) || '').toLowerCase(),
                    text: (el.innerText || el.textContent || (/^(submit|button)$/i.test(el.type) && el.value) || '').trim(),
                    aria: el.getAttribute('aria-label') || '',
                    testid: el.getAttribute('data-testid') || '',
                    action: el.getAttribute('data-action') || '',
                    name: el.getAttribute('name') || '',
                    id: el.id || ''
                };
            }"""
        )
    except Exception as exc:
        raise _policy_block(f"Cannot verify click target {selector!r}.") from exc
    if not isinstance(meta, dict):
        raise _policy_block(f"Cannot verify click target {selector!r}.")
    label = " ".join(str(meta.get(k, "")) for k in ("text", "aria", "testid", "action", "name", "id"))
    label = label.replace("_", " ")
    if str(meta.get("text", "")).strip().casefold() in {"close", "cancel", "关闭", "取消"} and not meta.get("action"):
        label = re.sub(r"\b(close|cancel)-(create|edit)\b", r"\1", label, flags=re.IGNORECASE)
    intents = {kind for kind, pattern in _WRITE_LABELS.items() if re.search(pattern, label, re.IGNORECASE)}
    submit = meta.get("type") == "submit" or _SUBMIT_LABEL.search(label)
    if re.search(r"\bnew\b", label, re.IGNORECASE):
        if meta.get("opensDialog") and not intents and not submit:
            return False
        intents.add("create")
    if not intents and not submit:
        if not read_only and not re.search(
            r"\b(tab|query|search|filter|reset|detail|view|inspect|open|next|back|close|cancel)\b"
            r"|查询|筛选|重置|详情|查看|打开|返回|关闭|取消", label, re.IGNORECASE
        ):
            raise _policy_block(f"Cannot identify the intent of control {selector!r}.")
        return False
    if (scope is None or read_only or intents != {category}
            or category in scope["forbidden_actions"] or category not in scope["allowed_actions"]):
        raise _policy_block(f"Scope or operation does not authorize write-intent control {selector!r}.")
    return True


def _compile_post_patterns(patterns: Sequence[str] | None) -> tuple[re.Pattern[str], ...]:
    if isinstance(patterns, str):
        patterns = (patterns,)
    try:
        return tuple(re.compile(pattern) for pattern in patterns or () if pattern != "")
    except (re.error, OverflowError, RecursionError) as exc:
        raise CapturePatternError(f"Invalid --allow-readonly-post-pattern: {exc}") from exc


@contextmanager
def _request_guard(
    context: Any, allowed_methods: set[str], post_patterns: Sequence[re.Pattern[str]],
    *, after_click: Callable[[], bool], owned_context: bool = False,
) -> Iterator[Callable[[], None]]:
    blocked: str | None = None

    def route_guard(route: Any) -> None:
        nonlocal blocked
        method = str(route.request.method).upper()
        if (
            method in {"GET", "HEAD", "OPTIONS"} or method in allowed_methods
            or (method == "POST" and any(pattern.search(route.request.url) for pattern in post_patterns))
        ):
            route.continue_()
        else:
            if blocked is None:
                phase = "after post_click" if after_click() else "during page_load"
                blocked = f"Capture guard blocked unauthorized HTTP method {method} {phase}."
            route.abort()

    def check() -> None:
        if blocked is not None:
            raise _policy_block(blocked)

    context.route("**/*", route_guard)
    try:
        yield check
    except CapturePolicyError:
        raise
    except Exception:
        # Aborting a request can also make Playwright raise before the next explicit check.
        check()
        raise
    finally:
        if not owned_context:
            context.unroute("**/*", route_guard)


def _output_path(workspace_dir: Path, path: Path) -> tuple[Path, str]:
    try:
        relative = ensure_workspace_relative(workspace_dir, path)
        if path.exists() or path.is_symlink():
            raise CaptureError("Raw capture path already exists; overwriting is forbidden.")
        return path.resolve(), relative
    except ImageIntegrityError as exc:
        raise CaptureError("Raw capture path must stay inside the workspace.") from exc


def _finite_number(value: Any) -> TypeGuard[float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate_viewport(viewport: dict[str, Any]) -> None:
    if any(type(viewport.get(key)) is not int or viewport[key] < 1 for key in ("width", "height")):
        raise CaptureError("Viewport dimensions must be positive integers.")
    scale = viewport.get("device_scale_factor")
    if not _finite_number(scale) or scale <= 0:
        raise CaptureError("Viewport device_scale_factor must be positive and finite.")


def _read_box(page: Any, locator: Any, bounds: dict[str, Any] | None) -> dict[str, float]:
    box = locator.bounding_box()
    if not isinstance(box, dict):
        raise CaptureError("Visible selector has no bounding box.")
    values: dict[str, float] = {}
    for key in ("x", "y", "width", "height"):
        value = box.get(key)
        if not _finite_number(value):
            raise CaptureError("Bounding box coordinates must be finite numbers.")
        values[key] = value
    if bounds is None and hasattr(page, "evaluate"):
        dx, dy = page.evaluate("() => [window.scrollX, window.scrollY]")
        values["x"] += dx
        values["y"] += dy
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


def _prepare_capture(workspace_dir: Path, output_raw_path: Path, selectors: list[dict[str, str]],
                     viewport: dict[str, Any], evidence_id: str, capture_id: str, session_id: str,
                     page_id: str, operation_id: str, evidence_type: str, supports_claim: str
                     ) -> tuple[Path, dict[str, Any]]:
    output, relative_output = _output_path(workspace_dir, output_raw_path)
    _validate_viewport(viewport)
    if not isinstance(selectors, list):
        raise CaptureError("Selectors must be a list.")
    for item in selectors:
        if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip() for key in ("selector", "label")):
            raise CaptureError("Selectors require nonempty selector and label strings.")

    doc: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "evidence_id": evidence_id, "capture_id": capture_id, "session_id": session_id,
        "page_id": page_id, "operation_id": operation_id,
        "captured_at": datetime.now(UTC).isoformat(),
        "evidence_type": evidence_type, "supports_claim": supports_claim, "scale_mode": "css",
        "viewport": deepcopy(viewport),
        "raw_image": {"path": relative_output, "sha256": "0" * 64,
                      "width": viewport["width"], "height": viewport["height"]},
        "derived_images": [], "dom_boxes": [], "status": "active", "superseded_by": None,
    }
    # Reject invalid identifiers and metadata before navigating or writing a file.
    _validate_evidence(doc)
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CaptureError("Cannot prepare the raw capture directory.") from exc
    return output, doc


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
    check_requests: Callable[[], None] | None = None,
    full_page: bool = False,
    allow_readonly_post_patterns: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Capture and measure through the same supplied synchronous Page.

    Rejected captures are removed and never returned as active evidence.
    The destination is published only after all integrity checks pass.
    """
    post_patterns = _compile_post_patterns(allow_readonly_post_patterns)
    _enforce_policy(scope, action_category, requires_write)
    if evidence_type not in LIVE_EVIDENCE_TYPES:
        raise CaptureError(
            f"Live browser capture only supports evidence_type in {sorted(LIVE_EVIDENCE_TYPES)}, got {evidence_type!r}."
        )
    if evidence_type == "observed_action" and not action_executed:
        raise CaptureError(
            "evidence_type='observed_action' requires an executed UI action in the same session."
        )
    output, doc = _prepare_capture(workspace_dir, output_raw_path, selectors, viewport, evidence_id,
                                   capture_id, session_id, page_id, operation_id, evidence_type, supports_claim)
    if type(stability_wait_ms) is not int or stability_wait_ms < 0:
        raise CaptureError("Stability wait must be a nonnegative integer.")
    if not _finite_number(stability_tolerance_px) or stability_tolerance_px < 0:
        raise CaptureError("Stability tolerance must be nonnegative and finite.")
    temporary_path = None
    try:
        needs_route = check_requests is None and (url is not None or hasattr(page, "context"))
        guard = (
            _request_guard(page.context, set(), post_patterns, after_click=lambda: action_executed and url is None)
            if needs_route else nullcontext(check_requests)
        )
        with guard as check_pending:
            if url is not None:
                page.goto(url, wait_until="networkidle")
                if check_pending is not None:
                    check_pending()
            observed = []
            for item in selectors:
                locator = page.locator(item["selector"]).first
                if not locator.is_visible():
                    raise CaptureError("Selector is not visible in the capture session.")
                observed.append((item, locator, _read_box(page, locator, None if full_page else viewport)))
            page.wait_for_timeout(stability_wait_ms)
            stable = []
            for item, locator, box1 in observed:
                box2 = _read_box(page, locator, None if full_page else viewport)
                _check_stability(box1, box2, stability_tolerance_px)
                stable.append((locator, box2))
                doc["dom_boxes"].append({"selector": item["selector"], "label": item["label"],
                                         "bbox": box2, "stability_verified": True})
            with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".png", delete=False) as temporary:
                temporary_path = Path(temporary.name)
            page.screenshot(path=str(temporary_path), full_page=full_page, scale="css")
            for locator, box2 in stable:
                box3 = _read_box(page, locator, None if full_page else viewport)
                _check_stability(box2, box3, stability_tolerance_px)
            width, height, digest = verify_png_image(temporary_path)
            if full_page:
                if width < viewport["width"] or height < viewport["height"]:
                    raise CaptureError("Full-page screenshot dimensions are smaller than the CSS viewport.")
                for item in doc["dom_boxes"]:
                    bbox = item["bbox"]
                    if bbox["x"] + bbox["width"] > width or bbox["y"] + bbox["height"] > height:
                        raise CaptureError("Bounding box exceeds the full-page screenshot dimensions.")
            elif (width, height) != (viewport["width"], viewport["height"]):
                raise CaptureError("Screenshot dimensions differ from the CSS viewport.")
            doc["captured_at"] = datetime.now(UTC).isoformat()
            doc["raw_image"].update(sha256=digest, width=width, height=height)
            _validate_evidence(doc)
            if check_pending is not None:
                check_pending()
            publish_new_image(workspace_dir, temporary_path, output)
            return doc
    except CaptureError:
        raise
    except Exception as exc:
        raise CaptureError("Page capture failed.") from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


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
    allow_readonly_post_patterns: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Launch an isolated context or an explicitly supplied capture profile.

    Enforces scope policy, registered operation alignment, read-only DOM/HTTP guards,
    and requires an actual executed action before minting observed_action evidence.
    No cookie database or browser storage file is read by this module.
    """
    post_patterns = _compile_post_patterns(allow_readonly_post_patterns)
    if scope is None and click_selectors:
        raise _policy_block("Automatic clicks require a valid scope; capture without scope is screenshot-only.")
    if operation is not None and (
        operation.get("operation_id", operation_id) != operation_id or operation.get("page_id", page_id) != page_id
    ):
        raise CaptureError("Evidence operation and page must match the registered operation.")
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
    viewport = {"width": viewport_width, "height": viewport_height, "device_scale_factor": device_scale_factor}
    _prepare_capture(workspace_dir, output_raw_path, selectors, viewport, evidence_id, capture_id,
                     session_id, page_id, operation_id, evidence_type, supports_claim)
    if click_selectors is not None and not isinstance(click_selectors, list):
        raise CaptureError("click_selectors must be a list.")
    navigation_selectors = list(click_selectors or [])
    if scroll_to_selector is not None:
        navigation_selectors.append(scroll_to_selector)
    if any(not isinstance(sel, str) or not sel.strip() for sel in navigation_selectors):
        raise CaptureError("Click and scroll selectors must be nonempty strings.")
    if not has_playwright():
        raise MissingCapabilityError("Playwright is required for live capture.")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise MissingCapabilityError("Playwright sync API is unavailable.") from exc

    launch_options: dict[str, Any] = {"headless": headless}
    if channel:
        launch_options["channel"] = channel
    if urlsplit(url).hostname in ("127.0.0.1", "localhost"):
        launch_options["args"] = ["--no-proxy-server"]
    context_options: dict[str, Any] = {
        "viewport": {"width": viewport_width, "height": viewport_height},
        "device_scale_factor": device_scale_factor,
        "service_workers": "block",
    }
    read_only_guard = _is_read_only_guarded(scope, action_category, requires_write)
    allowed_methods: set[str] = set()
    click_attempted = False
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
                with _request_guard(
                    context, allowed_methods, post_patterns, after_click=lambda: click_attempted, owned_context=True,
                ) as check_requests:
                    page = context.new_page()
                    page.goto(url, wait_until="networkidle")
                    check_requests()
                    # Validate syntax. Controls revealed by a click may currently have zero matches.
                    for selector in [*(item["selector"] for item in selectors), *navigation_selectors]:
                        page.locator(selector).count()
                    for selector in click_selectors or []:
                        locator = page.locator(selector).first
                        can_write = _guard_click_element(locator, selector, scope, action_category, read_only_guard)
                        if can_write:
                            allowed_methods.update(_WRITE_METHODS[action_category])
                        click_attempted = True
                        try:
                            locator.click()
                            page.wait_for_timeout(120)
                            check_requests()
                        finally:
                            allowed_methods.clear()
                    if scroll_to_selector:
                        page.locator(scroll_to_selector).first.scroll_into_view_if_needed()
                        page.wait_for_timeout(120)
                    return capture_from_page(
                        page, workspace_dir, url=None, output_raw_path=output_raw_path, selectors=selectors,
                        evidence_id=evidence_id, capture_id=capture_id, session_id=session_id,
                        page_id=page_id, operation_id=operation_id, evidence_type=evidence_type,
                        supports_claim=supports_claim, viewport=viewport, scope=scope,
                        action_category=action_category, requires_write=requires_write,
                        action_executed=click_attempted, full_page=full_page, check_requests=check_requests,
                    )
            finally:
                try:
                    if context is not None:
                        context.close()
                finally:
                    if browser is not None:
                        browser.close()
    except Exception as exc:
        if click_attempted:
            message = f"{exc} A click may already have triggered the operation. Verify its state before retrying."
            if isinstance(exc, CapturePolicyError):
                raise CapturePolicyError(replace(exc.decision, reason=message)) from exc
            raise CaptureError(message) from exc
        if isinstance(exc, CaptureError):
            raise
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
