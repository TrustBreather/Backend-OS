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
from bridge_core.settings_manager import (
    get_bridge_settings,
    get_native_grammar_profile_metadata,
    save_bridge_settings,
)
from bridge_core.response_wait_policy import get_provider_response_wait_capabilities
from bridge_core.retry_policy import get_retry_policy_capabilities
from bridge_core.context_compactor import (
    get_client_turn_progress,
    get_latest_client_turn_progress,
)
from bridge_core.prompt_formatter import build_initial_system_prompt, build_tool_guidance
from bridge_core.parsers import parse_grammar_to_json, repair_json, apply_prompt_shield
from bridge_core.utils import get_tool_signature, add_line_numbers, clean_user_message, extract_fallback_model_from_plugin, validate_safe_url
from bridge_core.auth import get_base_url, get_app_token, verify_bridge_auth

# Session Hijacking State: Maps Hub tab ID -> (active Worker tab ID, job_id)
hijacked_sessions: Dict[int, Tuple[int, str]] = {}


def get_active_hijacked_session(
    hub_tab_id: Optional[int],
    *,
    sessions: Optional[Dict[int, Tuple[int, str]]] = None,
) -> Optional[Tuple[int, str]]:
    """Return a real Hub→Worker route, never a self-referential feedback edge.

    ``external_parent_tabs`` is also used to preserve grammar-feedback ownership
    for a direct Client.  Those entries legitimately have the same parent and
    target tab, but they are not delegation routes and must never suppress the
    Client's initial prompt contract.
    """
    if hub_tab_id is None:
        return None

    try:
        normalized_hub_tab_id = int(hub_tab_id)
    except (TypeError, ValueError):
        return None

    active_sessions = hijacked_sessions if sessions is None else sessions
    session = active_sessions.get(normalized_hub_tab_id)
    if not session:
        return None

    try:
        worker_tab_id = int(session[0])
    except (IndexError, TypeError, ValueError):
        # Preserve legacy malformed-state behavior; this helper only owns the
        # explicit self-route invariant.
        return session

    if worker_tab_id != normalized_hub_tab_id:
        return session

    active_sessions.pop(normalized_hub_tab_id, None)
    log_to_file(
        "[Bridge] Discarded invalid self-referential Hub→Worker route for "
        f"Tab {normalized_hub_tab_id}."
    )
    return None


router = APIRouter()

# Reuse internal HTTP connection pools across chat requests. Creating and
# entering a fresh AsyncClient was measured as the missing ~0.6–1.0s between
# normalization and prompt building on Windows; this pool does not change the
# enqueue/injection protocol, only removes per-request client construction.
_bridge_http_clients: Dict[str, httpx.AsyncClient] = {}
_bridge_http_clients_lock = asyncio.Lock()


async def get_bridge_http_client(base_url: str) -> httpx.AsyncClient:
    """Return one reusable internal client for a BackendOS base URL."""

    client = _bridge_http_clients.get(base_url)
    if client is not None and not client.is_closed:
        return client

    async with _bridge_http_clients_lock:
        client = _bridge_http_clients.get(base_url)
        if client is None or client.is_closed:
            client = httpx.AsyncClient(base_url=base_url)
            _bridge_http_clients[base_url] = client
        return client


async def close_bridge_http_clients() -> None:
    """Close reusable internal clients during application shutdown."""

    clients = list(_bridge_http_clients.values())
    _bridge_http_clients.clear()
    if clients:
        await asyncio.gather(*(client.aclose() for client in clients))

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
# Tabs in this set have either completed a context rotation or failed a stream
# and must never be selected for a later client request, even while the Chrome
# side-car is still closing/re-registering the old browser tab. The API client
# is intentionally tab-blind, so the bridge must fence the old route before the
# extension finishes teardown or its heartbeat lease expires.
retiring_tab_ids: set[int] = set()
# ``retiring_tab_ids`` predates manual Client mode and intentionally remains
# the compatibility fence consumed by worker/rotation paths.  Its reason is
# required for the primary V1 route: a planned context rotation may select a
# replacement, while a popup-owned Client whose provider stream timed out must
# fail closed instead of silently opening a different provider conversation.
ROUTING_FENCE_CONTEXT_ROTATION = "context_rotation"
ROUTING_FENCE_STREAM_TIMEOUT = "stream_timeout"
routing_fence_reasons: Dict[int, str] = {}


