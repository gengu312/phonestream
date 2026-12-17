"""Local OCR backend for PhoneStream perception.

Uses Apple Vision (PyObjC) on macOS for fast Chinese/English recognition, and
RapidOCR (ONNX Runtime) on Linux/Windows.
"""

from __future__ import annotations

import io
import sys
import threading
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL import Image

DEFAULT_VISION_LANGUAGES: tuple[str, ...] = ("zh-Hans", "zh-Hant", "en-US")

_rapidocr_lock = threading.Lock()
_rapidocr_engine: Any = None


class OcrError(RuntimeError):
    """Raised when OCR initialization, input validation, or recognition fails."""


def _validate_image(image: Any) -> tuple[int, int]:
    """Validate that *image* is a non-empty PIL Image and return (width, height)."""
    if image is None or not hasattr(image, "size") or not hasattr(image, "save"):
        raise OcrError("OCR input must be a PIL.Image.Image instance.")

    try:
        from PIL import Image as pil_image_mod
    except ImportError:
        pil_image_mod = None

    if pil_image_mod is not None and not isinstance(image, pil_image_mod.Image):
        raise OcrError(f"OCR input must be a PIL.Image.Image instance, got {type(image).__name__}.")

    try:
        width, height = image.size
        width = int(width)
        height = int(height)
    except Exception as exc:
        raise OcrError(f"Invalid image dimensions: {exc}") from exc

    if width <= 0 or height <= 0:
        raise OcrError(f"Image dimensions must be positive, got ({width}, {height}).")

    return width, height


def _to_rgb_image(image: Image.Image) -> Image.Image:
    """Return an 8-bit RGB/RGBA image safe for BMP encoding and OCR backends."""
    mode = getattr(image, "mode", None)
    if mode == "RGB":
        return image
    try:
        return image.convert("RGB")
    except Exception as exc:
        raise OcrError(f"Failed to convert image from mode {mode!r} to RGB: {exc}") from exc


def _encode_bitmap(image: Image.Image) -> bytes:
    """Encode a PIL Image to BMP bytes in memory."""
    buf = io.BytesIO()
    try:
        _to_rgb_image(image).save(buf, format="BMP")
    except OcrError:
        raise
    except Exception as exc:
        raise OcrError(f"Failed to encode image as BMP: {exc}") from exc
    return buf.getvalue()


def _clamp_bounds(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    width: int,
    height: int,
) -> list[int]:
    """Round and clamp floating-point coordinates to integer top-left pixel bounds."""
    ix1 = max(0, min(width, int(round(x1))))
    iy1 = max(0, min(height, int(round(y1))))
    ix2 = max(ix1, min(width, int(round(x2))))
    iy2 = max(iy1, min(height, int(round(y2))))
    return [ix1, iy1, ix2, iy2]


def _clamp_confidence(value: Any) -> float:
    """Convert confidence score to float clamped to [0.0, 1.0]."""
    score = float(value)
    if score < 0.0:
        return 0.0
    if score > 1.0:
        return 1.0
    return score


def _vision_bbox_to_bounds(bbox: Any, width: int, height: int) -> list[int]:
    """Convert Vision normalized bottom-left CGRect to integer top-left [x1, y1, x2, y2]."""
    nx = float(bbox.origin.x)
    ny = float(bbox.origin.y)
    nw = float(bbox.size.width)
    nh = float(bbox.size.height)

    x1 = nx * width
    x2 = (nx + nw) * width
    y1 = (1.0 - (ny + nh)) * height
    y2 = (1.0 - ny) * height
    return _clamp_bounds(x1, y1, x2, y2, width, height)


def _polygon_to_bounds(polygon: Any, width: int, height: int) -> list[int]:
    """Convert a RapidOCR 4-point polygon to integer top-left [x1, y1, x2, y2]."""
    xs = [float(pt[0]) for pt in polygon]
    ys = [float(pt[1]) for pt in polygon]
    if not xs or not ys:
        raise OcrError("RapidOCR returned an empty bounding polygon.")
    return _clamp_bounds(min(xs), min(ys), max(xs), max(ys), width, height)


