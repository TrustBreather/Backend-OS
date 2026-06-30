"""
UI Computer Use Runtime — Element model (merge + filter + assign ref_id).

Merges UIA elements and OCR blocks into a unified UIElementCU list,
assigns stable ref_ids, filters by interactivity and confidence.
"""
from __future__ import annotations

import logging
import hashlib
import re
from typing import List, Optional, Set

from .confidence import compute_element_confidence, compute_ocr_element_confidence
from .models import ElementAction, OCRBlockEx, Rect, UIElementCU, UIRole
from .safety import annotate_risk, is_suspicious_text

logger = logging.getLogger(__name__)

# Roles kept when interactive_only=True
_INTERACTIVE_ROLES: Set[str] = {
    "window",
    "button",
    "textbox",
    "checkbox",
    "radio",
    "combobox",
    "menuitem",
    "tabitem",
    "link",
    "slider",
    "scrollbar",
    "listitem",
    "cell",
    "panel",
    "document",
    "canvas_region",
    "surface_region",
    "geometry_region",
    "scroll_region",
    "dynamic_region",
    "loading_region",
}

_OCR_CONTAINER_ROLES: Set[str] = {
    "window",
    "pane",
    "image",
    "document",
    "toolbar",
    "menu",
    "list",
    "table",
    "row",
    "column",
    "dynamic_region",
    "loading_region",
    "noise_region",
}


def compute_element_stable_id(element: UIElementCU) -> str:
    """Stable-ish element identity from role, label, sources, and quantized rect."""
    label = " ".join(
        part for part in [
            element.name or "",
            element.text or "",
            element.value or "",
            " ".join(element.nearby_text[:3]),
        ]
        if part
    ).strip().lower()
    label = re.sub(r"\s+", " ", label)[:120]
    if element.rect:
        qx = round(element.rect.x / 16)
        qy = round(element.rect.y / 16)
        qw = round(element.rect.width / 16)
        qh = round(element.rect.height / 16)
        rect_part = f"{qx}:{qy}:{qw}:{qh}"
    elif element.center:
        rect_part = f"c:{round(element.center[0] / 16)}:{round(element.center[1] / 16)}"
    else:
        rect_part = "nogeo"
    source_part = ",".join(sorted(element.source))
    raw = f"{element.role}|{label}|{rect_part}|{source_part}"
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# IoU helper
# ---------------------------------------------------------------------------


def iou(a: Rect, b: Rect) -> float:
    """Intersection-over-Union of two rectangles."""
    ax1, ay1 = a.x, a.y
    ax2, ay2 = a.x + a.width, a.y + a.height
    bx1, by1 = b.x, b.y
    bx2, by2 = b.x + b.width, b.y + b.height

    inter_x1 = max(ax1, bx1)
    inter_y1 = max(ay1, by1)
    inter_x2 = min(ax2, bx2)
    inter_y2 = min(ay2, by2)

    if inter_x2 <= inter_x1 or inter_y2 <= inter_y1:
        return 0.0

    inter = (inter_x2 - inter_x1) * (inter_y2 - inter_y1)
    area_a = a.width * a.height
    area_b = b.width * b.height
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _point_in_rect(px: int, py: int, rect: Rect) -> bool:
    return (
        rect.x <= px <= rect.x + rect.width
        and rect.y <= py <= rect.y + rect.height
    )


# ---------------------------------------------------------------------------
# OCR-only pseudo element creation
# ---------------------------------------------------------------------------

# Heuristic: OCR text that likely represents a clickable label
_CLICKABLE_PATTERNS = [
    "ok", "cancel", "yes", "no", "close", "open", "save", "submit", "apply",
    "next", "back", "continue", "done", "finish", "start", "stop", "retry",
    # Vietnamese
    "đóng", "lưu", "tiếp theo", "quay lại", "hủy", "xong", "bắt đầu",
]


def _looks_clickable(text: str) -> bool:
    low = text.strip().lower()
    return low in _CLICKABLE_PATTERNS or (len(low) <= 30 and low.istitle())


def _ocr_block_to_element(block: OCRBlockEx) -> UIElementCU:
    """Convert an unmatched OCR block into a pseudo UIElementCU."""
    role: UIRole = "label"
    actions: List[ElementAction] = []

    if block.text and _looks_clickable(block.text):
        role = "button"
        actions = ["click"]

    conf = compute_ocr_element_confidence(block.conf)

    center_coords = None
    if block.rect:
        cx, cy = block.rect.center
        center_coords = [cx, cy]

    elem = UIElementCU(
        role=role,
        name=block.text,
        text=block.text,
        rect=block.rect,
        center=center_coords,
        enabled=True,
        visible=True,
        focused=False,
        confidence=conf,
        source=["ocr"],
        actions=actions,
    )
    annotate_risk(elem)
    return elem


# ---------------------------------------------------------------------------
# Main merge function
# ---------------------------------------------------------------------------