class ManualClientQuarantined(RuntimeError):
    """A manually attached primary Client is fenced after a stream timeout."""

    def __init__(self, tab_id: int):
        self.tab_id = int(tab_id)
        super().__init__(
            f"Manual Client tab {self.tab_id} is quarantined after a stream timeout"
        )


def manual_client_quarantined_detail(tab_id: int) -> Dict[str, Any]:
    """Stable V1 error detail for the explicit manual-Client recovery flow."""
    return {
        "code": "MANUAL_CLIENT_QUARANTINED",
        "message": (
            "The manually attached Client tab timed out before producing a "
            "provider stream. BackendOS will not auto-provision another "
            "provider tab for this Client route. Restore the provider tab, "
            "then Disconnect and Register the Client again."
        ),
        "tab_id": int(tab_id),
        "recovery": "disconnect_and_register_client",
    }


def set_cached_tab_id(tab_id: Optional[int]) -> None:
    """Update the optimistic routing cache after worker discovery/re-provision."""
    global cached_tab_id
    cached_tab_id = int(tab_id) if tab_id is not None else None
    if cached_tab_id is not None:
        retiring_tab_ids.discard(cached_tab_id)
        routing_fence_reasons.pop(cached_tab_id, None)


def activate_tab_rotation(old_tab_id: Optional[int], new_tab_id: int) -> None:
    """Atomically move the blind OpenAI route to a replacement tab.

    The old tab remains registered briefly so its in-flight stream can finish,
    but it is fenced from all subsequent route discovery immediately.  The
    extension later performs the physical unregister/close after it accepts the
    replacement bootstrap.
    """
    old_id = int(old_tab_id) if old_tab_id is not None else None
    new_id = int(new_tab_id)
    if old_id is not None and old_id != new_id:
        retiring_tab_ids.add(old_id)
        routing_fence_reasons[old_id] = ROUTING_FENCE_CONTEXT_ROTATION
    set_cached_tab_id(new_id)

# Nhớ các tab đã được gửi System Prompt
initiated_tabs = set()
tab_tool_signatures: Dict[int, str] = {}
# Keep only a digest of the last explicit Dashboard client override delivered
# to each tab.  This allows an opt-out Client tab to receive a changed override
# once without retaining the prompt body in routing state.
tab_client_override_signatures: Dict[int, str] = {}
# Nhớ các tab đã được inject "2nd turn" backend system prompt (chỉ inject 1 lần/tab)
second_turn_injected_tabs: set = set()
# Nhớ các job đã hoàn thành để tránh lặp lại logic kết thúc
finished_job_ids = set()
BRIDGE_WORKER_ROLE = "backend-os-browser"
# A primary route can become a Hub during delegation.  Keep that route
# cacheable while the Hub owns an active worker session; otherwise the next
# stream turn treats the Hub as missing and auto-provisions a third tab.
PRIMARY_BRIDGE_ROLES = frozenset({BRIDGE_WORKER_ROLE, "hub", "swarm_hub"})

# Auto-provisioning opens a browser tab as a process-wide side effect.  Serialise
# only the missing-worker branch so concurrent client requests converge on one
# freshly registered primary bridge tab instead of each opening its own tab.
_auto_provision_lock: Optional[asyncio.Lock] = None


def _get_auto_provision_lock() -> asyncio.Lock:
    global _auto_provision_lock
    if _auto_provision_lock is None:
        _auto_provision_lock = asyncio.Lock()
    return _auto_provision_lock


