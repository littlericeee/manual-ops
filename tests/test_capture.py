"""Same-session CSS capture using offline stubs and an optional demo browser."""

from __future__ import annotations

import copy
import errno
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for import_dir in (SCRIPTS_DIR, REPO_ROOT):
    if str(import_dir) not in sys.path:
        sys.path.insert(0, str(import_dir))

from manual_ops_core import EXIT_CAPABILITY, EXIT_CONTRACT, EXIT_INTEGRITY, EXIT_POLICY
from manual_ops_core.capture import (
    CaptureError,
    CapturePolicyError,
    MissingCapabilityError,
    capture_from_page,
    capture_live_url,
    has_playwright,
    open_manual_login_session,
)
from manual_ops_core.contracts import validate_document
from manual_ops_core.images import attach_derived_image, process_image_pipeline

from examples.demo.app import create_server

try:
    from tests.test_contracts import make_scope
except ImportError:
    from test_contracts import make_scope


VIEWPORT = {"width": 1280, "height": 720, "device_scale_factor": 2}
SELECTORS = [
    {"selector": "[data-testid='filter-counterparty']", "label": "Counterparty Filter"},
    {"selector": "[data-testid='btn-query']", "label": "Query"},
]
IDS = {
    "evidence_id": "EV-000001", "capture_id": "CAP-000001", "session_id": "session-demo",
    "page_id": "PG-000001", "operation_id": "OP-000001",
}


class FakeLocator:
    def __init__(self, page, selector, boxes, visible=True):
        self.page = page
        self.selector = selector
        self.boxes = boxes
        self.visible = visible
        self.reads = 0

    @property
    def first(self):
        self.page.events.append(("first", self.selector))
        return self

    def evaluate(self, script):
        return {"text": self.selector}

    def count(self):
        return 1

    def is_visible(self):
        self.page.events.append(("visible", self.selector))
        return self.visible

    def bounding_box(self):
        self.page.events.append(("box", self.selector))
        box = self.boxes[min(self.reads, len(self.boxes) - 1)]
        self.reads += 1
        return copy.deepcopy(box)

    def click(self):
        self.page.events.append(("click", self.selector))

    def scroll_into_view_if_needed(self):
        self.page.events.append(("scroll", self.selector))


class FakePage:
    def __init__(self):
        self.context = SimpleNamespace(route=lambda *args: None, unroute=lambda *args: None)
        self.events = []
        self.screenshot_calls = []
        self.image_size = (1280, 720)
        self.locators = {}
        for index, item in enumerate(SELECTORS):
            box = {"x": 20 + index * 250, "y": 100, "width": 120, "height": 30}
            self.locators[item["selector"]] = FakeLocator(self, item["selector"], [dict(box) for _ in range(3)])

    def locator(self, selector):
        self.events.append(("locator", selector))
        return self.locators[selector]

    def goto(self, url, **kwargs):
        self.events.append(("goto", url, kwargs))

    def wait_for_timeout(self, milliseconds):
        self.events.append(("wait", milliseconds))

    def screenshot(self, **kwargs):
        self.events.append(("screenshot",))
        self.screenshot_calls.append(kwargs)
        with Image.new("RGB", self.image_size, "white") as image:
            image.save(kwargs["path"], format="PNG")


class CaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.output = self.workspace / "raw.png"
        self.page = FakePage()

    def capture(self, **overrides):
        args = {**IDS, "output_raw_path": self.output, "selectors": SELECTORS, "viewport": VIEWPORT}
        args.update(overrides)
        return capture_from_page(self.page, self.workspace, **args)

    def test_css_capture_uses_three_geometry_samples_from_same_page(self) -> None:
        doc = self.capture(url="https://example.test/demo")
        self.assertEqual(validate_document("evidence", doc), [])
        self.assertEqual(doc["scale_mode"], "css")
        self.assertEqual(doc["viewport"], VIEWPORT)
        self.assertEqual((doc["raw_image"]["width"], doc["raw_image"]["height"]), (1280, 720))
        self.assertEqual(doc["raw_image"]["path"], "raw.png")
        self.assertEqual(doc["status"], "active")
        self.assertIsNone(doc["superseded_by"])
        self.assertEqual(doc["derived_images"], [])
        shot = self.page.screenshot_calls[0]
        self.assertEqual(shot["scale"], "css")
        self.assertIs(shot["full_page"], False)
        self.assertEqual(Path(shot["path"]).parent, self.output.parent)
        self.assertNotEqual(Path(shot["path"]), self.output)
        self.assertEqual(self.page.events[0], ("goto", "https://example.test/demo", {"wait_until": "networkidle"}))
        shot_index = self.page.events.index(("screenshot",))
        for item, dom_box in zip(SELECTORS, doc["dom_boxes"]):
            selector = item["selector"]
            reads = [index for index, event in enumerate(self.page.events) if event == ("box", selector)]
            self.assertEqual(len(reads), 3)
            self.assertLess(reads[1], shot_index)
            self.assertGreater(reads[2], shot_index)
            self.assertTrue(dom_box["stability_verified"])
            self.assertEqual(dom_box["bbox"], self.page.locators[selector].boxes[1])
        self.assertEqual([event for event in self.page.events if event[0] == "wait"], [("wait", 120)])
        self.assertEqual([p.name for p in self.workspace.iterdir()], ["raw.png"])

    def test_scroll_offsets_are_resampled_in_document_coordinates(self):
        self.page.image_size = (1900, 2400)
        loc = self.page.locators[SELECTORS[0]["selector"]]
        loc.boxes = [dict(box, x=20-dx, y=100-dy) for box, (dx, dy) in
                     zip(loc.boxes, [(40, 500), (60, 580), (40, 510)])]
        self.page.evaluate = Mock(side_effect=[(40, 500), (60, 580), (40, 510)])
        doc = self.capture(full_page=True, selectors=SELECTORS[:1])
        self.assertEqual((doc["dom_boxes"][0]["bbox"]["x"], doc["dom_boxes"][0]["bbox"]["y"]), (20, 100))

    def _run_browser(self, *, navigate=None, click=None, label="Query", **overrides):
        context = MagicMock()
        context.new_page.return_value = self.page
        driver = MagicMock()
        driver.chromium.launch.return_value.new_context.return_value = context
        manager = MagicMock()
        manager.__enter__.return_value = driver
        module = ModuleType("playwright.sync_api")
        module.sync_playwright = lambda: manager

        def request(method, url="https://example.test/"):
            handler = context.route.call_args.args[1]
            route = Mock()
            route.request.method = method
            route.request.url = url
            handler(route)
            return route

        self.page.goto = Mock(side_effect=lambda *a, **kw: navigate(request) if navigate else None)
        locator = self.page.locators[SELECTORS[0]["selector"]]
        locator.evaluate = Mock(return_value={"text": label})
        locator.click = Mock(side_effect=lambda: click(request) if click else None)
        args = {**IDS, "url": "https://example.test", "output_raw_path": self.output,
                "selectors": SELECTORS[:1], **overrides}
        with patch("manual_ops_core.capture.has_playwright", return_value=True), patch.dict(sys.modules, {"playwright.sync_api": module}):
            return capture_live_url(self.workspace, **args)

    def test_navigation_without_scope_blocks_mutating_requests_before_capture(self):
        requests = []
        with self.assertRaisesRegex(CapturePolicyError, "POST during page_load"):
            self._run_browser(navigate=lambda send: requests.append(send("POST")))
        requests[0].abort.assert_called_once()
        self.assertFalse(self.output.exists())

    def test_supplied_page_allows_only_matching_readonly_posts(self):
        patterns = (r"/heartbeat$", r"/graphql$")
        for method, path, allowed in (
            ("POST", "/graphql", True), ("POST", "/heartbeat", True), ("GET", "/items", True),
            ("POST", "/items", False), ("DELETE", "/graphql", False), ("PATCH", "/graphql", False),
            ("PUT", "/graphql", False), ("TRACE", "/graphql", False),
        ):
            with self.subTest(method=method, path=path):
                self._assert_page_request(method, path, allowed, patterns)

    def _assert_page_request(self, method, path, allowed, patterns):
        context = self.page.context = Mock()
        route = Mock(request=SimpleNamespace(method=method, url=f"https://example.test{path}"))
        self.page.goto = Mock(side_effect=lambda *args, **kwargs: context.route.call_args.args[1](route))
        output = self.workspace / f"{method}-{path[1:]}.png"
        args = {"url": "https://example.test", "output_raw_path": output, "allow_readonly_post_patterns": patterns}
        if allowed:
            self.capture(**args)
            route.continue_.assert_called_once()
            route.abort.assert_not_called()
        else:
            with self.assertRaisesRegex(CapturePolicyError, f"{method} during page_load"):
                self.capture(**args)
            route.abort.assert_called_once()
            route.continue_.assert_not_called()
        self.assertEqual(output.exists(), allowed)

    def test_live_readonly_posts_observe_click_phase(self):
        routed = []

        def navigate(send):
            routed.append(send("POST", "https://example.test/graphql"))

        def click(send):
            routed.append(send("POST", "https://example.test/heartbeat"))
            routed.append(send("DELETE", "https://example.test/graphql"))
            raise RuntimeError("Request aborted")

        with self.assertRaisesRegex(CapturePolicyError, "DELETE after post_click") as caught:
            self._run_browser(navigate=navigate, click=click, scope=make_scope(),
                              click_selectors=[SELECTORS[0]["selector"]],
                              allow_readonly_post_patterns=[r"/graphql$", r"/heartbeat$"])
        self.assertIn("after post_click", caught.exception.decision.reason)
        self.assertIn("may already", str(caught.exception))
        routed[0].continue_.assert_called_once()
        routed[1].continue_.assert_called_once()
        routed[2].abort.assert_called_once()
        self.assertFalse(self.output.exists())

    def test_empty_patterns_block_posts_and_invalid_patterns_fail_preflight(self):
        for patterns in (None, [], [""]):
            with self.subTest(patterns=patterns), self.assertRaisesRegex(CapturePolicyError, "POST during page_load"):
                self._run_browser(navigate=lambda send: send("POST", "https://example.test/graphql"),
                                  allow_readonly_post_patterns=patterns)

        invalid = ["/graphql$", "["]
        with patch("manual_ops_core.capture.has_playwright") as capability, self.assertRaises(CaptureError) as caught:
            capture_live_url(self.workspace, url="https://example.test", output_raw_path=self.output,
                             selectors=SELECTORS, allow_readonly_post_patterns=invalid, **IDS)
        capability.assert_not_called()
        self.assertEqual(caught.exception.exit_code, EXIT_CONTRACT)
        context = self.page.context = Mock()
        with self.assertRaises(CaptureError) as caught:
            self.capture(url="https://example.test", allow_readonly_post_patterns=invalid)
        self.assertEqual(caught.exception.exit_code, EXIT_CONTRACT)
        context.route.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_controlled_write_checks_intent_and_method_and_warns_after_click(self):
        args = {"scope": make_scope(access_mode="controlled_write", allowed_actions=["create"],
                                    forbidden_actions=["delete"]), "action_category": "create",
                "click_selectors": [SELECTORS[0]["selector"]]}
        with self.assertRaises(CapturePolicyError):
            self._run_browser(label="Delete", **args)
        self.page.locators[args["click_selectors"][0]].click.assert_not_called()
        for method in ("DELETE", "PATCH"):
            with self.subTest(method=method), self.assertRaisesRegex(CapturePolicyError, "may already"):
                self._run_browser(label="Create", click=lambda send, method=method: send(method), **args)
        with (
            patch.object(self.page, "screenshot", side_effect=RuntimeError("unavailable")),
            self.assertRaisesRegex(CaptureError, "may already"),
        ):
            self._run_browser(label="Create", **args)
        routed = []
        self._run_browser(label="Create", click=lambda send: routed.append(send("POST")), **args)
        routed[0].continue_.assert_called_once()

    def test_live_preflight_precedes_browser_for_all_metadata(self):
        for change in [*({key: ""} for key in IDS), {"supports_claim": ""}, {"evidence_type": "other"},
                       {"selectors": [None]}, {"click_selectors": [" "]}, {"viewport_height": 0},
                       {"output_raw_path": self.workspace.parent / "invalid.png"}]:
            args = {**IDS, "selectors": SELECTORS, "output_raw_path": self.output, "scope": make_scope(),
                    "click_selectors": [SELECTORS[0]["selector"]], **change}
            with self.subTest(change=change), patch("manual_ops_core.capture.has_playwright") as launch:
                with self.assertRaises(CaptureError):
                    capture_live_url(self.workspace, url="https://example.test", **args)
                launch.assert_not_called()

    def test_full_page_capture_accepts_long_page_boxes_and_records_png_size(self) -> None:
        self.page.image_size = (1280, 2400)
        locator = self.page.locators[SELECTORS[0]["selector"]]
        locator.boxes = [{"x": 20, "y": 1900, "width": 120, "height": 30} for _ in range(3)]
        doc = self.capture(full_page=True)
        self.assertEqual(self.page.screenshot_calls[0]["full_page"], True)
        self.assertEqual((doc["raw_image"]["width"], doc["raw_image"]["height"]), (1280, 2400))
        self.assertEqual(doc["dom_boxes"][0]["bbox"]["y"], 1900)

    def test_rejects_invisible_missing_invalid_and_outside_boxes_at_each_sample(self) -> None:
        for sample in range(3):
            for invalid in (None, {"x": -1}, {"y": -1}, {"width": 0}, {"height": -1},
                            {"x": 1270}, {"y": 710}, {"x": float("nan")}, {"width": float("inf")}):
                with self.subTest(sample=sample, invalid=invalid):
                    self.page = FakePage()
                    loc = self.page.locators[SELECTORS[0]["selector"]]
                    boxes = copy.deepcopy(loc.boxes)
                    boxes[sample] = None if invalid is None else {**boxes[sample], **invalid}
                    loc.boxes = boxes
                    with self.assertRaises(CaptureError):
                        self.capture()
                    self.assertFalse(self.output.exists())
        self.page = FakePage()
        self.page.locators[SELECTORS[0]["selector"]].visible = False
        with self.assertRaises(CaptureError):
            self.capture()
        self.assertEqual(self.page.screenshot_calls, [])

    def test_rejects_drift_before_and_after_screenshot_including_far_edge(self) -> None:
        for sample in (1, 2):
            for change in ({"x": 22}, {"width": 122}, {"x": 20.75, "width": 120.75}):
                with self.subTest(sample=sample, change=change):
                    self.page = FakePage()
                    loc = self.page.locators[SELECTORS[0]["selector"]]
                    loc.boxes = copy.deepcopy(loc.boxes)
                    loc.boxes[sample].update(change)
                    with self.assertRaisesRegex(CaptureError, "stabl|drift"):
                        self.capture()
                    self.assertFalse(self.output.exists())

    def test_tolerance_boundary_and_no_navigation_for_existing_page(self) -> None:
        loc = self.page.locators[SELECTORS[0]["selector"]]
        loc.boxes = copy.deepcopy(loc.boxes)
        loc.boxes[1]["x"] += 1
        loc.boxes[2]["x"] += 2
        doc = self.capture()
        self.assertEqual(doc["dom_boxes"][0]["bbox"]["x"], 21)
        self.assertFalse(any(event[0] == "goto" for event in self.page.events))

    def test_prohibits_existing_raw_paths_and_outside_workspace_before_navigation(self) -> None:
        self.output.write_bytes(b"preserve")
        with self.assertRaises(CaptureError):
            self.capture(url="https://example.test")
        self.assertEqual(self.output.read_bytes(), b"preserve")
        nested = self.workspace / "nested"
        nested.mkdir()
        with self.assertRaises(CaptureError):
            capture_from_page(self.page, nested, output_raw_path=nested / ".." / "escape.png",
                              selectors=SELECTORS, viewport=VIEWPORT, **IDS)
        self.assertEqual(self.page.events, [])

    def test_policy_rejection_precedes_navigation_and_browser_capability_checks(self) -> None:
        with self.assertRaises(CapturePolicyError) as caught:
            self.capture(scope=make_scope(), action_category="delete", url="https://example.test")
        self.assertFalse(caught.exception.decision.allowed)
        self.assertEqual(caught.exception.decision.exit_code, EXIT_POLICY)
        self.assertEqual(caught.exception.exit_code, EXIT_POLICY)
        self.assertEqual(self.page.events, [])
        with patch("manual_ops_core.capture.has_playwright", return_value=False) as capability:
            with self.assertRaises(CapturePolicyError):
                capture_live_url(self.workspace, url="https://example.test", output_raw_path=self.output,
                                 selectors=SELECTORS, scope=make_scope(), requires_write=True, **IDS)
            capability.assert_not_called()

    def test_dimension_mismatch_invalid_png_and_page_errors_have_no_valid_evidence(self) -> None:
        self.page.image_size = (2560, 1440)
        with self.assertRaisesRegex(CaptureError, "viewport|dimensions"):
            self.capture()
        self.assertFalse(self.output.exists())

        def corrupt(**kwargs):
            Path(kwargs["path"]).write_bytes(b"not a png")

        with patch.object(self.page, "screenshot", side_effect=corrupt), self.assertRaises(CaptureError):
            self.capture()
        self.assertEqual(list(self.workspace.iterdir()), [])
        with (
            patch.object(self.page, "goto", side_effect=RuntimeError("navigation failed")),
            self.assertRaises(CaptureError),
        ):
            self.capture(url="https://example.test")

    def test_invalid_contract_metadata_and_stability_settings_are_rejected(self) -> None:
        for kwargs in ({"evidence_id": "invalid"}, {"stability_wait_ms": -1},
                       {"stability_tolerance_px": -1}, {"stability_tolerance_px": float("nan")},
                       {"viewport": {**VIEWPORT, "width": 0}},
                       {"selectors": [{"selector": "", "label": "Field"}]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(CaptureError):
                self.capture(**kwargs)
            self.assertFalse(self.output.exists())

    def test_absent_playwright_is_lazy_and_reports_capability_exit_code(self) -> None:
        with patch("manual_ops_core.capture.importlib.util.find_spec", return_value=None):
            self.assertFalse(has_playwright())
            with self.assertRaises(MissingCapabilityError) as caught:
                capture_live_url(self.workspace, url="https://example.test", output_raw_path=self.output,
                                 selectors=SELECTORS, **IDS)
            self.assertEqual(caught.exception.exit_code, EXIT_CAPABILITY)
        self.assertEqual(CaptureError.exit_code, EXIT_INTEGRITY)
        script = (
            "import builtins, sys; sys.path.insert(0, sys.argv[1]); "
            "original = builtins.__import__\n"
            "def guarded(name, *args, **kwargs):\n"
            "    if name.startswith('playwright'): raise ImportError('blocked for test')\n"
            "    return original(name, *args, **kwargs)\n"
            "builtins.__import__ = guarded\nimport manual_ops_core.capture\n"
        )
        result = subprocess.run([sys.executable, "-B", "-c", script, str(SCRIPTS_DIR)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_clicks_without_scope_are_rejected_before_browser_start(self) -> None:
        with (
            patch("manual_ops_core.capture.has_playwright") as capability,
            self.assertRaises(CapturePolicyError) as caught,
        ):
            capture_live_url(
                self.workspace, url="https://example.test", output_raw_path=self.output,
                selectors=SELECTORS, click_selectors=[SELECTORS[0]["selector"]], **IDS,
            )
        capability.assert_not_called()
        self.assertIn("scope", caught.exception.decision.reason.lower())

    def test_concurrent_publish_has_one_verified_winner(self):
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                self._assert_concurrent_publish(fallback)

    def _assert_concurrent_publish(self, fallback):
        from manual_ops_core import capture
        original_verify = capture.verify_png_image
        target = self.workspace / f"race-{fallback}.png"
        ready = threading.Barrier(2)

        def verify(path):
            result = original_verify(path)
            self.assertNotEqual(path, target)
            ready.wait(timeout=8)
            return result

        def publish(i):
            page = FakePage()
            page.screenshot = lambda **kwargs: Image.new("RGB", (1280, 720), i).save(kwargs["path"])
            try:
                result = capture_from_page(page, self.workspace, output_raw_path=target, selectors=[],
                                           viewport=VIEWPORT, **IDS)
            except CaptureError:
                return None
            return result["raw_image"]["sha256"]

        links = (patch("manual_ops_core.images.os.link", side_effect=OSError(errno.EOPNOTSUPP, "unsupported"))
                 if fallback else nullcontext())
        with links, patch.object(capture, "verify_png_image", side_effect=verify), ThreadPoolExecutor(2) as pool:
            winners = [digest for digest in pool.map(publish, (1, 2)) if digest]
        self.assertEqual(winners, [original_verify(target)[2]])

    def test_raw_created_during_screenshot_is_preserved(self) -> None:
        screenshot = self.page.screenshot

        def create_competing_raw(**kwargs):
            screenshot(**kwargs)
            self.output.write_bytes(b"preserve competing capture")

        with patch.object(self.page, "screenshot", side_effect=create_competing_raw), self.assertRaises(CaptureError):
            self.capture()
        self.assertEqual(self.output.read_bytes(), b"preserve competing capture")
        self.assertEqual([path.name for path in self.workspace.iterdir()], ["raw.png"])

    def test_live_wrapper_closes_browser_after_navigation_and_context_close_errors(self) -> None:
        for close_error in (False, True):
            with self.subTest(close_error=close_error):
                self._assert_close_after_navigation_error(close_error)

    def _assert_close_after_navigation_error(self, close_error):
        closed = []

        def close_context():
            closed.append("context")
            if close_error:
                raise RuntimeError("context close failed")

        context = SimpleNamespace(route=lambda *args: None, unroute=lambda *args: None, new_page=lambda: self.page, close=close_context)
        browser = SimpleNamespace(new_context=lambda **kwargs: context, close=lambda: closed.append("browser"))

        class Manager:
            def __enter__(self):
                return SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: browser))

            def __exit__(self, *args):
                closed.append("driver")

        module = ModuleType("playwright.sync_api")
        module.sync_playwright = Manager
        with (
            patch("manual_ops_core.capture.has_playwright", return_value=True),
            patch.dict(sys.modules, {"playwright.sync_api": module}),
            patch.object(self.page, "goto", side_effect=RuntimeError("navigation failed")),
            self.assertRaises(CaptureError),
        ):
            capture_live_url(self.workspace, url="https://example.test", output_raw_path=self.output,
                             selectors=SELECTORS, **IDS)
        self.assertEqual(closed, ["context", "browser", "driver"])
        self.assertFalse(self.output.exists())

    def test_live_wrapper_launch_options_click_order_and_cleanup_offline(self) -> None:
        for persistent, host in ((False, "127.0.0.1"), (True, "localhost"), (False, "example.test")):
            with self.subTest(persistent=persistent, host=host):
                self._assert_launch_and_click_order(persistent, host)

    def _assert_launch_and_click_order(self, persistent, host):
        page = FakePage()
        events = []
        context = SimpleNamespace(route=lambda *args: None, unroute=lambda *args: None, new_page=lambda: page, close=lambda: events.append("context closed"))

        def new_context(**kwargs):
            events.append(("context", kwargs))
            return context

        browser = SimpleNamespace(new_context=new_context, close=lambda: events.append("browser closed"))

        def launch(**kwargs):
            events.append(("launch", kwargs))
            return browser

        def launch_persistent(**kwargs):
            events.append(("persistent", kwargs))
            return context

        class Manager:
            def __enter__(self):
                return SimpleNamespace(chromium=SimpleNamespace(
                    launch=launch, launch_persistent_context=launch_persistent))

            def __exit__(self, *args):
                events.append("driver closed")

        module = ModuleType("playwright.sync_api")
        module.sync_playwright = Manager
        out = self.workspace / f"capture-{persistent}-{host}.png"
        with patch("manual_ops_core.capture.has_playwright", return_value=True), patch.dict(
            sys.modules, {"playwright.sync_api": module}
        ):
            doc = capture_live_url(
                self.workspace, url=f"http://{host}/demo", output_raw_path=out, selectors=SELECTORS,
                device_scale_factor=2, profile_dir=self.workspace / "profile" if persistent else None,
                click_selectors=[item["selector"] for item in SELECTORS], scope=make_scope(), **IDS,
                headless=False, channel="chrome", scroll_to_selector=SELECTORS[0]["selector"],
                full_page=True,
            )
        self.assertEqual(validate_document("evidence", doc), [])
        options = events[0][1]
        self.assertIs(options["headless"], False)
        self.assertEqual(options["channel"], "chrome")
        if host in ("127.0.0.1", "localhost"):
            self.assertEqual(options["args"], ["--no-proxy-server"])
        else:
            self.assertNotIn("args", options)
        context_options = options if persistent else events[1][1]
        self.assertEqual(context_options["device_scale_factor"], 2)
        self.assertEqual(context_options["viewport"], {"width": 1280, "height": 720})
        self.assertEqual(context_options["service_workers"], "block")
        self.assertEqual([e[1] for e in page.events if e[0] == "click"],
                         [item["selector"] for item in SELECTORS])
        scroll_index = page.events.index(("scroll", SELECTORS[0]["selector"]))
        self.assertGreater(scroll_index, max(
            index for index, event in enumerate(page.events) if event[0] == "click"
        ))
        self.assertLess(scroll_index, min(
            index for index, event in enumerate(page.events) if event[0] == "box"
        ))
        self.assertEqual(len([e for e in page.events if e[0] == "goto"]), 1)
        self.assertIn("context closed", events)
        self.assertEqual("browser closed" in events, not persistent)
        self.assertEqual(events[-1], "driver closed")

    def test_manual_login_uses_visible_persistent_context_waits_and_closes(self) -> None:
        events = []
        page = FakePage()
        context = SimpleNamespace(route=lambda *args: None, unroute=lambda *args: None, new_page=lambda: page, close=lambda: events.append("context closed"))

        def launch_persistent(**kwargs):
            events.append(("persistent", kwargs))
            return context

        class Manager:
            def __enter__(self):
                return SimpleNamespace(chromium=SimpleNamespace(
                    launch_persistent_context=launch_persistent))

            def __exit__(self, *args):
                events.append("driver closed")

        module = ModuleType("playwright.sync_api")
        module.sync_playwright = Manager
        profile_dir = self.workspace.parent / "manual-login-profile"
        with patch("manual_ops_core.capture.has_playwright", return_value=True), patch.dict(
            sys.modules, {"playwright.sync_api": module}
        ):
            result = open_manual_login_session(
                profile_dir, url="https://example.test/login", channel="chrome",
                wait_callback=lambda: events.append("waited"),
            )
        options = events[0][1]
        self.assertIs(options["headless"], False)
        self.assertEqual(options["channel"], "chrome")
        self.assertEqual(options["viewport"], {"width": 1280, "height": 720})
        self.assertEqual(events[-3:], ["waited", "context closed", "driver closed"])
        self.assertEqual(result["status"], "saved")

        with self.assertRaises(CaptureError):
            open_manual_login_session(REPO_ROOT / "browser-profile", url="https://example.test")

    def test_observed_action_requires_executed_action_and_rejects_non_live_types(self) -> None:
        with self.assertRaisesRegex(CaptureError, "observed_action"):
            self.capture(evidence_type="observed_action")
        with self.assertRaisesRegex(CaptureError, "external_doc"):
            self.capture(evidence_type="external_doc")
        doc = self.capture(evidence_type="observed_action", action_executed=True)
        self.assertEqual(doc["evidence_type"], "observed_action")

        with self.assertRaisesRegex(CaptureError, "click_selector"):
            capture_live_url(
                self.workspace, url="http://127.0.0.1/demo", output_raw_path=self.output,
                selectors=SELECTORS, evidence_type="observed_action", click_selectors=None, **IDS,
            )

    def test_operation_write_classification_cannot_be_downgraded(self) -> None:
        write_op = {
            "operation_id": "OP-000001",
            "action_category": "create",
            "requires_write": True,
        }
        with self.assertRaises(CapturePolicyError):
            capture_live_url(
                self.workspace, url="http://127.0.0.1/demo", output_raw_path=self.output,
                selectors=SELECTORS, scope=make_scope(), operation=write_op,
                action_category="query", requires_write=False, **IDS,
            )


@unittest.skipUnless(has_playwright(), "playwright not installed")
class LiveCaptureTests(unittest.TestCase):
    def test_demo_css_pixels_at_double_device_scale_and_image_pipeline(self) -> None:
        server = create_server(host="127.0.0.1", port=0, default_mode="read_only")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                workspace = Path(tmp)
                raw = workspace / "raw.png"
                doc = capture_live_url(
                    workspace, url=f"http://127.0.0.1:{server.server_port}/", output_raw_path=raw,
                    selectors=SELECTORS, device_scale_factor=2, viewport_width=1280, viewport_height=720,
                    click_selectors=["[data-testid='tab-limits']"], scope=make_scope(), **IDS,
                )
                with Image.open(raw) as image:
                    self.assertEqual(image.size, (1280, 720))
                entry = process_image_pipeline(
                    workspace, raw_path=raw, output_path=workspace / "marked.png",
                    annotations=[{"bbox": box["bbox"], "label": box["label"]} for box in doc["dom_boxes"]],
                )
                updated = attach_derived_image(doc, entry)
                self.assertEqual(validate_document("evidence", updated), [])
                self.assertEqual(entry["parent_sha256"], doc["raw_image"]["sha256"])

                capture_live_url(
                    workspace, url=f"http://127.0.0.1:{server.server_port}/",
                    output_raw_path=workspace / "form.png",
                    selectors=[{"selector": "[data-testid='btn-submit-create']", "label": "Submit"}],
                    click_selectors=["[data-testid='btn-new-limit']"], scope=make_scope(), **IDS,
                )
                # Inspecting the form does not authorize its submit button.
                with self.assertRaises(CapturePolicyError):
                    capture_live_url(
                        workspace, url=f"http://127.0.0.1:{server.server_port}/",
                        output_raw_path=workspace / "blocked.png",
                        selectors=SELECTORS,
                        click_selectors=[
                            "[data-testid='btn-new-limit']",
                            "[data-testid='btn-submit-create']",
                        ],
                        scope=make_scope(),
                        action_category="query",
                        requires_write=False,
                        **IDS,
                    )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
