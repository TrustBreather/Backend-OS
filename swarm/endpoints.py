import os
import sys
import time
import uuid
import json
import hashlib
import asyncio
import logging
from typing import Dict, List, Any, Optional, Union
from fastapi import APIRouter, Depends, Header, HTTPException, Request, BackgroundTasks
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse
from pydantic import BaseModel

from api.models import (
    ProvisionRequest, ProvisionCallbackRequest, SwarmAssignment,
    SwarmDispatchRequest, SwarmHarvestRequest, SwarmRegisterRequest,
    SwarmUnregisterRequest, SwarmHeartbeatRequest, SwarmExternalEnqueueRequest, SwarmExternalHarvestRequest,
    SwarmStreamAppendRequest, SwarmStreamCompleteRequest, SwarmTestWebhookRequest, DebugInjectRequest,
    SwarmRetireTabRequest
)
from api.deps import auth_dep
from core.config import LOCAL_TOKEN
from jobs import append_stream_log, stream_log_path
from bridge_core.pipeline.worker_handoff import extract_terminal_harvest
from bridge_core.settings_manager import get_bridge_settings

import swarm_engine

logger = logging.getLogger(__name__)


def _provider_bootstrap_for_provision(provider: Optional[str]) -> Optional[Dict[str, Any]]:
    """Snapshot provider-only UI bootstrap policy at provision creation time."""
    normalized_provider = str(provider or "").strip().lower()
    if normalized_provider != "gemini":
        return None

    settings = get_bridge_settings()
    if settings.get("gemini_initial_chat_draft_enabled") is not True:
        return None

    return {
        "version": 1,
        "action": "initial_chat_draft",
    }

# ==============================================================================
# ⚠️ API CONTRACT WARNING ⚠️
# ------------------------------------------------------------------------------
# The endpoints defined in this file (under /v1/swarm) serve as the strict API
# contract for the standalone Chrome Extension (Swarm Worker Node).
# The Chrome Extension now lives in a separate repository:
# BackendOS_Contract_Parts/Chrome_Extension
#
# ANY BREAKING CHANGES to the input/output schemas, route paths, or expected
# HTTP methods here WILL BREAK the Chrome Extension. If you modify these routes,
# you MUST update the extension code to match and maintain cross-repo consistency.
# ==============================================================================
router = APIRouter(tags=["Swarm Engine"])


_auth_async_lock: asyncio.Lock | None = None
_auth_async_lock_loop: asyncio.AbstractEventLoop | None = None


def _get_auth_async_lock() -> asyncio.Lock:
    """Return one auth single-flight lock for the current ASGI event loop.

    ``auth_dep`` performs a cached license/session verification in a worker
    thread. Electron workers poll the swarm queue frequently, so a cache
    refresh can otherwise enqueue many identical verifier jobs that block on
    the verifier's internal lock and consume the shared executor. Keep those
    callers waiting on the event loop instead; only the verifier itself needs
    a worker thread.
    """

    global _auth_async_lock, _auth_async_lock_loop
    loop = asyncio.get_running_loop()
    if _auth_async_lock is None or _auth_async_lock_loop is not loop:
        _auth_async_lock = asyncio.Lock()
        _auth_async_lock_loop = loop
    return _auth_async_lock


async def _require_auth_async(authorization: str | None) -> bool:
    """Run the synchronous security boundary without blocking ASGI."""

    # Declarative Depends(auth_dep) already uses FastAPI's worker threadpool.
    # These handlers historically called the same sync verifier directly from
    # async functions, so NTP/HTTPS trusted-time checks stalled the event loop
    # while Electron registered or polled workers. Serialize this explicit
    # offload before entering the executor so high-frequency queue polling
    # cannot fill the executor with threads waiting on the verifier's own
    # single-flight/cache lock.
    async with _get_auth_async_lock():
        return await asyncio.to_thread(auth_dep, authorization)

# A terminal stream event contains the complete ``done`` text. The previous
# 256 KiB reader could return a partial JSON line and leave ``next_offset``
# unchanged forever. Keep a generous floor for source-file/tool payloads.
DEFAULT_STREAM_READ_BYTES = 64 * 1024 * 1024
MAX_STREAM_READ_BYTES = 64 * 1024 * 1024

# -------------------------
# SSE Provisioning System State
# -------------------------
provisioning_queues: Dict[int, asyncio.Queue] = {}
pending_provisions: Dict[str, asyncio.Future] = {}
pending_registrations: Dict[str, asyncio.Future] = {} # Keyed by provision_id
# Filled by provision_callback and consumed by unregister/register.  The
# Extension can close a freshly-created tab before its delayed registration;
# keep the correlation separate from the engine registry because that tab is
# not registered there yet.
pending_registration_tabs: Dict[int, str] = {}

@router.get("/v1/swarm/ping")
async def swarm_ping():
    return {"status": "ok"}

@router.post("/v1/swarm/heartbeat")
async def swarm_heartbeat(req: SwarmHeartbeatRequest, authorization: str = Header(None)):
    """Refresh one worker lease without consuming its pending task."""
    await _require_auth_async(authorization)
    result = swarm_engine.swarm_engine.heartbeat_tab(req.tab_id)
    if result.get("registered") is False:
        try:
            from openai_bridge import clear_tab_routing_state
            clear_tab_routing_state(req.tab_id)
        except Exception as exc:
            logger.warning("SWARM: Failed to clear heartbeat routing state for tab %s: %s", req.tab_id, exc)
    return result

@router.get("/v1/swarm/sse/events")
async def sse_events(request: Request):
    """Extension connects to this endpoint to receive provision commands."""
    token = request.query_params.get("token")
    if not token or token != LOCAL_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")

    connection_id = id(request)
    provisioning_queues[connection_id] = asyncio.Queue()

    async def event_generator():
        # Initial greeting with connection_id for isolation
        yield {
            "event": "INIT",
            "data": json.dumps({"connection_id": connection_id})
        }

        # RETIRE is a durable control command. Replay outstanding commands as
        # soon as an extension reconnects; a one-shot SSE frame is insufficient
        # because Manifest V3 service workers may restart between delivery and
        # physical chrome.tabs.remove().
        for retirement in swarm_engine.swarm_engine.get_pending_tab_retirements():
            yield {
                "event": "RETIRE",
                "data": json.dumps(retirement),
            }
        
        try:
            while True:
                if await request.is_disconnected():
                    break
                message = await provisioning_queues[connection_id].get()
                # The provision queue also carries control-plane commands
                # (for example RETIRE during context rotation).  Preserve an
                # explicit event envelope instead of wrapping it as PROVISION:
                # doing so makes the extension treat a retire command as a
                # fresh worker request and create another browser tab.
                if (
                    isinstance(message, dict)
                    and isinstance(message.get("event"), str)
                    and "data" in message
                ):
                    event_name = message["event"]
                    event_data = message["data"]
                    yield {
                        "event": event_name,
                        "data": event_data if isinstance(event_data, str) else json.dumps(event_data),
                    }
                else:
                    yield {
                        "event": "PROVISION",
                        "data": json.dumps(message),
                    }
        except asyncio.CancelledError:
            pass
        finally:
            if connection_id in provisioning_queues:
                del provisioning_queues[connection_id]

    return EventSourceResponse(event_generator())

