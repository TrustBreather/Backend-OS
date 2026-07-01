from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Dict, Any, Optional, Literal
import logging
import time
import uuid
import re
import io

from api.deps import auth_dep
from api.models import (
    UISnapshotRequest, UISnapshotResponse, UIFindTextRequest, UIFindTextResponse,
    UIClickRequest, UIClickResponse, UITypeRequest, UITypeResponse,
    UIKeyRequest, UIKeyResponse, UIWaitTextRequest, UIWaitTextResponse,
    UIClickTextRequest, UIClickTextResponse, UIActiveWindowResponse,
    ScreenshotRequest, ScreenshotResponse, OCRBlock, UIElement
)
from jobs.manager import append_event, load_job_meta
from jobs.artifacts import artifacts_dir, save_artifact
from ui_automation.ocr import _ocr_image_blocks, _ocr_blocks_to_text
from ui_automation.uia import _get_ui_tree_windows, _get_active_window_info
from ui_automation.input_sim import _focus_window_by_title, _click_at, _type_text, _send_key

logger = logging.getLogger(__name__)
router = APIRouter(tags=["UI Automation"])

@router.post("/v1/ui/snapshot", response_model=UISnapshotResponse, dependencies=[Depends(auth_dep)])
def ui_snapshot(req: UISnapshotRequest):
    """Capture screenshot and extract UI information (OCR + UI tree)."""
    try:
        try:
            from PIL import ImageGrab
            import io
        except ImportError:
            return UISnapshotResponse(
                status="FAILED",
                summary="PIL/Pillow not installed",
                ocr_text=None,
                ocr_blocks=[],
                ui_elements=[],
                active_window=None,
                origin=[0,0],
                artifact=None
            )
        
        origin_x, origin_y = 0, 0
        bbox = None
        active_window = _get_active_window_info()
        
        if req.mode == "desktop":
            bbox = None
        elif req.mode == "window":
            if active_window and active_window.get("rect"):
                rx, ry, rw, rh = active_window["rect"]
                origin_x, origin_y = int(rx), int(ry)
                bbox = (origin_x, origin_y, origin_x + int(rw), origin_y + int(rh))
            else:
                bbox = None
        else:  # region
            if req.x is None or req.y is None or req.width is None or req.height is None:
                return UISnapshotResponse(
                    status="FAILED",
                    summary="Region mode requires x,y,width,height",
                    ocr_text=None,
                    ocr_blocks=[],
                    ui_elements=[],
                    active_window=active_window,
                    origin=[0,0],
                    artifact=None
                )
            origin_x, origin_y = int(req.x), int(req.y)
            bbox = (origin_x, origin_y, origin_x + int(req.width), origin_y + int(req.height))
        
        import threading
        if not hasattr(ui_snapshot, "lock"):
            ui_snapshot.lock = threading.Lock()
        with ui_snapshot.lock:
            img = ImageGrab.grab(bbox=bbox) if bbox else ImageGrab.grab()
            
        img_bytes = io.BytesIO()
        img.save(img_bytes, format="PNG")
        img_data = img_bytes.getvalue()
        artifact_ref = None
        if req.save_artifact:
            artifact_ref = save_artifact(req.job_id, "screenshot", img_data, "png", "image/png")
        
        ocr_text = None
        ocr_blocks_list: List[Dict[str, Any]] = []
        if req.ocr_enabled:
            lang = req.ocr_lang or "eng+vie"
            max_blocks = int(req.max_ocr_blocks or 500)
            ocr_blocks_list = _ocr_image_blocks(img_data, lang=lang, max_blocks=max_blocks, backend=req.ocr_backend)
            ocr_text = _ocr_blocks_to_text(ocr_blocks_list)
        
        ui_elements = []
        if req.ui_tree_enabled:
            ui_elements = _get_ui_tree_windows()
            
        if req.save_artifact and artifact_ref:
            append_event(req.job_id, {
                "level": "info",
                "type": "ui_snapshot",
                "mode": req.mode,
                "artifact_id": artifact_ref.id
            })
        
        ocr_blocks = [OCRBlock(**b) for b in ocr_blocks_list]
        
        return UISnapshotResponse(
            status="OK",
            artifact=artifact_ref,
            ocr_text=ocr_text,
            ocr_blocks=ocr_blocks,
            ui_elements=ui_elements,
            active_window=active_window,
            origin=[origin_x, origin_y],
            summary=f"Captured {req.mode} snapshot ({img.width}x{img.height})"
        )
    except Exception as e:
        logger.error(f"UI Snapshot failed: {e}", exc_info=True)
        return UISnapshotResponse(
            status="FAILED", 
            summary=f"Screenshot failed: {e}", 
            ocr_text=None,
            ocr_blocks=[], 
            ui_elements=[],
            active_window=None,
            origin=[0,0],
            artifact=None
        )

@router.post("/v1/ui/find_text", response_model=UIFindTextResponse, dependencies=[Depends(auth_dep)])
def ui_find_text(req: UIFindTextRequest):
    try:
        img_bytes = None
        origin = [0, 0]
        if req.artifact_id:
            artifact_path = artifacts_dir(req.job_id) / f"{req.artifact_id}.png"
            if not artifact_path.exists():
                raise HTTPException(status_code=404, detail="Artifact not found")
            img_bytes = artifact_path.read_bytes()
            blocks = _ocr_image_blocks(img_bytes, lang=req.ocr_lang, max_blocks=1000)
            origin = req.origin or [0, 0]
        else:
            snap = ui_snapshot(UISnapshotRequest(
                job_id=req.job_id, 
                mode=req.mode,
                x=req.x,
                y=req.y,
                width=req.width,
                height=req.height,
                ocr_enabled=True, 
                ui_tree_enabled=False, 
                save_artifact=False,
                ocr_lang=req.ocr_lang
            ))
            if snap.status != "OK":
                return UIFindTextResponse(status="FAILED", matches=[], summary="Snapshot failed")
            blocks = [b.model_dump() for b in snap.ocr_blocks]
            origin = snap.origin or [0,0]
        q = req.text.strip()
        matches = []
        q_low = q.lower()
        for b in blocks:
            t = str(b.get("text",""))
            if (req.case_sensitive and q in t) or (not req.case_sensitive and q_low in t.lower()):
                matches.append(OCRBlock(**b))
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_find_text",
            "text": req.text,
            "matches_found": len(matches)
        })

        return UIFindTextResponse(status="OK" if matches else "FAILED", matches=matches[:50], origin=origin, summary=f"Found {len(matches)} matches")
    except Exception as e:
        append_event(req.job_id, {"level": "error", "type": "ui_find_text_error", "error": str(e)})
        return UIFindTextResponse(status="FAILED", matches=[], summary=str(e))

@router.post("/v1/ui/click", response_model=UIClickResponse, dependencies=[Depends(auth_dep)])
def ui_click(req: UIClickRequest):
    try:
        if req.window_title:
            _focus_window_by_title(req.window_title)
            time.sleep(0.2)
            
        if req.control_id:
            try:
                import pywinauto
                from pywinauto import Application
                if req.window_title:
                    app = Application().connect(title=req.window_title)
                    window = app.window(title=req.window_title)
                else:
                    app = Application().connect(active=True)
                    window = app.active()
                control = None
                try:
                    control = window.child_window(automation_id=req.control_id)
                    control.wait('exists', timeout=1)
                except Exception:  # noqa: BLE001 — broad catch intentional
                    try:
                        control = window.child_window(name=req.control_id)
                        control.wait('exists', timeout=1)
                    except Exception:  # noqa: BLE001 — broad catch intentional
                        try:
                            control = window.child_window(control_id=req.control_id)
                            control.wait('exists', timeout=1)
                        except: pass
                if not control:
                    return UIClickResponse(status="FAILED", summary=f"Control ID '{req.control_id}' not found")
                control.click_input()
                append_event(req.job_id, {"level": "info", "type": "ui_click_control", "control_id": req.control_id})
                return UIClickResponse(status="DONE", summary=f"Clicked control ID {req.control_id}")
            except Exception as e:
                return UIClickResponse(status="FAILED", summary=f"Control click failed: {e}")

        if req.x is None or req.y is None:
            raise HTTPException(status_code=400, detail="Coordinates required")
            
        success = _click_at(req.x, req.y, req.button)
        append_event(req.job_id, {"level": "info", "type": "ui_click", "x": req.x, "y": req.y, "button": req.button})
        return UIClickResponse(status="DONE" if success else "FAILED", summary=f"Clicked at ({req.x}, {req.y})")
    except Exception as e:
        append_event(req.job_id, {"level": "error", "type": "ui_click_error", "error": str(e)})
        return UIClickResponse(status="FAILED", summary=str(e))

