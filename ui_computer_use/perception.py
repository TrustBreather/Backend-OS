"""
UI Computer Use Runtime — Perception pipeline.

build_observation() is the central function that:
  1. Captures screenshot
  2. Gets active window
  3. Runs OCR
  4. Gets UIA tree
  5. Merges into UIElementCU list
  6. Assigns ref_ids
  7. Generates screen summary
  8. Persists artifact
  9. Returns UISnapshotState
"""
from __future__ import annotations

import logging
import hashlib
import time
from collections import Counter
from typing import List, Optional, Tuple

from .element_model import merge_elements
from .errors import UIError
from .models import (
    ActiveWindowCU,
    OCRBlockEx,
    Rect,
    UIElementCU,
    UIObserveRequest,
    UISnapshotState,
)
from .ocr_adapter import run_ocr
from .replay_logger import ReplayLogger
from .safety import is_suspicious_text
from .snapshot_store import SNAPSHOT_STORE, new_snapshot_id
from .uia_adapter import get_uia_elements
from .window_adapter import get_active_window, list_windows
from .physics import compute_topology_profile
from .attention_engine import apply_foveated_view
from .dynamic_regions import tag_dynamic_elements
try:
    from .physics import compute_spatial_topology
    _SPATIAL_TOPOLOGY_AVAILABLE = True
except Exception:
    _SPATIAL_TOPOLOGY_AVAILABLE = False
try:
    from .geometry_parser import parse_geometry_regions, geometry_regions_to_elements
    _GEOMETRY_AVAILABLE = True
except Exception:
    _GEOMETRY_AVAILABLE = False

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Screenshot capture wrapper
# ---------------------------------------------------------------------------


def _capture_screenshot(req: UIObserveRequest) -> Tuple[bytes, Tuple[int, int]]:
    """
    Capture screenshot based on request mode.
    Returns (img_bytes, (origin_x, origin_y)).
    Raises UIError("INTERNAL_ERROR") on failure.
    """
    # Map active_window → window for the underlying capture function
    mode = req.mode
    if mode == "active_window":
        mode = "window"

    try:
        from ui_automation.screenshot import capture_screenshot  # type: ignore

        img_data, origin, _ = capture_screenshot(
            mode=mode,
            x=req.x,
            y=req.y,
            width=req.width,
            height=req.height,
        )
    except Exception as exc:
        raise UIError("INTERNAL_ERROR", f"Screenshot capture failed: {exc}") from exc

    if not img_data:
        raise UIError("INTERNAL_ERROR", "Screenshot returned empty image (PIL may not be installed).")

    return img_data, origin


# ---------------------------------------------------------------------------
# Active window normalisation
# ---------------------------------------------------------------------------


def _get_active_window_cu() -> Optional[ActiveWindowCU]:
    try:
        return get_active_window()
    except Exception as exc:
        logger.debug(f"[perception] get_active_window failed: {exc}")
        return None


def _window_to_element(window: ActiveWindowCU) -> Optional[UIElementCU]:
    """Expose a top-level OS window as a focusable U-DOM element."""
    if not window.rect or window.rect.width <= 0 or window.rect.height <= 0:
        return None

    label = window.title or window.process_name or window.hwnd or "Window"
    cx, cy = window.rect.center
    return UIElementCU(
        role="window",
        name=label,
        text=label,
        rect=window.rect,
        center=[cx, cy],
        enabled=True,
        visible=True,
        focused=bool(window.is_active),
        confidence=0.55,
        source=["window"],
        hwnd=window.hwnd,
        actions=["focus"],
        raw={
            "window": {
                "title": window.title,
                "process_name": window.process_name,
                "pid": window.pid,
                "hwnd": window.hwnd,
            }
        },
    )


def _collect_window_elements(
    req: UIObserveRequest,
    active_window: Optional[ActiveWindowCU],
) -> List[UIElementCU]:
    windows: List[ActiveWindowCU] = []
    if req.mode == "desktop":
        try:
            windows = list_windows(include_hidden=False, include_minimized=True)[:40]
        except Exception as exc:
            logger.debug(f"[perception] list_windows fallback failed: {exc}")
            windows = []
    elif active_window:
        windows = [active_window]

    elements: List[UIElementCU] = []
    seen_hwnds = set()
    for window in windows:
        if window.hwnd and window.hwnd in seen_hwnds:
            continue
        elem = _window_to_element(window)
        if elem is not None:
            elements.append(elem)
            if window.hwnd:
                seen_hwnds.add(window.hwnd)
    return elements


