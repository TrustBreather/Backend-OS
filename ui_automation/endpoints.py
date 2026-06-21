import time
import logging
# ============================================================
# DEPRECATED — This file is NOT used by the live application.
# The active UI router is: api/routers/ui.py
# app.py includes: api.routers.ui (NOT this module)
#
# Do NOT modify this file expecting changes to take effect.
# All fixes should be applied to api/routers/ui.py instead.
# ============================================================
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException

from api.models import (
    UISnapshotRequest, UISnapshotResponse, OCRBlock,
    UIFindTextRequest, UIFindTextResponse,
    UIClickRequest, UIClickResponse,
    UITypeRequest, UITypeResponse,
    UIKeyRequest, UIKeyResponse,
    UIWaitTextRequest, UIWaitTextResponse,
    UIClickTextRequest, UIClickTextResponse
)
from api.deps import auth_dep
from jobs import append_event, save_artifact, artifacts_dir
from .screenshot import capture_screenshot
from .ocr import _ocr_image_blocks, _ocr_blocks_to_text
from .uia import _get_ui_tree_windows
from .input_sim import _focus_window_by_title, _click_at, _type_text, _send_key

logger = logging.getLogger(__name__)
router = APIRouter(tags=["UI Automation"])

@router.post("/v1/ui/snapshot", response_model=UISnapshotResponse, dependencies=[Depends(auth_dep)])
def ui_snapshot(req: UISnapshotRequest):
    """Capture screenshot and extract UI information (OCR + UI tree)."""
    try:
        img_data, origin, active_window = capture_screenshot(
            mode=req.mode, x=req.x, y=req.y, width=req.width, height=req.height
        )
        if not img_data:
            return UISnapshotResponse(
                status="FAILED",
                summary="Screenshot capture failed or PIL not installed",
                ocr_text=None,
                ocr_blocks=[],
                ui_elements=[],
                active_window=active_window,
                origin=[0, 0],
                artifact=None
            )
        
        artifact_ref = save_artifact(req.job_id, "screenshot", img_data, "png", "image/png")
        
        ocr_text = None
        ocr_blocks: List[Dict[str, Any]] = []
        if req.ocr_enabled:
            lang = req.ocr_lang or "eng+vie"
            max_blocks = int(req.max_ocr_blocks or 500)
            ocr_blocks = _ocr_image_blocks(img_data, lang=lang, max_blocks=max_blocks)
            ocr_text = _ocr_blocks_to_text(ocr_blocks)
        
        ui_elements = []
        if req.ui_tree_enabled:
            ui_elements = _get_ui_tree_windows()
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_snapshot",
            "mode": req.mode,
            "artifact_id": artifact_ref.id
        })
        
        ocr_block_models = [OCRBlock(**b) for b in ocr_blocks]
        
        return UISnapshotResponse(
            status="OK",
            artifact=artifact_ref,
            ocr_text=ocr_text,
            ocr_blocks=ocr_block_models,
            ui_elements=ui_elements,
            active_window=active_window,
            origin=list(origin),
            summary=f"Captured {req.mode} snapshot"
        )
    except Exception as e:
        return UISnapshotResponse(
            status="FAILED",
            summary=f"Screenshot failed: {e}",
            ocr_text=None,
            ocr_blocks=[],
            ui_elements=[],
            active_window=None,
            origin=[0, 0],
            artifact=None
        )