async def _internal_provision_tab(
    role: str, 
    enable_stream_sync: bool = False, 
    stream_external_alias: Optional[str] = None, 
    external_webhook: Optional[str] = None, 
    webhook_secret: Optional[str] = None, 
    provider: Optional[str] = None
):
    if not provisioning_queues:
        raise HTTPException(status_code=503, detail="No active extension connected to SSE.")

    provision_id = str(uuid.uuid4())
    loop = asyncio.get_running_loop()
    
    # Absolute uniqueness: Key by provision_id, not role
    reg_future = loop.create_future()
    pending_registrations[provision_id] = reg_future

    provider_bootstrap = _provider_bootstrap_for_provision(provider)

    message = {
        "provision_id": provision_id,
        "role": role,
        "provider": provider,
        "enable_stream_sync": enable_stream_sync,
        "stream_external_alias": stream_external_alias,
        "external_webhook": external_webhook,
        "webhook_secret": webhook_secret
    }
    # Omit the field when disabled to preserve the legacy SSE shape. Older
    # Extensions therefore continue to receive exactly the old provision
    # contract; newer Extensions consume this only for Gemini.
    if provider_bootstrap is not None:
        message["provider_bootstrap"] = provider_bootstrap

    for q in list(provisioning_queues.values()):
        await q.put(message)

    try:
        # Wait until the worker actually registers itself with the specific provision_id
        tab_id = await asyncio.wait_for(reg_future, timeout=30.0)
        if tab_id is None:
            raise HTTPException(
                status_code=409,
                detail=f"Provision '{provision_id}' was cancelled because the Extension closed the tab before registration.",
            )
        return tab_id
    except asyncio.TimeoutError:
        if provision_id in pending_registrations:
            del pending_registrations[provision_id]
        for tab_id, pending_id in list(pending_registration_tabs.items()):
            if pending_id == provision_id:
                pending_registration_tabs.pop(tab_id, None)
        raise HTTPException(status_code=504, detail=f"Extension did not REGISTER tab for role '{role}' (ID: {provision_id}) in time.")

@router.post("/v1/swarm/tabs/provision")
async def provision_tab(req: ProvisionRequest, authorization: str = Header(None)):
    await _require_auth_async(authorization)
    tab_id = await _internal_provision_tab(
        req.role, 
        enable_stream_sync=req.enable_stream_sync, 
        stream_external_alias=req.stream_external_alias,
        external_webhook=req.external_webhook, 
        webhook_secret=req.webhook_secret,
        provider=req.provider
    )
    return {"status": "ok", "tab_id": tab_id}

@router.post("/v1/swarm/tabs/provision_callback")
async def provision_callback(req: ProvisionCallbackRequest, authorization: str = Header(None)):
    await _require_auth_async(authorization)
    
    provision_id = req.provision_id
    if provision_id in pending_registrations:
        pending_registration_tabs[int(req.tab_id)] = provision_id
        # Acknowledge the opened tab, but do not resolve provisioning yet.
        # /v1/swarm/tabs/provision must wait until /register confirms the
        # worker is usable; otherwise callers can enqueue before polling starts.
        return {"status": "ok", "tab_id": req.tab_id, "registered": False}

    if provision_id in pending_provisions:
        future = pending_provisions.pop(provision_id)
        if not future.done():
            future.set_result(req.tab_id)
        return {"status": "ok"}
    else:
        raise HTTPException(status_code=404, detail="Provision ID not found or expired.")

async def _schedule_and_broadcast_tab_retirement(
    old_tab_id: int,
    replacement_tab_id: Optional[int],
    reason: str,
) -> Dict[str, Any]:
    """Compatibility wrapper for the historical Extension RETIRE primitive."""
    from bridge_core.hosts import get_host_driver

    return await get_host_driver("extension").retire_worker(
        tab_id=int(old_tab_id),
        replacement_tab_id=replacement_tab_id,
        reason=reason,
    )


@router.post("/v1/swarm/tabs/retire")
async def retire_tab(req: SwarmRetireTabRequest, authorization: str = Header(None)):
    """Retire an exact tab through its registered physical host owner."""
    await _require_auth_async(authorization)
    from bridge_core.hosts import get_host_driver_for_tab

    return await get_host_driver_for_tab(
        req.tab_id,
        settings=get_bridge_settings(),
    ).retire_worker(
        tab_id=req.tab_id,
        replacement_tab_id=req.replacement_tab_id,
        reason=req.reason or "context_compaction",
    )