def clear_tab_routing_state(tab_id: Optional[int]) -> None:
    """Forget all process-local routing/session state owned by a closed tab."""
    if tab_id is None:
        return

    tab_id = int(tab_id)
    retiring_tab_ids.discard(tab_id)
    routing_fence_reasons.pop(tab_id, None)
    if cached_tab_id == tab_id:
        set_cached_tab_id(None)

    initiated_tabs.discard(tab_id)
    tab_tool_signatures.pop(tab_id, None)
    tab_client_override_signatures.pop(tab_id, None)
    second_turn_injected_tabs.discard(tab_id)

    # A closed worker can leave a hub session pointing at the dead worker.
    for hub_tab_id, session in list(hijacked_sessions.items()):
        worker_tab_id = session[0] if isinstance(session, tuple) and session else None
        if hub_tab_id == tab_id or worker_tab_id == tab_id:
            hijacked_sessions.pop(hub_tab_id, None)


def quarantine_tab_routing_state(tab_id: Optional[int]) -> None:
    """Fence a worker that failed a stream before its browser lease expires.

    A stalled stream is stronger evidence than a normal client disconnect, but
    the Extension may still be registered for a short time before its heartbeat
    lease expires. Keep the tab registered for lifecycle cleanup while excluding
    it from cached and idle-worker route discovery. A successful unregister
    clears this process-local fence through ``clear_tab_routing_state``; a
    later registration can then become the primary route again.
    """
    if tab_id is None:
        return

    tab_id = int(tab_id)
    retiring_tab_ids.add(tab_id)
    routing_fence_reasons[tab_id] = ROUTING_FENCE_STREAM_TIMEOUT
    if cached_tab_id == tab_id:
        set_cached_tab_id(None)

    initiated_tabs.discard(tab_id)
    tab_tool_signatures.pop(tab_id, None)
    tab_client_override_signatures.pop(tab_id, None)
    second_turn_injected_tabs.discard(tab_id)

    # A failed delegated worker must not leave a stale Hub -> Worker route.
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
            log_to_file(
                f"[Bridge] Auto-provisioned new tab: {tab_id} "
                f"(role={role}, stream_sync={bool(enable_stream_sync)})"
            )
            return tab_id
        else:
            log_to_file(f"[Bridge] Provision failed: HTTP {res.status_code} - {res.text[:100]}")
            raise HTTPException(status_code=res.status_code, detail=f"Provision failed: HTTP {res.status_code} - {res.text[:100]}")
    except HTTPException:
        raise
    except Exception as e:
        log_to_file(f"[Bridge] Provision error: {e}")
        raise HTTPException(status_code=500, detail=f"Provision error: {e}")


def is_idle_bridge_worker(worker: dict) -> bool:
    try:
        worker_tab_id = int(worker.get("tab_id"))
    except (TypeError, ValueError):
        worker_tab_id = None
    return (
        worker_tab_id not in retiring_tab_ids
        and
        worker.get("role") == BRIDGE_WORKER_ROLE
        and str(worker.get("status", "idle")).lower() == "idle"
        and not worker.get("current_task_payload")
        and not worker.get("current_mission")
    )


def is_manual_client_registration(worker: dict) -> bool:
    """Return whether a worker record is the popup's primary Client identity."""
    try:
        int(worker.get("tab_id"))
    except (TypeError, ValueError):
        return False
    return (
        worker.get("registration_kind") == "client"
        and str(worker.get("role", "")).strip().lower() in PRIMARY_BRIDGE_ROLES
    )


def is_registered_manual_client(worker: dict) -> bool:
    """Identify the popup-owned primary Client that owns the blind V1 route.

    Auto-provisioned tabs keep the historical ``backend-os-browser`` role but
    omit ``registration_kind``. They stay eligible for legacy fallback
    selection only when no manually attached Client is registered.  A manual
    Client remains the primary conversation owner while its current browser
    turn is busy: the Extension's per-tab FIFO queue serializes the next V1
    task after that turn completes.  Busy is therefore capacity state, not
    evidence that the primary route is missing.
    """
    if not is_manual_client_registration(worker):
        return False
    return int(worker["tab_id"]) not in retiring_tab_ids