# ---------------------------------------------------------------------------
# Screen summary (deterministic, no LLM)
# ---------------------------------------------------------------------------


def build_screen_summary(
    active_window: Optional[ActiveWindowCU],
    elements: List[UIElementCU],
    mode: str = "active_window",
) -> str:
    title = (active_window.title if active_window and active_window.title else "unknown window")
    process = (
        f" [{active_window.process_name}]"
        if active_window and active_window.process_name
        else ""
    )
    counts = Counter(e.role for e in elements)
    focused = next((e for e in elements if e.focused), None)

    top_buttons = [
        e.name or e.text
        for e in elements
        if e.role == "button" and (e.name or e.text)
    ][:8]

    top_type_targets = [
        f"{e.ref_id} {e.role}" + (
            f" {label[:40]}" if (label := (e.name or e.text or e.value or "").strip()) else ""
        )
        for e in elements
        if _is_summary_type_target(e, mode)
    ][:5]

    summary = (
        f"Active window: {title}{process}. "
        f"Visible actionable elements: {len(elements)}. "
    )

    if top_buttons:
        summary += f"Buttons: {', '.join(filter(None, top_buttons))}. "

    if top_type_targets:
        summary += f"Type targets: {', '.join(filter(None, top_type_targets))}. "

    summary += f"Focused: {focused.ref_id if focused else 'none'}."

    return summary.strip()


def _is_summary_type_target(element: UIElementCU, mode: str) -> bool:
    if not (element.role in {"textbox", "combobox", "document"} or "type" in element.actions):
        return False
    if mode == "desktop" and "geometry" in element.source and not any(
        source in element.source for source in ("uia", "dom", "cdp", "browser_accessibility")
    ):
        return False
    return True


# ---------------------------------------------------------------------------
# Artifact saving
# ---------------------------------------------------------------------------


def _save_screenshot_artifact(job_id: str, img_data: bytes) -> Optional[str]:
    try:
        from jobs.artifacts import save_artifact  # type: ignore

        ref = save_artifact(job_id, "screenshot", img_data, "png", "image/png")
        return ref.id if ref else None
    except Exception as exc:
        logger.debug(f"[perception] save_artifact failed: {exc}")
        return None


# ---------------------------------------------------------------------------
# Main observation builder
# ---------------------------------------------------------------------------