@router.post("/v1/swarm/dispatch")
async def swarm_dispatch(req: SwarmDispatchRequest, authorization: str = Header(None)):
    """Hub uses this to assign tasks to workers"""
    await _require_auth_async(authorization)
    
    resolved_ids = {}
    tasks_provisioning = 0
    
    # PHASE 1: Identity Bootstrap (if auto_provision is enabled)
    if req.auto_provision:
        roles_to_provision = []
        
        # Determine the connection_id of the requester (Hub) to isolate workers
        # Fallback to None if not identifiable, which forces new provision for safety
        requester_cid = None
        hub_id = swarm_engine.swarm_engine.hub_tab_id
        if hub_id in swarm_engine.swarm_engine.tabs:
            requester_cid = swarm_engine.swarm_engine.tabs[hub_id].connection_id

        for a in req.assignments:
            if isinstance(a.tab_id, str):
                role = a.tab_id
                # SCOPED REUSE: Only reuse if role is known AND belongs to the same connection (user session)
                found_tid = None
                for tid, tab in swarm_engine.swarm_engine.tabs.items():
                    if tab.role == role and tab.connection_id == requester_cid and requester_cid is not None:
                        found_tid = tid
                        break
                
                if found_tid:
                    resolved_ids[role] = found_tid
                else:
                    # Mark for provisioning if not already in the list to avoid duplicate requests
                    if role not in roles_to_provision:
                        roles_to_provision.append(role)
        
        if roles_to_provision:
            tasks_provisioning = len(roles_to_provision)
            # Parallel provisioning
            provision_tasks = [
                _internal_provision_tab(role) for role in roles_to_provision
            ]
            results = await asyncio.gather(*provision_tasks, return_exceptions=True)
            
            for role, res in zip(roles_to_provision, results):
                if isinstance(res, Exception):
                    raise res
                resolved_ids[role] = res

    # PHASE 2: DAG Normalization & Dispatch
    assignments_dict = {}
    for a in req.assignments:
        # Use resolved ID if it was a bootstrap role
        tid = resolved_ids.get(a.tab_id, a.tab_id)
        
        # Guard: Ensure we have an integer ID now
        try:
            tid_int = int(tid)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail=f"Unresolved role alias: {tid}. Ensure auto_provision=true or use integer tab_id.")

        # BLUEPRINT RESOLUTION: Resolve depends_on
        raw_deps = a.depends_on or []
        resolved_deps = []
        for dep in raw_deps:
            if isinstance(dep, str):
                # Map Role -> ID
                if dep in resolved_ids:
                    resolved_deps.append(int(resolved_ids[dep]))
                else:
                    # If index-based like "0", "1" (common GPT hallucination)
                    try:
                        idx = int(dep)
                        if 0 <= idx < len(req.assignments):
                            target_role = req.assignments[idx].tab_id
                            if target_role in resolved_ids:
                                resolved_deps.append(int(resolved_ids[target_role]))
                            else:
                                resolved_deps.append(idx) # Fallback to literal if digit
                    except:
                        raise HTTPException(status_code=400, detail=f"Cannot resolve dependency role: {dep}")
            else:
                resolved_deps.append(int(dep))

        # BLUEPRINT RESOLUTION: Resolve template Role Aliases
        processed_template = a.template
        if processed_template:
            for role, r_tid in resolved_ids.items():
                processed_template = processed_template.replace(f"TAB_{role}", f"TAB_{r_tid}")
                processed_template = processed_template.replace(f"RESULT_{role}", f"RESULT_{r_tid}")
                processed_template = processed_template.replace(f"<TAB_{role}/>", f"<TAB_{r_tid}/>")
                processed_template = processed_template.replace(f"<TAB_{role}>", f"<TAB_{r_tid}>")

        assignments_dict[tid_int] = {
            "instruction": a.instruction,
            "submit_enabled": bool(a.submit_enabled),
            "depends_on": resolved_deps,
            "template": processed_template,
            "inject_policy": a.inject_policy,
            "context_max_chars": int(a.context_max_chars)
        }
    
    result = swarm_engine.swarm_engine.dispatch_mission(
        req.mission_id, 
        req.step_id, 
        assignments_dict,
        mode=req.mode,
        reject_if_busy=req.reject_if_busy,
        max_queue=req.max_queue
    )
    
    # Inject extra metadata into response
    if req.auto_provision:
        result["resolved_ids"] = resolved_ids
        result["tasks_provisioning"] = tasks_provisioning
        
    return result

@router.post("/v1/swarm/register")
async def swarm_register(req: SwarmRegisterRequest, authorization: str = Header(None)):
    """Extension uses this to register a tab role"""
    await _require_auth_async(authorization)
    previous_registration_id = None
    previous_registration_kind = None
    try:
        with swarm_engine.swarm_engine.lock:
            previous = swarm_engine.swarm_engine.tabs.get(int(req.tab_id))
            if previous is not None:
                previous_registration_id = getattr(previous, "registration_id", None)
                previous_registration_kind = getattr(previous, "registration_kind", None)
    except Exception as exc:
        logger.warning("SWARM: Could not inspect previous registration for tab %s: %s", req.tab_id, exc)
    try:
        success = swarm_engine.swarm_engine.register_tab(
            tab_id=req.tab_id,
            role=req.role,
            registration_id=req.registration_id,
            connection_id=req.connection_id,
            external_webhook=req.external_webhook,
            webhook_secret=req.webhook_secret,
            webhook_header=req.webhook_header,
            stream_external_enabled=req.stream_external_enabled,
            provider=req.provider,
            include_system_prompt=req.include_system_prompt,
            registration_kind=req.registration_kind,
            profile_id=req.profile_id,
            profile_name=req.profile_name,
        )
    except swarm_engine.ClientRegistrationConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CLIENT_ALREADY_REGISTERED",
                "active_tab_id": exc.active_tab_id,
                "provider": exc.provider,
            },
        ) from exc

    effective_registration_kind = req.registration_kind
    effective_registration_id = req.registration_id
    effective_provider = req.provider
    effective_profile_id = req.profile_id
    effective_profile_name = req.profile_name
    if success:
        with swarm_engine.swarm_engine.lock:
            registered = swarm_engine.swarm_engine.tabs.get(int(req.tab_id))
            if registered is not None:
                effective_registration_kind = getattr(
                    registered, "registration_kind", effective_registration_kind
                )
                effective_registration_id = getattr(
                    registered, "registration_id", effective_registration_id
                )
                effective_provider = getattr(registered, "provider", effective_provider)
                effective_profile_id = getattr(registered, "profile_id", effective_profile_id)
                effective_profile_name = getattr(registered, "profile_name", effective_profile_name)

    # Host-specific lifecycle policy lives behind the host boundary. Extension
    # registrations receive the base no-op hook; Electron code is lazy-imported
    # only when an Electron registration actually arrives.
    try:
        from bridge_core.hosts import get_host_driver_for_registration_kind

        get_host_driver_for_registration_kind(effective_registration_kind).on_registration_transition(
            tab_id=req.tab_id,
            registration_kind=effective_registration_kind,
            registration_id=effective_registration_id,
            previous_registration_kind=previous_registration_kind,
            previous_registration_id=previous_registration_id,
            provider=effective_provider,
            profile_id=effective_profile_id,
        )
    except Exception as exc:
        logger.warning("SWARM: Host registration lifecycle hook failed for tab %s: %s", req.tab_id, exc)

    # Resolve any pending bootstrap futures using provision_id correlation
    pid = req.provision_id
    if success and pid and pid in pending_registrations:
        future = pending_registrations.pop(pid)
        if pending_registration_tabs.get(int(req.tab_id)) == pid:
            pending_registration_tabs.pop(int(req.tab_id), None)
        if not future.done():
            future.set_result(req.tab_id)

    return {
        "status": "ok" if success else "error",
        "tab_id": req.tab_id,
        "role": req.role,
        "registration_kind": effective_registration_kind,
        "registration_id": effective_registration_id,
        "profile_id": effective_profile_id,
        "profile_name": effective_profile_name,
    }