def _quarantined_manual_client_tab_id(workers: List[dict]) -> Optional[int]:
    """Find a manual Client fenced specifically for a failed provider stream."""
    for worker in workers:
        if not is_manual_client_registration(worker):
            continue
        tab_id = int(worker["tab_id"])
        if routing_fence_reasons.get(tab_id) == ROUTING_FENCE_STREAM_TIMEOUT:
            return tab_id
    return None


def ensure_manual_client_tab_not_quarantined(tab_id: int) -> None:
    """Reject an explicit ``backend-os-tab-N`` route to a timed-out Client.

    Normal tab-blind selection sees the timeout fence through worker discovery.
    An explicit model name bypasses that resolver, so it must perform the same
    manual-Client check before a task can reach ``/external/enqueue``.
    """
    try:
        normalized_tab_id = int(tab_id)
    except (TypeError, ValueError):
        return
    if routing_fence_reasons.get(normalized_tab_id) != ROUTING_FENCE_STREAM_TIMEOUT:
        return

    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            tab = engine.tabs.get(normalized_tab_id)
            is_manual_client = bool(
                tab
                and getattr(tab, "registration_kind", None) == "client"
                and str(getattr(tab, "role", "")).strip().lower()
                in PRIMARY_BRIDGE_ROLES
            )
        if is_manual_client:
            raise HTTPException(
                status_code=503,
                detail=manual_client_quarantined_detail(normalized_tab_id),
            )
    except HTTPException:
        raise
    except Exception as err:
        log_to_file(
            f"[Bridge] Failed to inspect explicit tab {normalized_tab_id} "
            f"against manual Client quarantine: {err}"
        )


async def find_registered_manual_client_tab_id(client: httpx.AsyncClient) -> Optional[int]:
    """Return the healthy manual Client route without treating busy as missing.

    This is deliberately narrower than ``get_target_tab_id``.  The dispatcher
    uses it after an authoritative enqueue 404 so a Client that re-registered
    between route selection and enqueue wins before the legacy auto-provision
    fallback can open a different provider tab.
    """
    try:
        response = await client.get(
            "/swarm/workers",
            headers={"Authorization": f"Bearer {get_app_token()}"},
        )
        response.raise_for_status()
        workers = response.json().get("workers", [])
        manual_client = next(
            (worker for worker in workers if is_registered_manual_client(worker)),
            None,
        )
        if manual_client is None:
            quarantined_tab_id = _quarantined_manual_client_tab_id(workers)
            if quarantined_tab_id is not None:
                raise ManualClientQuarantined(quarantined_tab_id)
            return None
        return int(manual_client["tab_id"])
    except ManualClientQuarantined:
        raise
    except Exception as err:
        log_to_file(
            "[Bridge] Failed to rediscover registered manual Client after "
            f"route loss: {err}"
        )
        return None


def _restore_active_hijacks_from_engine() -> Optional[int]:
    """Rebuild the blind Hub -> Worker route after a BackendOS restart."""
    try:
        from swarm_engine import swarm_engine as engine

        with engine.lock:
            for raw_job_id, metadata in engine.external_job_metadata.items():
                if not isinstance(metadata, dict):
                    continue
                try:
                    worker_tab_id = int(metadata.get("tab_id"))
                except (TypeError, ValueError):
                    continue
                raw_parent_tab_id = engine.external_parent_tabs.get(raw_job_id)
                try:
                    parent_tab_id = int(raw_parent_tab_id)
                except (TypeError, ValueError):
                    continue
                if parent_tab_id == worker_tab_id:
                    # Grammar-feedback ownership for a direct Client uses this
                    # same-tab shape. It is not a Hub→Worker delegation and
                    # must not be restored into the hijack routing cache.
                    log_to_file(
                        "[Bridge] Ignoring self-referential persisted "
                        f"handoff for Tab {parent_tab_id}; job={raw_job_id}."
                    )
                    continue
                if parent_tab_id not in engine.tabs or worker_tab_id not in engine.tabs:
                    continue
                if raw_job_id in getattr(engine, "external_results", {}):
                    continue
                hijacked_sessions[parent_tab_id] = (worker_tab_id, str(raw_job_id))
                return parent_tab_id
    except Exception as err:
        log_to_file(f"[Bridge] Failed to restore active delegation route: {err}")
    return None