@router.post("/v1/ui/find_text", response_model=UIFindTextResponse, dependencies=[Depends(auth_dep)])
def ui_find_text(req: UIFindTextRequest):
    """Find text in the latest screenshot or a specified artifact."""
    try:
        img_bytes = None
        origin = [0, 0]
        if req.artifact_id:
            artifact_path = artifacts_dir(req.job_id) / f"{req.artifact_id}.png"
            if not artifact_path.exists():
                raise HTTPException(status_code=404, detail="Artifact not found")
            with artifact_path.open("rb") as f:
                img_bytes = f.read()
        else:
            snap = ui_snapshot(UISnapshotRequest(
                job_id=req.job_id,
                mode="desktop",
                ocr_enabled=True,
                ui_tree_enabled=False
            ))
            if snap.status != "OK" or not snap.artifact:
                return UIFindTextResponse(status="FAILED", matches=[], summary="Snapshot failed")
            artifact_path = artifacts_dir(req.job_id) / f"{snap.artifact.id}.png"
            with artifact_path.open("rb") as f:
                img_bytes = f.read()
            origin = snap.origin or [0, 0]
        
        blocks = _ocr_image_blocks(img_bytes, lang=req.ocr_lang, max_blocks=1000)
        q = req.text.strip()
        matches: List[Dict[str, Any]] = []
        
        if req.case_sensitive:
            for b in blocks:
                t = str(b.get("text", ""))
                if q in t:
                    matches.append(dict(b))
        else:
            q_low = q.lower()
            for b in blocks:
                t = str(b.get("text", ""))
                if q_low in t.lower():
                    matches.append(dict(b))
        
        matches.sort(key=lambda x: x.get("conf", -1), reverse=True)
        match_models = [OCRBlock(**m) for m in matches[:50]]
        
        return UIFindTextResponse(
            status="OK" if matches else "FAILED",
            matches=match_models,
            origin=origin,
            summary=f"Found {len(matches)} matches" if matches else "No matches"
        )
    except HTTPException:
        raise
    except Exception as e:
        return UIFindTextResponse(status="FAILED", matches=[], summary=f"Find text failed: {e}")

@router.post("/v1/ui/click", response_model=UIClickResponse, dependencies=[Depends(auth_dep)])
def ui_click(req: UIClickRequest):
    """Click at coordinates or control."""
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
                        except:
                            pass
                
                if not control:
                    return UIClickResponse(
                        status="FAILED",
                        summary=f"Control ID '{req.control_id}' not found in window."
                    )
                
                control.click_input()
                return UIClickResponse(status="DONE", summary=f"Clicked control ID {req.control_id}")
            except ImportError:
                return UIClickResponse(status="FAILED", summary="Click by control_id requires pywinauto.")
            except Exception as e:
                return UIClickResponse(status="FAILED", summary=f"Click by control_id failed: {e}")
        
        if req.x is None or req.y is None:
            return UIClickResponse(status="FAILED", summary="x and y coordinates required")
        
        if req.x < 0 or req.y < 0:
            return UIClickResponse(status="FAILED", summary=f"Invalid coordinates: x={req.x}, y={req.y}")
        
        success = _click_at(req.x, req.y, req.button)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_click",
            "x": req.x,
            "y": req.y,
            "button": req.button
        })
        
        return UIClickResponse(
            status="DONE" if success else "FAILED",
            summary=f"Clicked at ({req.x}, {req.y}) with {req.button} button"
        )
    except Exception as e:
        return UIClickResponse(status="FAILED", summary=f"Click failed: {e}")

@router.post("/v1/ui/type", response_model=UITypeResponse, dependencies=[Depends(auth_dep)])
def ui_type(req: UITypeRequest):
    """Type text into active window."""
    try:
        if req.window_title:
            _focus_window_by_title(req.window_title)
            time.sleep(0.2)
        
        success = _type_text(req.text, req.delay_ms)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_type",
            "text_length": len(req.text)
        })
        
        return UITypeResponse(
            status="DONE" if success else "FAILED",
            summary=f"Typed {len(req.text)} characters"
        )
    except Exception as e:
        return UITypeResponse(status="FAILED", summary=f"Type failed: {e}")

@router.post("/v1/ui/key", response_model=UIKeyResponse, dependencies=[Depends(auth_dep)])
def ui_key(req: UIKeyRequest):
    """Send key (Enter, Esc, Tab, etc.)."""
    try:
        success = _send_key(req.key)
        
        append_event(req.job_id, {
            "level": "info",
            "type": "ui_key",
            "key": req.key
        })
        
        return UIKeyResponse(
            status="DONE" if success else "FAILED",
            summary=f"Sent key: {req.key}"
        )
    except Exception as e:
        return UIKeyResponse(status="FAILED", summary=f"Send key failed: {e}")

