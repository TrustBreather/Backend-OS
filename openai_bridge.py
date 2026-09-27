import json
import logging
import re
import uuid
import os
import time
import asyncio
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime

import httpx
from fastapi import APIRouter, Request, HTTPException, Header, Depends
from fastapi.responses import JSONResponse, StreamingResponse

from dotenv import load_dotenv

# Enable Windows VT100 ANSI processing for console colors
if os.name == 'nt':
    os.system('')

load_dotenv()


from bridge_core.logger import logger, log_to_file, colorize_json_for_log
from bridge_core.settings_manager import get_bridge_settings, save_bridge_settings
from bridge_core.prompt_formatter import build_initial_system_prompt, build_tool_guidance
from bridge_core.parsers import parse_grammar_to_json, repair_json, apply_prompt_shield
from bridge_core.utils import get_tool_signature, add_line_numbers, clean_user_message, extract_sender_info, extract_fallback_model_from_plugin, validate_safe_url
from bridge_core.auth import get_base_url, get_app_token, verify_bridge_auth

# Session Hijacking State: Maps Hub tab ID -> (active Worker tab ID, job_id)
hijacked_sessions: Dict[int, Tuple[int, str]] = {}

router = APIRouter()

from pydantic import BaseModel
class ProviderCookiesPayload(BaseModel):
    provider_id: str
    cookies: list
    