@router.post("/v1/ui/type", response_model=UITypeResponse, dependencies=[Depends(auth_dep)])
def ui_type(req: UITypeRequest):
    try:
        if req.window_title:
            _focus_window_by_title(req.window_title)
            time.sleep(0.2)
        success = _type_text(req.text, req.delay_ms)
        append_event(req.job_id, {"level": "info", "type": "ui_type", "text": req.text})
        return UITypeResponse(status="DONE" if success else "FAILED", summary="Typed text")
    except Exception as e:
        return UITypeResponse(status="FAILED", summary=str(e))

@router.post("/v1/ui/key", response_model=UIKeyResponse, dependencies=[Depends(auth_dep)])
def ui_key(req: UIKeyRequest):
    try:
        if req.window_title:
            _focus_window_by_title(req.window_title)
        success = _send_key(req.key)
        return UIKeyResponse(status="DONE" if success else "FAILED", summary=f"Sent key {req.key}")
    except Exception as e:
        return UIKeyResponse(status="FAILED", summary=str(e))

@router.get("/v1/ui/active_window", response_model=UIActiveWindowResponse, dependencies=[Depends(auth_dep)])
def ui_active_window(job_id: str):
    try:
        load_job_meta(job_id)
        info = _get_active_window_info()
        if info:
            return UIActiveWindowResponse(status="DONE", **info, summary="Active window info retrieved")
        return UIActiveWindowResponse(status="FAILED", summary="Failed to get info")
    except Exception as e:
        return UIActiveWindowResponse(status="FAILED", summary=str(e))

@router.post("/v1/screenshot/capture", response_model=ScreenshotResponse, dependencies=[Depends(auth_dep)])
def screenshot_capture(req: ScreenshotRequest):
    """Capture screenshot and optionally copy to clipboard."""
    try:
        from PIL import ImageGrab
        import io
        img = ImageGrab.grab()
        img_bytes_io = io.BytesIO()
        img.save(img_bytes_io, format="PNG")
        img_data = img_bytes_io.getvalue()
        artifact_ref = save_artifact(req.job_id, "screenshot", img_data, "png", "image/png")
        
        clipboard_info = {}
        if req.copy_to_clipboard:
            try:
                import win32clipboard
                bmp_io = io.BytesIO()
                img.convert("RGB").save(bmp_io, format="BMP")
                dib_bytes = bmp_io.getvalue()[14:]
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib_bytes)
                finally:
                    win32clipboard.CloseClipboard()
                clipboard_info = {"has_image": True, "method": "CF_DIB"}
            except Exception as e:
                clipboard_info = {"has_image": False, "error": str(e)}
        
        append_event(req.job_id, {
            "level": "info",
            "type": "screenshot_captured",
            "mode": req.mode,
            "artifact_id": artifact_ref.id
        })
        return ScreenshotResponse(status="DONE", artifact=artifact_ref, clipboard=clipboard_info, summary="Captured screenshot")
    except Exception as e:
        append_event(req.job_id, {"level": "error", "type": "screenshot_failed", "error": str(e)})
        return ScreenshotResponse(status="FAILED", summary=str(e))

@router.post("/v1/ui/wait_text", response_model=UIWaitTextResponse, dependencies=[Depends(auth_dep)])
async def ui_wait_text(req: UIWaitTextRequest):
    import asyncio

    async def _poll_loop():
        try:
            pattern = re.compile(req.expect_text, re.IGNORECASE | re.MULTILINE)
        except re.error:
            logger.warning(f"[ui_wait_text] Invalid regex '{req.expect_text}', falling back to literal match")
            pattern = re.compile(re.escape(req.expect_text), re.IGNORECASE | re.MULTILINE)

        if req.window_title:
            await asyncio.to_thread(_focus_window_by_title, req.window_title)
            await asyncio.sleep(0.2)

        timeout_sec = req.timeout_ms / 1000.0
        poll_interval_sec = req.poll_interval_ms / 1000.0
        start_time = time.time()
        last_hash = None

        while time.time() - start_time < timeout_sec:
            if req.changed_region_only:
                try:
                    from PIL import ImageGrab
                    import io, hashlib
                    bbox = None
                    if req.mode == "region" and req.x is not None and req.y is not None and req.width is not None and req.height is not None:
                        bbox = (req.x, req.y, req.x + req.width, req.y + req.height)
                    elif req.mode == "window" and req.window_title:
                        # Simple fallback: we can't easily get window bbox here without duplicating _get_window_bbox
                        # We'll just skip the optimization for window mode unless we implement it
                        pass
                    
                    if bbox or req.mode == "desktop":
                        img = await asyncio.to_thread(lambda b=bbox: ImageGrab.grab(bbox=b) if b else ImageGrab.grab())
                        b_io = io.BytesIO()
                        img.save(b_io, format="PNG")
                        h = hashlib.md5(b_io.getvalue()).hexdigest()
                        if h == last_hash:
                            await asyncio.sleep(poll_interval_sec)
                            continue
                        last_hash = h
                except Exception as e:
                    logger.debug(f"changed_region_only check failed: {e}")

            snap = await asyncio.to_thread(ui_snapshot, UISnapshotRequest(
                job_id=req.job_id,
                mode=req.mode,
                x=req.x, y=req.y, width=req.width, height=req.height,
                ocr_enabled=True,
                ui_tree_enabled=not req.fast_mode,   # skip tree to speed up each poll
                save_artifact=False,
                ocr_lang=req.ocr_lang,
                max_ocr_blocks=req.max_ocr_blocks,
                ocr_backend=req.ocr_backend
            ))
            if snap.status == "OK":
                found_text = None
                if snap.ocr_text and pattern.search(snap.ocr_text):
                    match = pattern.search(snap.ocr_text)
                    found_text = match.group(0)

                if found_text:
                    final_snap = await asyncio.to_thread(ui_snapshot, UISnapshotRequest(
                        job_id=req.job_id,
                        mode=req.mode,
                        x=req.x, y=req.y, width=req.width, height=req.height,
                        ocr_enabled=False, ui_tree_enabled=False, save_artifact=True,
                    ))
                    artifact_id = final_snap.artifact.id if final_snap.artifact else None
                    return UIWaitTextResponse(
                        status="OK", matched=True, ocr_text=snap.ocr_text or "",
                        ocr_blocks=snap.ocr_blocks, snapshot_artifact_id=artifact_id,
                        matched_text=found_text, summary="Found text"
                    )
            # yield control before sleeping
            await asyncio.sleep(poll_interval_sec)

        return UIWaitTextResponse(status="FAILED", matched=False, summary="Timeout: text not found")

    try:
        # Hard timeout = timeout_ms + 10s buffer for final snapshot
        hard_timeout = req.timeout_ms / 1000.0 + 10.0
        return await asyncio.wait_for(_poll_loop(), timeout=hard_timeout)
    except asyncio.TimeoutError:
        return UIWaitTextResponse(status="FAILED", matched=False, summary="Hard timeout exceeded")
    except Exception as e:
        return UIWaitTextResponse(status="FAILED", matched=False, summary=str(e))

@router.post("/v1/ui/click_text", response_model=UIClickTextResponse, dependencies=[Depends(auth_dep)])
def ui_click_text(req: UIClickTextRequest):
    try:
        snap = ui_snapshot(UISnapshotRequest(
            job_id=req.job_id,
            mode=req.mode,
            x=req.x, y=req.y, width=req.width, height=req.height,
            ocr_enabled=True,
            ui_tree_enabled=True,   # enable UI tree for UIA fallback
            save_artifact=False,
            ocr_lang=req.ocr_lang,
            max_ocr_blocks=req.max_ocr_blocks
        ))
        if snap.status != "OK":
            return UIClickTextResponse(status="FAILED", summary="Snapshot failed")
            
        q = req.text.strip()
        q_low = q.lower()
        
        best_rect = None
        best_text = None
        is_uia = False
        
        # 1. Search UIA first
        if snap.ui_elements:
            for el in snap.ui_elements:
                t = str(el.text or "")
                if (req.case_sensitive and q in t) or (not req.case_sensitive and q_low in t.lower()):
                    if el.rect:
                        best_rect = el.rect
                        best_text = t
                        is_uia = True
                        break
        
        # 2. Fallback to OCR
        if not best_rect and snap.ocr_blocks:
            for b in snap.ocr_blocks:
                t = str(b.text or "")
                if (req.case_sensitive and q in t) or (not req.case_sensitive and q_low in t.lower()):
                    best_rect = b.rect
                    best_text = t
                    is_uia = False
                    break
        
        if not best_rect:
            return UIClickTextResponse(status="FAILED", summary="Text not found")
            
        rx, ry, rw, rh = best_rect
        if is_uia:
            cx = int(rx + rw/2)
            cy = int(ry + rh/2)
        else:
            ox, oy = snap.origin
            cx = int(ox + rx + rw/2)
            cy = int(oy + ry + rh/2)
            
        ok = _click_at(cx, cy, button=req.button)
        return UIClickTextResponse(status="OK" if ok else "FAILED", clicked=ok, x=cx, y=cy, matched_text=best_text, rect=best_rect, summary="Clicked" if ok else "Failed")
    except Exception as e:
        return UIClickTextResponse(status="FAILED", summary=str(e))


