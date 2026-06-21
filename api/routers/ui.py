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
                except:
                    try:
                        control = window.child_window(name=req.control_id)
                        control.wait('exists', timeout=1)
                    except:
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
