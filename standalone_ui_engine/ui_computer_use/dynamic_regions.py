"""
Dynamic/loading/noise region tagging for robust U-DOM.

This layer is intentionally deterministic. It annotates regions that should be
treated as unstable or low-value context so foveated observe and ref-id logic can
avoid over-trusting them.
"""
from __future__ import annotations

import re
from typing import List

from .models import UIElementCU


_LOADING_PATTERNS = [
    r"\bloading\b",
    r"\bplease wait\b",
    r"\bprocessing\b",
    r"\bsyncing\b",
    r"\bupdating\b",
    r"\bprogress\b",
    r"\bspinner\b",
    r"\bwait\b",
    r"\bđang tải\b",
    r"\bđang xử lý\b",
]


def tag_dynamic_elements(elements: List[UIElementCU]) -> int:
    """Mutate elements with dynamic/loading/noise annotations. Returns count."""
    count = 0
    for element in elements:
        label = " ".join(
            part for part in [
                element.name or "",
                element.text or "",
                element.description or "",
                " ".join(element.nearby_text[:3]),
            ]
            if part
        ).strip().lower()

        if label and any(re.search(pattern, label) for pattern in _LOADING_PATTERNS):
            _mark_dynamic(element, role="loading_region", kind="loading")
            count += 1
            continue

        geom = (element.raw or {}).get("geometry") or {}
        edge_energy = float(geom.get("edge_energy") or 0.0)
        contrast = float(geom.get("contrast_score") or 0.0)
        area = element.rect.width * element.rect.height if element.rect else 0
        if element.role in {"geometry_region", "icon"} and area and area < 1200 and edge_energy > 0.45 and contrast < 0.20:
            _mark_dynamic(element, role="noise_region", kind="noise")
            count += 1

    return count


def _mark_dynamic(element: UIElementCU, *, role: str, kind: str) -> None:
    element.role = role  # type: ignore[assignment]
    element.actions = []
    element.is_dynamic = True
    element.dynamic_kind = kind  # type: ignore[assignment]
    if "dynamic" not in element.source:
        element.source = list(element.source) + ["dynamic"]
    element.raw.setdefault("dynamic", {})["kind"] = kind
