"""Unit and synthetic-image tests for phonestream.perception.ocr."""

from __future__ import annotations

import builtins
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont

from phonestream.perception import ocr


def _has_apple_vision() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Foundation  # noqa: F401
        import Vision  # noqa: F401
    except ImportError:
        return False
    return True


def _make_rect(x: float, y: float, w: float, h: float) -> Any:
    origin = types.SimpleNamespace(x=x, y=y)
    size = types.SimpleNamespace(width=w, height=h)
    return types.SimpleNamespace(origin=origin, size=size)


class _FakeCandidate:
    def __init__(self, text: str, confidence: float) -> None:
        self._text = text
        self._confidence = confidence

    def string(self) -> str:
        return self._text

    def confidence(self) -> float:
        return self._confidence


class _FakeObservation:
    def __init__(self, text: str, confidence: float, bbox: Any) -> None:
        self._candidate = _FakeCandidate(text, confidence)
        self._bbox = bbox

    def topCandidates_(self, count: int) -> list[_FakeCandidate]:
        return [self._candidate][:count]

    def boundingBox(self) -> Any:
        return self._bbox


def _install_fake_vision(
    monkeypatch: pytest.MonkeyPatch,
    observations: list[Any] | None = None,
    perform_result: tuple[bool, Any] = (True, None),
    handler_returns_none: bool = False,
) -> dict[str, Any]:
    """Install fake Foundation/Vision modules into sys.modules and capture config."""
    state: dict[str, Any] = {}

    class _FakeNSData:
        @staticmethod
        def dataWithBytes_length_(data: bytes, length: int) -> bytes:
            state["data_len"] = length
            return data

    class _FakeRequest:
        @classmethod
        def alloc(cls) -> _FakeRequest:
            return cls()

        def init(self) -> _FakeRequest:
            return self

        def setRecognitionLevel_(self, level: Any) -> None:
            state["level"] = level

        def setRecognitionLanguages_(self, langs: list[str]) -> None:
            state["languages"] = list(langs)

        def setUsesLanguageCorrection_(self, flag: bool) -> None:
            state["language_correction"] = flag

        def setAutomaticallyDetectsLanguage_(self, flag: bool) -> None:
            state["auto_detect"] = flag

        def results(self) -> list[Any] | None:
            return observations

    class _FakeHandler:
        @classmethod
        def alloc(cls) -> _FakeHandler:
            return cls()

        def initWithData_options_(self, ns_data: Any, options: Any) -> _FakeHandler | None:
            state["handler_ns_data"] = ns_data
            if handler_returns_none:
                return None
            return self

        def performRequests_error_(self, requests: list[Any], err: Any) -> tuple[bool, Any]:
            state["performed_requests"] = requests
            return perform_result

    fake_foundation = types.ModuleType("Foundation")
    fake_foundation.NSData = _FakeNSData  # type: ignore[attr-defined]

    fake_vision = types.ModuleType("Vision")
    fake_vision.VNRequestTextRecognitionLevelAccurate = 1  # type: ignore[attr-defined]
    fake_vision.VNRecognizeTextRequest = _FakeRequest  # type: ignore[attr-defined]
    fake_vision.VNImageRequestHandler = _FakeHandler  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "Foundation", fake_foundation)
    monkeypatch.setitem(sys.modules, "Vision", fake_vision)
    monkeypatch.setattr(ocr.sys, "platform", "darwin")
    return state


def test_invalid_inputs_raise_ocr_error() -> None:
    with pytest.raises(ocr.OcrError):
        ocr.read(None)  # type: ignore[arg-type]

    with pytest.raises(ocr.OcrError):
        ocr.read("not-an-image")  # type: ignore[arg-type]

    zero_img = Image.new("RGB", (0, 100), color="white")
    with pytest.raises(ocr.OcrError):
        ocr.read(zero_img)


def test_macos_vision_mock_chinese_english_and_coordinates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Bottom-left normalized coords:
    # - Top banner: y in [0.85, 0.95] -> top-left y in [50, 150] on 1000px height
    # - Bottom button: y in [0.05, 0.15] -> top-left y in [850, 950] on 1000px height
    observations = [
        _FakeObservation("加入购物车", 0.98, _make_rect(0.5, 0.05, 0.4, 0.10)),
        _FakeObservation("  PhoneStream  ", 0.92, _make_rect(0.1, 0.85, 0.3, 0.10)),
        _FakeObservation("   ", 0.50, _make_rect(0.0, 0.0, 0.1, 0.1)),
    ]
    state = _install_fake_vision(monkeypatch, observations=observations)

    img = Image.new("RGB", (500, 1000), color="white")
    results = ocr.read(img)

    assert state["level"] == 1
    assert state["languages"] == ["zh-Hans", "zh-Hant", "en-US"]
    assert state["language_correction"] is True
    assert state["auto_detect"] is True
    assert state["data_len"] > 0

    assert results == [
        {"text": "PhoneStream", "bounds": [50, 50, 200, 150], "confidence": 0.92},
        {"text": "加入购物车", "bounds": [250, 850, 450, 950], "confidence": 0.98},
    ]
    for item in results:
        assert isinstance(item["text"], str)
        assert isinstance(item["confidence"], float)
        assert len(item["bounds"]) == 4
        assert all(isinstance(v, int) for v in item["bounds"])


