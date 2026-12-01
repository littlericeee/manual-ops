"""PNG integrity and atomic, field-level image transformations."""

from __future__ import annotations

import errno
import hashlib
import math
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

from manual_ops_core import EXIT_INTEGRITY, workspace_lock
from manual_ops_core.contracts import (
    MAX_ANNOTATIONS_PER_IMAGE,
    MAX_SINGLE_ANNOTATION_RATIO,
    MAX_TOTAL_ANNOTATION_RATIO,
    validate_document,
)


class ImageIntegrityError(Exception):
    """An image or its provenance failed validation."""

    exit_code = EXIT_INTEGRITY


def sha256_file(path: Path) -> str:
    """Hash a file without loading its contents into memory."""
    try:
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()
    except OSError as exc:
        raise ImageIntegrityError("Cannot hash image file.") from exc


def verify_png_image(path: Path) -> tuple[int, int, str]:
    """Check the PNG signature, chunk integrity, and complete pixel decoding."""
    try:
        with path.open("rb") as source:
            if source.read(8) != b"\x89PNG\r\n\x1a\n":
                raise ImageIntegrityError("Image is not a PNG.")
        with Image.open(path) as image:
            if image.format != "PNG":
                raise ImageIntegrityError("Image is not a PNG.")
            image.verify()
        with Image.open(path) as image:
            image.load()
            width, height = image.size
        return width, height, sha256_file(path)
    except ImageIntegrityError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ImageIntegrityError("PNG integrity check failed.") from exc


def ensure_workspace_relative(workspace_dir: Path, path: Path) -> str:
    """Resolve symlinks before requiring a path to stay inside its workspace."""
    try:
        workspace = workspace_dir.resolve()
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace):
            raise ImageIntegrityError("Image path is outside the workspace.")
        relative = resolved.relative_to(workspace).as_posix()
        if "\\" in relative:
            raise ImageIntegrityError("Image path must use POSIX separators.")
        return relative
    except (OSError, RuntimeError, ValueError) as exc:
        raise ImageIntegrityError("Cannot resolve image path.") from exc


def publish_new_image(workspace: Path, temporary: Path, output: Path) -> None:
    """Publish verified bytes once. Callers own cleanup of the temporary name."""
    ensure_workspace_relative(workspace, output)
    try:
        os.link(temporary, output)
    except FileExistsError as exc:
        raise ImageIntegrityError("Image output already exists.") from exc
    except OSError as exc:
        if exc.errno not in {errno.EXDEV, errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM, errno.EACCES}:
            raise
        with workspace_lock(workspace):
            if output.exists() or output.is_symlink():
                raise ImageIntegrityError("Image output already exists.")
            os.replace(temporary, output)


def _bbox(rect: dict[str, Any]) -> dict[str, float]:
    """Copy finite CSS geometry, excluding booleans and invalid dimensions."""
    if not isinstance(rect, dict):
        raise ImageIntegrityError("Bounding box must be an object.")
    result: dict[str, float] = {}
    for key in ("x", "y", "width", "height"):
        value = rect.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ImageIntegrityError("Bounding box coordinates must be finite numbers.")
        if value < 0 or (key in ("width", "height") and value == 0):
            raise ImageIntegrityError("Bounding box has invalid dimensions or position.")
        result[key] = value
    return result


def _within(rect: dict[str, float], width: float, height: float) -> None:
    if rect["x"] + rect["width"] > width or rect["y"] + rect["height"] > height:
        raise ImageIntegrityError("Bounding box is outside image bounds.")


def transform_bbox_for_crop(bbox: dict[str, float], crop: dict[str, float]) -> dict[str, float]:
    """Translate a wholly contained CSS box into the crop coordinate system."""
    box, crop_box = _bbox(bbox), _bbox(crop)
    shifted = {**box, "x": box["x"] - crop_box["x"], "y": box["y"] - crop_box["y"]}
    shifted = _bbox(shifted)
    _within(shifted, crop_box["width"], crop_box["height"])
    return shifted


def _stroke(value: Any) -> None:
    if type(value) is not int or value not in (2, 3):
        raise ImageIntegrityError("Annotation stroke_px must be 2 or 3.")


def validate_field_boxes(boxes: list[dict[str, Any]], img_width: int, img_height: int) -> None:
    """Reject large page frames, excess annotations, and invalid geometry."""
    if not 1 <= len(boxes) <= MAX_ANNOTATIONS_PER_IMAGE:
        raise ImageIntegrityError(f"Require 1 to {MAX_ANNOTATIONS_PER_IMAGE} field annotations.")
    if img_width <= 0 or img_height <= 0:
        raise ImageIntegrityError("Image dimensions must be positive.")
    image_area = img_width * img_height
    total_area = 0.0
    for annotation in boxes:
        box = _bbox(annotation.get("bbox", annotation))
        _within(box, img_width, img_height)
        area = box["width"] * box["height"]
        if area / image_area > MAX_SINGLE_ANNOTATION_RATIO:
            raise ImageIntegrityError("Single annotation exceeds 60% of image area.")
        total_area += area
        if "stroke_px" in annotation:
            _stroke(annotation["stroke_px"])
    if total_area / image_area > MAX_TOTAL_ANNOTATION_RATIO:
        raise ImageIntegrityError("Combined annotations exceed 70% of image area.")


