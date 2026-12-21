"""OCR engines for scanned PDF pages.

Order of preference:
  1. Tesseract via pytesseract, if the tesseract binary is installed.
  2. RapidOCR (ONNX models shipped in the pip package; no system install needed).
If neither is available, scanned pages are reported as unreadable instead of
being silently skipped.
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional


@dataclass
class OcrLine:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    conf: float  # 0..1


@lru_cache(maxsize=1)
def _tesseract():
    try:
        import pytesseract  # type: ignore

        pytesseract.get_tesseract_version()
        return pytesseract
    except Exception:
        return None


# Text detection runs on the page scaled so its longer side is at most this many
# pixels (RapidOCR's default only sets a minimum, so a 200-dpi A4 page is fed at
# full size and peaks at ~670 MB; at 1280 the peak is ~390 MB with the same
# results on the test scan). Recognition still reads the full-resolution crops.
# Override with EXAMFORGE_OCR_DET_SIDE.
DET_SIDE = int(os.environ.get("EXAMFORGE_OCR_DET_SIDE") or "1280")


# onnxruntime starts one compute thread per visible core by default. A container
# that is granted a fraction of a CPU still "sees" every host core, so the threads
# only contend and each adds scratch memory. EXAMFORGE_OCR_THREADS bounds them
# (0 = onnxruntime default).
OCR_THREADS = int(os.environ.get("EXAMFORGE_OCR_THREADS") or "0")


@lru_cache(maxsize=1)
def _rapid():
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
    except Exception:
        return None
    if OCR_THREADS > 0:
        try:
            import rapidocr_onnxruntime.utils as _ru

            _base = _ru.SessionOptions

            def _bounded_options():
                o = _base()
                o.intra_op_num_threads = OCR_THREADS
                o.inter_op_num_threads = 1
                return o

            _ru.SessionOptions = _bounded_options  # used by RapidOCR's OrtInferSession
        except Exception:
            pass
    try:
        return RapidOCR(det_limit_side_len=DET_SIDE, det_limit_type="max", det_model_path=None)
    except Exception:
        try:
            return RapidOCR()
        except Exception:
            return None


def engine_available() -> Optional[str]:
    """Which engine would be used, without loading any model (cheap; for the health check)."""
    import importlib.util
    import shutil

    if shutil.which("tesseract") and importlib.util.find_spec("pytesseract"):
        return "tesseract"
    if importlib.util.find_spec("rapidocr_onnxruntime"):
        return "rapidocr (onnxruntime)" + ("" if _rapid.cache_info().currsize else ", not loaded yet")
    return None


def engine_name() -> Optional[str]:
    if _tesseract() is not None:
        return "tesseract"
    if _rapid() is not None:
        return "rapidocr (onnxruntime)"
    return None


def ocr_png(png: bytes) -> list[OcrLine]:
    from PIL import Image

    img = Image.open(io.BytesIO(png)).convert("RGB")
    tess = _tesseract()
    if tess is not None:
        data = tess.image_to_data(img, output_type=tess.Output.DICT)
        lines: dict[tuple, list[int]] = {}
        for i, word in enumerate(data["text"]):
            if not str(word).strip():
                continue
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            lines.setdefault(key, []).append(i)
        out = []
        for idx in lines.values():
            xs = [data["left"][i] for i in idx]
            ys = [data["top"][i] for i in idx]
            x1 = max(data["left"][i] + data["width"][i] for i in idx)
            y1 = max(data["top"][i] + data["height"][i] for i in idx)
            confs = [float(data["conf"][i]) for i in idx if float(data["conf"][i]) >= 0]
            out.append(OcrLine(min(xs), min(ys), x1, y1, " ".join(str(data["text"][i]) for i in idx),
                               (sum(confs) / len(confs) / 100) if confs else 0.5))
        return out
    rapid = _rapid()
    if rapid is None:
        raise RuntimeError("No OCR engine available")
    import numpy as np

    result, _ = rapid(np.array(img))
    out = []
    for box, text, score in result or []:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        out.append(OcrLine(min(xs), min(ys), max(xs), max(ys), str(text), float(score)))
    return out