def _read_macos_vision(image: Image.Image, width: int, height: int) -> list[dict[str, Any]]:
    """Run Chinese + English OCR on macOS via Apple Vision (PyObjC)."""
    try:
        import Foundation
        import Vision
    except ImportError as exc:
        raise OcrError("Apple Vision OCR requires pyobjc-framework-Vision on macOS.") from exc

    try:
        import objc

        pool_ctx = objc.autorelease_pool()
    except ImportError:
        pool_ctx = nullcontext()

    bitmap = _encode_bitmap(image)

    with pool_ctx:
        try:
            ns_data = Foundation.NSData.dataWithBytes_length_(bitmap, len(bitmap))
            if ns_data is None:
                raise OcrError("Failed to create NSData buffer from image.")

            request = Vision.VNRecognizeTextRequest.alloc().init()
            if request is None:
                raise OcrError("Failed to create VNRecognizeTextRequest.")

            request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
            request.setRecognitionLanguages_(list(DEFAULT_VISION_LANGUAGES))
            request.setUsesLanguageCorrection_(True)
            if hasattr(request, "setAutomaticallyDetectsLanguage_"):
                request.setAutomaticallyDetectsLanguage_(True)

            handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(ns_data, None)
            if handler is None:
                raise OcrError("Failed to create VNImageRequestHandler.")

            success, error = handler.performRequests_error_([request], None)
            if not success or error is not None:
                raise OcrError(f"Apple Vision OCR failed: {error}")

            observations = request.results() or []
            items: list[dict[str, Any]] = []
            for obs in observations:
                candidates = obs.topCandidates_(1)
                if not candidates:
                    continue
                top = candidates[0]
                text = str(top.string()).strip()
                if not text:
                    continue
                bounds = _vision_bbox_to_bounds(obs.boundingBox(), width, height)
                confidence = _clamp_confidence(top.confidence())
                items.append(
                    {
                        "text": text,
                        "bounds": bounds,
                        "confidence": confidence,
                    }
                )
        except OcrError:
            raise
        except Exception as exc:
            raise OcrError(f"Apple Vision OCR error: {exc}") from exc

    items.sort(key=lambda item: (item["bounds"][1], item["bounds"][0]))
    return items


def _get_rapidocr_engine() -> Any:
    """Lazily initialize and cache the RapidOCR ONNX engine."""
    global _rapidocr_engine
    if _rapidocr_engine is not None:
        return _rapidocr_engine

    with _rapidocr_lock:
        if _rapidocr_engine is not None:
            return _rapidocr_engine
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise OcrError(
                "Cross-platform OCR requires rapidocr-onnxruntime on non-macOS platforms."
            ) from exc
        try:
            _rapidocr_engine = RapidOCR()
        except Exception as exc:
            raise OcrError(f"Failed to initialize RapidOCR engine: {exc}") from exc
        return _rapidocr_engine


def _read_rapidocr(image: Image.Image, width: int, height: int) -> list[dict[str, Any]]:
    """Run local OCR on Linux/Windows via rapidocr_onnxruntime."""
    engine = _get_rapidocr_engine()
    rgb_image = _to_rgb_image(image)
    try:
        output = engine(rgb_image)
    except Exception as exc:
        raise OcrError(f"RapidOCR inference failed: {exc}") from exc

    if isinstance(output, tuple) and len(output) >= 1:
        raw_results = output[0]
    else:
        raw_results = output

    if not raw_results:
        return []

    items: list[dict[str, Any]] = []
    try:
        for entry in raw_results:
            polygon, raw_text, score = entry
            text = str(raw_text).strip()
            if not text:
                continue
            bounds = _polygon_to_bounds(polygon, width, height)
            confidence = _clamp_confidence(score)
            items.append(
                {
                    "text": text,
                    "bounds": bounds,
                    "confidence": confidence,
                }
            )
    except OcrError:
        raise
    except Exception as exc:
        raise OcrError(f"Malformed RapidOCR output: {exc}") from exc

    items.sort(key=lambda item: (item["bounds"][1], item["bounds"][0]))
    return items


def read(image: Image.Image) -> list[dict[str, Any]]:
    """Recognize text and bounding boxes in *image*.

    Args:
        image: A Pillow ``PIL.Image.Image`` instance.

    Returns:
        A list of dicts sorted in top-to-bottom, left-to-right reading order,
        each with keys:
        - ``text`` (``str``): Recognized text string.
        - ``bounds`` (``list[int]``): ``[x1, y1, x2, y2]`` in top-left pixel coordinates.
        - ``confidence`` (``float``): Confidence score in ``[0.0, 1.0]``.

    Raises:
        OcrError: If the image is invalid or the OCR backend fails.
    """
    width, height = _validate_image(image)
    if sys.platform == "darwin":
        from phonestream.transport.device import scaled

        reduced = scaled(image, 600)
        result = _read_macos_vision(reduced, width, height)
        return result
    return _read_rapidocr(image, width, height)


__all__ = ["DEFAULT_VISION_LANGUAGES", "OcrError", "read"]