def merge_elements(
    uia_elements: List[UIElementCU],
    ocr_blocks: List[OCRBlockEx],
    origin: tuple[int, int] = (0, 0),
    interactive_only: bool = True,
    min_confidence: float = 0.15,
    max_elements: int = 120,
    include_raw: bool = False,
) -> List[UIElementCU]:
    """
    Merge UIA elements and OCR blocks into a unified, ref_id–assigned list.

    Algorithm
    ---------
    1. For each UIA element, look for OCR blocks whose rect overlaps
       (IoU > 0.2) or whose center is inside the UIA rect.
       - Overlapping OCR text augments the UIA element (nearby_text, confidence boost).
    2. Remaining OCR blocks become pseudo-elements.
    3. Optionally filter to interactive roles only.
    4. Filter by min_confidence.
    5. Sort (top-to-bottom, left-to-right).
    6. Assign stable ref_ids e1..eN.
    """
    ox, oy = origin
    used_block_indices: Set[int] = set()

    # ------------------------------------------------------------------
    # Step 1: Augment UIA elements with OCR
    # ------------------------------------------------------------------
    merged: List[UIElementCU] = []
    for elem in uia_elements:
        if elem.rect is None and elem.center is None:
            continue  # no geometry → skip

        nearby: List[str] = []
        container_actions = {"click", "type", "select", "toggle", "expand", "collapse"}
        allow_ocr_augment = elem.role not in _OCR_CONTAINER_ROLES or any(
            action in container_actions for action in elem.actions
        )
        if allow_ocr_augment:
            for bi, block in enumerate(ocr_blocks):
                if bi in used_block_indices:
                    continue
                if block.rect is None:
                    continue

                # Translate OCR block rect to screen coords
                bx = block.rect.x + ox
                by = block.rect.y + oy
                screen_rect = Rect(x=bx, y=by, width=block.rect.width, height=block.rect.height)

                overlap = 0.0
                if elem.rect:
                    overlap = iou(elem.rect, screen_rect)

                center_inside = False
                if elem.rect and block.rect:
                    bcx, bcy = screen_rect.center
                    center_inside = _point_in_rect(bcx, bcy, elem.rect)

                if overlap > 0.2 or center_inside:
                    used_block_indices.add(bi)
                    if block.text and block.text not in (elem.text or ""):
                        nearby.append(block.text)
                    # Boost confidence if OCR confirms UIA text
                    if block.text and (block.text in (elem.name or "") or block.text in (elem.text or "")):
                        if "ocr" not in elem.source:
                            elem.source = list(elem.source) + ["ocr"]
                    elif "ocr" not in elem.source:
                        elem.source = list(elem.source) + ["ocr"]

        if nearby:
            elem.nearby_text = nearby
            if not (elem.name or elem.text):
                label = " ".join(text for text in nearby if text and text.strip()).strip()
                if label:
                    elem.name = label
                    elem.text = label

        if not include_raw:
            elem.raw = {}

        # Re-compute confidence with augmented source
        elem.confidence = compute_element_confidence(elem)
        annotate_risk(elem)
        merged.append(elem)

    # ------------------------------------------------------------------
    # Step 2: OCR-only pseudo elements
    # ------------------------------------------------------------------
    for bi, block in enumerate(ocr_blocks):
        if bi in used_block_indices:
            continue
        if not block.text or not block.text.strip():
            continue
        if block.suspicious:
            logger.debug(f"[element_model] Skipping suspicious OCR block: {block.text[:60]!r}")
            continue

        pseudo = _ocr_block_to_element(block)
        # Offset to screen coords
        if pseudo.rect:
            pseudo.rect = Rect(
                x=pseudo.rect.x + ox,
                y=pseudo.rect.y + oy,
                width=pseudo.rect.width,
                height=pseudo.rect.height,
            )
            cx, cy = pseudo.rect.center
            pseudo.center = [cx, cy]
        merged.append(pseudo)

    # ------------------------------------------------------------------
    # Step 3: Filter
    # ------------------------------------------------------------------
    if interactive_only:
        filtered = [
            e for e in merged
            if e.role in _INTERACTIVE_ROLES or (e.actions and any(a in ("click", "type") for a in e.actions))
        ]
        # Always keep a few label elements if they are near interactive ones (useful context)
        # For P0, just drop non-interactive with no actions
        merged = filtered

    merged = [e for e in merged if e.confidence >= min_confidence]

    # ------------------------------------------------------------------
    # Step 4: Sort top-to-bottom, left-to-right
    # ------------------------------------------------------------------
    def sort_key(e: UIElementCU):
        if e.rect:
            return (e.rect.y, e.rect.x, e.role, e.name or "")
        if e.center:
            return (e.center[1], e.center[0], e.role, e.name or "")
        return (9999, 9999, e.role, e.name or "")

    merged.sort(key=sort_key)

    # ------------------------------------------------------------------
    # Step 5: Limit and assign ref_ids
    # ------------------------------------------------------------------
    merged = merged[:max_elements]
    for idx, elem in enumerate(merged, start=1):
        elem.ref_id = f"e{idx}"
        elem.stable_id = elem.stable_id or compute_element_stable_id(elem)
        elem.raw.setdefault("stable_id", elem.stable_id)

    return merged