@router.post("/v1/bridge_settings/provider_cookies", tags=["OpenAI Bridge"])
async def save_provider_cookies(payload: ProviderCookiesPayload, request: Request):
    """Save provider cookies uploaded from the extension dashboard.
    Looks up the provider plugin's data_dir from bridge_settings to determine where to write."""
    try:
        import pathlib
        bridge_settings = get_bridge_settings()
        
        # Find the matching provider plugin
        target_plugin = None
        for plugin in bridge_settings.get("plugins", []):
            if plugin.get("type") == "provider" and plugin.get("id") == payload.provider_id:
                target_plugin = plugin
                break
        
        if not target_plugin:
            raise HTTPException(status_code=404, detail=f"Provider plugin '{payload.provider_id}' not found in loaded plugins.")
        
        # Resolve data_dir from plugin manifest
        plugin_data_dir = target_plugin.get("provider", {}).get("data_dir")
        if not plugin_data_dir:
            raise HTTPException(status_code=400, detail=f"Provider plugin '{payload.provider_id}' does not declare a 'data_dir' in its manifest.")
        
        data_dir = pathlib.Path(plugin_data_dir).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        session_file = data_dir / "session.json"
        
        # Cookie-Editor often exports an array of cookies.
        # Playwright storageState expects {"cookies": [...]}
        sanitized_cookies = []
        for cookie in payload.cookies:
            # Playwright sameSite must be "Strict", "Lax", or "None". If null/invalid, remove it or set to None.
            same_site = cookie.get("sameSite")
            if not same_site or str(same_site).capitalize() not in ["Strict", "Lax", "None"]:
                cookie.pop("sameSite", None)
            else:
                cookie["sameSite"] = str(same_site).capitalize()
            sanitized_cookies.append(cookie)
            
        session_data = {"cookies": sanitized_cookies}
        session_file.write_text(json.dumps(session_data, indent=2), encoding='utf-8')

        plugin_label = target_plugin.get("provider", {}).get("label", payload.provider_id)
        log_to_file(f"[Bridge] Saved provider cookies for {plugin_label} to {session_file}")
        return {"status": "success", "message": f"Cookies saved for {plugin_label}."}
    except HTTPException:
        raise
    except Exception as e:
        log_to_file(f"[Bridge] Error saving provider cookies: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# Tự động tìm Tab ID (Fallback nếu không tìm thấy tab 'hub')
# Giữ giống server.js
cached_tab_id = None


def set_cached_tab_id(tab_id: Optional[int]) -> None:
    """Update the optimistic routing cache after worker discovery/re-provision."""
    global cached_tab_id
    cached_tab_id = int(tab_id) if tab_id is not None else None

# Nhớ các tab đã được gửi System Prompt
initiated_tabs = set()
tab_tool_signatures: Dict[int, str] = {}
# Nhớ các tab đã được inject "2nd turn" backend system prompt (chỉ inject 1 lần/tab)
second_turn_injected_tabs: set = set()
# Nhớ các job đã hoàn thành để tránh lặp lại logic kết thúc
finished_job_ids = set()
BRIDGE_WORKER_ROLE = "backend-os-browser"


def clear_tab_routing_state(tab_id: Optional[int]) -> None:
    """Forget all process-local routing/session state owned by a closed tab."""
    if tab_id is None:
        return

    tab_id = int(tab_id)
    if cached_tab_id == tab_id:
        set_cached_tab_id(None)

    initiated_tabs.discard(tab_id)
    tab_tool_signatures.pop(tab_id, None)
    second_turn_injected_tabs.discard(tab_id)

    # A closed worker can leave a hub session pointing at the dead worker.
    for hub_tab_id, session in list(hijacked_sessions.items()):
        worker_tab_id = session[0] if isinstance(session, tuple) and session else None
        if hub_tab_id == tab_id or worker_tab_id == tab_id:
            hijacked_sessions.pop(hub_tab_id, None)


async def _provision_new_tab(
    client: httpx.AsyncClient,
    role: str = BRIDGE_WORKER_ROLE,
    enable_stream_sync: bool = False,
    provider: Optional[str] = None,
) -> Optional[int]:
    """Auto-provision: gọi /swarm/tabs/provision để yêu cầu Extension mở tab mới.
    Chờ tối đa 35s (provision timeout 30s + buffer). Trả None nếu thất bại.
    Yêu cầu Extension phải đang kết nối SSE.
    """
    try:
        payload = {"role": role, "enable_stream_sync": enable_stream_sync}
        if provider:
            payload["provider"] = provider

        res = await client.post(
            "/swarm/tabs/provision",
            json=payload,
            headers={"Authorization": f"Bearer {get_app_token()}"},
            timeout=35.0
        )
        if res.status_code == 200:
            tab_id = res.json().get("tab_id")
            log_to_file(f"[Bridge] Auto-provisioned new tab: {tab_id} (role={role})")
            return tab_id
        else:
            log_to_file(f"[Bridge] Provision failed: HTTP {res.status_code} - {res.text[:100]}")
            raise HTTPException(status_code=res.status_code, detail=f"Provision failed: HTTP {res.status_code} - {res.text[:100]}")
    except HTTPException:
        raise
    except Exception as e:
        log_to_file(f"[Bridge] Provision error: {e}")
        raise HTTPException(status_code=500, detail=f"Provision error: {e}")


def worker_supports_stream_sync(worker: dict) -> bool:
    """Return the authoritative stream side-car capability advertised by a tab."""
    value = worker.get("stream_external_enabled", False)
    return value is True or str(value).lower() == "true"


def is_idle_bridge_worker(worker: dict, require_stream_sync: bool = False) -> bool:
    return (
        worker.get("role") == BRIDGE_WORKER_ROLE
        and str(worker.get("status", "idle")).lower() == "idle"
        and not worker.get("current_task_payload")
        and not worker.get("current_mission")
        and (not require_stream_sync or worker_supports_stream_sync(worker))
    )


async def get_target_tab_id(client: httpx.AsyncClient, require_stream_sync: bool = False) -> int:
    global cached_tab_id

    # The enqueue endpoint validates the target tab authoritatively and returns
    # 404 when it is gone. Avoid an internal /swarm/workers round-trip on every
    # chat request; that preflight can block behind SwarmEngine.lock and add the
    # observed multi-second latency before the payload is queued.
    if cached_tab_id is not None:
        if not require_stream_sync:
            return cached_tab_id

        # A cached tab is only safe for a streaming request when the backend
        # knows that the Chrome side-car is enabled for that exact tab. The
        # old fast path treated the cache as universally capable, which could
        # make a stream request wait forever after a preceding non-stream turn.
        try:
            capability_res = await client.get(
                "/swarm/workers",
                headers={"Authorization": f"Bearer {get_app_token()}"},
            )
            capability_res.raise_for_status()
            capability_workers = capability_res.json().get("workers", [])
            cached_worker = next(
                (
                    worker for worker in capability_workers
                    if int(worker.get("tab_id", -1)) == int(cached_tab_id)
                ),
                None,
            )
            if cached_worker and worker_supports_stream_sync(cached_worker):
                return cached_tab_id
        except Exception as err:
            log_to_file(
                f"[Bridge] Cached stream capability check failed for Tab "
                f"{cached_tab_id}: {err}"
            )

        set_cached_tab_id(None)

    try:
        res = await client.get("/swarm/workers", headers={"Authorization": f"Bearer {get_app_token()}"})
        res.raise_for_status()
        data = res.json()
        workers = data.get("workers", [])
        
        bridge_worker = next(
            (
                w for w in workers
                if is_idle_bridge_worker(w, require_stream_sync=require_stream_sync)
            ),
            None,
        )
        if bridge_worker:
            tab_id = bridge_worker.get("tab_id")
            role = bridge_worker.get("role")
            log_to_file(f"[Bridge] Found new idle bridge Tab: {tab_id} (Role: {role})")
            set_cached_tab_id(tab_id)
            return tab_id
        # GUARD 1 (Proactive): No workers found → try auto-provision if enabled
        bridge_settings = get_bridge_settings()
        if bridge_settings.get("auto_provision_on_missing", False):
            if workers:
                log_to_file("[Bridge] No idle bridge worker. auto_provision_on_missing=ON; provisioning bridge tab.")
            else:
                log_to_file("[Bridge] No workers registered. auto_provision_on_missing=ON; provisioning bridge tab.")
            new_tab_id = await _provision_new_tab(
                client,
                role=BRIDGE_WORKER_ROLE,
                enable_stream_sync=require_stream_sync,
                provider=bridge_settings.get("preferred_provider", "deepseek"),
            )
            if new_tab_id:
                set_cached_tab_id(new_tab_id)
                return new_tab_id
            log_to_file("[Bridge] Auto-provision failed (Extension offline?).")
            raise HTTPException(status_code=500, detail="Auto-provision failed. Extension offline?")

    except HTTPException:
        raise
    except Exception as err:
        log_to_file(f"[Bridge] Failed to fetch workers: {err}. Using cached Tab ID: {cached_tab_id}")
    
    if cached_tab_id is None:
        raise HTTPException(status_code=503, detail="No bridge worker available and auto-provision is disabled/failed.")
        
    return cached_tab_id


@router.get("/v1/models", tags=["OpenAI Bridge"])
@router.get("/v1/models/info", tags=["OpenAI Bridge"])
@router.get("/v1/model/info", tags=["OpenAI Bridge"])
async def list_models(request: Request):
    auth_err = verify_bridge_auth(request)
    if auth_err: return auth_err
    
    log_to_file("[Bridge] Models list requested")
    base_url = get_base_url(request.url.port or 3210)
    
    models = []
    try:
        async with httpx.AsyncClient(base_url=base_url) as client:
            res = await client.get("/swarm/workers", headers={"Authorization": f"Bearer {get_app_token()}"})
            res.raise_for_status()
            workers = res.json().get("workers", [])
            
            for w in workers:
                models.append({
                    "id": f"backend-os-tab-{w.get('tab_id')}",
                    "object": "model",
                    "created": int(datetime.now().timestamp()),
                    "owned_by": "backend-os",
                    "role": w.get("role")
                })
    except Exception as err:
        log_to_file(f"[Bridge] Failed to fetch models from backend: {err}")
        
    if not models:
        log_to_file("[Bridge] No workers found or failed, returning fallback backend-os-browser")
        models.append({"id": "backend-os-browser", "object": "model", "created": int(datetime.now().timestamp()), "owned_by": "backend-os"})
    else:
        log_to_file(f"[Bridge] Found {len(workers)} workers, returning models: {[m['id'] for m in models]}")

    return {"object": "list", "data": models}

@router.get("/v1/bridge_settings", tags=["OpenAI Bridge"])
async def api_get_bridge_settings(request: Request):
    # No auth required for internal settings fetch from local extension
    return get_bridge_settings()

@router.post("/v1/bridge_settings", tags=["OpenAI Bridge"])
async def api_set_bridge_settings(request: Request):
    # No auth required for internal settings fetch from local extension
    try:
        data = await request.json()
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": f"Invalid JSON payload: {str(e)}"})
    new_settings = save_bridge_settings(data)
    colored_settings = colorize_json_for_log(new_settings)
    log_to_file(f"[Bridge] Settings updated:\n{colored_settings}")
    return new_settings


@router.post("/v1/chat/completions", tags=["OpenAI Bridge"])

@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    from bridge_core.pipeline import (
        GatewayPipeline, PluginRegistry, MessageNormalizer, PromptBuilder,
        KernelDispatcher, StreamOrchestrator
    )
    import httpx
    from fastapi.responses import StreamingResponse

    # 1. Gateway & Auth
    ctx = await GatewayPipeline.authenticate_and_parse(request)
    
    # 2. Tool & Plugin Registration
    ctx = PluginRegistry.resolve_tools(ctx)
    
    # 3. Chat History Normalization (Error Intercepting)
    ctx = MessageNormalizer.format_chat_history(ctx)
    
    # 4. Proxy Routing (Bypass if using 3rd-party LLM APIs directly)
    if ctx.should_proxy_to_provider():
        # TODO: Implement Provider Proxy if necessary
        pass
        
    async with httpx.AsyncClient(base_url=get_base_url(request.url.port or 3210)) as client:
        # 5. Tab Resolution & Prompt Building (Context Injection)
        ctx = await PromptBuilder.build_final_payload(ctx, client)
        
        # 6. Kernel Dispatch (Enqueue Job to Swarm Engine)
        ctx = await KernelDispatcher.enqueue_job(ctx, client)
        if isinstance(ctx, JSONResponse):
            return ctx  # Return early if error

    # 7. Stream Response (Activate SSE Generator or Hybrid Wait)
    return await StreamOrchestrator.generate_sse(ctx)
async def cleanup_job(job_id: str):
    await asyncio.sleep(60)
    finished_job_ids.discard(job_id)

log_to_file("--- BRIDGE ROUTER ACTIVATED ---")
