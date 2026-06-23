"""
UI Computer Use Runtime — Confidence scoring.

Computes a [0, 1] confidence score for each UIElementCU based on
evidence quality: data source, geometry, label availability, state.
"""
from __future__ import annotations

from .models import UIElementCU


def compute_element_confidence(element: UIElementCU) -> float:
    """
    Compute and return a confidence score in [0.0, 1.0].

    Score components
    ----------------
    +0.55  element came from UIA (accessibility tree)
    +0.20  element has OCR confirmation
    +0.10  element has a non-zero rect
    +0.10  element has a non-empty name or text label
    +0.05  element is marked enabled=True

    -0.30  element is explicitly not visible
    -0.20  element has no geometry at all (no rect, no center)
    """
    score = 0.0

    sources = element.source or []
    if "uia" in sources:
        score += 0.55
    if "dom" in sources or "cdp" in sources or "browser_accessibility" in sources:
        score += 0.50
    if "ocr" in sources or "ocr_group" in sources:
        score += 0.20

    if element.rect and element.rect.width > 0 and element.rect.height > 0:
        score += 0.10
    elif element.center:
        score += 0.05  # has center but no rect

    if element.name or element.text or element.value:
        score += 0.10

    if element.enabled is True:
        score += 0.05

    # Penalties
    if element.visible is False:
        score -= 0.30

    if element.rect is None and not element.center:
        score -= 0.20

    return round(max(0.0, min(1.0, score)), 4)


def compute_ocr_element_confidence(ocr_conf: float) -> float:
    """
    Confidence for a *pure OCR* pseudo-element (no UIA backing).

    formula: 0.35 + 0.40 * ocr_conf, capped at 0.75
    """
    raw = 0.35 + 0.40 * max(0.0, min(1.0, ocr_conf))
    return round(min(0.75, raw), 4)