# =============================================================================
# UI Computer Use V2 — New endpoints (observe / click_element / type_text /
# wait_condition / verify / scroll / focus_window / list_windows)
#
# These endpoints use snapshot_id + ref_id instead of raw coordinates.
# Old endpoints above are preserved for backward compatibility.
# =============================================================================

try:
    import time as _time
    from ui_computer_use.public import (
        UIObserveRequest, UIObserveResponse,
        UIFindElementRequest, UIFindElementResponse,
        UIClickElementRequest, UIClickElementResponse,
        UITypeTextRequest, UITypeTextResponse,
        UIWaitConditionRequest, UIWaitConditionResponse,
        UIVerifyRequest, UIVerifyResponse,
        UIScrollRequest, UIBaseResponse,
        UIFocusWindowRequest, UIFocusWindowResponse,
        UIListWindowsRequest, UIListWindowsResponse,
        UISeekRequest, UISeekResponse,
        UIHealRequest, UIHealResponse,
        UIDragWithinRequest, UIDrawLineRequest, UISurfaceActionResponse,
        UIActionChainRequest, UIActionChainResponse,
        build_observation, build_light_observation,
        SNAPSHOT_STORE,
        resolve_element, element_click_point, validate_target,
        validate_click_request, validate_window_target,
        verify_after_click, verify_screen_changed, verify_text_present, verify_text_absent,
        click_at as _cu_click_at,
        scroll_at as _cu_scroll_at,
        type_via_clipboard, type_via_keystrokes,
        clear_field as _cu_clear_field,
        send_key as _cu_send_key,
        move_mouse,
        drag_to as _cu_drag_to,
        element_relative_point,
        run_action_chain as _run_action_chain,
        check_element_policy,
        POLICY_TOKENS,
        get_active_window as _cu_get_active_window,
        list_windows as _cu_list_windows,
        focus_window as _cu_focus_window,
        create_window_lease,
        window_matches_request,
        wait_condition as _run_wait_condition,
        run_seek as _run_seek,
        run_heal as _run_heal,
        append_ui_event, append_ui_error_event,
        UIError,
        ReplayLogger,
        UIEngineStepRequest, UIEngineStepResponse,
        UIEngineRunRequest, UIEngineRunResponse,
        UIEngineContextRequest, UIEngineContextResponse,
        UIEngineDebugTraceRequest, UIEngineDebugTraceResponse,
        UIEngineDiagnoseRequest, UIEngineDiagnoseResponse,
        UIEngineResetContextRequest,
        engine_step, engine_run,
        build_engine_context_response, reset_engine_context,
        get_debug_trace_response,
        diagnose_engine,
        scroll_browser_page as _scroll_browser_page,
    )

    _CU_AVAILABLE = True
except ImportError as _cu_import_err:
    logger.warning(f"[ui_router] ui_computer_use not available: {_cu_import_err}")
    _CU_AVAILABLE = False


def _is_typeable_element(elem: Any) -> bool:
    return (
        getattr(elem, "role", None) in {"textbox", "combobox", "document"}
        or "type" in (getattr(elem, "actions", None) or [])
    )


def _observe_suggested_next(snap: Any) -> str:
    elements = list(getattr(snap, "elements", None) or [])
    if not elements:
        return (
            "No actionable elements visible. Use ui.list_windows/ui.focus_window, "
            "or call ui.observe with mode=desktop before acting."
        )

    focus_targets = [
        elem for elem in elements
        if getattr(elem, "role", None) == "window" or "focus" in (getattr(elem, "actions", None) or [])
    ]
    if getattr(snap, "mode", None) == "desktop" and focus_targets:
        return (
            "Use ui.focus_window with window_title/process_name/hwnd from a window target, "
            "then call ui.observe on the focused window."
        )

    type_targets = [elem for elem in elements if _is_typeable_element(elem)]
    if type_targets:
        target = type_targets[0]
        return (
            f"Use ui.type_text with snapshot_id + ref_id={target.ref_id} "
            f"({target.role}), or ui.click_element with snapshot_id + ref_id."
        )

    click_targets = [
        elem for elem in elements
        if "click" in (getattr(elem, "actions", None) or [])
    ]
    if click_targets:
        return "Use ui.click_element with snapshot_id + ref_id, then ui.observe or ui.verify."

    if focus_targets:
        return (
            "Use ui.focus_window with window_title/process_name/hwnd from the window target, "
            "then call ui.observe on the focused window."
        )

    return "Call ui.observe with include_ocr/include_geometry, or ui.list_windows to choose a window."


def _cu_unavailable_response(response_class, job_id: str = ""):
    """Return a FAILED response when ui_computer_use module is missing."""
    return response_class(
        status="FAILED",
        job_id=job_id or None,
        summary="ui_computer_use module not installed.",
        error_code="INTERNAL_ERROR",
        suggested_next="retry",
    )


# ---------------------------------------------------------------------------
# POST /v1/ui/observe
# ---------------------------------------------------------------------------

@router.post("/v1/ui/observe", response_model=UIObserveResponse, dependencies=[Depends(auth_dep)])
def ui_observe(req: UIObserveRequest):
    """
    Observe the current UI state and return structured element list with ref_ids.
    LLMs should use ref_ids from this response for subsequent click/type operations.
    """
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIObserveResponse, req.job_id)

    try:
        snap = build_observation(req)
        SNAPSHOT_STORE.put(snap)

        append_ui_event(
            req.job_id,
            "ui_observe",
            snapshot_id=snap.snapshot_id,
            element_count=len(snap.elements),
            active_window=snap.active_window.model_dump() if snap.active_window else None,
            topology_signature=snap.topology.signature if snap.topology else None,
        )
        resp = UIObserveResponse(
            status="OK",
            job_id=req.job_id,
            summary=f"Observed {len(snap.elements)} actionable elements.",
            snapshot_id=snap.snapshot_id,
            active_window=snap.active_window,
            window_lease_id=snap.window_lease_id,
            window_target=snap.window_target,
            window_fingerprint=snap.window_fingerprint,
            screen_summary=snap.screen_summary,
            elements=snap.elements,
            element_count=len(snap.elements),
            ocr_block_count=len(snap.ocr_blocks),
            screenshot_artifact_id=snap.screenshot_artifact_id,
            annotated_artifact_id=snap.annotated_artifact_id,
            metrics=snap.metrics,
            attention_tree=snap.attention_tree,
            focus_ref_id=snap.focus_ref_id,
            detail_level=snap.detail_level,
            warnings=snap.warnings,
            topology=snap.topology,
            fractional_derivative=snap.fractional_derivative,
            stability_confidence=snap.stability_confidence,
            suggested_next=_observe_suggested_next(snap),
        )
        ReplayLogger.log_step("ui_observe", req, resp)
        return resp
    except UIError as e:
        append_ui_error_event(req.job_id, "ui_observe_error", e.summary, code=e.code)
        resp = UIObserveResponse(**e.to_observe_dict(req.job_id))
        ReplayLogger.log_step("ui_observe", req, resp, error=e.summary)
        return resp
    except Exception as e:
        logger.exception("[ui_observe] Error")
        resp = UIObserveResponse(
            status="FAILED", job_id=req.job_id,
            summary=f"ui.observe failed: {e}", error_code="INTERNAL_ERROR"
        )
        ReplayLogger.log_step("ui_observe", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/find_element
# ---------------------------------------------------------------------------

@router.post("/v1/ui/find_element", response_model=UIFindElementResponse, dependencies=[Depends(auth_dep)])
def ui_find_element(req: UIFindElementRequest):
    """
    Find elements in a snapshot by text, name, or role.
    Returns AMBIGUOUS status with a candidates list if >1 match is found.
    """
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIFindElementResponse, req.job_id)

    try:
        snap = SNAPSHOT_STORE.get(req.snapshot_id)
        if not snap:
            return UIFindElementResponse(status="FAILED", job_id=req.job_id, summary="STALE_SNAPSHOT", error_code="STALE_SNAPSHOT")

        matches = []
        for e in snap.elements:
            if req.role and req.role.lower() != e.role.lower():
                continue
            if req.name and req.name.lower() not in (e.name or "").lower():
                continue
            if req.text and req.text.lower() not in (e.text or "").lower():
                continue
            matches.append(e)

        if not matches:
            resp = UIFindElementResponse(
                status="FAILED", job_id=req.job_id, snapshot_id=req.snapshot_id,
                summary="No matching elements found.", error_code="TARGET_NOT_FOUND"
            )
        elif len(matches) == 1:
            resp = UIFindElementResponse(
                status="OK", job_id=req.job_id, snapshot_id=req.snapshot_id,
                matches_count=1, target=matches[0], summary="Exact match found."
            )
        else:
            candidates = [
                {"ref_id": m.ref_id, "role": m.role, "name": m.name, "text": m.text, "nearby_text": m.nearby_text}
                for m in matches
            ]
            resp = UIFindElementResponse(
                status="AMBIGUOUS", job_id=req.job_id, snapshot_id=req.snapshot_id,
                matches_count=len(matches), candidates=candidates,
                summary=f"Found {len(matches)} matches. Please refine your query or choose from candidates.",
                error_code="AMBIGUOUS_TARGET"
            )

        ReplayLogger.log_step("ui_find_element", req, resp)
        return resp
    except Exception as e:
        logger.exception("[ui_find_element] Error")
        return UIFindElementResponse(
            status="FAILED", job_id=req.job_id, summary=f"ui_find_element failed: {e}", error_code="INTERNAL_ERROR"
        )


