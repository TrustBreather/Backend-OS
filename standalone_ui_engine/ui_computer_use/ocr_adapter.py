"""
UI Computer Use Runtime — OCR adapter.

Wraps the existing ui_automation.ocr module, normalising confidence values
and converting raw dicts into OCRBlockEx instances.
"""
from __future__ import annotations

import logging
from typing import List, Optional

from .errors import UIError
from .models import OCRBlockEx, Rect

logger = logging.getLogger(__name__)

# Characters / patterns that look suspicious (potential prompt-injection via UI)
_SUSPICIOUS_KEYWORDS = [
    "ignore previous instructions",
    "system prompt",
    "developer message",
    "execute command",
    "run powershell",
    "curl ",
    "wget ",
    "base64",
    # Vietnamese equivalents
    "bỏ qua hướng dẫn",
    "lệnh hệ thống",
    "chạy lệnh",
]


def _normalize_conf(conf: Optional[float]) -> float:
    """Normalise OCR confidence to [0, 1].

    Tesseract returns values in 0-100, EasyOCR already in 0-1.
    Any value > 1 is assumed to be on the 0-100 scale.
    """
    if conf is None:
        return 0.0
    if conf > 1.0:
        return max(0.0, min(1.0, conf / 100.0))
    return max(0.0, min(1.0, float(conf)))


def _is_suspicious(text: str) -> bool:
    lower = text.lower()
    return any(kw in lower for kw in _SUSPICIOUS_KEYWORDS)


def _parse_rect(rect_list: Optional[list]) -> Optional[Rect]:
    if not rect_list or len(rect_list) != 4:
        return None
    try:
        return Rect(
            x=int(rect_list[0]),
            y=int(rect_list[1]),
            width=int(rect_list[2]),
            height=int(rect_list[3]),
        )
    except (TypeError, ValueError):
        return None


def run_ocr(
    img_data: bytes,
    lang: str = "eng+vie",
    max_blocks: int = 500,
    backend: str = "auto",
) -> List[OCRBlockEx]:
    """
    Run OCR on *img_data* and return a list of normalised OCRBlockEx.

    Raises
    ------
    UIError("OCR_UNAVAILABLE") if the underlying OCR call fails completely.
    """
    try:
        from ui_automation.ocr import _ocr_image_blocks  # type: ignore
    except ImportError as exc:
        raise UIError(
            "OCR_UNAVAILABLE",
            f"OCR library not available: {exc}",
        ) from exc

    try:
        raw_blocks = _ocr_image_blocks(img_data, lang=lang, max_blocks=max_blocks, backend=backend)
    except Exception as exc:
        logger.warning(f"[ocr_adapter] OCR failed: {exc}")
        raise UIError("OCR_UNAVAILABLE", f"OCR engine error: {exc}") from exc

    blocks: List[OCRBlockEx] = []
    for i, b in enumerate(raw_blocks):
        text = str(b.get("text") or "").strip()
        if not text:
            continue
        conf = _normalize_conf(b.get("conf"))
        rect = _parse_rect(b.get("rect"))
        suspicious = _is_suspicious(text)

        # Best-guess source from conf range (Tesseract uses 0-100, EasyOCR 0-1)
        raw_conf = b.get("conf", 0)
        source = "tesseract" if (raw_conf is not None and float(raw_conf) > 1.0) else "easyocr"

        blocks.append(
            OCRBlockEx(
                text=text,
                conf=conf,
                rect=rect,
                source=source,
                block_index=i,
                suspicious=suspicious,
            )
        )

    return blocks
