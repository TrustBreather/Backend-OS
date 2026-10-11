from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Dict, Any, Optional
import logging
import json
import time
import shutil
import platform
import subprocess

from api.deps import auth_dep
from api.models import (
    ApproveRequest, ApproveResponse, FormatToolResultRequest,
    PlanExecuteRequest, PlanExecuteResponse, PlanStepResult,
    Status, ChangedInfo, SystemCapabilitiesResponse,
    CreateJobRequest, CreateJobResponse, Policy
)
from jobs.manager import (
    load_job_meta, append_event, events_path, validate_job_id
)
from jobs.approvals import (
    _peek_pending_approval, _pop_pending_approval, _command_digest,
    _job_lock, _approval_locks, _approvals_file, _read_json, _write_json_atomic
)
from jobs.artifacts import job_dir, artifacts_dir
from core.config import JOBS_DIR
from utils.path_utils import resolve_job_path, validate_path_security
from utils.security_utils import check_network_allowed
import uuid
import pathlib
import os

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Jobs & Planning"])

@router.post("/v1/jobs", response_model=CreateJobResponse, dependencies=[Depends(auth_dep)])
def create_job(req: CreateJobRequest):
    """Initialize a new agent job with dedicated workspace and metadata tracking."""
    try:
        job_id = f"j_{uuid.uuid4().hex}"
        jd = job_dir(job_id)
        jd.mkdir(parents=True, exist_ok=True)
        
        ws_root = pathlib.Path(req.workspace_root)
        try:
            ws_root.mkdir(parents=True, exist_ok=True)
            ws = (ws_root / job_id)
            ws.mkdir(parents=True, exist_ok=True)
        except (OSError, ValueError) as e:
            logger.warning(f"Invalid workspace path '{req.workspace_root}': {e}")
            raise HTTPException(status_code=400, detail=f"Invalid workspace path: {e}")
        
        meta = {
            "job_id": job_id,
            "goal": req.goal,
            "workspace_path": str(ws),
            "policy": req.policy.model_dump(),
            "status": "OK",
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        
        (jd / "job.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        
        append_event(job_id, {
            "level": "info",
            "type": "job_created",
            "workspace": str(ws),
            "goal": req.goal
        })
        
        # Create initial JOB_CONTEXT.md in workspace
        from jobs.manager import update_job_context
        import threading
        def update_context_async():
            try:
                update_job_context(job_id)
            except Exception:  # noqa: BLE001 — broad catch intentional
                pass
        threading.Thread(target=update_context_async, daemon=True).start()

        return CreateJobResponse(job_id=job_id, status="OK", workspace_path=str(ws), goal=req.goal)
    except PermissionError as e:
        raise HTTPException(
            status_code=403,
            detail=get_user_friendly_error("PERMISSION_DENIED", {
                "path": req.workspace_root,
                "suggestions": ["Run as administrator", "Check directory permissions"]
            })
        )
    except OSError as e:
        raise HTTPException(
            status_code=500,
            detail=get_user_friendly_error("IO_ERROR", {"error": str(e)})
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unexpected error creating job: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=get_user_friendly_error("UNKNOWN", {"error": str(e)})
        )

@router.post("/v1/approve", response_model=ApproveResponse, dependencies=[Depends(auth_dep)])
def approve_action(req: ApproveRequest):
    """Approve or deny a pending command execution."""
    try:
        # File-based logic for strict integrity with original implementation
        pending_entry = _peek_pending_approval(req.job_id, req.approval_token)
        if not pending_entry:
            return ApproveResponse(status="FAILED", message="No pending approval found.")
            
        command = pending_entry.get("command", "")
        digest = pending_entry.get("digest") or _command_digest(command)
        
        if req.approved:
            lock = _job_lock(req.job_id, _approval_locks)
            with lock:
                approvals_file = _approvals_file(req.job_id)
                approvals = _read_json(approvals_file, {})
                approvals[digest] = req.approval_token
                _write_json_atomic(approvals_file, approvals)
            
            _pop_pending_approval(req.job_id, req.approval_token)
            append_event(req.job_id, {"level": "info", "type": "approval_granted", "approval_token": req.approval_token})
            return ApproveResponse(status="DONE", message="Approval granted.")
        else:
            _pop_pending_approval(req.job_id, req.approval_token)
            append_event(req.job_id, {"level": "warn", "type": "approval_denied", "approval_token": req.approval_token})
            return ApproveResponse(status="DONE", message="Approval denied.")
    except Exception as e:
        logger.error(f"Error in approve_action: {e}")
        return ApproveResponse(status="FAILED", message=str(e))

@router.get("/v1/jobs/{job_id}", dependencies=[Depends(auth_dep)])
def get_job_status(job_id: str):
    try:
        meta = load_job_meta(job_id)
        return {
            "job_id": job_id, "status": meta.get("status", "OK"),
            "goal": meta.get("goal", ""), "workspace_path": meta.get("workspace_path", ""),
            "created_at": meta.get("created_at"), "updated_at": meta.get("updated_at")
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/v1/jobs/{job_id}/latest", dependencies=[Depends(auth_dep)])
def get_job_latest(job_id: str):
    try:
        meta = load_job_meta(job_id)
        ev_path = events_path(job_id)
        latest_event = None
        if ev_path.exists():
            with ev_path.open("r", encoding="utf-8") as f:
                lines = f.readlines()
                if lines:
                    try: latest_event = json.loads(lines[-1])
                    except: pass
        
        ad = artifacts_dir(job_id)
        arts = []
        if ad.exists():
            for f in ad.glob("*"):
                if f.is_file():
                    arts.append({"id": f.stem, "filename": f.name, "size": f.stat().st_size, "mtime": f.stat().st_mtime})
        arts.sort(key=lambda x: x["mtime"], reverse=True)
        
        return {
            "job_id": job_id, "status": meta.get("status", "OK"),
            "latest_event": latest_event, "artifacts": arts[:5],
            "updated_at": meta.get("updated_at", time.time())
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/v1/jobs/{job_id}/events", dependencies=[Depends(auth_dep)])
def get_job_events(job_id: str, offset: int = 0, max_bytes: int = 65536, max_events: int = 200):
    try:
        load_job_meta(job_id)
        p = events_path(job_id)
        if not p.exists():
            return {"job_id": job_id, "events": [], "next_offset": 0}
        
        file_size = p.stat().st_size
        offset = min(max(0, offset), file_size)
        
        max_bytes = max(1, min(int(max_bytes), 4 * 1024 * 1024))
        max_events = max(1, min(int(max_events), 1000))

        with p.open("rb") as f:
            f.seek(offset)
            data = f.read(max_bytes)
            
        if not data:
            return {"job_id": job_id, "events": [], "next_offset": offset}
            
        last_nl = data.rfind(b"\n")
        if last_nl == -1: return {"job_id": job_id, "events": [], "next_offset": offset}
        
        chunk = data[:last_nl+1]
        events = []
        consumed = 0
        for line in chunk.splitlines(keepends=True):
            if line.strip():
                try:
                    parsed = json.loads(line)
                except Exception:
                    parsed = None
                if parsed is not None and len(events) >= max_events:
                    break
                if parsed is not None:
                    events.append(parsed)
            consumed += len(line)
            if len(events) >= max_events:
                break

        return {
            "job_id": job_id,
            "events": events,
            "next_offset": offset + consumed,
            "truncated": consumed < len(chunk) or len(chunk) < len(data),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/v1/format_tool_result", dependencies=[Depends(auth_dep)])
def format_tool_result(req: FormatToolResultRequest):
    resp = req.response
    lines = [
        "[TOOL_RESULT]",
        f"job_id={req.job_id}",
        f"status={resp.get('status', 'UNKNOWN')}",
        f"action={req.action}",
    ]
    if "exit_code" in resp: lines.append(f"exit_code={resp['exit_code']}")
    if "error_code" in resp: lines.append(f"error_code={resp['error_code']}")
    summary = resp.get("summary", resp.get("stderr_summary", ""))[:200]
    if summary: lines.append(f"summary={summary}")
    lines.append("[/TOOL_RESULT]")
    return {"tool_result_text": "\n".join(lines)}

@router.delete("/v1/jobs/{job_id}", dependencies=[Depends(auth_dep)])
def delete_job(job_id: str):
    try:
        # Validate before constructing a deletion target. The job ID contract
        # permits only a single direct child of JOBS_DIR; canonical containment
        # also rejects symlink escapes.
        validate_job_id(job_id)
        jobs_root = JOBS_DIR.resolve()
        raw_job_dir = jobs_root / job_id
        if raw_job_dir.is_symlink():
            raise HTTPException(status_code=400, detail="Symlink job paths are not allowed")
        jd = raw_job_dir.resolve(strict=False)
        if jd.parent != jobs_root:
            raise HTTPException(status_code=400, detail="Invalid job path")
        if not jd.exists(): raise HTTPException(status_code=404, detail="Not found")
        shutil.rmtree(jd)
        return {"status": "DONE", "message": "Job deleted"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/v1/system/capabilities", response_model=SystemCapabilitiesResponse, dependencies=[Depends(auth_dep)])
def system_capabilities():
    os_info = {"name": platform.system(), "version": platform.version(), "release": platform.release(), "arch": platform.machine()}
    tools = {}
    # Simple check for demo
    for t in ["python", "node", "git"]:
        tools[t] = shutil.which(t) is not None
    return SystemCapabilitiesResponse(status="OK", os=os_info, tools=tools, admin=False, summary="System capabilities")

@router.post("/v1/plan/execute", response_model=PlanExecuteResponse, dependencies=[Depends(auth_dep)])
def execute_plan(req: PlanExecuteRequest, request: Request):
    """Execute a plan of multiple steps sequentially."""
    try:
        from api.routers.fs import fs_write, fs_read, fs_list
        from api.routers.commands import run_command
        from api.models import RunCommandRequest, FsWriteRequest, FsReadRequest, FsListRequest

        meta = load_job_meta(req.job_id)
        policy = meta["policy"]
        workspace_path = meta["workspace_path"]
        
        append_event(req.job_id, {
            "level": "info",
            "type": "plan_started",
            "step_count": len(req.plan),
            "fail_fast": req.fail_fast
        })
        
        results = []
        all_artifacts = []
        all_changed = ChangedInfo()
        
        for step in req.plan:
            # Determine cwd for this step
            step_cwd = step.cwd or workspace_path
            if step_cwd:
                step_cwd = str(resolve_job_path(req.job_id, step_cwd))
                validate_path_security(req.job_id, step_cwd)
            
            append_event(req.job_id, {
                "level": "info",
                "type": "plan_step_start",
                "step_id": step.id,
                "step_type": step.type
            })
            
            step_result = None
            
            # Execute step based on type
            if step.type == "run_command":
                if not step.command:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing 'command' field for run_command step",
                        error_code="MISSING_FIELD"
                    )
                else:
                    # Check network policy
                    try:
                        check_network_allowed(req.job_id, step.command)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=e.detail,
                            error_code="PERMISSION_DENIED",
                            suggested_next="ask_user"
                        )
                        results.append(step_result)
                        if req.fail_fast:
                            return PlanExecuteResponse(
                                status="FAILED",
                                job_id=req.job_id,
                                summary=f"Plan execution stopped at step '{step.id}': {e.detail}",
                                failed_step_id=step.id,
                                steps=results,
                                artifacts=all_artifacts,
                                changed=all_changed
                            )
                        continue
                    
                    # Delegate gating/retries/logging to run_command (supports approval_token)
                    # Fix: Ensure max_retries is never negative (default to 1 attempt if max_attempts missing)
                    max_attempts = (step.retry or {}).get("max_attempts", 1)
                    max_retries = max(0, int(max_attempts) - 1)
                    cmd_req = RunCommandRequest(
                        job_id=req.job_id,
                        shell=step.shell or "powershell",
                        cwd=step_cwd,
                        command=step.command,
                        timeout_sec=step.timeout_sec,
                        capture=req.capture,
                        approval_token=step.approval_token,
                        max_retries=max_retries,
                        retry_backoff_ms=500
                    )
                    cmd_result = run_command(cmd_req, request)
                    
                    summary = cmd_result.summary
                    if cmd_result.status not in ("DONE", "OK") and getattr(cmd_result, "stderr_raw", ""):
                        stderr_snippet = cmd_result.stderr_raw.strip()
                        if len(stderr_snippet) > 200:
                            stderr_snippet = stderr_snippet[:200] + "..."
                        if stderr_snippet:
                            summary += f" | Stderr: {stderr_snippet}"

                    step_result = PlanStepResult(
                        id=step.id,
                        status=cmd_result.status,
                        exit_code=cmd_result.exit_code,
                        summary=summary,
                        error_code=cmd_result.error_code,
                        artifacts=cmd_result.artifacts,
                        suggested_next=cmd_result.suggested_next,
                        stdout_raw=cmd_result.stdout_raw,
                        stderr_raw=cmd_result.stderr_raw,
                    )
                    all_artifacts.extend(cmd_result.artifacts)
                    all_changed.files_created.extend(cmd_result.changed.files_created)
                    all_changed.files_modified.extend(cmd_result.changed.files_modified)
                    all_changed.files_deleted.extend(cmd_result.changed.files_deleted)
            
            elif step.type == "fs_write":
                if not step.path:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing required field 'path' for fs_write step. Please provide the file path (e.g., 'folder_1/system.log').",
                        error_code="MISSING_FIELD",
                        suggested_next="change_command"
                    )
                elif step.content is None:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing required field 'content' for fs_write step. Please provide the file content to write.",
                        error_code="MISSING_FIELD",
                        suggested_next="change_command"
                    )
                else:
                    try:
                        write_req = FsWriteRequest(
                            job_id=req.job_id,
                            path=step.path,
                            content=step.content,
                            encoding=step.encoding,
                            overwrite=step.overwrite
                        )
                        write_result = fs_write(write_req)
                        
                        if type(write_result).__name__ == "JSONResponse":
                            import json
                            body = json.loads(write_result.body.decode('utf-8'))
                            step_result = PlanStepResult(
                                id=step.id,
                                status="FAILED",
                                summary=body.get("summary", "Unknown error writing file"),
                                error_code=body.get("error_code", "UNKNOWN")
                            )
                        else:
                            step_result = PlanStepResult(
                                id=step.id,
                                status=write_result.status,
                                summary=write_result.summary,
                                error_code=write_result.error_code,
                                artifacts=write_result.artifacts,
                                suggested_next="continue" if write_result.status in ("DONE", "OK") else "change_command"
                            )
                            all_artifacts.extend(write_result.artifacts)
                            all_changed.files_created.extend(write_result.changed.files_created)
                            all_changed.files_modified.extend(write_result.changed.files_modified)
                            all_changed.files_deleted.extend(write_result.changed.files_deleted)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=str(e.detail),
                            error_code="PERMISSION_DENIED" if e.status_code == 400 else "INVALID_INPUT"
                        )
            
            elif step.type == "fs_read":
                if not step.path:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing 'path' field for fs_read step",
                        error_code="MISSING_FIELD"
                    )
                else:
                    try:
                        read_req = FsReadRequest(
                            job_id=req.job_id,
                            path=step.path,
                            max_bytes=step.max_bytes
                        )
                        read_result = fs_read(read_req, request)
                        
                        if type(read_result).__name__ == "JSONResponse":
                            import json
                            body = json.loads(read_result.body.decode('utf-8'))
                            step_result = PlanStepResult(
                                id=step.id,
                                status="FAILED",
                                summary=body.get("summary", "Unknown error reading file"),
                                error_code=body.get("error_code", "UNKNOWN")
                            )
                        else:
                            step_result = PlanStepResult(
                                id=step.id,
                                status=read_result.status,
                                summary=read_result.summary,
                                error_code=read_result.error_code,
                                artifacts=read_result.artifacts,
                                content=read_result.content,
                                truncated=read_result.truncated,
                            )
                            all_artifacts.extend(read_result.artifacts)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=str(e.detail),
                            error_code="FILE_NOT_FOUND" if e.status_code == 404 else "PERMISSION_DENIED"
                        )
            
            elif step.type == "fs_list":
                if not step.path:
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary="Missing 'path' field for fs_list step",
                        error_code="MISSING_FIELD"
                    )
                else:
                    try:
                        list_req = FsListRequest(
                            job_id=req.job_id,
                            path=step.path,
                            pattern=step.pattern,
                            recursive=step.recursive,
                            directories_only=step.directories_only
                        )
                        list_result = fs_list(list_req, request)
                        
                        if type(list_result).__name__ == "JSONResponse":
                            import json
                            body = json.loads(list_result.body.decode('utf-8'))
                            step_result = PlanStepResult(
                                id=step.id,
                                status="FAILED",
                                summary=body.get("summary", "Unknown error listing directory"),
                                error_code=body.get("error_code", "UNKNOWN")
                            )
                        else:
                            step_result = PlanStepResult(
                                id=step.id,
                                status=list_result.status,
                                summary=list_result.summary,
                                error_code=list_result.error_code,
                                artifacts=list_result.artifacts,
                                entries=list_result.entries,
                                truncated=list_result.truncated,
                            )
                            all_artifacts.extend(list_result.artifacts)
                    except HTTPException as e:
                        step_result = PlanStepResult(
                            id=step.id,
                            status="FAILED",
                            summary=str(e.detail),
                            error_code="PERMISSION_DENIED" if e.status_code == 400 else "INVALID_INPUT"
                        )
            
            # --------------- UI automation steps ---------------
            elif step.type in ("ui_snapshot", "ui_click", "ui_type", "ui_find_text",
                               "ui_key", "ui_wait_text", "ui_click_text"):
                try:
                    import asyncio
                    from api.routers.ui import (
                        ui_snapshot as _ui_snapshot,
                        ui_click as _ui_click,
                        ui_type as _ui_type,
                        ui_find_text as _ui_find_text,
                        ui_key as _ui_key,
                        ui_wait_text as _ui_wait_text,
                        ui_click_text as _ui_click_text,
                    )
                    from api.models import (
                        UISnapshotRequest, UIClickRequest, UITypeRequest,
                        UIFindTextRequest, UIKeyRequest, UIWaitTextRequest,
                        UIClickTextRequest,
                    )

                    ui_result_summary = ""
                    ui_status = "DONE"

                    if step.type == "ui_snapshot":
                        r = _ui_snapshot(UISnapshotRequest(
                            job_id=req.job_id,
                            mode=step.mode or "desktop",
                            x=step.x,
                            y=step.y,
                            width=step.width,
                            height=step.height,
                            ocr_enabled=True,
                            ui_tree_enabled=True,
                            save_artifact=True,
                        ))
                        ui_status = r.status
                        ui_result_summary = r.summary

                    elif step.type == "ui_click":
                        r = _ui_click(UIClickRequest(
                            job_id=req.job_id,
                            x=step.x,
                            y=step.y,
                            control_id=step.control_id,
                            button=step.button or "left",
                            window_title=step.window_title,
                        ))
                        ui_status = r.status
                        ui_result_summary = r.summary

                    elif step.type == "ui_type":
                        r = _ui_type(UITypeRequest(
                            job_id=req.job_id,
                            text=step.text or "",
                            delay_ms=step.delay_ms or 50,
                            window_title=step.window_title,
                        ))
                        ui_status = r.status
                        ui_result_summary = r.summary

                    elif step.type == "ui_find_text":
                        r = _ui_find_text(UIFindTextRequest(
                            job_id=req.job_id,
                            text=step.text or "",
                            mode=step.mode or "desktop",
                            x=step.x,
                            y=step.y,
                            width=step.width,
                            height=step.height,
                            case_sensitive=step.case_sensitive,
                            ocr_lang=step.ocr_lang or "eng+vie",
                        ))
                        ui_status = r.status
                        ui_result_summary = r.summary

                    elif step.type == "ui_key":
                        r = _ui_key(UIKeyRequest(
                            job_id=req.job_id,
                            key=step.key or "",
                            window_title=step.window_title,
                        ))
                        ui_status = r.status
                        ui_result_summary = r.summary

                    elif step.type == "ui_wait_text":
                        # ui_wait_text is async — must run in a fresh isolated event loop
                        # because plan_execute runs in FastAPI's thread pool (not the main loop)
                        # using loop.run_until_complete() would deadlock; use a thread instead
                        import concurrent.futures
                        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                            future = pool.submit(
                                asyncio.run,
                                _ui_wait_text(UIWaitTextRequest(
                                    job_id=req.job_id,
                                    expect_text=step.expect_text or step.text or "",
                                    timeout_ms=step.timeout_ms or 10000,
                                    mode=step.mode or "desktop",
                                    x=step.x, y=step.y, width=step.width, height=step.height,
                                    window_title=step.window_title,
                                    poll_interval_ms=step.poll_interval_ms or 500,
                                ))
                            )
                            r = future.result(timeout=(step.timeout_ms or 10000) / 1000.0 + 30)

                        ui_status = r.status
                        ui_result_summary = r.summary

                    elif step.type == "ui_click_text":
                        r = _ui_click_text(UIClickTextRequest(
                            job_id=req.job_id,
                            text=step.text or "",
                            mode=step.mode or "desktop",
                            x=step.x,
                            y=step.y,
                            width=step.width,
                            height=step.height,
                            button=step.button or "left",
                            case_sensitive=step.case_sensitive,
                            ocr_lang=step.ocr_lang or "eng+vie",
                        ))
                        ui_status = r.status
                        ui_result_summary = r.summary

                    # Normalise status: UI tools return "OK" or "DONE" for success
                    final_ui_status = "DONE" if ui_status in ("OK", "DONE") else "FAILED"
                    step_result = PlanStepResult(
                        id=step.id,
                        status=final_ui_status,
                        summary=ui_result_summary,
                        error_code=None if final_ui_status == "DONE" else "UNKNOWN",
                    )

                except Exception as ui_exc:
                    logger.error(f"[plan_execute] UI step '{step.type}' failed: {ui_exc}", exc_info=True)
                    step_result = PlanStepResult(
                        id=step.id,
                        status="FAILED",
                        summary=f"UI step '{step.type}' raised exception: {ui_exc}",
                        error_code="UNKNOWN",
                    )
            
            if step_result is None:
                step_result = PlanStepResult(
                    id=step.id,
                    status="FAILED",
                    summary=f"Unsupported or unhandled step type: {step.type}",
                    error_code="INVALID_INPUT",
                    suggested_next="change_command",
                )

            results.append(step_result)
            
            append_event(req.job_id, {
                "level": "info" if step_result.status == "DONE" else "warn",
                "type": "plan_step_end",
                "step_id": step.id,
                "status": step_result.status
            })
            
            # Fail fast: stop if step failed and fail_fast is True
            if req.fail_fast and step_result.status not in ["DONE", "OK"]:
                append_event(req.job_id, {
                    "level": "warn",
                    "type": "plan_failed_fast",
                    "failed_step_id": step.id
                })
                if step_result.status == "NEED_APPROVAL":
                    return PlanExecuteResponse(
                        status="NEED_APPROVAL",
                        job_id=req.job_id,
                        summary=f"Plan paused at step '{step.id}' awaiting approval: {step_result.summary}",
                        failed_step_id=step.id,
                        steps=results,
                        artifacts=all_artifacts,
                        changed=all_changed
                    )
                # Fix: Return RETRYABLE_ERROR if step status is RETRYABLE_ERROR (don't convert to FAILED)
                if step_result.status == "RETRYABLE_ERROR":
                    return PlanExecuteResponse(
                        status="RETRYABLE_ERROR",
                        job_id=req.job_id,
                        summary=f"Plan execution stopped at step '{step.id}' due to timeout/retryable error: {step_result.summary}",
                        failed_step_id=step.id,
                        steps=results,
                        artifacts=all_artifacts,
                        changed=all_changed
                    )
                return PlanExecuteResponse(
                    status="FAILED",
                    job_id=req.job_id,
                    summary=f"Plan execution stopped at step '{step.id}': {step_result.summary}",
                    failed_step_id=step.id,
                    steps=results,
                    artifacts=all_artifacts,
                    changed=all_changed
                )
        
        # All steps completed
        # Fix: Count both "DONE" and "OK" as successful (consistent with fail_fast check)
        success_count = sum(1 for r in results if r.status in ["DONE", "OK"])
        
        # Fix: Coi RETRYABLE_ERROR là failed (timeout không nên được coi là success)
        has_failed = any(r.status in ["FAILED", "RETRYABLE_ERROR"] for r in results)
        has_retryable_error = any(r.status == "RETRYABLE_ERROR" for r in results)
        has_need_approval = any(r.status == "NEED_APPROVAL" for r in results)
        
        if has_failed:
            # Fix: Trả RETRYABLE_ERROR nếu có step timeout (để caller biết phải retry)
            if has_retryable_error and not any(r.status == "FAILED" for r in results):
                final_status = "RETRYABLE_ERROR"
                summary = f"Plan completed with retryable errors (timeout). {success_count}/{len(results)} steps successful."
            else:
                final_status = "FAILED"
                summary = f"Completed {len(results)} steps ({success_count} successful)."
            failed_step_id = None
        elif has_need_approval:
            final_status = "NEED_APPROVAL"
            pending = [r.id for r in results if r.status == "NEED_APPROVAL"]
            first_pending = pending[0] if pending else None
            summary = f"Plan paused awaiting approval for step(s): {', '.join(pending)}. Completed {success_count}/{len(results)}."
            failed_step_id = first_pending
        else:
            final_status = "DONE"
            summary = f"Plan completed successfully. {success_count}/{len(results)} steps successful."
            failed_step_id = None
        
        # Fix: Append plan_completed event with final_status to prevent regress from RETRYABLE_ERROR to DONE
        event_level = "info"
        if final_status == "FAILED":
            event_level = "error"
        elif final_status == "RETRYABLE_ERROR":
            event_level = "warn"
        elif final_status == "NEED_APPROVAL":
            event_level = "warn"
        
        append_event(req.job_id, {
            "level": event_level,
            "type": "plan_completed",
            "total_steps": len(results),
            "successful_steps": success_count,
            "final_status": final_status  # Fix: Include final_status in event
        })
        
        return PlanExecuteResponse(
            status=final_status,
            job_id=req.job_id,
            summary=summary,
            failed_step_id=failed_step_id,
            steps=results,
            artifacts=all_artifacts,
            changed=all_changed
        )
    except HTTPException:
        raise
    except Exception as e:
        append_event(req.job_id, {"level": "error", "type": "plan_error", "error": str(e)})
        raise HTTPException(status_code=500, detail=f"Plan execution failed: {str(e)}")
