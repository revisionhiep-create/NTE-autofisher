"""Offline OCR helper using rapidocr-onnxruntime for catch dismissal and UI scanning."""

from __future__ import annotations

from dataclasses import dataclass
import re
import threading
from typing import Callable

import cv2
import numpy as np

@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float
    box: tuple[tuple[float, float], ...]
    center_x: float
    center_y: float


_ocr_lock = threading.Lock()
_ocr_engine = None


def get_ocr_engine():
    """Return a lazily initialized, process-wide RapidOCR instance."""
    global _ocr_engine
    if _ocr_engine is not None:
        return _ocr_engine
    with _ocr_lock:
        if _ocr_engine is None:
            from rapidocr_onnxruntime import RapidOCR

            _ocr_engine = RapidOCR(
                use_cls=False,
                intra_op_num_threads=2,
                inter_op_num_threads=1,
            )
    return _ocr_engine


def run_ocr(bgr: np.ndarray, max_width: int = 1000) -> list[OcrLine]:
    """Run OCR on a BGR image and return lines scaled back to original pixel coordinates."""
    if bgr is None or bgr.size == 0:
        return []

    h, w = bgr.shape[:2]
    scale = 1.0
    img = bgr
    if max_width > 0 and w > max_width:
        scale = float(max_width) / float(w)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        img = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)

    engine = get_ocr_engine()
    with _ocr_lock:
        raw_results, _elapsed = engine(img)

    if not raw_results:
        return []

    inv_scale = 1.0 / scale
    lines: list[OcrLine] = []
    for item in raw_results:
        if len(item) < 3:
            continue
        raw_box, text, conf = item[0], str(item[1]).strip(), float(item[2])
        if not text:
            continue
        pts = tuple((float(p[0]) * inv_scale, float(p[1]) * inv_scale) for p in raw_box)
        cx = sum(p[0] for p in pts) / float(len(pts))
        cy = sum(p[1] for p in pts) / float(len(pts))
        lines.append(OcrLine(text=text, confidence=conf, box=pts, center_x=cx, center_y=cy))

    lines.sort(key=lambda ln: (round(ln.center_y / 12.0), ln.center_x))
    return lines


_CATCH_PHRASES = (
    "empty area",
    "area to close",
    "area to dismiss",
    "to dismiss",
    "press empty",
    "click empty",
    "click an empty",
    "tap empty",
    "点击空白",
    "空白处关闭",
)


def is_catch_dismiss_text(text: str) -> bool:
    """Return True if text matches NTE's catch-dismiss prompt."""
    normalized = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", str(text).lower()).strip()
    return any(phrase in normalized for phrase in _CATCH_PHRASES)


def detect_catch_ocr(
    catch_crop: np.ndarray,
    ocr_fn: Callable[[np.ndarray], list[OcrLine]] | None = None,
) -> tuple[bool, str, float]:
    """Check whether the catch-dismiss prompt appears in catch_crop via OCR.

    Returns (matched, text_or_preview, confidence_pct).
    """
    if catch_crop is None or catch_crop.size == 0:
        return False, "", 0.0

    runner = ocr_fn if ocr_fn is not None else (lambda img: run_ocr(img, max_width=800))
    lines = runner(catch_crop)
    if not lines:
        return False, "", 0.0

    for line in lines:
        if is_catch_dismiss_text(line.text):
            return True, line.text, max(0.0, min(100.0, line.confidence * 100.0))

    combined = " ".join(ln.text for ln in lines)
    if is_catch_dismiss_text(combined):
        avg_conf = sum(ln.confidence for ln in lines) / float(len(lines))
        return True, combined, max(0.0, min(100.0, avg_conf * 100.0))

    preview = combined[:80]
    return False, preview, 0.0