@router.post("/v1/swarm/harvest")
async def swarm_harvest(req: SwarmHarvestRequest, authorization: str = Header(None)):
    """Extension uses this to submit worker results"""
    await _require_auth_async(authorization)
    success = swarm_engine.swarm_engine.submit_result(
        req.tab_id, req.content, req.mission_id, req.task_id
    )
    if success and req.task_id:
        # Catch up: stream missing final text
        append_stream_log(req.task_id, {"kind": "text", "text": req.content})
        # Signal completion to unblock listeners
        append_stream_log(req.task_id, {"kind": "done", "text": req.content})
    return {"status": "ok" if success else "error"}

def _pending_task_response(task, tab_id: int):
    if not task:
        return {"registered": False, "error": "NO_TASK_OBJECT"}
    if task.get("registered") is False:
        try:
            from openai_bridge import clear_tab_routing_state
            clear_tab_routing_state(tab_id)
        except Exception as exc:
            logger.warning("SWARM: Failed to clear expired bridge routing state: %s", exc)
    
    response = {
        "registered": task.get("registered", True),
        "prompt": task.get("prompt") if "prompt" in task else task.get("text"),
        "tools": task.get("tools", []),
        "tool_choice": task.get("tool_choice"),
        "parallel_tool_calls": task.get("parallel_tool_calls"),
        "native_grammar_syntax_version": task.get("native_grammar_syntax_version"),
        "mission_id": task.get("mission_id"),
        "step_id": task.get("step_id"),
        "role": task.get("role"),
        "task_id": task.get("task_id"),
        "mention_connector": task.get("mention_connector", True),
        "connector_name": task.get("connector_name", "backend os"),
        "client_tool_mcp_lane": task.get("client_tool_mcp_lane", False),
        "client_tool_result_mode": task.get("client_tool_result_mode", "browser_continuation"),
        "submit_enabled": task.get("submit_enabled", True),
        "client_pacing_mode": task.get("client_pacing_mode", "paced"),
        "pressEnter": task.get("pressEnter", True),
        "humanLike": task.get("humanLike", True),
        "is_new_tab": task.get("is_new_tab", True),
    }
    if "gemini_file_upload_enabled" in task:
        response["gemini_file_upload_enabled"] = task.get("gemini_file_upload_enabled")
    if "gemini_multi_block_tool_enabled" in task:
        response["gemini_multi_block_tool_enabled"] = task.get("gemini_multi_block_tool_enabled")
    if "deepseek_file_upload_enabled" in task:
        response["deepseek_file_upload_enabled"] = task.get("deepseek_file_upload_enabled")
    if "deepseek_multi_block_tool_enabled" in task:
        response["deepseek_multi_block_tool_enabled"] = task.get("deepseek_multi_block_tool_enabled")
    if "qwen_file_upload_enabled" in task:
        response["qwen_file_upload_enabled"] = task.get("qwen_file_upload_enabled")
    if "qwen_multi_block_tool_enabled" in task:
        response["qwen_multi_block_tool_enabled"] = task.get("qwen_multi_block_tool_enabled")
    if "gemini_mcp_enabled" in task:
        response["gemini_mcp_enabled"] = task.get("gemini_mcp_enabled")
    if "companion_tools_content" in task:
        response["companion_tools_content"] = task.get("companion_tools_content")
    if "companion_grammar_content" in task:
        response["companion_grammar_content"] = task.get("companion_grammar_content")
    if "provider_model" in task:
        response["provider_model"] = task.get("provider_model")
    if "reasoning_effort" in task:
        response["reasoning_effort"] = task.get("reasoning_effort")
    # Legacy Extension replacement tasks may still carry this optional field.
    # Omit it entirely for normal/shared tasks so Electron consumers never see
    # Extension-only physical-lifecycle metadata as part of their wire shape.
    if task.get("retire_tab_id") is not None:
        response["retire_tab_id"] = task.get("retire_tab_id")
    return response


def _bounded_pending_wait_seconds(wait_ms: int) -> float:
    """Normalize optional long-poll input without changing legacy callers."""

    return max(0.0, min(25.0, float(wait_ms) / 1000.0))


@router.get("/v1/swarm/pending_tasks")
async def swarm_pending(
    tab_id: int,
    wait_ms: int = 0,
    authorization: str = Header(None),
):
    """Atomically claim now, or bounded-wait for an Electron queue wake-up."""
    await _require_auth_async(authorization)
    wait_seconds = _bounded_pending_wait_seconds(wait_ms)
    if wait_seconds > 0:
        task = await asyncio.to_thread(
            swarm_engine.swarm_engine.get_pending_tasks_wait,
            tab_id,
            wait_seconds,
        )
    else:
        task = swarm_engine.swarm_engine.get_pending_tasks(tab_id)
    return _pending_task_response(task, tab_id)


@router.get("/v1/swarm/pending_feedback_task")
async def swarm_pending_feedback_task(
    tab_id: int,
    wait_ms: int = 0,
    authorization: str = Header(None),
):
    """Claim only a feedback task while ordinary client pacing is closed."""
    await _require_auth_async(authorization)
    wait_seconds = _bounded_pending_wait_seconds(wait_ms)
    if wait_seconds > 0:
        task = await asyncio.to_thread(
            swarm_engine.swarm_engine.get_pending_feedback_task_wait,
            tab_id,
            wait_seconds,
        )
    else:
        task = swarm_engine.swarm_engine.get_pending_feedback_task(tab_id)
    return _pending_task_response(task, tab_id)


@router.get("/v1/swarm/pending_pacing_bypass_task")
async def swarm_pending_pacing_bypass_task(
    tab_id: int,
    wait_ms: int = 0,
    authorization: str = Header(None),
):
    """Claim only same-logical-turn work while fresh-turn pacing is closed."""
    await _require_auth_async(authorization)
    wait_seconds = _bounded_pending_wait_seconds(wait_ms)
    if wait_seconds > 0:
        task = await asyncio.to_thread(
            swarm_engine.swarm_engine.get_pending_pacing_bypass_task_wait,
            tab_id,
            wait_seconds,
        )
    else:
        task = swarm_engine.swarm_engine.get_pending_pacing_bypass_task(tab_id)
    return _pending_task_response(task, tab_id)

@router.get("/v1/swarm/workers")
async def swarm_workers(authorization: str = Header(None)):
    """Hub uses this to see available roles"""
    await _require_auth_async(authorization)
    before_ids = set(swarm_engine.swarm_engine.tabs)
    # list_workers may reap stale leases and snapshot task payloads while
    # holding the engine RLock. Run it outside the ASGI event loop so a busy
    # worker cannot stall unrelated health/dashboard requests.
    workers = await asyncio.to_thread(swarm_engine.swarm_engine.list_workers)
    removed_ids = before_ids - {int(worker.get("tab_id")) for worker in workers if worker.get("tab_id") is not None}
    if removed_ids:
        try:
            from openai_bridge import clear_tab_routing_state
            for tab_id in removed_ids:
                clear_tab_routing_state(tab_id)
        except Exception as exc:
            logger.warning("SWARM: Failed to clear stale bridge routing state: %s", exc)
    return {"status": "ok", "workers": workers}