def test_macos_vision_blank_image_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_vision(monkeypatch, observations=[])
    img = Image.new("L", (200, 100), color=255)
    assert ocr.read(img) == []


def test_macos_vision_failure_raises_ocr_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_vision(monkeypatch, observations=[], perform_result=(False, "Vision failed"))
    img = Image.new("RGB", (200, 100), color="white")
    with pytest.raises(ocr.OcrError, match="Apple Vision OCR failed"):
        ocr.read(img)


def test_macos_vision_none_handler_raises_ocr_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_vision(monkeypatch, handler_returns_none=True)
    img = Image.new("RGB", (200, 100), color="white")
    with pytest.raises(ocr.OcrError, match="VNImageRequestHandler"):
        ocr.read(img)


def test_rapidocr_mock_linux_chinese_english_and_clamping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ocr.sys, "platform", "linux")
    monkeypatch.setattr(ocr, "_rapidocr_engine", None)

    captured: dict[str, Any] = {}

    class _FakeRapidOCR:
        def __call__(self, img: Any) -> tuple[list[Any], list[float]]:
            captured["mode"] = img.mode
            return (
                [
                    (
                        [[200.4, 300.2], [420.6, 299.8], [420.1, 350.7], [199.9, 351.2]],
                        "微信支付",
                        0.96,
                    ),
                    (
                        [[-5.0, 10.0], [120.0, 10.0], [120.0, 45.0], [-5.0, 45.0]],
                        "Settings",
                        1.2,  # should clamp to 1.0
                    ),
                    (
                        [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]],
                        "   ",
                        0.5,
                    ),
                ],
                [0.01, 0.01, 0.02],
            )

    fake_mod = types.ModuleType("rapidocr_onnxruntime")
    fake_mod.RapidOCR = _FakeRapidOCR  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", fake_mod)

    img = Image.new("L", (400, 400), color=255)
    results = ocr.read(img)

    assert captured["mode"] == "RGB"
    assert results == [
        {"text": "Settings", "bounds": [0, 10, 120, 45], "confidence": 1.0},
        {"text": "微信支付", "bounds": [200, 300, 400, 351], "confidence": 0.96},
    ]


def test_rapidocr_blank_image_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr.sys, "platform", "linux")
    monkeypatch.setattr(ocr, "_rapidocr_engine", lambda _img: (None, None))
    img = Image.new("RGB", (300, 200), color="white")
    assert ocr.read(img) == []


def test_rapidocr_inference_error_raises_ocr_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr.sys, "platform", "linux")

    def _boom(_img: Any) -> Any:
        raise RuntimeError("onnx runtime crash")

    monkeypatch.setattr(ocr, "_rapidocr_engine", _boom)
    img = Image.new("RGB", (300, 200), color="white")
    with pytest.raises(ocr.OcrError, match="RapidOCR inference failed"):
        ocr.read(img)


def test_rapidocr_missing_dependency_raises_ocr_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr.sys, "platform", "linux")
    monkeypatch.setattr(ocr, "_rapidocr_engine", None)
    monkeypatch.delitem(sys.modules, "rapidocr_onnxruntime", raising=False)

    real_import = builtins.__import__

    def _fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "rapidocr_onnxruntime":
            raise ImportError("No module named 'rapidocr_onnxruntime'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    img = Image.new("RGB", (200, 100), color="white")
    with pytest.raises(ocr.OcrError, match="rapidocr-onnxruntime"):
        ocr.read(img)


def _load_font(candidates: list[str], size: int) -> Any:
    for font_path in candidates:
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=size)
            except OSError:
                continue
    return None


@pytest.mark.skipif(not _has_apple_vision(), reason="Requires macOS with pyobjc-framework-Vision")
def test_macos_vision_real_synthetic_image() -> None:
    width, height = 800, 320
    img = Image.new("RGB", (width, height), color="white")
    draw = ImageDraw.Draw(img)

    en_font = _load_font(
        [
            "/System/Library/Fonts/Helvetica.ttc",
            "/System/Library/Fonts/SFNS.ttf",
            "/Library/Fonts/Arial.ttf",
        ],
        size=48,
    )
    if en_font is None:
        en_font = ImageFont.load_default(size=48)

    zh_font = _load_font(
        [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
        ],
        size=48,
    )

    draw.text((40, 40), "PhoneStream 2026", fill="black", font=en_font)
    if zh_font is not None:
        draw.text((40, 170), "搜索设置", fill="black", font=zh_font)

    results = ocr.read(img)
    assert len(results) >= 1

    joined = " ".join(item["text"] for item in results)
    assert "phonestream" in joined.lower()
    if zh_font is not None:
        assert "搜索" in joined or "设置" in joined

    for item in results:
        x1, y1, x2, y2 = item["bounds"]
        assert isinstance(item["text"], str) and item["text"]
        assert all(isinstance(v, int) for v in item["bounds"])
        assert 0 <= x1 < x2 <= width
        assert 0 <= y1 < y2 <= height
        assert isinstance(item["confidence"], float)
        assert 0.0 <= item["confidence"] <= 1.0

    # Blank synthetic image should cleanly return []
    blank = Image.new("RGB", (320, 160), color="white")
    assert ocr.read(blank) == []