def process_image_pipeline(
    workspace_dir: Path,
    *,
    raw_path: Path,
    output_path: Path,
    annotations: list[dict[str, Any]],
    redactions: list[dict[str, float]] | None = None,
    crop: dict[str, float] | None = None,
    pad_px: int = 2,
    stroke_px: int = 3,
    blur_radius: int = 12,
) -> dict[str, Any]:
    """Blur, crop, then outline a copy while preserving the raw PNG bytes.

    Redactions and crop use source coordinates; returned annotation boxes use
    derived coordinates. Pillow quantizes fractional crop edges to pixels.
    """
    ensure_workspace_relative(workspace_dir, raw_path)
    relative_output = ensure_workspace_relative(workspace_dir, output_path)
    if output_path.exists() or output_path.is_symlink() or output_path.resolve() == raw_path.resolve():
        raise ImageIntegrityError("Derived image must not overwrite an existing path.")
    raw_path, output_path = raw_path.resolve(), output_path.resolve()
    raw_width, raw_height, raw_sha_before = verify_png_image(raw_path)
    _stroke(stroke_px)
    if type(pad_px) is not int or pad_px < 0 or type(blur_radius) is not int or blur_radius < 0:
        raise ImageIntegrityError("Padding and blur radius must be nonnegative integers.")

    redaction_boxes = [_bbox(rect) for rect in (redactions or [])]
    crop_box = _bbox(crop) if crop is not None else None
    for rect in redaction_boxes + ([crop_box] if crop_box is not None else []):
        _within(rect, raw_width, raw_height)
    normalized: list[dict[str, Any]] = []
    for item in annotations:
        box = _bbox(item.get("bbox", {}))
        _within(box, raw_width, raw_height)
        if crop_box is not None:
            box = transform_bbox_for_crop(box, crop_box)
        label = item.get("label")
        if not isinstance(label, str) or not label:
            raise ImageIntegrityError("Annotation label must be a nonempty string.")
        normalized.append({"bbox": box, "label": label, "stroke_px": item.get("stroke_px", stroke_px)})

    temporary_path = None
    try:
        with Image.open(raw_path) as source:
            image = source.convert("RGB")
        try:
            for rect in redaction_boxes:
                # Round outward so every pixel touched by a CSS redaction is blurred.
                bounds = (math.floor(rect["x"]), math.floor(rect["y"]),
                          math.ceil(rect["x"] + rect["width"]), math.ceil(rect["y"] + rect["height"]))
                with image.crop(bounds) as region, region.filter(ImageFilter.GaussianBlur(radius=blur_radius)) as blurred:
                    image.paste(blurred, bounds)
            if crop_box is not None:
                cropped = image.crop((crop_box["x"], crop_box["y"],
                                      crop_box["x"] + crop_box["width"], crop_box["y"] + crop_box["height"]))
                image.close()
                image = cropped
            validate_field_boxes(normalized, image.width, image.height)
            draw = ImageDraw.Draw(image)
            for item in normalized:
                box = item["bbox"]
                bounds = (min(image.width - 1, max(0, box["x"] - pad_px)),
                          min(image.height - 1, max(0, box["y"] - pad_px)),
                          min(image.width - 1, box["x"] + box["width"] + pad_px),
                          min(image.height - 1, box["y"] + box["height"] + pad_px))
                draw.rectangle(bounds, outline=(220, 0, 0), width=item["stroke_px"])
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=output_path.parent, suffix=".png", delete=False) as target:
                temporary_path = Path(target.name)
                image.save(target, format="PNG")
                target.flush()
                os.fsync(target.fileno())
            width, height, digest = verify_png_image(temporary_path)
        finally:
            image.close()
        if sha256_file(raw_path) != raw_sha_before:
            raise ImageIntegrityError("Raw image changed during processing.")
        publish_new_image(workspace_dir, temporary_path, output_path)
    except ImageIntegrityError:
        raise
    except (OSError, ValueError) as exc:
        raise ImageIntegrityError("Image processing failed.") from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    return {
        "kind": "annotated", "path": relative_output, "sha256": digest, "parent_sha256": raw_sha_before,
        "redactions": redaction_boxes, "crop": crop_box, "annotations": normalized, "width": width, "height": height,
    }


def attach_derived_image(evidence_doc: dict[str, Any], derived_entry: dict[str, Any]) -> dict[str, Any]:
    """Append to a detached evidence document and validate the complete chain."""
    updated = deepcopy(evidence_doc)
    derived_images = updated.setdefault("derived_images", [])
    if not isinstance(derived_images, list):
        raise ImageIntegrityError("Evidence derived_images must be an array.")
    derived_images.append(deepcopy(derived_entry))
    errors = validate_document("evidence", updated)
    if errors:
        raise ImageIntegrityError("Derived evidence failed validation: " + "; ".join(error.code for error in errors))
    return updated