async def get_target_tab_id(client: httpx.AsyncClient, require_stream_sync: bool = False) -> int:
    global cached_tab_id

    if cached_tab_id is None:
        restored_hub_tab_id = _restore_active_hijacks_from_engine()
        if restored_hub_tab_id is not None:
            set_cached_tab_id(restored_hub_tab_id)

    async def get_cached_if_registered() -> Optional[int]:
        """Return a cached primary/Hub tab while it remains registered."""
        if cached_tab_id is None:
            return None

        if cached_tab_id in retiring_tab_ids:
            return None

        if not require_stream_sync:
            return cached_tab_id

        # Preserve the stable primary-session policy: an OpenAI ``stream``
        # request changes the client response transport, not the ownership of
        # the active browser chat. The enqueue endpoint remains authoritative
        # for liveness; only validate the cached role locally here so a stream
        # turn does not pay for a second HTTP round-trip to /swarm/workers.
        try:
            from swarm_engine import swarm_engine as engine

            perf_trace = os.getenv("BRIDGE_PERF_TRACE", "").strip().lower() in {
                "1", "true", "yes", "on",
            }
            route_lock_started = time.perf_counter() if perf_trace else 0.0
            with engine.lock:
                cached_worker = engine.tabs.get(int(cached_tab_id))
                cached_role = (
                    str(cached_worker.role).strip().lower()
                    if cached_worker
                    else ""
                )
                if cached_worker and (
                    cached_role in PRIMARY_BRIDGE_ROLES
                    or get_active_hijacked_session(cached_tab_id) is not None
                ):
                    if route_lock_started:
                        log_to_file(
                            f"[Bridge][PERF] cached route tab={cached_tab_id} "
                            f"lock_ms={(time.perf_counter() - route_lock_started) * 1000:.1f}"
                        )
                    return cached_tab_id
            if route_lock_started:
                log_to_file(
                    f"[Bridge][PERF] cached route tab={cached_tab_id} "
                    f"lock_ms={(time.perf_counter() - route_lock_started) * 1000:.1f} "
                    "result=invalid"
                )
        except Exception as err:
            log_to_file(
                f"[Bridge] Cached worker registration check failed for Tab "
                f"{cached_tab_id}: {err}"
            )

        set_cached_tab_id(None)
        return None

    async def find_primary_route() -> tuple[Optional[dict], list]:
        res = await client.get(
            "/swarm/workers",
            headers={"Authorization": f"Bearer {get_app_token()}"},
        )
        res.raise_for_status()
        workers = res.json().get("workers", [])
        # The manual Client is the user's explicit primary browser session.
        # Select it before generic workers after a backend restart/cache miss,
        # even while it is processing a turn.  Its pending-injection queue
        # serializes browser work; falling through to worker discovery here
        # would silently split one V1 conversation across provider tabs.
        manual_client = next(
            (worker for worker in workers if is_registered_manual_client(worker)),
            None,
        )
        if manual_client:
            return manual_client, workers
        quarantined_tab_id = _quarantined_manual_client_tab_id(workers)
        if quarantined_tab_id is not None:
            raise ManualClientQuarantined(quarantined_tab_id)
        bridge_worker = next(
            (
                worker for worker in workers
                if is_idle_bridge_worker(worker)
            ),
            None,
        )
        return bridge_worker, workers

    # The enqueue endpoint validates the target tab authoritatively and returns
    # 404 when it is gone. Avoid an internal /swarm/workers round-trip on every
    # chat request; that preflight can block behind SwarmEngine.lock and add the
    # observed multi-second latency before the payload is queued.
    cached = await get_cached_if_registered()
    if cached is not None:
        return cached

    try:
        bridge_worker, workers = await find_primary_route()
        if bridge_worker:
            tab_id = bridge_worker.get("tab_id")
            role = bridge_worker.get("role")
            registration_kind = bridge_worker.get("registration_kind")
            if registration_kind == "client":
                log_to_file(
                    f"[Bridge] Found registered manual Client Tab: {tab_id} "
                    f"(Role: {role})"
                )
            else:
                log_to_file(f"[Bridge] Found new idle bridge Tab: {tab_id} (Role: {role})")
            set_cached_tab_id(tab_id)
            return tab_id
        # GUARD 1 (Proactive): No workers found → try auto-provision if enabled
        bridge_settings = get_bridge_settings()
        if bridge_settings.get("auto_provision_on_missing", False):
            async with _get_auto_provision_lock():
                # A concurrent request may have provisioned a compatible tab
                # while this request waited for the lock. Re-check cache and
                # workers before opening another browser tab.
                cached = await get_cached_if_registered()
                if cached is not None:
                    return cached

                bridge_worker, workers = await find_primary_route()
                if bridge_worker:
                    tab_id = bridge_worker.get("tab_id")
                    role = bridge_worker.get("role")
                    log_to_file(
                        f"[Bridge] Reusing bridge Tab {tab_id} after "
                        f"auto-provision lock (Role: {role})"
                    )
                    set_cached_tab_id(tab_id)
                    return tab_id

                if workers:
                    log_to_file("[Bridge] No idle bridge worker. auto_provision_on_missing=ON; provisioning bridge tab.")
                else:
                    log_to_file("[Bridge] No workers registered. auto_provision_on_missing=ON; provisioning bridge tab.")

                # A primary bridge tab must always advertise its stream
                # side-car. Clients can switch between non-stream and stream
                # turns; deriving this capability from only the first turn
                # caused every later streaming turn to reject the cached tab
                # and create another one.
                new_tab_id = await _provision_new_tab(
                    client,
                    role=BRIDGE_WORKER_ROLE,
                    enable_stream_sync=True,
                    provider=bridge_settings.get("preferred_provider", "deepseek"),
                )
                if new_tab_id:
                    set_cached_tab_id(new_tab_id)
                    return new_tab_id
                log_to_file("[Bridge] Auto-provision failed (Extension offline?).")
                raise HTTPException(status_code=500, detail="Auto-provision failed. Extension offline?")

    except ManualClientQuarantined as exc:
        raise HTTPException(
            status_code=503,
            detail=manual_client_quarantined_detail(exc.tab_id),
        ) from exc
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
        client = await get_bridge_http_client(base_url)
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
    settings = get_bridge_settings()
    settings["deepseek_retry_policy_capabilities"] = get_retry_policy_capabilities()
    settings["provider_response_wait_capabilities"] = (
        get_provider_response_wait_capabilities()
    )
    return settings