def build_observation(req: UIObserveRequest) -> UISnapshotState:
    """
    Full perception pipeline: screenshot → OCR → UIA → merge → snapshot.

    Returns a UISnapshotState ready to be stored in SNAPSHOT_STORE.
    Raises UIError on critical failure.
    """
    t_start = time.time()
    warnings: List[str] = []
    metrics: dict = {}
    previous_snapshot = SNAPSHOT_STORE.latest_for_job(req.job_id)

    # ------------------------------------------------------------------
    # 1. Screenshot
    # ------------------------------------------------------------------
    img_data, origin = _capture_screenshot(req)
    metrics["screenshot_ms"] = round((time.time() - t_start) * 1000, 1)
    metrics["screenshot_sha256"] = hashlib.sha256(img_data).hexdigest()

    # ------------------------------------------------------------------
    # 2. Active window
    # ------------------------------------------------------------------
    active_window = _get_active_window_cu()

    # ------------------------------------------------------------------
    # 3. OCR
    # ------------------------------------------------------------------
    ocr_blocks: List[OCRBlockEx] = []
    if req.include_ocr:
        t_ocr = time.time()
        try:
            ocr_blocks = run_ocr(
                img_data,
                lang=req.ocr_lang,
                max_blocks=req.max_ocr_blocks,
                backend=req.ocr_backend,
            )
        except UIError as e:
            warnings.append(f"OCR unavailable: {e.summary}")
        except Exception as exc:
            warnings.append(f"OCR error: {exc}")
        metrics["ocr_ms"] = round((time.time() - t_ocr) * 1000, 1)
        metrics["ocr_blocks"] = len(ocr_blocks)

        # Scan for suspicious blocks
        for block in ocr_blocks:
            if is_suspicious_text(block.text):
                block.suspicious = True
                warnings.append(
                    f"Suspicious OCR text detected (possible prompt injection): "
                    f"{block.text[:80]!r}"
                )

    # ------------------------------------------------------------------
    # 4. UIA tree
    # ------------------------------------------------------------------
    uia_elements: List[UIElementCU] = []
    window_elements = _collect_window_elements(req, active_window)
    include_ui_tree = req.include_ui_tree and req.perception_mode != "strict_geometry"
    if include_ui_tree:
        t_uia = time.time()
        try:
            uia_elements = get_uia_elements(max_elements=req.max_elements * 2)
            if window_elements:
                uia_elements = window_elements + uia_elements
        except UIError as e:
            warnings.append(f"UI tree unavailable: {e.summary}")
        except Exception as exc:
            warnings.append(f"UIA error: {exc}")
        if window_elements and not any("window" in e.source for e in uia_elements):
            uia_elements = window_elements + uia_elements
        metrics["uia_ms"] = round((time.time() - t_uia) * 1000, 1)
        metrics["uia_elements"] = len(uia_elements)
        metrics["window_elements"] = len(window_elements)
    elif window_elements:
        uia_elements = window_elements
        metrics["window_elements"] = len(window_elements)

    # ------------------------------------------------------------------
    # 4.5. Browser DOM Bridge (P2.1)
    # ------------------------------------------------------------------
    if getattr(req, "include_browser_dom", False) and active_window:
        try:
            from browser_bridge import is_supported_browser, get_dom_snapshot
            if is_supported_browser(active_window.process_name or "", active_window.title or ""):
                t_dom = time.time()
                dom_elements = get_dom_snapshot()
                metrics["dom_ms"] = round((time.time() - t_dom) * 1000, 1)
                metrics["dom_elements"] = len(dom_elements)
                uia_elements.extend(dom_elements)
        except Exception as exc:
            warnings.append(f"Browser bridge error: {exc}")

    # ------------------------------------------------------------------
    # 4.6. Geometry Parser (Spec Stage 3 — Classical CV, No ML)
    # ------------------------------------------------------------------
    geometry_elements: List[UIElementCU] = []
    if getattr(req, "include_geometry", True) and _GEOMETRY_AVAILABLE:
        t_geom = time.time()
        try:
            geometry_profile = "standard"
            if req.perception_mode in ("geometry_first", "strict_geometry"):
                geometry_profile = "robust"
            if req.perception_mode == "strict_geometry":
                geometry_profile = "strict"
            regions = parse_geometry_regions(
                img_bytes=img_data,
                origin=origin,
                max_regions=150,
                profile=geometry_profile,
            )
            geometry_elements = geometry_regions_to_elements(regions)
            dynamic_geometry_count = tag_dynamic_elements(geometry_elements)
            metrics["geometry_ms"] = round((time.time() - t_geom) * 1000, 1)
            metrics["geometry_profile"] = geometry_profile
            metrics["geometry_regions"] = len(regions)
            metrics["geometry_dynamic_regions"] = dynamic_geometry_count
            logger.debug(f"[perception] Geometry: {len(regions)} regions → {len(geometry_elements)} elements")
        except Exception as exc:
            warnings.append(f"Geometry parser error: {exc}")
            metrics["geometry_ms"] = round((time.time() - t_geom) * 1000, 1)

    # Merge geometry elements into uia_elements pool for fusion
    # They have lower confidence and will be boosted by OCR/UIA overlap
    if geometry_elements:
        uia_elements = uia_elements + geometry_elements

    # ------------------------------------------------------------------
    # 5. Merge
    # ------------------------------------------------------------------
    t_merge = time.time()
    elements = merge_elements(
        uia_elements=uia_elements,
        ocr_blocks=ocr_blocks,
        origin=origin,
        interactive_only=req.interactive_only,
        min_confidence=req.min_confidence,
        max_elements=req.max_elements,
        include_raw=req.include_raw,
    )
    dynamic_count = tag_dynamic_elements(elements)
    metrics["merge_ms"] = round((time.time() - t_merge) * 1000, 1)
    metrics["elements_after_merge"] = len(elements)
    metrics["dynamic_regions"] = dynamic_count + int(metrics.get("geometry_dynamic_regions", 0) or 0)

    # ------------------------------------------------------------------
    # 5.5. Foveated U-DOM / attention culling
    # ------------------------------------------------------------------
    t_attention = time.time()
    attention_tree = None
    resolved_focus_ref_id = None
    try:
        elements, resolved_focus_ref_id, attention_tree, attention_metrics, attention_warnings = apply_foveated_view(
            elements,
            focus_ref_id=req.focus_ref_id,
            detail_level=req.detail_level,
            max_elements=req.max_elements,
            token_budget=req.token_budget,
            previous_snapshot=previous_snapshot,
            active_window=active_window,
        )
        metrics.update(attention_metrics)
        warnings.extend(attention_warnings)
    except Exception as exc:
        warnings.append(f"Foveated attention error: {exc}")
    metrics["attention_ms"] = round((time.time() - t_attention) * 1000, 1)

    # ------------------------------------------------------------------
    # 6. OCR text (full concatenated)
    # ------------------------------------------------------------------
    ocr_text = " ".join(b.text for b in ocr_blocks if b.text and not b.suspicious).strip() or None

    # ------------------------------------------------------------------
    # 7. Screen summary
    # ------------------------------------------------------------------
    screen_summary = ""
    if req.summarize:
        screen_summary = build_screen_summary(active_window, elements, mode=req.mode)

    # ------------------------------------------------------------------
    # 8. Save artifact
    # ------------------------------------------------------------------
    screenshot_artifact_id: Optional[str] = None
    if req.include_screenshot_artifact:
        screenshot_artifact_id = _save_screenshot_artifact(req.job_id, img_data)

    annotated_artifact_id: Optional[str] = None
    if req.include_annotated_artifact:
        from .som_annotator import create_som_annotation
        annotated_data = create_som_annotation(img_data, elements)
        if annotated_data:
            from jobs.artifacts import save_artifact # type: ignore
            try:
                ref = save_artifact(req.job_id, "screenshot_annotated", annotated_data, "png", "image/png")
                if ref:
                    annotated_artifact_id = ref.id
            except Exception as exc:
                logger.debug(f"[perception] save_artifact for SoM failed: {exc}")

    # ------------------------------------------------------------------
    # 8.5. Physics / Topology Profile
    # ------------------------------------------------------------------
    topology = None
    if getattr(req, "include_physics", True):
        t_physics = time.time()
        try:
            topology = compute_topology_profile(elements)
            metrics["physics_ms"] = round((time.time() - t_physics) * 1000, 1)
            metrics["topology_signature"] = topology.signature
            metrics["topology_lz_complexity"] = topology.lz_complexity
            metrics["topology_katz_fractal_dimension"] = topology.katz_fractal_dimension
            metrics["topology_spectral_flatness"] = topology.spectral_flatness
        except Exception as exc:
            warnings.append(f"Physics topology error: {exc}")
            metrics["physics_ms"] = round((time.time() - t_physics) * 1000, 1)

    # ------------------------------------------------------------------
    # 9. Build snapshot state
    # ------------------------------------------------------------------
    metrics["total_ms"] = round((time.time() - t_start) * 1000, 1)

    snapshot = UISnapshotState(
        snapshot_id=new_snapshot_id(),
        job_id=req.job_id,
        created_at=time.time(),
        mode=req.mode,
        origin=list(origin),
        active_window=active_window,
        screenshot_artifact_id=screenshot_artifact_id,
        annotated_artifact_id=annotated_artifact_id,
        ocr_text=ocr_text,
        ocr_blocks=ocr_blocks,
        elements=elements,
        screen_summary=screen_summary,
        warnings=warnings,
        metrics=metrics,
        attention_tree=attention_tree,
        focus_ref_id=resolved_focus_ref_id,
        detail_level=req.detail_level,
        topology=topology,
    )

    return snapshot