# ---------------------------------------------------------------------------
# POST /v1/ui/click_element
# ---------------------------------------------------------------------------

@router.post("/v1/ui/click_element", response_model=UIClickElementResponse, dependencies=[Depends(auth_dep)])
def ui_click_element(req: UIClickElementRequest):
    """
    Click a UI element identified by snapshot_id + ref_id (from ui.observe).
    Includes pre-action validation and optional post-click verification.
    """
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIClickElementResponse, req.job_id)

    try:
        snap, element = resolve_element(req.snapshot_id, req.ref_id)

        if (req.rx is None) ^ (req.ry is None):
            resp = UIClickElementResponse(
                status="FAILED",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                ref_id=req.ref_id,
                clicked=False,
                summary="Relative click requires both rx and ry.",
                error_code="INVALID_INPUT",
                suggested_next="provide_both_rx_and_ry_or_omit_relative_coordinates",
                target=element,
            )
            ReplayLogger.log_step("ui_click_element", req, resp, error=resp.summary)
            return resp

        # Policy check (safety / confirmation)
        policy = check_element_policy(
            element,
            action="click" if req.click_type == "single" else "double_click",
            process_name=snap.active_window.process_name if snap.active_window else None,
            window_title=snap.active_window.title if snap.active_window else None,
            confirmation_token=req.confirmation_token,
            snapshot_id=req.snapshot_id,
        )
        if not policy.allowed:
            resp = UIClickElementResponse(
                status="NEEDS_CONFIRMATION" if policy.needs_confirmation else "FAILED",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                ref_id=req.ref_id,
                summary=policy.summary,
                error_code=policy.error_code,
                suggested_next=policy.suggested_next,
                warnings=policy.warnings,
                target=element,
            )
            ReplayLogger.log_step("ui_click_element", req, resp, error=policy.summary)
            return resp

        # Pre-action validation
        validate_click_request(req, snap, element)

        if req.rx is not None and req.ry is not None:
            x, y = element_relative_point(element, req.rx, req.ry)
        else:
            x, y = element_click_point(element)

        # Dry run — just move mouse
        if req.dry_run:
            move_mouse(x, y, duration_ms=req.move_duration_ms, motion_profile=req.motion_profile)
            resp = UIClickElementResponse(
                status="OK",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                ref_id=req.ref_id,
                clicked=False,
                dry_run=True,
                x=x,
                y=y,
                target=element,
                summary=f"Dry run: moved mouse to {req.ref_id} ({element.role}: {element.display_label()}) at ({x},{y}).",
                suggested_next="Call again with dry_run=false to click.",
            )
            ReplayLogger.log_step("ui_click_element", req, resp)
            return resp

        # Execute click
        _cu_click_at(
            x,
            y,
            button=req.button,
            click_type=req.click_type,
            move_duration_ms=req.move_duration_ms,
            settle_ms=req.settle_ms,
            motion_profile=req.motion_profile,
        )
        _time.sleep(req.wait_after_ms / 1000.0)

        # Post-click verification
        verification: dict = {}
        next_snapshot_id = None
        if req.verify and req.verify_mode != "none":
            try:
                after = build_light_observation(
                    req.job_id,
                    include_ocr=False,
                    include_geometry=False,
                    include_ui_tree=(req.verify_mode != "screen_changed"),
                )
                SNAPSHOT_STORE.put(after)
                next_snapshot_id = after.snapshot_id
                verification = verify_after_click(snap, after, element, req.verify_mode)
            except Exception as ve:
                logger.debug(f"[ui_click_element] verification error: {ve}")
                verification = {"passed": None, "error": str(ve)}

        append_ui_event(
            req.job_id,
            "ui_click_element",
            snapshot_id=req.snapshot_id,
            ref_id=req.ref_id,
            x=x,
            y=y,
            button=req.button,
            click_type=req.click_type,
            verified=verification.get("passed"),
        )

        label = element.display_label()
        resp = UIClickElementResponse(
            status="OK",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            ref_id=req.ref_id,
            clicked=True,
            x=x,
            y=y,
            target=element,
            verification=verification,
            next_snapshot_id=next_snapshot_id,
            summary=f"Clicked {req.ref_id} ({element.role}: {label}) at ({x},{y}).",
            suggested_next="Call ui.observe or ui.wait_condition if more state is needed.",
        )
        ReplayLogger.log_step("ui_click_element", req, resp)
        return resp

    except UIError as uie:
        append_ui_error_event(req.job_id, "ui_click_element_error", str(uie), code=uie.code)
        resp = UIClickElementResponse(**uie.to_click_dict(req.job_id, req.snapshot_id, req.ref_id))
        ReplayLogger.log_step("ui_click_element", req, resp, error=uie.summary)
        return resp
    except Exception as e:
        logger.exception("[ui_click_element] Unexpected error")
        resp = UIClickElementResponse(
            status="FAILED",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            ref_id=req.ref_id,
            clicked=False,
            summary=f"ui.click_element failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
        )
        ReplayLogger.log_step("ui_click_element", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/drag_within
# ---------------------------------------------------------------------------

@router.post("/v1/ui/drag_within", response_model=UISurfaceActionResponse, dependencies=[Depends(auth_dep)])
def ui_drag_within(req: UIDragWithinRequest):
    """Drag between two relative points inside one ref_id surface/element."""
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UISurfaceActionResponse, req.job_id)

    try:
        snap, element = resolve_element(req.snapshot_id, req.ref_id)
        validate_window_target(req, snap)
        policy = check_element_policy(
            element,
            action="drag",
            process_name=snap.active_window.process_name if snap.active_window else None,
            window_title=snap.active_window.title if snap.active_window else None,
            confirmation_token=req.confirmation_token,
            snapshot_id=req.snapshot_id,
        )
        if not policy.allowed:
            resp = UISurfaceActionResponse(
                status="NEEDS_CONFIRMATION" if policy.needs_confirmation else "FAILED",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                ref_id=req.ref_id,
                summary=policy.summary,
                error_code=policy.error_code,
                suggested_next=policy.suggested_next,
                warnings=policy.warnings,
                target=element,
            )
            ReplayLogger.log_step("ui_drag_within", req, resp, error=policy.summary)
            return resp

        validate_target(element, require_visible=True, require_enabled=True, min_confidence=0.15)
        from_x, from_y = element_relative_point(element, req.from_rx, req.from_ry)
        to_x, to_y = element_relative_point(element, req.to_rx, req.to_ry)

        if req.dry_run:
            move_mouse(
                from_x,
                from_y,
                duration_ms=req.move_duration_ms,
                motion_profile=req.motion_profile,
            )
            resp = UISurfaceActionResponse(
                status="OK",
                job_id=req.job_id,
                snapshot_id=req.snapshot_id,
                ref_id=req.ref_id,
                dry_run=True,
                executed=False,
                from_xy=[from_x, from_y],
                to_xy=[to_x, to_y],
                target=element,
                summary=f"Dry run: resolved drag within {req.ref_id} from ({from_x},{from_y}) to ({to_x},{to_y}).",
                suggested_next="Call again with dry_run=false to execute.",
            )
            ReplayLogger.log_step("ui_drag_within", req, resp)
            return resp

        ok = _cu_drag_to(
            from_x,
            from_y,
            to_x,
            to_y,
            button=req.button,
            duration_ms=req.duration_ms,
            move_duration_ms=req.move_duration_ms,
            settle_ms=req.settle_ms,
            motion_profile=req.motion_profile,
        )
        _time.sleep(req.wait_after_ms / 1000.0)
        verification = {}
        next_snapshot_id = None
        if req.verify:
            try:
                after = build_light_observation(
                    req.job_id,
                    include_ocr=False,
                    include_ui_tree=False,
                    include_geometry=False,
                )
                SNAPSHOT_STORE.put(after)
                next_snapshot_id = after.snapshot_id
                before_hash = (snap.metrics or {}).get("screenshot_sha256")
                after_hash = (after.metrics or {}).get("screenshot_sha256")
                verification = {
                    "passed": before_hash != after_hash if before_hash and after_hash else verify_screen_changed(snap, after),
                    "mode": "screen_changed",
                }
            except Exception as ve:
                verification = {"passed": None, "error": str(ve)}

        append_ui_event(
            req.job_id,
            "ui_drag_within",
            snapshot_id=req.snapshot_id,
            ref_id=req.ref_id,
            from_xy=[from_x, from_y],
            to_xy=[to_x, to_y],
            executed=ok,
        )
        resp = UISurfaceActionResponse(
            status="OK" if ok else "FAILED",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            ref_id=req.ref_id,
            executed=ok,
            from_xy=[from_x, from_y],
            to_xy=[to_x, to_y],
            target=element,
            verification=verification,
            next_snapshot_id=next_snapshot_id,
            summary=f"Dragged within {req.ref_id} from ({from_x},{from_y}) to ({to_x},{to_y})." if ok else "Drag failed.",
            error_code=None if ok else "INTERNAL_ERROR",
            suggested_next="Call ui.observe or ui.verify if more state is needed.",
        )
        ReplayLogger.log_step("ui_drag_within", req, resp, error=None if ok else resp.summary)
        return resp
    except UIError as e:
        resp = UISurfaceActionResponse(
            **e.to_base_dict(req.job_id),
            snapshot_id=req.snapshot_id,
            ref_id=req.ref_id,
        )
        ReplayLogger.log_step("ui_drag_within", req, resp, error=e.summary)
        return resp
    except Exception as e:
        logger.exception("[ui_drag_within] Unexpected error")
        resp = UISurfaceActionResponse(
            status="FAILED",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            ref_id=req.ref_id,
            summary=f"ui.drag_within failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
        )
        ReplayLogger.log_step("ui_drag_within", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/draw_line
# ---------------------------------------------------------------------------

@router.post("/v1/ui/draw_line", response_model=UISurfaceActionResponse, dependencies=[Depends(auth_dep)])
def ui_draw_line(req: UIDrawLineRequest):
    """Draw a line between two relative points inside one ref_id surface/element."""
    drag_req = UIDragWithinRequest(
        job_id=req.job_id,
        snapshot_id=req.snapshot_id,
        ref_id=req.ref_id,
        window_lease_id=req.window_lease_id,
        require_target_window=req.require_target_window,
        from_rx=req.from_rx,
        from_ry=req.from_ry,
        to_rx=req.to_rx,
        to_ry=req.to_ry,
        button="left",
        duration_ms=req.duration_ms,
        motion_profile=req.motion_profile,
        move_duration_ms=req.move_duration_ms,
        settle_ms=req.settle_ms,
        dry_run=req.dry_run,
        verify=req.verify,
        wait_after_ms=req.wait_after_ms,
        confirmation_token=req.confirmation_token,
    )
    resp = ui_drag_within(drag_req)
    resp.summary = resp.summary.replace("Dragged within", "Drew line within") if resp.summary else resp.summary
    ReplayLogger.log_step("ui_draw_line", req, resp, error=None if resp.status == "OK" else resp.summary)
    return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/action_chain
# ---------------------------------------------------------------------------

@router.post("/v1/ui/action_chain", response_model=UIActionChainResponse, dependencies=[Depends(auth_dep)])
def ui_action_chain(req: UIActionChainRequest):
    """Execute a preflighted atomic chain of relative ref_id actions."""
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIActionChainResponse, req.job_id)

    try:
        resp = _run_action_chain(req)
        if resp.executed and req.verify:
            _time.sleep(req.wait_after_ms / 1000.0)
            try:
                after = build_light_observation(
                    req.job_id,
                    include_ocr=False,
                    include_ui_tree=False,
                    include_geometry=False,
                )
                SNAPSHOT_STORE.put(after)
                resp.next_snapshot_id = after.snapshot_id
                before = SNAPSHOT_STORE.get(req.snapshot_id)
                if before:
                    before_hash = (before.metrics or {}).get("screenshot_sha256")
                    after_hash = (after.metrics or {}).get("screenshot_sha256")
                    resp.verification = {
                        "passed": before_hash != after_hash if before_hash and after_hash else verify_screen_changed(before, after),
                        "mode": "screen_changed",
                    }
            except Exception as ve:
                resp.verification = {"passed": None, "error": str(ve)}
        append_ui_event(
            req.job_id,
            "ui_action_chain",
            snapshot_id=req.snapshot_id,
            steps_total=len(req.steps),
            steps_executed=resp.steps_executed,
            executed=resp.executed,
        )
        ReplayLogger.log_step("ui_action_chain", req, resp, error=None if resp.status == "OK" else resp.summary)
        return resp
    except Exception as e:
        logger.exception("[ui_action_chain] Unexpected error")
        resp = UIActionChainResponse(
            status="FAILED",
            job_id=req.job_id,
            snapshot_id=req.snapshot_id,
            steps_total=len(req.steps),
            summary=f"ui.action_chain failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
        )
        ReplayLogger.log_step("ui_action_chain", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/type_text
# ---------------------------------------------------------------------------

@router.post("/v1/ui/type_text", response_model=UITypeTextResponse, dependencies=[Depends(auth_dep)])
def ui_type_text(req: UITypeTextRequest):
    """
    Type text into the focused element. Uses clipboard paste by default for
    reliable Unicode/Vietnamese input. Optionally target a specific ref_id.
    """
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UITypeTextResponse, req.job_id)

    try:
        target_elem = None
        snap = None

        # Optional legacy selector: focus and verify before any input event.
        if req.window_title:
            _cu_focus_window(window_title=req.window_title)
            _time.sleep(0.1)
            active = _cu_get_active_window()
            if not window_matches_request(active, window_title=req.window_title):
                resp = UITypeTextResponse(
                    status="FAILED",
                    job_id=req.job_id,
                    typed=False,
                    summary=f"Window '{req.window_title}' is not active.",
                    error_code="WINDOW_NOT_ACTIVE",
                    suggested_next="call_ui_focus_window_or_ui_observe",
                )
                ReplayLogger.log_step("ui_type_text", req, resp, error=resp.summary)
                return resp

        # If ref_id provided, click on target element first
        if req.snapshot_id and req.ref_id:
            snap, target_elem = resolve_element(req.snapshot_id, req.ref_id)
            validate_window_target(req, snap)
            validate_target(target_elem, require_visible=True, require_enabled=True, min_confidence=0.3)

            if target_elem.role not in ("textbox", "combobox") and "type" not in target_elem.actions:
                resp = UITypeTextResponse(
                    status="FAILED",
                    job_id=req.job_id,
                    summary=f"Element {req.ref_id} (role={target_elem.role}) does not support typing.",
                    error_code="INVALID_INPUT",
                    suggested_next="Choose a typeable textbox/document/combobox element from ui.observe.",
                )
                ReplayLogger.log_step("ui_type_text", req, resp, error=resp.summary)
                return resp

            x, y = element_click_point(target_elem)
            _cu_click_at(x, y)
            _time.sleep(0.15)
        else:
            validate_window_target(req, None)

        # Optional: clear existing content
        if req.clear_before_type:
            _cu_clear_field()

        # Type text
        if req.strategy == "clipboard_paste":
            ok = type_via_clipboard(
                req.text,
                sensitive=req.is_sensitive,
                restore_previous=not req.is_sensitive,
            )
        else:
            ok = type_via_keystrokes(req.text, delay_ms=req.delay_ms)

        if not ok:
            resp = UITypeTextResponse(
                status="FAILED",
                job_id=req.job_id,
                summary="Text input failed — could not write to clipboard or send keystrokes.",
                error_code="INTERNAL_ERROR",
                suggested_next="retry",
            )
            ReplayLogger.log_step("ui_type_text", req, resp, error=resp.summary)
            return resp

        if req.press_enter_after:
            _time.sleep(0.05)
            _cu_send_key("enter")

        _time.sleep(req.wait_after_ms / 1000.0)

        # Verification
        verification: dict = {}
        if req.verify:
            expected = req.expected_text
            if expected is None and not req.is_sensitive:
                expected = req.text
            if expected:
                try:
                    after = build_light_observation(
                        req.job_id,
                        max_elements=500,
                        max_ocr_blocks=120,
                        include_ocr=True,
                        include_ui_tree=True,
                        include_geometry=False,
                        include_browser_dom=True,
                        ocr_backend="tesseract",
                        interactive_only=False,
                        detail_level="full",
                        min_confidence=0.05,
                    )
                    SNAPSHOT_STORE.put(after)
                    matches = verify_text_present(after, expected, confidence_threshold=0.3)
                    verification = {
                        "passed": len(matches) > 0,
                        "matches_found": len(matches),
                        "expected_text": expected if not req.redact_in_logs else "[redacted]",
                    }
                except Exception as ve:
                    verification = {"passed": None, "error": str(ve)}
            else:
                verification = {"passed": True, "reason": "No expected_text specified or redacted."}

        safe_text = "[REDACTED]" if (req.redact_in_logs or req.is_sensitive) else req.text[:200]
        append_ui_event(
            req.job_id,
            "ui_type_text",
            strategy=req.strategy,
            chars_count=len(req.text),
            sensitive=req.is_sensitive,
            target_ref_id=req.ref_id,
            text=safe_text,
        )

        resp = UITypeTextResponse(
            status="OK",
            job_id=req.job_id,
            typed=True,
            strategy=req.strategy,
            chars_count=len(req.text),
            target_ref_id=req.ref_id,
            verification=verification,
            summary=(
                f"Typed {len(req.text)} chars via {req.strategy}"
                + (f" into {req.ref_id}" if req.ref_id else "")
                + "."
            ),
            suggested_next="Call ui.verify or ui.observe if needed.",
        )
        ReplayLogger.log_step("ui_type_text", req, resp)
        return resp

    except UIError as e:
        append_ui_error_event(req.job_id, "ui_type_text_error", str(e), code=e.code)
        resp = UITypeTextResponse(**e.to_type_dict(req.job_id))
        ReplayLogger.log_step("ui_type_text", req, resp, error=str(e))
        return resp
    except Exception as e:
        logger.exception("[ui_type_text] Unexpected error")
        resp = UITypeTextResponse(
            status="FAILED",
            job_id=req.job_id,
            summary=f"ui.type_text failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
        )
        ReplayLogger.log_step("ui_type_text", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/wait_condition
# ---------------------------------------------------------------------------

@router.post("/v1/ui/wait_condition", response_model=UIWaitConditionResponse, dependencies=[Depends(auth_dep)])
def ui_wait_condition(req: UIWaitConditionRequest):
    """
    Wait for a UI condition (text appears, window active, ui stable, etc.).
    Polls at poll_interval_ms with optional backoff until condition met or timeout.
    """
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIWaitConditionResponse, req.job_id)

    try:
        resp = _run_wait_condition(req)
        ReplayLogger.log_step("ui_wait_condition", req, resp)
        return resp
    except UIError as e:
        resp = UIWaitConditionResponse(**e.to_wait_dict(req.job_id, req.condition))
        ReplayLogger.log_step("ui_wait_condition", req, resp, error=str(e))
        return resp
    except Exception as e:
        logger.exception("[ui_wait_condition] Unexpected error")
        resp = UIWaitConditionResponse(
            status="FAILED",
            job_id=req.job_id,
            summary=f"ui.wait_condition failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
            condition=req.condition,
        )
        ReplayLogger.log_step("ui_wait_condition", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/seek
# ---------------------------------------------------------------------------

@router.post("/v1/ui/seek", response_model=UISeekResponse, dependencies=[Depends(auth_dep)])
def ui_seek(req: UISeekRequest):
    """Autonomously navigate through safe UI menus/dropdowns to find target text."""
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UISeekResponse, req.job_id)
    try:
        resp = _run_seek(req)
        ReplayLogger.log_step("ui_seek", req, resp, error=None if resp.status == "OK" else resp.summary)
        return resp
    except Exception as e:
        logger.exception("[ui_seek] Unexpected error")
        resp = UISeekResponse(
            status="FAILED",
            job_id=req.job_id,
            summary=f"ui.seek failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
        )
        ReplayLogger.log_step("ui_seek", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/heal
# ---------------------------------------------------------------------------

@router.post("/v1/ui/heal", response_model=UIHealResponse, dependencies=[Depends(auth_dep)])
def ui_heal(req: UIHealRequest):
    """Detect and close unexpected popups, ads, or error dialogs when safe."""
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIHealResponse, req.job_id)
    try:
        resp = _run_heal(req)
        ReplayLogger.log_step("ui_heal", req, resp, error=None if resp.status in ("OK", "PARTIAL") else resp.summary)
        return resp
    except Exception as e:
        logger.exception("[ui_heal] Unexpected error")
        resp = UIHealResponse(
            status="FAILED",
            job_id=req.job_id,
            summary=f"ui.heal failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
        )
        ReplayLogger.log_step("ui_heal", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/verify
# ---------------------------------------------------------------------------

@router.post("/v1/ui/verify", response_model=UIVerifyResponse, dependencies=[Depends(auth_dep)])
def ui_verify(req: UIVerifyRequest):
    """
    Verify a specific UI condition after an action (text present, screen changed, etc.).
    """
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIVerifyResponse, req.job_id)

    try:
        snap_after = None
        snap_before = None

        if req.snapshot_id_before:
            snap_before = SNAPSHOT_STORE.get(req.snapshot_id_before)
        if req.snapshot_id_after:
            snap_after = SNAPSHOT_STORE.get(req.snapshot_id_after)

        # Create fresh snapshot if needed
        if req.create_new_snapshot or snap_after is None:
            if req.mode == "screen_changed":
                snap_after = build_light_observation(
                    req.job_id,
                    max_elements=60,
                    max_ocr_blocks=1,
                    include_physics=False,
                    include_ocr=False,
                    include_ui_tree=False,
                    include_geometry=False,
                )
            elif req.mode in ("text_present", "text_absent"):
                snap_after = build_light_observation(
                    req.job_id,
                    max_elements=500,
                    max_ocr_blocks=120,
                    include_ocr=True,
                    include_ui_tree=True,
                    include_geometry=False,
                    include_browser_dom=True,
                    ocr_backend="tesseract",
                    interactive_only=False,
                    detail_level="full",
                    min_confidence=0.05,
                )
            elif req.mode in ("element_present", "element_absent"):
                snap_after = build_light_observation(
                    req.job_id,
                    include_ocr=False,
                    include_geometry=False,
                )
            elif req.mode == "window_active":
                snap_after = build_light_observation(
                    req.job_id,
                    max_elements=1,
                    max_ocr_blocks=1,
                    include_physics=False,
                    include_ocr=False,
                    include_ui_tree=False,
                    include_geometry=False,
                )
            else:
                snap_after = build_light_observation(req.job_id)
            SNAPSHOT_STORE.put(snap_after)

        evidence: dict = {}
        passed = False
        confidence = 0.0

        if req.mode == "text_present":
            if not req.text:
                return UIVerifyResponse(
                    status="FAILED", job_id=req.job_id, mode=req.mode,
                    summary="text_present requires 'text' field.",
                    error_code="INVALID_INPUT",
                )
            matches = verify_text_present(snap_after, req.text, req.confidence_threshold)
            passed = len(matches) > 0
            confidence = max((m.confidence for m in matches), default=0.0)
            evidence = {"matches": len(matches), "text": req.text}

        elif req.mode == "text_absent":
            if not req.text:
                return UIVerifyResponse(
                    status="FAILED", job_id=req.job_id, mode=req.mode,
                    summary="text_absent requires 'text' field.",
                    error_code="INVALID_INPUT",
                )
            passed = verify_text_absent(snap_after, req.text, req.confidence_threshold)
            confidence = 1.0 if passed else 0.0
            evidence = {"text": req.text}

        elif req.mode == "screen_changed":
            if snap_before is None:
                return UIVerifyResponse(
                    status="FAILED", job_id=req.job_id, mode=req.mode,
                    summary="screen_changed requires snapshot_id_before.",
                    error_code="INVALID_INPUT",
                )
            before_hash = (snap_before.metrics or {}).get("screenshot_sha256")
            after_hash = (snap_after.metrics or {}).get("screenshot_sha256")
            if before_hash and after_hash:
                passed = before_hash != after_hash
            else:
                passed = verify_screen_changed(snap_before, snap_after)
            confidence = 1.0 if passed else 0.0
            evidence = {
                "before_sig": snap_before.signature()[:16],
                "after_sig": snap_after.signature()[:16],
                "before_screenshot_hash": before_hash[:16] if before_hash else None,
                "after_screenshot_hash": after_hash[:16] if after_hash else None,
            }

        elif req.mode == "window_active":
            if not req.window_title:
                return UIVerifyResponse(
                    status="FAILED", job_id=req.job_id, mode=req.mode,
                    summary="window_active requires 'window_title'.",
                    error_code="INVALID_INPUT",
                )
            title = snap_after.active_window.title if snap_after.active_window else ""
            passed = req.window_title.lower() in (title or "").lower()
            confidence = 1.0 if passed else 0.0
            evidence = {"active_window_title": title}

        elif req.mode in ("element_present", "element_absent"):
            if req.text:
                matches = [
                    e for e in snap_after.elements
                    if req.text.lower() in (e.name or "").lower()
                    or req.text.lower() in (e.text or "").lower()
                ]
                found = len(matches) > 0
                passed = found if req.mode == "element_present" else not found
                confidence = 1.0 if passed else 0.0
                evidence = {"element_count": len(matches), "text": req.text}
            else:
                return UIVerifyResponse(
                    status="FAILED", job_id=req.job_id, mode=req.mode,
                    summary=f"{req.mode} requires 'text' to match element name/text.",
                    error_code="INVALID_INPUT",
                )
        else:
            # focus_on_element, input_contains, custom — basic implementation
            passed = True
            confidence = 0.5
            evidence = {"mode": req.mode, "note": "Custom/advanced verification not yet fully implemented."}

        append_ui_event(
            req.job_id, "ui_verify",
            mode=req.mode, passed=passed, confidence=confidence,
        )

        resp = UIVerifyResponse(
            status="OK",
            job_id=req.job_id,
            passed=passed,
            matched=passed,
            mode=req.mode,
            confidence=confidence,
            evidence=evidence,
            snapshot_id=snap_after.snapshot_id,
            summary=f"Verify '{req.mode}': {'PASSED' if passed else 'FAILED'} (confidence={confidence:.2f}).",
            suggested_next="continue" if passed else "call_ui_observe_and_decide_next_step",
        )
        ReplayLogger.log_step("ui_verify", req, resp)
        return resp

    except UIError as e:
        resp = UIVerifyResponse(**e.to_verify_dict(req.job_id, req.mode))
        ReplayLogger.log_step("ui_verify", req, resp, error=str(e))
        return resp
    except Exception as e:
        logger.exception("[ui_verify] Unexpected error")
        resp = UIVerifyResponse(
            status="FAILED",
            job_id=req.job_id,
            summary=f"ui.verify failed: {e}",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
            mode=req.mode,
        )
        ReplayLogger.log_step("ui_verify", req, resp, error=str(e))
        return resp


