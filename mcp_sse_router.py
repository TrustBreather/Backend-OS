#!/usr/bin/env python3
"""
Model Context Protocol (MCP) SSE Transport Router.
Implements standards-compliant MCP EventSource stream and JSON-RPC message passing.
Secured using existing BackendOS authentication middleware.
"""

import asyncio
import base64
import json
import logging
import os
import pathlib
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from api.deps import auth_dep
from mcp_core.mcp_protocol import handle_mcp_jsonrpc, resolve_mcp_tools
from mcp_core.mcp_shared import ensure_default_job
from bridge_core.console_ribbon import RuntimeLogFormatter
from bridge_core.hosts import get_route_mode_for_settings
from bridge_core.settings_manager import get_bridge_settings

def _resolve_tools_for_request(request: Request) -> List[Dict[str, Any]]:
    profile = (
        request.query_params.get('profile')
        or request.headers.get('x-mcp-profile')
        or os.environ.get("BACKENDOS_MCP_SURFACE_PROFILE", "client_harness").strip()
        or "client_harness"
    )
    if profile:
        return resolve_mcp_tools(profile)
    try:
        settings = get_bridge_settings()
        return resolve_mcp_tools(
            settings=settings,
            route_mode=get_route_mode_for_settings(settings),
        )
    except Exception:
        return resolve_mcp_tools("standard")

logger = logging.getLogger("mcp_sse_router")
logger.setLevel(logging.INFO)
import sys

if not any(isinstance(h, logging.FileHandler) and h.baseFilename.endswith("mcp_debug.log") for h in logger.handlers):
    mode = 'w' if os.environ.get("MCP_LOG_NEW_ON_START", "true").lower() == "true" else 'a'
    file_handler = logging.FileHandler("mcp_debug.log", mode=mode, encoding="utf-8")
    if mode == 'w':
        from datetime import datetime
        file_handler.stream.write(f"--- New MCP Log Lifecycle Started at {datetime.now().isoformat()} ---\n")
    file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)

import sys
if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers):
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(RuntimeLogFormatter())
    logger.addHandler(stream_handler)
    logger.propagate = False  # Prevent double logging to the root logger

# Active SSE sessions mapping: session_id -> asyncio.Queue
_mcp_sessions: Dict[str, asyncio.Queue] = {}
_mcp_session_profiles: Dict[str, str] = {}

router = APIRouter(prefix='/mcp', tags=['mcp'])

@router.get("", dependencies=[Depends(auth_dep)])
@router.get("/", dependencies=[Depends(auth_dep)])
@router.get("/sse", dependencies=[Depends(auth_dep)])
async def mcp_sse(request: Request) -> EventSourceResponse:
    """
    Establish an MCP SSE connection stream.
    Gated by authentication middleware verifying GPT_AGENT_TOKEN.
    """
    profile = (
        request.query_params.get('profile')
        or request.headers.get('x-mcp-profile')
        or os.environ.get("BACKENDOS_MCP_SURFACE_PROFILE", "client_harness").strip()
        or "client_harness"
    )
    session_id = f"mcp_sess_{uuid.uuid4().hex}"
    queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()
    _mcp_sessions[session_id] = queue
    _mcp_session_profiles[session_id] = profile

    logger.info(f"[MCP SSE] Client connected, session_id={session_id}")
    ensure_default_job()

    async def event_generator():
        try:
            # Emit standard endpoint event targeting POST JSON-RPC messaging route
            post_url = f"/mcp/messages?session_id={session_id}"
            yield {"event": "endpoint", "data": post_url}

            # FIX WARN-003: Use wait_for with timeout for heartbeat to prevent proxy timeouts
            # and detect dead connections early.
            HEARTBEAT_INTERVAL = 25.0  # Send ping every 25s (before typical 30s proxy timeout)
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_INTERVAL)
                    if message is None:
                        break
                    yield {"event": "message", "data": json.dumps(message, ensure_ascii=False)}
                except asyncio.TimeoutError:
                    # Send keepalive ping to maintain connection
                    yield {"event": "ping", "data": str(int(time.time()))}
        except asyncio.CancelledError:
            logger.info(f"[MCP SSE] Client disconnected, session_id={session_id}")
        finally:
            _mcp_sessions.pop(session_id, None)
            _mcp_session_profiles.pop(session_id, None)

    return EventSourceResponse(event_generator())


@router.post("", dependencies=[Depends(auth_dep)])
@router.post("/", dependencies=[Depends(auth_dep)])
@router.post("/sse", dependencies=[Depends(auth_dep)])
async def mcp_stateless(request: Request) -> Dict[str, Any]:
    """
    Stateless HTTP POST transport for MCP (used by Grok and other simple connectors).
    Handles standard JSON-RPC in a single synchronous response.
    """
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON-RPC payload must be an object")

    if payload.get("jsonrpc") != "2.0":
        raise HTTPException(status_code=400, detail="Invalid JSON-RPC version. Must be '2.0'")

    method = payload.get("method")
    req_id = payload.get("id")

    # Pure notifications omit response delivery
    if req_id is None:
        if method == "notifications/initialized":
            logger.info(f"[MCP Stateless] Client acknowledged successful init.")
        return {}

    profile = (
        request.query_params.get('profile')
        or request.headers.get('x-mcp-profile')
        or os.environ.get("BACKENDOS_MCP_SURFACE_PROFILE", "client_harness").strip()
        or "client_harness"
    )
    response = await handle_mcp_jsonrpc(
        payload,
        request=request,
        profile=profile,
        logger=logger,
    )
    return response or {}

@router.post("/messages", dependencies=[Depends(auth_dep)])
async def mcp_messages(request: Request, session_id: str) -> Dict[str, str]:
    """
    Handle incoming JSON-RPC calls over established SSE transport sessions.
    """
    if session_id not in _mcp_sessions:
        raise HTTPException(status_code=404, detail="MCP session not found or expired")

    queue = _mcp_sessions[session_id]

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON-RPC payload must be an object")

    if payload.get("jsonrpc") != "2.0":
        raise HTTPException(status_code=400, detail="Invalid JSON-RPC version. Must be '2.0'")

    method = payload.get("method")
    req_id = payload.get("id")

    # Pure notifications omit response delivery
    if req_id is None:
        if method == "notifications/initialized":
            logger.info(f"[MCP SSE] Session {session_id} acknowledged successful init.")
        return {"status": "accepted"}

    session_profile = _mcp_session_profiles.get(session_id)

    async def process_task() -> None:
        profile = (
            request.query_params.get('profile')
            or request.headers.get('x-mcp-profile')
            or session_profile
            or os.environ.get("BACKENDOS_MCP_SURFACE_PROFILE", "client_harness").strip()
            or "client_harness"
        )
        response = await handle_mcp_jsonrpc(
            payload,
            request=request,
            profile=profile,
            logger=logger,
        )
        if response is not None:
            await queue.put(response)

    asyncio.create_task(process_task())
    return {"status": "accepted"}