@router.get("/v1/context_compaction/status", tags=["OpenAI Bridge"])
async def api_get_context_compaction_status(
    request: Request,
    tab_id: Optional[int] = None,
):
    """Return read-only context-turn progress for the Extension indicator."""

    settings = get_bridge_settings()
    if tab_id is None:
        return get_latest_client_turn_progress(
            threshold=settings.get("context_compaction_turn_threshold", 50),
            enabled=settings.get("native_context_compaction_enabled") is not False,
        )
    return get_client_turn_progress(
        tab_id=tab_id,
        threshold=settings.get("context_compaction_turn_threshold", 50),
        enabled=settings.get("native_context_compaction_enabled") is not False,
    )


@router.get("/v1/native_grammar/profiles", tags=["OpenAI Bridge"])
async def api_get_native_grammar_profiles(request: Request):
    """Return profile metadata for the local Extension selector."""

    return {"profiles": get_native_grammar_profile_metadata()}


@router.post("/v1/bridge_settings", tags=["OpenAI Bridge"])
async def api_set_bridge_settings(request: Request):
    # No auth required for internal settings fetch from local extension
    try:
        data = await request.json()
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": f"Invalid JSON payload: {str(e)}"})
    new_settings = save_bridge_settings(data)
    if isinstance(new_settings.get("error"), dict):
        return JSONResponse(status_code=400, content=new_settings)
    new_settings["deepseek_retry_policy_capabilities"] = get_retry_policy_capabilities()
    new_settings["provider_response_wait_capabilities"] = (
        get_provider_response_wait_capabilities()
    )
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

    # Optional stage timing for diagnosing long-context latency. Disabled by
    # default so normal requests do not pay for extra logging or lifecycle work.
    perf_trace = os.getenv("BRIDGE_PERF_TRACE", "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    perf_started = time.perf_counter() if perf_trace else 0.0
    perf_raw_bytes = request.headers.get("content-length", "?")

    # 1. Gateway & Auth
    ctx = await GatewayPipeline.authenticate_and_parse(request)
    perf_parsed = time.perf_counter() if perf_trace else 0.0

    # 2. Tool & Plugin Registration
    ctx = PluginRegistry.resolve_tools(ctx)
    perf_tools = time.perf_counter() if perf_trace else 0.0

    # 3. Chat History Normalization (Error Intercepting)
    ctx = MessageNormalizer.format_chat_history(ctx)
    perf_normalized = time.perf_counter() if perf_trace else 0.0
    
    # 4. Proxy Routing (Bypass if using 3rd-party LLM APIs directly)
    if ctx.should_proxy_to_provider():
        # TODO: Implement Provider Proxy if necessary
        pass
        
    client = await get_bridge_http_client(get_base_url(request.url.port or 3210))
    # 5. Tab Resolution & Prompt Building (Context Injection)
    ctx = await PromptBuilder.build_final_payload(ctx, client)
    perf_prompt = time.perf_counter() if perf_trace else 0.0

    # The generic request-size guard runs before this route can parse the
    # OpenAI envelope, so its raw Content-Length includes the client's
    # retained history. This route deliberately measures the reduced prompt
    # that will actually be sent to the browser-backed session.
    if len(ctx.final_prompt.encode("utf-8")) > 5 * 1024 * 1024:
        return JSONResponse(
            status_code=413,
            content={
                "status": "FAILED",
                "error_code": "PAYLOAD_TOO_LARGE",
                "summary": "Stripped chat payload is too large",
            },
        )

    # 6. Kernel Dispatch (Enqueue Job to Swarm Engine)
    ctx = await KernelDispatcher.enqueue_job(ctx, client)
    perf_enqueued = time.perf_counter() if perf_trace else 0.0
    if perf_trace:
        log_to_file(
            "[Bridge][PERF] chat pipeline "
            f"request_id={getattr(ctx, 'request_id', '')} "
            f"raw_bytes={perf_raw_bytes} "
            f"messages={len(getattr(ctx, 'messages', []))} "
            f"tools={len(getattr(ctx, 'tools', []))} "
            f"parse_ms={(perf_parsed - perf_started) * 1000:.1f} "
            f"plugin_ms={(perf_tools - perf_parsed) * 1000:.1f} "
            f"normalize_ms={(perf_normalized - perf_tools) * 1000:.1f} "
            f"prompt_ms={(perf_prompt - perf_normalized) * 1000:.1f} "
            f"enqueue_ms={(perf_enqueued - perf_prompt) * 1000:.1f} "
            f"prompt_bytes={len(getattr(ctx, 'final_prompt', '').encode('utf-8'))}"
        )
    if isinstance(ctx, JSONResponse):
        return ctx  # Return early if error

    # 7. Stream Response (Activate SSE Generator or Hybrid Wait)
    return await StreamOrchestrator.generate_sse(ctx)
async def cleanup_job(job_id: str):
    await asyncio.sleep(60)
    finished_job_ids.discard(job_id)

log_to_file("--- BRIDGE ROUTER ACTIVATED ---")