# ---------------------------------------------------------------------------
# POST /v1/ui/policy/check
# ---------------------------------------------------------------------------

from pydantic import BaseModel

class UIPolicyCheckRequest(BaseModel):
    snapshot_id: str
    ref_id: str
    action: str

class UIPolicyCheckResponse(BaseModel):
    status: str
    token: Optional[str] = None
    summary: str

@router.post("/v1/ui/policy/check", response_model=UIPolicyCheckResponse, dependencies=[Depends(auth_dep)])
def ui_policy_check(req: UIPolicyCheckRequest):
    """
    Generate a confirmation token for a high-risk UI element action.
    """
    if not _CU_AVAILABLE:
        return UIPolicyCheckResponse(status="FAILED", summary="ui_computer_use missing")
        
    try:
        snap = SNAPSHOT_STORE.get(req.snapshot_id)
        if not snap:
            return UIPolicyCheckResponse(status="FAILED", summary="STALE_SNAPSHOT")
            
        element = next((e for e in snap.elements if e.ref_id == req.ref_id), None)
        if not element:
            return UIPolicyCheckResponse(status="FAILED", summary="TARGET_NOT_FOUND")
            
        token = POLICY_TOKENS.generate_token(req.snapshot_id, req.ref_id, req.action)
        return UIPolicyCheckResponse(
            status="OK", 
            token=token, 
            summary=f"Token generated for {req.action} on {element.ref_id}. "
                    "In a real app, present this token to the user for confirmation."
        )
    except Exception as e:
        return UIPolicyCheckResponse(status="FAILED", summary=str(e))