# ---------------------------------------------------------------------------
# Light observe — for wait/verify loops (no artifact save, fewer elements)
# ---------------------------------------------------------------------------


def build_light_observation(
    job_id: str,
    mode: str = "active_window",
    ocr_lang: str = "eng+vie",
    max_elements: int = 100,
    max_ocr_blocks: int = 300,
    include_physics: bool = False,
    include_ocr: bool = True,
    include_ui_tree: bool = True,
    include_geometry: bool = True,
    ocr_backend: str = "tesseract",
) -> UISnapshotState:
    """
    Lightweight observe for polling loops. No artifact saved, minimal processing.
    """
    light_req = UIObserveRequest(
        job_id=job_id,
        mode=mode,  # type: ignore[arg-type]
        include_ocr=include_ocr,
        include_ui_tree=include_ui_tree,
        include_geometry=include_geometry,
        include_screenshot_artifact=False,
        include_annotated_artifact=False,
        max_elements=max_elements,
        max_ocr_blocks=max_ocr_blocks,
        ocr_lang=ocr_lang,
        ocr_backend=ocr_backend,  # type: ignore[arg-type]
        interactive_only=True,
        min_confidence=0.1,
        summarize=False,
        include_raw=False,
        include_physics=include_physics,
    )
    return build_observation(light_req)