@router.post("/v1/ui/wait_text", response_model=UIWaitTextResponse, dependencies=[Depends(auth_dep)])
def ui_wait_text(req: UIWaitTextRequest):
    """Wait for text to appear in UI."""
    try:
        import re
        try:
            pattern = re.compile(req.expect_text, re.IGNORECASE | re.MULTILINE)
        except re.error as e:
            return UIWaitTextResponse(
                status="FAILED", matched=False, clicked=False,
                summary=f"Invalid regex pattern '{req.expect_text}': {e}"
            )
        
        if req.window_title:
            _focus_window_by_title(req.window_title)
            time.sleep(0.2)
        
        timeout_sec = req.timeout_ms / 1000.0
        poll_interval_sec = req.poll_interval_ms / 1000.0
        start_time = time.time()
        
        while time.time() - start_time < timeout_sec:
            try:
                snapshot_req = UISnapshotRequest(
                    job_id=req.job_id, mode=req.mode, x=req.x, y=req.y,
                    width=req.width, height=req.height, ocr_enabled=True,
                    ocr_lang=req.ocr_lang, max_ocr_blocks=req.max_ocr_blocks,
                    ui_tree_enabled=False
                )
                snapshot_resp = ui_snapshot(snapshot_req)
                
                if snapshot_resp.status != "OK":
                    return UIWaitTextResponse(
                        status="FAILED", matched=False, clicked=False,
                        summary=f"Failed to take snapshot: {snapshot_resp.summary}"
                    )
                
                ocr_text = snapshot_resp.ocr_text or ""
                match = pattern.search(ocr_text)
                if match:
                    artifact_id = snapshot_resp.artifact.id if snapshot_resp.artifact else None
                    return UIWaitTextResponse(
                        status="OK", matched=True, clicked=False,
                        ocr_text=ocr_text, ocr_blocks=snapshot_resp.ocr_blocks or [],
                        snapshot_artifact_id=artifact_id, matched_text=match.group(0),
                        summary=f"Text pattern '{req.expect_text}' found in UI"
                    )
                time.sleep(poll_interval_sec)
            except Exception:
                time.sleep(poll_interval_sec)
        
        return UIWaitTextResponse(
            status="FAILED", matched=False, clicked=False,
            summary=f"Text pattern '{req.expect_text}' not found within {req.timeout_ms}ms"
        )
    except Exception as e:
        return UIWaitTextResponse(status="FAILED", matched=False, clicked=False, summary=f"Error: {e}")

@router.post("/v1/ui/click_text", response_model=UIClickTextResponse, dependencies=[Depends(auth_dep)])
def ui_click_text(req: UIClickTextRequest):
    """Snapshot + OCR + click the best text match."""
    try:
        snap = ui_snapshot(UISnapshotRequest(
            job_id=req.job_id, mode=req.mode or "desktop",
            x=req.x, y=req.y, width=req.width, height=req.height,
            ocr_enabled=True, ui_tree_enabled=False,
            ocr_lang=req.ocr_lang or "eng+vie", max_ocr_blocks=req.max_ocr_blocks or 800
        ))
        if snap.status != "OK":
            return UIClickTextResponse(status="FAILED", summary=snap.summary, clicked=False)
        
        q = req.text.strip()
        best = None
        
        if req.case_sensitive:
            for b in (snap.ocr_blocks or []):
                if q in str(b.text or ""):
                    best = b
                    break
        else:
            q_low = q.lower()
            for b in (snap.ocr_blocks or []):
                if q_low in str(b.text or "").lower():
                    best = b
                    break
                    
        if not best:
            return UIClickTextResponse(status="FAILED", summary="No text match to click", clicked=False)
        
        if not best.rect or len(best.rect) != 4:
            return UIClickTextResponse(
                status="FAILED", summary="OCR block has invalid rect", clicked=False,
                matched_text=best.text if best else None
            )
        
        ox, oy = (snap.origin or [0, 0])
        rx, ry, rw, rh = best.rect
        cx = int(ox + rx + rw/2)
        cy = int(oy + ry + rh/2)
        ok = _click_at(cx, cy, button=req.button or "left")
        
        append_event(req.job_id, {
            "level": "info", "type": "ui_click_text",
            "text": req.text, "clicked": ok, "x": cx, "y": cy
        })
        
        return UIClickTextResponse(
            status="OK" if ok else "FAILED",
            summary="Clicked" if ok else "Click failed",
            clicked=ok, x=cx, y=cy, matched_text=best.text, rect=best.rect
        )
    except Exception as e:
        return UIClickTextResponse(status="FAILED", summary=f"Click text failed: {e}", clicked=False)