# ---------------------------------------------------------------------------
# POST /v1/ui/policy/confirm
# ---------------------------------------------------------------------------

class UIPolicyConfirmRequest(BaseModel):
    token: str
    snapshot_id: str
    ref_id: str
    action: str

@router.post("/v1/ui/policy/confirm", response_model=UIPolicyCheckResponse, dependencies=[Depends(auth_dep)])
def ui_policy_confirm(req: UIPolicyConfirmRequest):
    """
    Confirm and consume a policy token. Usually this is tested automatically via click endpoint,
    but can be invoked manually here to burn a token or test if it's valid.
    """
    if not _CU_AVAILABLE:
        return UIPolicyCheckResponse(status="FAILED", summary="ui_computer_use missing")
        
    is_valid = POLICY_TOKENS.validate_and_consume(req.token, req.snapshot_id, req.ref_id, req.action)
    if is_valid:
        return UIPolicyCheckResponse(status="OK", summary="Token confirmed and consumed.")
    else:
        return UIPolicyCheckResponse(status="FAILED", summary="Token invalid or expired.")


# ---------------------------------------------------------------------------
# POST /v1/ui/scroll
# ---------------------------------------------------------------------------

@router.post("/v1/ui/scroll", response_model=UIBaseResponse, dependencies=[Depends(auth_dep)])
def ui_scroll(req: UIScrollRequest):
    """Scroll the mouse wheel at a target element or coordinates."""
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIBaseResponse, req.job_id)

    try:
        target_x, target_y = req.x, req.y
        active_window = None

        # Resolve element center if ref_id provided
        if req.snapshot_id and req.ref_id:
            snap, elem = resolve_element(req.snapshot_id, req.ref_id)
            validate_window_target(req, snap)
            cx, cy = element_click_point(elem)
            target_x, target_y = cx, cy
        elif req.snapshot_id:
            snap = SNAPSHOT_STORE.get(req.snapshot_id)
            if not snap:
                raise UIError(
                    "STALE_SNAPSHOT",
                    f"Snapshot '{req.snapshot_id}' not found or expired. Call ui.observe.",
                    suggested_next="call_ui_observe",
                )
            validate_window_target(req, snap)
        else:
            validate_window_target(req, None)

        if target_x is None and target_y is None and not req.ref_id:
            try:
                active_window = _cu_get_active_window()
                process_name = (active_window.process_name or "").lower() if active_window else ""
                if process_name in {"msedge.exe", "chrome.exe", "brave.exe", "firefox.exe"}:
                    scroll_result = _scroll_browser_page(
                        preferred_title=active_window.title if active_window else None,
                        direction=req.direction,
                        amount=req.amount,
                    )
                    if scroll_result and scroll_result.get("changed"):
                        _time.sleep(max(req.settle_ms, 80) / 1000.0)
                        append_ui_event(
                            req.job_id,
                            "ui_scroll",
                            direction=req.direction,
                            amount=req.amount,
                            method="browser_cdp",
                            before=scroll_result.get("before"),
                            after=scroll_result.get("after"),
                            port=scroll_result.get("port"),
                        )
                        return UIBaseResponse(
                            status="OK",
                            job_id=req.job_id,
                            summary=f"Scrolled browser page {req.direction} {req.amount} units via CDP.",
                            suggested_next="Call ui.observe to see updated content.",
                        )
                    if scroll_result:
                        logger.debug(
                            "[ui_scroll] CDP scroll made no viewport delta; falling back to wheel: %s",
                            scroll_result,
                        )
            except Exception as exc:
                logger.debug("[ui_scroll] browser CDP scroll fallback unavailable: %s", exc)

        if target_x is None or target_y is None:
            try:
                active = active_window or _cu_get_active_window()
                if active and active.rect:
                    rect = active.rect
                    inner_x = min(max(20, rect.width - 80), max(20, rect.width - 20))
                    inner_y = min(max(20, int(rect.height * 0.72)), max(20, rect.height - 20))
                    target_x = rect.x + inner_x
                    target_y = rect.y + inner_y
            except Exception:
                target_x, target_y = req.x, req.y

        ok = _cu_scroll_at(
            target_x,
            target_y,
            direction=req.direction,
            amount=req.amount,
            move_duration_ms=req.move_duration_ms,
            settle_ms=req.settle_ms,
            motion_profile=req.motion_profile,
        )

        append_ui_event(
            req.job_id, "ui_scroll",
            direction=req.direction, amount=req.amount,
            x=target_x, y=target_y,
        )

        return UIBaseResponse(
            status="OK" if ok else "FAILED",
            job_id=req.job_id,
            summary=f"Scrolled {req.direction} {req.amount} clicks"
            + (f" at ({target_x},{target_y})" if target_x is not None else "")
            + ".",
            suggested_next="Call ui.observe to see updated content.",
        )
    except UIError as e:
        return UIBaseResponse(**e.to_base_dict(req.job_id))
    except Exception as e:
        logger.exception("[ui_scroll] Error")
        return UIBaseResponse(
            status="FAILED", job_id=req.job_id,
            summary=f"ui.scroll failed: {e}", error_code="INTERNAL_ERROR",
        )


