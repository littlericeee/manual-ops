"""Same-session browser evidence with CSS pixels and stable DOM geometry."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import math
import os
from pathlib import Path
import tempfile
from typing import Any
from urllib.parse import urlsplit

from ops import CONTRACT_VERSION, EXIT_CAPABILITY, EXIT_INTEGRITY, EXIT_POLICY
from ops.contracts import validate_document
from ops.images import ImageIntegrityError, ensure_workspace_relative, verify_png_image
from ops.policy import PolicyDecision, evaluate_action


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


def _read_box(locator: Any, viewport: dict[str, Any]) -> dict[str, float]:
    box = locator.bounding_box()
    if not isinstance(box, dict):
        raise CaptureError("Visible selector has no bounding box.")
    values = {key: box.get(key) for key in ("x", "y", "width", "height")}
    if not all(_finite_number(value) for value in values.values()):
        raise CaptureError("Bounding box coordinates must be finite numbers.")
    x, y, width, height = (values[key] for key in ("x", "y", "width", "height"))
    if x < 0 or y < 0 or width <= 0 or height <= 0:
        raise CaptureError("Bounding box has invalid dimensions or position.")
    if x + width > viewport["width"] or y + height > viewport["height"]:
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
) -> dict[str, Any]:
    """Capture and measure through the same supplied synchronous Page.

    Rejected captures are removed and never returned as active evidence.
    Callers must serialize writers to each raw destination path.
    """
    _enforce_policy(scope, action_category, requires_write)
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
            observed.append((item, locator, _read_box(locator, viewport)))
        page.wait_for_timeout(stability_wait_ms)
        stable = []
        for item, locator, box1 in observed:
            box2 = _read_box(locator, viewport)
            _check_stability(box1, box2, stability_tolerance_px)
            stable.append((locator, box2))
            doc["dom_boxes"].append({"selector": item["selector"], "label": item["label"],
                                     "bbox": box2, "stability_verified": True})
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".png", delete=False) as temporary:
            temporary_path = Path(temporary.name)
        page.screenshot(path=str(temporary_path), full_page=False, scale="css")
        # Check again after screenshotting, before publishing the immutable raw file.
        _output_path(workspace_dir, output)
        os.replace(temporary_path, output)
        published = True
        for locator, box2 in stable:
            box3 = _read_box(locator, viewport)
            _check_stability(box2, box3, stability_tolerance_px)
        width, height, digest = verify_png_image(output)
        if (width, height) != (viewport["width"], viewport["height"]):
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
    click_selectors: list[str] | None = None,
    scope: dict[str, Any] | None = None,
    action_category: str = "query",
    requires_write: bool = False,
) -> dict[str, Any]:
    """Launch an isolated context or an explicitly supplied capture profile.

    The caller classifies every requested click under the supplied action policy.
    No cookie database or browser storage file is read by this module.
    """
    _enforce_policy(scope, action_category, requires_write)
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
    if urlsplit(url).hostname in ("127.0.0.1", "localhost"):
        launch_options["args"] = ["--no-proxy-server"]
    context_options = {"viewport": {"width": viewport_width, "height": viewport_height},
                       "device_scale_factor": device_scale_factor}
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
                page = context.new_page()
                page.goto(url, wait_until="networkidle")
                for selector in click_selectors or []:
                    page.locator(selector).first.click()
                    page.wait_for_timeout(120)
                return capture_from_page(
                    page, workspace_dir, url=None, output_raw_path=output_raw_path, selectors=selectors,
                    evidence_id=evidence_id, capture_id=capture_id, session_id=session_id,
                    page_id=page_id, operation_id=operation_id, evidence_type=evidence_type,
                    supports_claim=supports_claim, viewport=viewport, scope=scope,
                    action_category=action_category, requires_write=requires_write,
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
