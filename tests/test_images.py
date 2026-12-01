"""Image integrity, field annotations, and optional transformations."""

from __future__ import annotations

import copy
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core.contracts import validate_document
from manual_ops_core.images import (
    ImageIntegrityError,
    attach_derived_image,
    ensure_workspace_relative,
    process_image_pipeline,
    sha256_file,
    transform_bbox_for_crop,
    validate_field_boxes,
    verify_png_image,
)

try:
    from tests.test_contracts import make_evidence
except ImportError:
    from test_contracts import make_evidence


def annotation(x=20, y=20, width=20, height=15, **extra):
    return {"bbox": {"x": x, "y": y, "width": width, "height": height}, "label": "Field", **extra}


class ImageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.raw = self.workspace / "raw.png"
        self.output = self.workspace / "marked.png"
        with Image.new("RGB", (100, 100), (250, 250, 250)) as image:
            image.save(self.raw)

    def process(self, **overrides):
        args = {"raw_path": self.raw, "output_path": self.output, "annotations": [annotation()]}
        args.update(overrides)
        return process_image_pipeline(self.workspace, **args)

    def evidence(self):
        width, height, digest = verify_png_image(self.raw)
        return make_evidence(
            viewport={"width": width, "height": height, "device_scale_factor": 1},
            raw_image={"path": "raw.png", "sha256": digest, "width": width, "height": height},
            derived_images=[],
            dom_boxes=[],
        )

    def test_plain_red_outline_preserves_source_and_passes_contract(self) -> None:
        before = self.raw.read_bytes()
        annotations = [annotation(stroke_px=2)]
        original_annotations = copy.deepcopy(annotations)
        entry = self.process(annotations=annotations)
        self.assertEqual(self.raw.read_bytes(), before)
        self.assertEqual(sha256_file(self.raw), hashlib.sha256(before).hexdigest())
        self.assertEqual(entry["parent_sha256"], sha256_file(self.raw))
        self.assertEqual(entry["sha256"], sha256_file(self.output))
        self.assertEqual(entry["kind"], "annotated")
        self.assertEqual(entry["path"], "marked.png")
        self.assertEqual(entry["redactions"], [])
        self.assertIsNone(entry["crop"])
        self.assertEqual(entry["annotations"], original_annotations)
        self.assertEqual(annotations, original_annotations)
        with Image.open(self.output) as image:
            self.assertEqual(image.getpixel((18, 18)), (220, 0, 0))
            self.assertEqual(image.getpixel((18, 19)), (220, 0, 0))
            self.assertEqual(image.getpixel((30, 27)), (250, 250, 250))
            self.assertEqual(image.getpixel((0, 0)), (250, 250, 250))
        evidence = self.evidence()
        updated = attach_derived_image(evidence, entry)
        self.assertEqual(validate_document("evidence", updated), [])
        self.assertEqual(evidence["derived_images"], [])
        updated["derived_images"][0]["annotations"][0]["label"] = "Changed"
        self.assertEqual(entry["annotations"][0]["label"], "Field")

    def test_redaction_blurs_only_requested_region(self) -> None:
        with Image.new("RGB", (100, 100), (250, 250, 250)) as image:
            for x in range(50, 80):
                for y in range(50, 80):
                    image.putpixel((x, y), (0, 0, 0) if x % 2 else (255, 255, 255))
            image.save(self.raw)
        digest = sha256_file(self.raw)
        region = {"x": 50, "y": 50, "width": 30, "height": 30}
        entry = self.process(redactions=[region])
        with Image.open(self.raw) as raw, Image.open(self.output) as marked:
            self.assertNotEqual(raw.getpixel((60, 60)), marked.getpixel((60, 60)))
            self.assertEqual(raw.crop((45, 50, 50, 80)).tobytes(), marked.crop((45, 50, 50, 80)).tobytes())
            self.assertEqual(raw.crop((80, 50, 90, 80)).tobytes(), marked.crop((80, 50, 90, 80)).tobytes())
        self.assertEqual(entry["redactions"], [region])
        self.assertEqual(sha256_file(self.raw), digest)
        self.assertEqual(validate_document("evidence", attach_derived_image(self.evidence(), entry)), [])

    def test_crop_translates_fractional_boxes_without_mutating_input(self) -> None:
        crop = {"x": 10, "y": 12, "width": 60, "height": 50}
        boxes = [annotation(x=20.25, y=22.5, width=15.5, height=10.25)]
        before = copy.deepcopy(boxes)
        entry = self.process(crop=crop, annotations=boxes)
        self.assertEqual((entry["width"], entry["height"]), (60, 50))
        self.assertEqual(entry["crop"], crop)
        self.assertEqual(entry["annotations"][0]["bbox"], {
            "x": 10.25, "y": 10.5, "width": 15.5, "height": 10.25,
        })
        self.assertEqual(boxes, before)
        self.assertEqual(validate_document("evidence", attach_derived_image(self.evidence(), entry)), [])
        shifted = transform_bbox_for_crop(
            {"x": 10.5, "y": 12.75, "width": 5.25, "height": 4.5},
            {"x": 10.25, "y": 12.5, "width": 30.5, "height": 20.5},
        )
        self.assertEqual(shifted, {"x": 0.25, "y": 0.25, "width": 5.25, "height": 4.5})

    def test_crop_and_redaction_are_applied_in_source_coordinates(self) -> None:
        with Image.new("RGB", (100, 100), "white") as image:
            image.putpixel((60, 60), (0, 0, 0))
            image.save(self.raw)
        entry = self.process(
            crop={"x": 40, "y": 40, "width": 50, "height": 50},
            redactions=[{"x": 50, "y": 50, "width": 25, "height": 25}],
            annotations=[annotation(x=42, y=42, width=5, height=5)],
        )
        with Image.open(self.output) as image:
            self.assertNotEqual(image.getpixel((20, 20)), (0, 0, 0))
        self.assertEqual(validate_document("evidence", attach_derived_image(self.evidence(), entry)), [])

    def test_rejects_invalid_annotation_counts_geometry_area_and_strokes(self) -> None:
        cases = [
            [], [annotation(), annotation(), annotation()],
            [annotation(x=0, y=0, width=61, height=100)],
            [annotation(x=0, y=0, width=40, height=100), annotation(x=60, y=0, width=40, height=100)],
            [annotation(x=-1)], [annotation(y=-1)], [annotation(width=0)], [annotation(height=-1)],
            [annotation(x=90)], [annotation(y=95)], [annotation(stroke_px=1)],
            [annotation(stroke_px=2.5)], [annotation(stroke_px=True)],
            [annotation(x=float("nan"))], [annotation(width=float("inf"))],
        ]
        for boxes in cases:
            with self.subTest(boxes=boxes), self.assertRaises(ImageIntegrityError):
                self.process(annotations=boxes)
        self.assertFalse(self.output.exists())
        # Equality at the area limits is allowed, including overlapping rectangles.
        validate_field_boxes([annotation(x=0, y=0, width=60, height=100)], 100, 100)
        validate_field_boxes([
            annotation(x=0, y=0, width=35, height=100),
            annotation(x=65, y=0, width=35, height=100),
        ], 100, 100)

    def test_rejects_out_of_bounds_crops_redactions_and_crop_annotations(self) -> None:
        for rect in (
            {"x": -1, "y": 0, "width": 10, "height": 10},
            {"x": 0, "y": 0, "width": 0, "height": 10},
            {"x": 95, "y": 0, "width": 10, "height": 10},
            {"x": 0, "y": 95, "width": 10, "height": 10},
        ):
            for kwargs in ({"crop": rect}, {"redactions": [rect]}):
                with self.subTest(kwargs=kwargs), self.assertRaises(ImageIntegrityError):
                    self.process(**kwargs)
        for box in (annotation(x=5), annotation(x=60), annotation(y=5), annotation(y=60)):
            with self.subTest(box=box), self.assertRaises(ImageIntegrityError):
                self.process(crop={"x": 10, "y": 10, "width": 50, "height": 50}, annotations=[box])

    def test_red_outline_padding_clamps_to_image_edges(self) -> None:
        self.process(annotations=[annotation(x=0, y=0, width=10, height=10)], pad_px=5)
        with Image.open(self.output) as image:
            self.assertEqual(image.getpixel((0, 0)), (220, 0, 0))
            self.assertEqual(image.getpixel((7, 7)), (250, 250, 250))
        second = self.workspace / "lower-edge.png"
        self.process(annotations=[annotation(x=90, y=90, width=10, height=10)], pad_px=5, output_path=second)
        with Image.open(second) as image:
            self.assertEqual(image.getpixel((99, 99)), (220, 0, 0))

    def test_rejects_path_traversal_symlinks_and_raw_overwrite(self) -> None:
        workspace = self.workspace / "workspace"
        workspace.mkdir()
        before = self.raw.read_bytes()
        for kwargs in (
            {"raw_path": self.raw, "output_path": workspace / "marked.png"},
            {"raw_path": workspace / "raw.png", "output_path": workspace / ".." / "marked.png"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ImageIntegrityError):
                process_image_pipeline(workspace, annotations=[annotation()], **kwargs)
        with self.assertRaises(ImageIntegrityError):
            self.process(output_path=self.raw)
        link = workspace / "outside"
        link.symlink_to(self.workspace, target_is_directory=True)
        with self.assertRaises(ImageIntegrityError):
            ensure_workspace_relative(workspace, link / "raw.png")
        alias = self.workspace / "alias.png"
        alias.symlink_to(self.raw)
        with self.assertRaises(ImageIntegrityError):
            self.process(output_path=alias)
        self.assertEqual(self.raw.read_bytes(), before)

    def test_rejects_missing_non_png_and_truncated_files(self) -> None:
        bad = self.workspace / "bad.png"
        with self.assertRaises(ImageIntegrityError):
            verify_png_image(bad)
        for content in (b"not an image", b"\x89PNG\r\n\x1a\n", self.raw.read_bytes()[:50]):
            bad.write_bytes(content)
            with self.subTest(content=content[:8]), self.assertRaises(ImageIntegrityError):
                verify_png_image(bad)
        with Image.new("RGB", (10, 10), "white") as image:
            image.save(bad, format="JPEG")
        with self.assertRaises(ImageIntegrityError):
            self.process(raw_path=bad)

    def test_invalid_settings_and_attachment_fail_without_mutation(self) -> None:
        for kwargs in ({"stroke_px": 4}, {"pad_px": -1}, {"blur_radius": -1},
                       {"annotations": [annotation(label="")]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ImageIntegrityError):
                self.process(**kwargs)
        entry = self.process()
        entry["parent_sha256"] = "f" * 64
        evidence = self.evidence()
        original = copy.deepcopy(evidence)
        with self.assertRaises(ImageIntegrityError):
            attach_derived_image(evidence, entry)
        self.assertEqual(evidence, original)

    def test_existing_derived_output_is_immutable(self) -> None:
        self.process()
        before = self.output.read_bytes()
        with self.assertRaises(ImageIntegrityError):
            self.process()
        self.assertEqual(self.output.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.workspace.iterdir()), ["marked.png", "raw.png"])

    def test_unsupported_links_fallback_and_dangling_symlink(self):
        import errno
        with patch("manual_ops_core.images.os.link", side_effect=OSError(errno.EOPNOTSUPP, "unavailable")):
            self.assertEqual(self.process()["sha256"], sha256_file(self.output))
        link = self.workspace / "alias.png"
        link.symlink_to(self.workspace / "absent.png")
        with self.assertRaises(ImageIntegrityError):
            self.process(output_path=link)
        self.assertTrue(link.is_symlink())
        self.assertFalse(link.exists())

    def test_detects_raw_tampering_during_processing(self) -> None:
        from manual_ops_core import images
        verify = images.verify_png_image

        def tamper(path):
            result = verify(path)
            if path != self.raw:
                with Image.new("RGB", (100, 100), "black") as changed:
                    changed.save(self.raw)
            return result

        with (
            patch("manual_ops_core.images.verify_png_image", side_effect=tamper),
            self.assertRaisesRegex(ImageIntegrityError, "changed"),
        ):
            self.process()

    def test_fractional_annotation_at_last_pixel_with_zero_padding(self) -> None:
        self.process(annotations=[annotation(x=99.75, y=99.75, width=0.25, height=0.25)], pad_px=0)
        with Image.open(self.output) as image:
            self.assertEqual(image.getpixel((99, 99)), (220, 0, 0))

    def test_missing_bbox_and_malformed_evidence_raise_integrity_error(self) -> None:
        with self.assertRaises(ImageIntegrityError):
            self.process(annotations=[{"label": "Field"}])
        entry = self.process()
        evidence = self.evidence()
        evidence["derived_images"] = None
        with self.assertRaises(ImageIntegrityError):
            attach_derived_image(evidence, entry)
        self.assertIsNone(evidence["derived_images"])


if __name__ == "__main__":
    unittest.main()