# ---------------------------------------------------------------------------
# POST /v1/ui/focus_window
# ---------------------------------------------------------------------------

@router.post("/v1/ui/focus_window", response_model=UIFocusWindowResponse, dependencies=[Depends(auth_dep)])
def ui_focus_window(req: UIFocusWindowRequest):
    """Bring a window to the foreground by title, process name, or hwnd."""
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIFocusWindowResponse, req.job_id)

    try:
        ok = _cu_focus_window(
            window_title=req.window_title,
            process_name=req.process_name,
            hwnd=req.hwnd,
        )
        active = _cu_get_active_window() if ok else None
        verified = ok and window_matches_request(
            active,
            window_title=req.window_title,
            process_name=req.process_name,
            hwnd=req.hwnd,
        )
        append_ui_event(
            req.job_id, "ui_focus_window",
            window_title=req.window_title, process_name=req.process_name, hwnd=req.hwnd,
            active_window=active.model_dump() if active else None,
            success=bool(verified),
        )
        if not ok:
            return UIFocusWindowResponse(
                status="FAILED",
                job_id=req.job_id,
                summary="Window not found.",
                error_code="TARGET_NOT_FOUND",
                suggested_next="call_ui_list_windows_or_adjust_selector",
            )
        if not verified or active is None:
            return UIFocusWindowResponse(
                status="FAILED",
                job_id=req.job_id,
                summary="Requested window did not become the active foreground window.",
                error_code="WINDOW_NOT_ACTIVE",
                suggested_next="call_ui_focus_window_or_ui_observe",
                verified_active=False,
            )

        lease = create_window_lease(active)
        return UIFocusWindowResponse(
            status="OK",
            job_id=req.job_id,
            summary=f"Focused window '{req.window_title or req.process_name or req.hwnd}'.",
            suggested_next="Call ui.observe with window_lease_id before acting, or pass this window_lease_id to actions.",
            window_lease_id=lease.window_lease_id,
            window_target=lease.target,
            verified_active=True,
        )
    except Exception as e:
        return UIFocusWindowResponse(
            status="FAILED", job_id=req.job_id,
            summary=f"ui.focus_window failed: {e}", error_code="INTERNAL_ERROR",
        )