@router.post("/v1/swarm/unregister")
async def swarm_unregister(req: SwarmUnregisterRequest, authorization: str = Header(None)):
    """Extension uses this to stop being a worker"""
    await _require_auth_async(authorization)
    previous_registration_kind = None
    previous_registration_id = None
    previous_provider = None
    previous_profile_id = None
    try:
        with swarm_engine.swarm_engine.lock:
            previous = swarm_engine.swarm_engine.tabs.get(int(req.tab_id))
            if previous is not None:
                previous_registration_kind = getattr(previous, "registration_kind", None)
                previous_registration_id = getattr(previous, "registration_id", None)
                previous_provider = getattr(previous, "provider", None)
                previous_profile_id = getattr(previous, "profile_id", None)
    except Exception as exc:
        logger.warning("SWARM: Could not inspect unregister owner for tab %s: %s", req.tab_id, exc)
    pending_provision_id = req.provision_id or pending_registration_tabs.get(int(req.tab_id))
    pending_cancelled = False
    if pending_provision_id and pending_provision_id in pending_registrations:
        future = pending_registrations.pop(pending_provision_id)
        pending_registration_tabs.pop(int(req.tab_id), None)
        pending_cancelled = True
        if not future.done():
            # Resolve the waiter with an explicit cancellation marker.  The
            # provisioning endpoint turns this into a bounded HTTP 409 rather
            # than remaining blocked until the 30-second registration timeout.
            future.set_result(None)

    success = swarm_engine.swarm_engine.unregister_tab(
        req.tab_id,
        registration_id=req.registration_id,
    )
    # The worker registry and the OpenAI bridge keep separate process-local
    # routing/session state. A stale incarnation must not clear routing for a
    # newer registration that reused the same numeric tab id.
    if success:
        try:
            from openai_bridge import clear_tab_routing_state
            clear_tab_routing_state(req.tab_id)
        except Exception as exc:
            logger.warning("SWARM: Failed to clear bridge routing state for tab %s: %s", req.tab_id, exc)
        try:
            from bridge_core.hosts import get_host_driver_for_registration_kind

            get_host_driver_for_registration_kind(previous_registration_kind).on_unregistration(
                tab_id=req.tab_id,
                registration_kind=previous_registration_kind,
                registration_id=previous_registration_id,
                provider=previous_provider,
                profile_id=previous_profile_id,
            )
        except Exception as exc:
            logger.warning("SWARM: Host unregister lifecycle hook failed for tab %s: %s", req.tab_id, exc)
    return {
        "status": "ok" if success or pending_cancelled else "error",
        "pending_provision_cancelled": pending_cancelled,
    }

@router.post("/v1/swarm/tabs/{tab_id}/recover")
async def swarm_recover_tab(tab_id: int, action: str = "cancel", authorization: str = Header(None)):
    """Dashboard uses this to force recovery of a stuck task on a tab"""
    await _require_auth_async(authorization)
    result = swarm_engine.swarm_engine.recover_tab_task(tab_id, action)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("error"))
    
    if action == "cancel" and result.get("task_id"):
        task_id = result["task_id"]
        append_stream_log(task_id, {"kind": "done", "text": "[CANCELLED]"})
        try:
            from bridge_core.behavior import get_delegation_broker

            get_delegation_broker().finalize_direct_tool_job(
                task_id,
                reason="swarm_task_cancelled",
            )
        except Exception as exc:
            logger.warning(
                "SWARM: Failed to finalize client tool state for cancelled job %s: %s",
                task_id,
                exc,
            )
        
    return result


@router.post("/v1/swarm/tabs/{tab_id}/capabilities")
async def swarm_update_tab_capabilities(
    tab_id: int, req: Dict[str, Any], authorization: str = Header(None)
):
    """Extension or Electron host uses this to update runtime capabilities (e.g. supportsVision)."""
    await _require_auth_async(authorization)
    tab_caps: Dict[str, Any] = {}
    with swarm_engine.swarm_engine.lock:
        tab = swarm_engine.swarm_engine.tabs.get(int(tab_id))
        if tab is not None:
            if not hasattr(tab, "capabilities") or not isinstance(tab.capabilities, dict):
                tab.capabilities = {}
            tab.capabilities.update(req)
            if "supportsVision" in req:
                tab.supports_vision = bool(req["supportsVision"])
            tab_caps = dict(tab.capabilities)
    return {
        "status": "ok",
        "tab_id": tab_id,
        "capabilities": tab_caps,
    }

# --- EXTERNAL MODE (WEB ENGINE) ---

@router.get("/v1/swarm/external/result")
async def swarm_external_result(task_id: str, authorization: str = Header(None)):
    """External tools use this to pull results"""
    await _require_auth_async(authorization)
    res = swarm_engine.swarm_engine.external_results.get(task_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"External job result not found for {task_id}")
    return {"status": "ok", "result": res}

@router.get("/v1/swarm/jobs/status")
async def swarm_job_status(job_id: str, authorization: str = Header(None)):
    """Check if a job is actively queued, assigned, or finished."""
    await _require_auth_async(authorization)

    def status_payload(status: str):
        payload = {"status": status}
        try:
            from bridge_core.behavior import get_delegation_broker

            progress = get_delegation_broker().get_direct_tool_job_progress(job_id)
            if progress is not None:
                payload["client_tool_progress"] = progress
        except Exception as exc:
            logger.warning("SWARM: Failed to read deferred tool progress for job %s: %s", job_id, exc)
        return payload
    
    if job_id in swarm_engine.swarm_engine.external_results:
        return status_payload("finished")
        
    with swarm_engine.swarm_engine.lock:
        if swarm_engine.swarm_engine.active_mission:
            for task in swarm_engine.swarm_engine.active_mission.tasks.values():
                if task.task_id == job_id:
                    return status_payload(task.status)
                    
        for tab_queue in swarm_engine.swarm_engine.pending_injections.values():
            for task in tab_queue:
                if task.get("task_id") == job_id:
                    return status_payload("queued")
                    
        for tab in swarm_engine.swarm_engine.tabs.values():
            if tab.current_task_payload and tab.current_task_payload.get("task_id") == job_id:
                return status_payload("assigned_stuck")
                
    raise HTTPException(status_code=404, detail="Job not found in any active tracker (Cancelled?)")

