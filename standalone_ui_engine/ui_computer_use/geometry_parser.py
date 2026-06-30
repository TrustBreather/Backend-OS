"""
UI Computer Use Runtime — Geometry Parser (Classical CV, No ML)

Implements Spec Stage 3: Geometry Parser
  - Canny/Sobel edge detection
  - Connected components
  - Contour detection + morphology
  - Rectangle fitting
  - Color contrast scoring
  - Whitespace segmentation

Output: list of GeometryRegion with kind_hint, edge_energy, rectilinearity,
        fill_homogeneity, contrast_score, border_score.

Integrates as an input to fusion_engine (alongside OCR and UIA).
Design: NO YOLO, NO ML, NO VLM. Pure classical CV.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Literal, Optional, Tuple

from .models import Rect

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Data model
# ─────────────────────────────────────────────────────────────────────────────

KindHint = Literal[
    "button_like",
    "textbox_like",
    "icon_like",
    "panel_like",
    "line",
    "rect",
    "unknown",
]


@dataclass
class GeometryRegion:
    """A candidate UI region detected by classical CV geometry analysis."""

    rect: Rect
    kind_hint: KindHint = "unknown"

    # Geometry scores (0.0 – 1.0)
    edge_energy: float = 0.0          # density of edges at borders
    rectilinearity: float = 0.0       # how rectangular (vs blob)
    fill_homogeneity: float = 0.0     # interior pixel variance (low = uniform fill)
    contrast_score: float = 0.0       # contrast vs surrounding region
    border_score: float = 0.0         # strength of bounding border
    aspect_ratio: float = 1.0         # width / height

    # Derived scores
    button_score: float = 0.0         # weighted button likelihood
    textbox_score: float = 0.0        # weighted textbox likelihood


# ─────────────────────────────────────────────────────────────────────────────
# Main geometry parser
# ─────────────────────────────────────────────────────────────────────────────


def parse_geometry_regions(
    img_bytes: bytes,
    origin: Tuple[int, int] = (0, 0),
    max_regions: int = 200,
    min_area: int = 400,          # px^2 minimum to avoid noise
    max_area_ratio: float = 0.35, # max fraction of total image area
    profile: Literal["standard", "robust", "strict"] = "standard",
) -> List[GeometryRegion]:
    """
    Detect geometric regions in a screenshot using classical CV.

    Returns a list of GeometryRegion with geometry scores.
    Falls back to empty list if OpenCV is not available.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        logger.debug("[geometry_parser] OpenCV not available — geometry disabled")
        return []

    try:
        img = _decode_image(img_bytes, np)
        if img is None:
            return []

        h, w = img.shape[:2]
        total_area = w * h
        ox, oy = origin

        # ── Step 1: Preprocessing ────────────────────────────────────────────
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        gray = _normalize_contrast(gray, cv2)
        blurred = cv2.GaussianBlur(gray, (3, 3), 0)

        # ── Step 2: Edge Detection (Canny) ───────────────────────────────────
        edges = _build_edge_map(blurred, cv2, np, profile)

        # ── Step 3: Morphological close to connect nearby edges ───────────────
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (4, 4))
        closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)

        # ── Step 4: Find contours ─────────────────────────────────────────────
        contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        regions: List[GeometryRegion] = []
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < min_area or area > total_area * max_area_ratio:
                continue

            # Bounding rectangle
            rx, ry, rw, rh = cv2.boundingRect(cnt)
            if rw < 8 or rh < 8:
                continue

            # ── Score computation ─────────────────────────────────────────────
            aspect = rw / rh if rh > 0 else 1.0

            # Rectilinearity: how much contour fills its bounding box
            rect_area = rw * rh
            rectilinearity = area / rect_area if rect_area > 0 else 0.0

            # Edge energy: edge density on the border of the bounding rect
            edge_energy = _border_edge_density(edges, rx, ry, rw, rh)

            # Fill homogeneity: low variance in interior = uniform fill (typical of buttons)
            roi = gray[ry:ry+rh, rx:rx+rw]
            if roi.size > 0:
                fill_homogeneity = 1.0 - min(1.0, float(roi.std()) / 128.0)
            else:
                fill_homogeneity = 0.0

            # Contrast: mean difference vs surrounding ring
            contrast_score = _contrast_vs_surrounding(gray, rx, ry, rw, rh)

            # Border score: strong Canny edges form the border
            border_score = min(1.0, edge_energy * 1.5)

            # ── Kind hint derivation ──────────────────────────────────────────
            kind, button_s, textbox_s = _classify_region(
                rw, rh, aspect, rectilinearity, edge_energy,
                fill_homogeneity, contrast_score, border_score,
            )

            region = GeometryRegion(
                rect=Rect(x=rx + ox, y=ry + oy, width=rw, height=rh),
                kind_hint=kind,
                edge_energy=round(edge_energy, 3),
                rectilinearity=round(rectilinearity, 3),
                fill_homogeneity=round(fill_homogeneity, 3),
                contrast_score=round(contrast_score, 3),
                border_score=round(border_score, 3),
                aspect_ratio=round(aspect, 3),
                button_score=round(button_s, 3),
                textbox_score=round(textbox_s, 3),
            )
            regions.append(region)

        # Sort by area descending, take top N
        regions.sort(key=lambda r: r.rect.width * r.rect.height, reverse=True)
        regions = regions[:max_regions]

        logger.debug(f"[geometry_parser] Detected {len(regions)} regions from {len(contours)} contours")
        return regions

    except Exception as exc:
        logger.warning(f"[geometry_parser] Error during geometry parsing: {exc}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _decode_image(img_bytes: bytes, np) -> Optional[object]:
    """Decode PNG/JPEG bytes to numpy BGR array."""
    try:
        import cv2
        buf = np.frombuffer(img_bytes, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


def _normalize_contrast(gray, cv2):
    """Normalize low/high brightness screens without changing the API surface."""
    try:
        mean = float(gray.mean())
        std = float(gray.std())
        if mean < 80 or mean > 190 or std < 35:
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            return clahe.apply(gray)
        return gray
    except Exception:
        return gray


def _build_edge_map(blurred, cv2, np, profile: str):
    """Adaptive Canny with optional Otsu/Sobel fusion for robust geometry."""
    try:
        median = float(np.median(blurred))
        sigma = 0.33
        lower = int(max(0, (1.0 - sigma) * median))
        upper = int(min(255, (1.0 + sigma) * median))
        if upper <= lower:
            lower, upper = 40, 120
        edges = cv2.Canny(blurred, threshold1=lower, threshold2=upper)

        if profile in {"robust", "strict"}:
            _, otsu = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            otsu_edges = cv2.Canny(otsu, threshold1=40, threshold2=140)

            sobel_x = cv2.Sobel(blurred, cv2.CV_64F, 1, 0, ksize=3)
            sobel_y = cv2.Sobel(blurred, cv2.CV_64F, 0, 1, ksize=3)
            mag = cv2.convertScaleAbs(cv2.magnitude(sobel_x, sobel_y))
            _, sobel_edges = cv2.threshold(mag, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

            fixed_edges = cv2.Canny(blurred, threshold1=35, threshold2=110)
            edges = cv2.bitwise_or(edges, otsu_edges)
            edges = cv2.bitwise_or(edges, sobel_edges)
            edges = cv2.bitwise_or(edges, fixed_edges)

            if profile == "strict":
                kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
                edges = cv2.morphologyEx(edges, cv2.MORPH_OPEN, kernel)

        return edges
    except Exception:
        return cv2.Canny(blurred, threshold1=40, threshold2=120)


def _border_edge_density(edges, rx: int, ry: int, rw: int, rh: int) -> float:
    """
    Fraction of edge pixels on the 3px border ring of the bounding rect.
    High value → strong rectangular border (button-like).
    """
    try:
        h, w = edges.shape
        # Clamp to image bounds
        x1, y1 = max(0, rx), max(0, ry)
        x2, y2 = min(w, rx + rw), min(h, ry + rh)
        if x2 <= x1 or y2 <= y1:
            return 0.0

        ring_size = 3
        total_pixels = 0
        edge_pixels = 0

        # Top/bottom strips
        for strip_y in [range(y1, min(y1 + ring_size, y2)), range(max(y1, y2 - ring_size), y2)]:
            for py in strip_y:
                for px in range(x1, x2):
                    total_pixels += 1
                    if edges[py, px] > 0:
                        edge_pixels += 1

        # Left/right strips (excluding corners already counted)
        for px in [range(x1, min(x1 + ring_size, x2)), range(max(x1, x2 - ring_size), x2)]:
            for py in range(y1 + ring_size, y2 - ring_size):
                for ppx in px:
                    total_pixels += 1
                    if edges[py, ppx] > 0:
                        edge_pixels += 1

        return edge_pixels / total_pixels if total_pixels > 0 else 0.0
    except Exception:
        return 0.0


def _contrast_vs_surrounding(gray, rx: int, ry: int, rw: int, rh: int) -> float:
    """
    Mean absolute difference between the interior pixel mean and
    a 10px surrounding ring. High contrast → likely a distinct UI element.
    """
    try:
        h, w = gray.shape
        ring = 10

        # Interior
        ix1, iy1 = max(0, rx + ring), max(0, ry + ring)
        ix2, iy2 = min(w, rx + rw - ring), min(h, ry + rh - ring)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        interior_mean = float(gray[iy1:iy2, ix1:ix2].mean())

        # Outer ring
        ox1, oy1 = max(0, rx - ring), max(0, ry - ring)
        ox2, oy2 = min(w, rx + rw + ring), min(h, ry + rh + ring)
        outer_region = gray[oy1:oy2, ox1:ox2]
        inner_mask = gray[max(0, ry):min(h, ry+rh), max(0, rx):min(w, rx+rw)]
        outer_mean = float(outer_region.mean())

        return min(1.0, abs(interior_mean - outer_mean) / 128.0)
    except Exception:
        return 0.0


def _classify_region(
    rw: int, rh: int, aspect: float,
    rectilinearity: float, edge_energy: float,
    fill_homogeneity: float, contrast_score: float, border_score: float,
) -> Tuple[KindHint, float, float]:
    """
    Classify a region as button_like, textbox_like, icon_like, panel_like, etc.
    Returns (kind_hint, button_score, textbox_score).

    Spec formula:
      button_like = border_score + rectilinearity + contrast + reasonable_size
      textbox_like = hollow_rect_score + horizontal_ratio + border + nearby_label
    """
    # Button score: spec section 3, Stage 3
    button_s = (
        0.30 * border_score
        + 0.25 * rectilinearity
        + 0.20 * contrast_score
        + 0.15 * fill_homogeneity
        + 0.10 * (1.0 if 1.5 <= aspect <= 6.0 else 0.0)  # reasonable aspect ratio
    )

    # Textbox score: hollow rect, horizontal, has border
    horizontal_ratio = 1.0 if aspect >= 3.0 else (aspect / 3.0)
    # textboxes have lower fill_homogeneity (hollow interior)
    hollow_score = 1.0 - fill_homogeneity
    textbox_s = (
        0.30 * hollow_score
        + 0.25 * horizontal_ratio
        + 0.25 * border_score
        + 0.20 * (1.0 if rh < 60 else 0.0)  # textboxes are not too tall
    )

    # Panel/icon size heuristics
    is_large = (rw * rh) > 40000
    is_tiny = (rw < 32 and rh < 32)

    if is_large:
        kind: KindHint = "panel_like"
    elif is_tiny:
        kind = "icon_like"
    elif button_s >= 0.55:
        kind = "button_like"
    elif textbox_s >= 0.55:
        kind = "textbox_like"
    elif abs(rh - 1) < 4 or abs(rw - 1) < 4:
        kind = "line"
    else:
        kind = "rect"

    return kind, button_s, textbox_s


# ─────────────────────────────────────────────────────────────────────────────
# Integration helper: Convert GeometryRegion → UIElementCU
# ─────────────────────────────────────────────────────────────────────────────


def geometry_regions_to_elements(regions: List[GeometryRegion]) -> list:
    """
    Convert GeometryRegions to UIElementCU list for fusion.
    These have source=['geometry'] and low initial confidence (will be boosted by OCR/UIA fusion).
    """
    from .models import UIElementCU

    elements = []
    for region in regions:
        role = "unknown"
        actions = []

        if region.kind_hint == "button_like":
            role = "button"
            actions = ["click"]
        elif region.kind_hint == "textbox_like":
            role = "textbox"
            actions = ["click", "type"]
        elif region.kind_hint == "icon_like":
            role = "icon"
            actions = ["click"]
        elif region.kind_hint == "panel_like":
            role = "panel"
            actions = ["scroll"]
        elif region.kind_hint in ("rect", "line"):
            role = "geometry_region"
            actions = []

        # Confidence starts low — will be boosted when OCR/UIA confirms
        conf = 0.25 + 0.4 * max(region.button_score, region.textbox_score)

        cx, cy = region.rect.center
        elem = UIElementCU(
            role=role,
            rect=region.rect,
            center=[cx, cy],
            confidence=round(conf, 3),
            source=["geometry"],
            actions=actions,
            raw={
                "geometry": {
                    "kind_hint": region.kind_hint,
                    "edge_energy": region.edge_energy,
                    "rectilinearity": region.rectilinearity,
                    "border_score": region.border_score,
                    "fill_homogeneity": region.fill_homogeneity,
                    "contrast_score": region.contrast_score,
                    "button_score": region.button_score,
                    "textbox_score": region.textbox_score,
                }
            }
        )
        elements.append(elem)

    return elements