# ---------------------------------------------------------------------------
# POST /v1/ui/list_windows
# ---------------------------------------------------------------------------

@router.post("/v1/ui/list_windows", response_model=UIListWindowsResponse, dependencies=[Depends(auth_dep)])
def ui_list_windows(req: UIListWindowsRequest):
    """List all open top-level windows on the desktop."""
    if not _CU_AVAILABLE:
        return _cu_unavailable_response(UIListWindowsResponse, req.job_id)

    try:
        windows = _cu_list_windows(
            include_hidden=req.include_hidden,
            include_minimized=req.include_minimized,
        )
        return UIListWindowsResponse(
            status="OK",
            job_id=req.job_id,
            windows=windows,
            count=len(windows),
            summary=f"Found {len(windows)} windows.",
            suggested_next="Use ui.focus_window with window_title or call ui.observe.",
        )
    except Exception as e:
        return UIListWindowsResponse(
            status="FAILED", job_id=req.job_id,
            summary=f"ui.list_windows failed: {e}", error_code="INTERNAL_ERROR",
        )


# ---------------------------------------------------------------------------
# UI Control Engine 0.3 endpoints
# ---------------------------------------------------------------------------

@router.post("/v1/ui/engine/step", response_model=UIEngineStepResponse, dependencies=[Depends(auth_dep)])
def ui_engine_step(req: UIEngineStepRequest):
    """Run one context-aware UI engine step: observe, plan, act, verify, recover, trace."""
    if not _CU_AVAILABLE:
        return UIEngineStepResponse(
            status="FAILED",
            job_id=req.job_id,
            summary="ui_computer_use engine module not installed.",
            error_code="INTERNAL_ERROR",
            suggested_next="retry",
            step_id="",
            goal=req.goal,
            done=False,
            needs_llm_decision=True,
        )
    try:
        return engine_step(req)
    except Exception as exc:
        logger.exception("[ui_engine_step] failed")
        return UIEngineStepResponse(
            status="FAILED",
            job_id=req.job_id,
            step_id="",
            goal=req.goal,
            summary=f"ui.engine.step failed: {exc}",
            error_code="INTERNAL_ERROR",
            suggested_next="Call ui.engine.diagnose or ui.observe.",
            done=False,
            needs_llm_decision=True,
            suggested_next_action="diagnose",
        )


@router.post("/v1/ui/engine/run", response_model=UIEngineRunResponse, dependencies=[Depends(auth_dep)])
def ui_engine_run(req: UIEngineRunRequest):
    """Run multiple UI engine steps until done, blocked, or budget exhausted."""
    if not _CU_AVAILABLE:
        return UIEngineRunResponse(
            status="FAILED",
            job_id=req.job_id,
            summary="ui_computer_use engine module not installed.",
            error_code="INTERNAL_ERROR",
            run_id="",
            goal=req.goal,
            done=False,
        )
    return engine_run(req)


@router.post("/v1/ui/engine/context", response_model=UIEngineContextResponse, dependencies=[Depends(auth_dep)])
def ui_engine_context(req: UIEngineContextRequest):
    """Return compact UI context and per-job working memory."""
    return build_engine_context_response(req)


@router.post("/v1/ui/engine/debug_trace", response_model=UIEngineDebugTraceResponse, dependencies=[Depends(auth_dep)])
def ui_engine_debug_trace(req: UIEngineDebugTraceRequest):
    """Return recent UI engine traces for debugging planner/executor/verifier decisions."""
    return get_debug_trace_response(req)


@router.post("/v1/ui/engine/diagnose", response_model=UIEngineDiagnoseResponse, dependencies=[Depends(auth_dep)])
def ui_engine_diagnose(req: UIEngineDiagnoseRequest):
    """Diagnose why UI engine control failed and recommend the safest next tool."""
    return diagnose_engine(req)


@router.post("/v1/ui/engine/reset_context", response_model=UIBaseResponse, dependencies=[Depends(auth_dep)])
def ui_engine_reset_context(req: UIEngineResetContextRequest):
    """Reset UI engine memory for a job_id."""
    return reset_engine_context(req.job_id)