@router.post("/v1/swarm/external/enqueue")
async def swarm_external_enqueue(req: SwarmExternalEnqueueRequest, authorization: str = Header(None)):
    """External tools use this to push work directly to a worker tab"""


    await _require_auth_async(authorization)
    engine = swarm_engine.swarm_engine
    result = engine.enqueue_external_task(
        tab_id=req.tab_id,
        text=req.text,
        tools=req.tools,
        tool_choice=req.tool_choice,
        parallel_tool_calls=req.parallel_tool_calls,
        native_grammar_syntax_version=req.native_grammar_syntax_version,
        client_job_id=req.client_job_id,
        grammar_feedback_root_job_id=req.grammar_feedback_root_job_id,
        grammar_feedback_attempt=req.grammar_feedback_attempt,
        callback_url=req.callback_url,
        webhook_secret=req.webhook_secret,
        submit_enabled=req.submit_enabled,
        client_pacing_mode=req.client_pacing_mode,
        parent_tab_id=req.parent_tab_id,
        one_shot=req.one_shot,
        retire_tab_id=req.retire_tab_id,
        is_new_tab=req.is_new_tab,
        mention_connector=req.mention_connector,
        connector_name=req.connector_name,
        client_tool_mcp_lane=req.client_tool_mcp_lane,
        client_tool_result_mode=req.client_tool_result_mode,
        provider_model=req.provider_model,
        reasoning_effort=req.reasoning_effort,
        gemini_mcp_enabled=req.gemini_mcp_enabled,
        gemini_file_upload_enabled=req.gemini_file_upload_enabled,
        gemini_multi_block_tool_enabled=req.gemini_multi_block_tool_enabled,
        deepseek_file_upload_enabled=req.deepseek_file_upload_enabled,
        deepseek_multi_block_tool_enabled=req.deepseek_multi_block_tool_enabled,
        qwen_file_upload_enabled=req.qwen_file_upload_enabled,
        qwen_multi_block_tool_enabled=req.qwen_multi_block_tool_enabled,
        companion_tools_content=req.companion_tools_content,
        companion_grammar_content=req.companion_grammar_content,
    )
    if result.get("status") == "error":
        raise HTTPException(
            status_code=int(result.get("http_status", 409)),
            detail=result.get("message", "External enqueue failed"),
        )
    return result

def notify_external_webhook(
    url: str, job_id: str, content: str, tab_id: int, 
    secret: Optional[str] = None, header_name: str = "X-BackendOSSwarm-Signature"
):
    """Notify external tool of completion via POST webhook"""
    import requests
    import hmac
    import hashlib
    
    payload = {
        "job_id": job_id,
        "tab_id": tab_id,
        "content": content,
        "status": "completed",
        "ts": time.time()
    }
    
    payload_json = json.dumps(payload)
    headers = {"Content-Type": "application/json"}
    
    if secret:
        signature = hmac.new(
            secret.encode('utf-8'),
            payload_json.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        hname = header_name or "X-BackendOSSwarm-Signature"
        headers[hname] = signature
    
    try:
        requests.post(url, data=payload_json, headers=headers, timeout=10)
    except Exception:
        pass

async def _accept_external_harvest(
    req: SwarmExternalHarvestRequest,
    background_tasks: BackgroundTasks,
):
    """Commit one external worker result exactly once using the legacy flow."""
    engine = swarm_engine.swarm_engine
    with engine.lock:
        job_meta = engine.external_job_metadata.get(req.job_id) or {}

    # The provider still submits every completed turn through the normal
    # HARVEST path.  The worker handoff flag is only an opt-in close request;
    # it is never a separate stream protocol.
    parsed_handoff = extract_terminal_harvest(req.content, req.job_id)
    terminal_handoff = parsed_handoff is not None
    requested_close = req.close_after_harvest
    if requested_close is None and parsed_handoff is not None:
        requested_close = parsed_handoff.close_after_harvest
    if "qa_close_after_harvest" in job_meta:
        # QA lifecycle is server-owned.  The worker echoes the handoff value
        # for protocol validation, but cannot override Dashboard policy.  Do
        # not turn an intermediate automatic harvest into a close request.
        requested_close = (
            bool(job_meta.get("qa_close_after_harvest"))
            if terminal_handoff
            else False
        )
    if requested_close is None:
        requested_close = False
    close_authorized = bool(job_meta.get("one_shot", False)) and requested_close is True

    # Native one-shot workers have an explicit final swarmExternalHarvest
    # contract.  The Extension still emits its legacy automatic HARVEST when
    # the provider stream becomes idle; that intermediate report must not
    # consume the job metadata or create the terminal result before the worker
    # emits the final handoff (and, for a closing worker, close=true).
    if job_meta.get("one_shot", False) and not (terminal_handoff or close_authorized):
        logger.info(
            "SWARM_EXT: Deferred intermediate harvest for one-shot job %s "
            "(tab=%s); awaiting final worker handoff.",
            req.job_id,
            req.tab_id,
        )
        return JSONResponse(
            status_code=202,
            content={
                "status": "deferred",
                "action": None,
                "duplicate": False,
                "reason": "AWAITING_FINAL_WORKER_HANDOFF",
            },
        )

    with engine.lock:
        duplicate = req.job_id in engine.external_results
        existing_result = (
            engine.external_results.get(req.job_id)
            if duplicate
            else None
        )
        res = engine.submit_external_result(
            tab_id=req.tab_id,
            result_text=req.content,
            job_id=req.job_id,
            allow_close=close_authorized,
            terminal_handoff=terminal_handoff,
        )
    
    action = existing_result.get("terminal_action") if isinstance(existing_result, dict) else None
    if not duplicate and isinstance(res, tuple):
        if len(res) == 4 and res[-1] == "KILL":
            callback_url, secret, header_name, action = res
        elif len(res) == 2 and res[-1] == "KILL":
            callback_url, secret, header_name = None, None, None
            action = res[-1]
            res = res[0] # it was True
        else:
            callback_url, secret, header_name = res
    elif not duplicate and res == "KILL":
        action = "KILL"
        res = True

    if not duplicate and action:
        with engine.lock:
            result_record = engine.external_results.get(req.job_id)
            if isinstance(result_record, dict):
                result_record["terminal_action"] = action

    if not duplicate and isinstance(res, tuple) and callback_url:
        background_tasks.add_task(
            notify_external_webhook,
            callback_url,
            req.job_id,
            req.content,
            req.tab_id,
            secret,
            header_name
        )

    if not res:
        return JSONResponse(
            status_code=409,
            content={
                "status": "error",
                "error": "HARVEST_REJECTED",
                "action": action,
                "duplicate": duplicate,
            },
        )

    if res and not duplicate:
        append_stream_log(req.job_id, {"kind": "text", "text": req.content})
        append_stream_log(req.job_id, {"kind": "done", "text": req.content})

    retirement = None
    if res and not duplicate and action == "KILL":
        try:
            # `one_shot` is the legacy job-metadata field. Its physical close
            # now uses the durable RETIRE pipeline rather than relying on a
            # response action being observed by the worker extension.
            from bridge_core.hosts import get_host_driver_for_tab

            retirement = await get_host_driver_for_tab(
                req.tab_id,
                settings=get_bridge_settings(),
            ).retire_worker(
                tab_id=req.tab_id,
                replacement_tab_id=None,
                reason="subagent_harvest",
            )
        except Exception:
            logger.exception(
                "SWARM_EXT: Harvest accepted for one-shot job %s, but RETIRE dispatch failed for tab %s",
                req.job_id,
                req.tab_id,
            )

        if retirement is not None:
            with engine.lock:
                result_record = engine.external_results.get(req.job_id)
                if isinstance(result_record, dict):
                    result_record["retirement"] = retirement

    if duplicate and isinstance(existing_result, dict):
        retirement = existing_result.get("retirement")

    # submit_external_result persists its base record before this endpoint
    # annotates the accepted terminal contract and possible durable RETIRE.
    # Persist once more so an orchestrator restart can make the same
    # completion/retirement decision without re-running the harvest.
    if res and not duplicate:
        engine.save_state()

    response = {"status": "ok" if res else "error", "action": action, "duplicate": duplicate}
    if retirement is not None:
        response["retirement"] = retirement
    return response


@router.post("/v1/swarm/external/harvest")
async def swarm_external_harvest(
    req: SwarmExternalHarvestRequest, background_tasks: BackgroundTasks, authorization: str = Header(None)
):
    """Extension uses this when a legacy external worker has a final result."""
    await _require_auth_async(authorization)
    return await _accept_external_harvest(req, background_tasks)


# --- STREAM SYNC (Real-time side-car) ---

@router.post("/v1/swarm/streams/append", dependencies=[Depends(auth_dep)])
async def swarm_stream_append(req: SwarmStreamAppendRequest):
    """Extension uses this to sync partial/delta stream data"""
    entry = req.dict()
    if entry.get("ts") is None:
        entry["ts"] = time.time()
    
    task_stream_id = req.task_id if req.task_id and req.task_id != req.stream_id else None
    safe_alias = None
    if req.stream_alias:
        safe_alias = "".join(c for c in req.stream_alias if c.isalnum() or c in ("-", "_")).strip()

    # The task stream is the authoritative client-facing stream. Append it
    # first: if it has already reached a durable terminal state, do not let a
    # late provider POST create an orphan event in its provider/alias mirrors.
    if task_stream_id and append_stream_log(task_stream_id, entry) is False:
        return {"status": "ignored", "reason": "task_stream_terminal_or_duplicate"}

    append_stream_log(req.stream_id, entry)

    if safe_alias and safe_alias not in {req.stream_id, task_stream_id}:
        alias_entry = entry.copy()
        alias_entry["_mirrored_from"] = req.stream_id
        append_stream_log(safe_alias, alias_entry)

    return {"status": "ok"}

@router.post("/v1/swarm/streams/complete")
async def swarm_stream_complete(req: SwarmStreamCompleteRequest, authorization: str = Header(None)):
    """Clear a stream-backed task after its terminal event was observed.

    The task id is matched before clearing so a late completion event cannot clear a
    newer task already assigned to the same worker. Tasks that require an explicit
    harvest remain tracked until ``/external/harvest`` handles them.
    """
    await _require_auth_async(authorization)
    result = swarm_engine.swarm_engine.complete_stream_task(req.task_id, req.tab_id)
    if result.get("status") == "error":
        raise HTTPException(status_code=409, detail=result.get("error"))
    if result.get("cleared"):
        try:
            from bridge_core.behavior import get_delegation_broker

            get_delegation_broker().finalize_direct_tool_job(
                req.task_id,
                reason="stream_task_completed",
                preserve_browser_continuations=True,
            )
        except Exception as exc:
            logger.warning(
                "SWARM: Failed to finalize client tool state for completed job %s: %s",
                req.task_id,
                exc,
            )
    return result


@router.get("/v1/swarm/streams/{stream_id}", dependencies=[Depends(auth_dep)])
async def swarm_stream_read(
    stream_id: str,
    offset: int = 0,
    max_bytes: int = DEFAULT_STREAM_READ_BYTES,
):
    """External tools use this to tail-read stream data (NDJSON)"""
    try:
        p = stream_log_path(stream_id)
        if not p.exists():
            return {
                "stream_id": stream_id,
                "events": [],
                "next_offset": 0,
                "truncated": False,
                "summary": "Stream not found"
            }
            
        file_size = p.stat().st_size
        if offset < 0: offset = 0
        if offset > file_size: offset = file_size
        
        try:
            requested_bytes = int(max_bytes)
        except (TypeError, ValueError):
            requested_bytes = DEFAULT_STREAM_READ_BYTES
        read_bytes = min(
            MAX_STREAM_READ_BYTES,
            max(DEFAULT_STREAM_READ_BYTES, requested_bytes),
        )

        with p.open("rb") as f:
            f.seek(offset)
            data = f.read(read_bytes)
            
        if not data:
            return {
                "stream_id": stream_id,
                "events": [],
                "next_offset": offset,
                "truncated": False,
                "summary": "No new data"
            }
            
        last_nl = data.rfind(b"\n")
        if last_nl == -1:
            try:
                ev = json.loads(data.decode("utf-8", errors="replace"))
                return {
                    "stream_id": stream_id,
                    "events": [ev],
                    "next_offset": offset + len(data),
                    "truncated": False,
                    "summary": "Read 1 event"
                }
            except:
                return {
                    "stream_id": stream_id,
                    "events": [],
                    "next_offset": offset,
                    "truncated": True,
                    "summary": "Partial line, increase max_bytes"
                }
        
        chunk = data[:last_nl + 1]
        next_offset = offset + len(chunk)
        
        events = []
        for line in chunk.splitlines():
            if not line.strip(): continue
            try:
                events.append(json.loads(line.decode("utf-8", errors="replace")))
            except:
                continue
                
        return {
            "stream_id": stream_id,
            "events": events,
            "next_offset": next_offset,
            "truncated": (len(chunk) < len(data)),
            "summary": f"Read {len(events)} events"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/v1/swarm/test_webhook", dependencies=[Depends(auth_dep)])
async def test_webhook(req: SwarmTestWebhookRequest):
    """Trigger a dummy ping to verify webhook reachability"""
    import requests
    import hmac
    import hashlib

    payload = {
        "event": "ping",
        "message": "Verify Webhook Connection",
        "ts": time.time()
    }
    
    payload_json = json.dumps(payload)
    headers = {"Content-Type": "application/json"}
    
    if req.secret:
        signature = hmac.new(
            req.secret.encode('utf-8'),
            payload_json.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        hname = req.header_name or "X-BackendOSSwarm-Signature"
        headers[hname] = signature
        
    try:
        response = requests.post(req.url, data=payload_json, headers=headers, timeout=10)
        return {
            "success": response.status_code < 300,
            "status_code": response.status_code,
            "response_body": response.text[:200]
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e)
        }


# -------------------------
# UI AUTOMATION (Pin Window)
# -------------------------
class PinWindowRequest(BaseModel):
    chrome_window_id: Optional[int] = None
    bounds: Dict[str, int] # {left, top, width, height}
    title: Optional[str] = None

class ResizeWindowRequest(BaseModel):
    chrome_window_id: Optional[int] = None
    bounds: Dict[str, int] # The current bounds to find the window
    new_width: int
    new_height: int
    title: Optional[str] = None

def _find_best_chrome_window(bounds: Dict[str, int], target_title: Optional[str] = None) -> Optional[int]:
    import win32gui
    candidates = []

    def enum_handler(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd): return
        cls = win32gui.GetClassName(hwnd)
        if cls != "Chrome_WidgetWin_1": return

        try:
            title = win32gui.GetWindowText(hwnd)
            if target_title and target_title not in title:
                return

            l, t, r, b = win32gui.GetWindowRect(hwnd)
            w, h = r - l, b - t
            if w <= 0 or h <= 0: return

            candidates.append({"hwnd": hwnd, "title": title, "rect": (l, t, w, h)})
        except Exception:
            pass

    win32gui.EnumWindows(enum_handler, None)
    if not candidates:
        return None

    best_hwnd = None
    best_score = float('inf')

    target_l = int(bounds.get("left", 0))
    target_t = int(bounds.get("top", 0))
    target_w = int(bounds.get("width", 0))
    target_h = int(bounds.get("height", 0))

    TOL = 20

    for c in candidates:
        l, t, w, h = c["rect"]
        
        # If no target_title, fallback to strict bounds matching (old logic)
        if not target_title:
            if (abs(l - target_l) <= TOL and abs(t - target_t) <= TOL and 
                abs(w - target_w) <= TOL and abs(h - target_h) <= TOL):
                best_hwnd = c["hwnd"]
                break
            continue
        
        # If target_title is provided, there might be multiple matches (e.g. main window vs PiP window)
        # Use aspect ratio and scaled position to find the correct PiP window (immune to DPI scaling)
        if target_w > 0 and target_h > 0:
            scale_x = w / float(target_w)
            scale_y = h / float(target_h)
            scale = (scale_x + scale_y) / 2.0
            
            scale_penalty = 0 if (0.5 <= scale <= 4.0) else 100000
            aspect_chrome = target_w / float(target_h)
            aspect_win = w / float(h)
            aspect_error = abs(aspect_chrome - aspect_win)
            
            pos_error = abs(l - target_l * scale) + abs(t - target_t * scale)
            score = aspect_error * 10000 + pos_error + scale_penalty
        else:
            score = 0
            
        if score < best_score:
            best_score = score
            best_hwnd = c["hwnd"]

    return best_hwnd

def pin_chrome_window_topmost(bounds: Dict[str, int], target_title: Optional[str] = None) -> bool:
    """Find a Chrome window by title or bounds and set it to TOPMOST using pywin32"""
    try:
        if sys.platform != "win32":
            return False
            
        import win32gui
        import win32con

        hwnd = _find_best_chrome_window(bounds, target_title)

        if not hwnd:
            print(f"[UI] Unpinned Window not found for title '{target_title}' or bounds {bounds}.")
            return False

        # HWND_TOPMOST = -1
        # SWP_NOMOVE = 0x0002
        # SWP_NOSIZE = 0x0001
        # SWP_SHOWWINDOW = 0x0040
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
        )
        print(f"[UI] Pinned window {hwnd} to TOPMOST")
        return True
    except Exception as e:
        print(f"[UI] pin_chrome_window_topmost failed: {e}")
        return False

@router.post("/v1/swarm/ui/pin_window")
async def pin_window(body: PinWindowRequest, authorization: str = Header(default="")):
    """Extension calls this to pin a PiP window always-on-top"""
    # auth_dep(authorization)  # Make UI endpoints open locally to avoid token sync issues
    
    import asyncio
    ok = False
    max_retries = 10 if body.title and body.title.startswith("PIP_") else 1
    
    for _ in range(max_retries):
        ok = pin_chrome_window_topmost(bounds=body.bounds, target_title=body.title)
        if ok: break
        await asyncio.sleep(0.05)
        
    return {"status": "ok" if ok else "error"}

def resize_chrome_window(bounds: Dict[str, int], new_width: int, new_height: int, target_title: Optional[str] = None) -> bool:
    """Find a Chrome window by title or bounds and resize it using pywin32"""
    try:
        if sys.platform != "win32":
            return False
            
        import win32gui
        import win32con

        hwnd = _find_best_chrome_window(bounds, target_title)

        if not hwnd:
            print(f"[UI] Window not found for title '{target_title}' or bounds {bounds}.")
            return False

        win32gui.SetWindowPos(
            hwnd,
            0, # Ignore z-order
            0, 0, new_width, new_height,
            win32con.SWP_NOMOVE | win32con.SWP_NOZORDER | win32con.SWP_SHOWWINDOW
        )
        print(f"[UI] Resized window {hwnd} to {new_width}x{new_height}")
        return True
    except Exception as e:
        print(f"[UI] resize_chrome_window failed: {e}")
        return False

@router.post("/v1/swarm/ui/resize_window")
async def resize_window(body: ResizeWindowRequest, authorization: str = Header(default="")):
    """Extension calls this to force resize a window via OS API"""
    # auth_dep(authorization) # Make UI endpoints open locally to avoid token sync issues
    
    import asyncio
    ok = False
    max_retries = 10 if body.title and body.title.startswith("PIP_") else 1
    
    for _ in range(max_retries):
        ok = resize_chrome_window(bounds=body.bounds, new_width=body.new_width, new_height=body.new_height, target_title=body.title)
        if ok: break
        await asyncio.sleep(0.05)
        
    return {"status": "ok" if ok else "error"}

@router.post("/v1/swarm/debug/inject")
async def debug_inject(
    body: DebugInjectRequest,
    authorization: str = Header(default="")
):
    """Manually queue a prompt for a specific tab"""
    await _require_auth_async(authorization)
    swarm_engine.swarm_engine.queue_injection(body.tab_id, body.text)
    
    return {
        "status": "ok", 
        "message": f"Injected prompt to Tab {body.tab_id}",
        "queue_length": len(swarm_engine.swarm_engine.pending_injections.get(body.tab_id, []))
    }
