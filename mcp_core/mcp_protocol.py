"""Transport-neutral MCP JSON-RPC handling for BackendOS.

HTTP/SSE and stdio transports must share this module so transport selection
cannot fork tool discovery or execution semantics.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import json
import os
import time
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from bridge_core.mcp_openai_adapter import openai_function_to_mcp_tool
from bridge_core.behavior import get_delegation_broker
from bridge_core.mcp_scanner import (
    dispatch_scanner_tool,
    scanner_tool_descriptors,
    scanner_tool_from_id,
)
from bridge_core.settings_manager import get_bridge_settings
from bridge_core.tool_schema import validate_tool_arguments
from jobs import artifacts_dir
from jobs.manager import append_stream_log
from mcp_core.mcp_executor import execute_mcp_tool
from mcp_core.mcp_schema import (
    get_client_harness_mcp_tools_list,
    get_hub_mcp_tools_list,
    get_mcp_tools_list,
)
from mcp_core.mcp_shared import _read_resource


MCP_PROTOCOL_VERSION = "2024-11-05"
MCP_SERVER_INFO = {"name": "backend-os-mcp-kernel", "version": "1.0.0"}
CLIENT_HARNESS_MCP_PROFILE = "client_harness"
DEFAULT_DEFERRED_CLIENT_TOOL_TIMEOUT_SECONDS = 300.0
DEFERRED_CLIENT_TOOL_POLL_SECONDS = 0.05


def _request_root_session_id(request: Any) -> str:
    headers = getattr(request, "headers", {}) or {}
    root_id = str(headers.get("x-root-session-id") or "").strip()
    if root_id:
        return root_id
    query_params = getattr(request, "query_params", {}) or {}
    return str(query_params.get("root_session_id") or "").strip()


def _resolve_client_tool_registry(request: Any):
    """Resolve one request-scoped client registry without cross-root guessing."""
    broker = get_delegation_broker()
    broker.refresh_from_disk()
    explicit_root = _request_root_session_id(request)
    if explicit_root:
        return broker.get_client_tool_registry_for_root(explicit_root)

    registries = broker.list_active_client_tool_registries()
    if not registries:
        return None

    # Prefer registries whose exact job is still assigned to the physical tab.
    # This excludes superseded/stale request snapshots without inventing a
    # global "current tools" registry.
    current = []
    live = []
    try:
        from swarm_engine import WORKER_STALE_TTL_SECONDS, swarm_engine as engine

        with engine.lock:
            for registry in registries:
                tab = engine.tabs.get(int(registry.provider_worker_id))
                if (
                    tab is None
                    or time.time() - float(getattr(tab, "last_seen", 0.0) or 0.0)
                    >= WORKER_STALE_TTL_SECONDS
                ):
                    # A persisted registry can outlive its Electron worker
                    # after a crash/heartbeat loss. Do not let that dead
                    # snapshot make a live request ambiguous.
                    continue
                live.append(registry)
                payload = getattr(tab, "current_task_payload", None) if tab else None
                if isinstance(payload, dict) and payload.get("task_id") == registry.job_id:
                    current.append(registry)
    except Exception:
        current = []
        live = []

    candidates = current or live or registries
    return candidates[0] if len(candidates) == 1 else None


def _project_client_registry_tools(registry: Any) -> List[Dict[str, Any]]:
    if registry is None:
        return []
    by_client_name = {}
    for tool in registry.tools:
        try:
            fn = tool.get("function") if isinstance(tool, dict) else None
            client_name = str(fn.get("name") or "").strip() if isinstance(fn, dict) else ""
            if client_name:
                by_client_name[client_name] = tool
        except Exception:
            continue

    projected: List[Dict[str, Any]] = []
    for mcp_name, client_name in registry.mcp_name_to_client_name.items():
        source = by_client_name.get(client_name)
        if source is None:
            continue
        try:
            mcp_tool = openai_function_to_mcp_tool(source)
        except ValueError:
            continue
        mcp_tool["name"] = mcp_name
        projected.append(mcp_tool)
    return projected


def _is_hub_surface(
    profile: Optional[str],
    *,
    settings: Optional[Dict[str, Any]] = None,
    route_mode: Optional[str] = None,
) -> bool:
    normalized = str(profile or "").strip().lower()
    if normalized in {"hub", "backendos_hub"}:
        return True
    if normalized in {"legacy", "console", "standard"}:
        return False
    try:
        if settings is None:
            from bridge_core.settings_manager import get_bridge_settings

            settings = get_bridge_settings()
        if route_mode is None:
            from bridge_core.hosts import get_route_mode_for_settings

            route_mode = get_route_mode_for_settings(settings)
        return route_mode == "electron" and bool(settings.get("chatgpt_hub_enabled", False))
    except Exception:
        return False


def _is_client_harness_surface(profile: Optional[str]) -> bool:
    return str(profile or "").strip().lower() == CLIENT_HARNESS_MCP_PROFILE


def resolve_mcp_tools(
    profile: Optional[str] = None,
    *,
    settings: Optional[Dict[str, Any]] = None,
    route_mode: Optional[str] = None,
    request: Any = None,
) -> List[Dict[str, Any]]:
    """Resolve the canonical BackendOS MCP surface for the current policy."""
    if _is_client_harness_surface(profile):
        # This surface is intentionally stable across requests. ChatGPT stores
        # an approved action snapshot for a custom MCP connector, so exposing
        # request-specific function names here would make subsequent requests
        # depend on stale connector discovery state.
        return list(get_client_harness_mcp_tools_list())

    if request is not None:
        registry = _resolve_client_tool_registry(request)
        if registry is not None:
            # A request-scoped OpenAI client registry means the outer client
            # owns this tool loop.  ChatGPT must see exactly that capability
            # surface (modulo collision-safe MCP aliases), not BackendOS Hub
            # orchestration tools such as launch_as_worker/close_worker.
            # Otherwise ChatGPT can select an internal Hub capability instead
            # of returning an OpenAI tool_call to the client harness.
            return _project_client_registry_tools(registry)

    if not _is_hub_surface(profile, settings=settings, route_mode=route_mode):
        return get_mcp_tools_list()

    # No client-owned request is active: preserve the standalone Hub surface.
    return list(get_hub_mcp_tools_list())


def list_mcp_resources() -> List[Dict[str, Any]]:
    resources: List[Dict[str, Any]] = []
    try:
        artifact_dir = artifacts_dir("mcp_default_session")
        if artifact_dir.exists():
            for item in artifact_dir.iterdir():
                if item.is_file():
                    resources.append(
                        {
                            "uri": f"file://{item.absolute()}",
                            "name": item.name,
                            "mimeType": "application/octet-stream",
                        }
                    )
    except Exception:
        pass
    return resources


def default_mcp_request() -> Any:
    """Create the minimal request shape required by the canonical executor."""
    return SimpleNamespace(headers={})


def _client_registry_context(registry: Any) -> str:
    """Return an opaque, stable identifier for one active request registry."""
    seed = "\0".join(
        [
            str(registry.registry_id),
            str(registry.root_session_id),
            str(registry.job_id),
            str(registry.provider_worker_id),
        ]
    )
    return f"ctx_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:32]}"


def _client_tool_id(context: str, index: int, client_name: str) -> str:
    seed = f"{context}\0{index}\0{client_name}"
    return f"tool_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:24]}"


def _client_registry_tool_descriptors(registry: Any) -> List[Dict[str, Any]]:
    context = _client_registry_context(registry)
    descriptors: List[Dict[str, Any]] = []
    visible_indices = getattr(registry, "visible_tool_indices", None)
    if visible_indices is None:
        indexed_tools = enumerate(registry.tools)
    else:
        indexed_tools = (
            (index, registry.tools[index])
            for index in visible_indices
            if isinstance(index, int) and 0 <= index < len(registry.tools)
        )
    for index, tool in indexed_tools:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        client_name = str(function.get("name") or "").strip()
        if not client_name:
            continue
        input_schema = function.get("parameters")
        if not isinstance(input_schema, dict):
            input_schema = {"type": "object", "properties": {}}
        descriptors.append(
            {
                "tool_id": _client_tool_id(context, index, client_name),
                "owner": "client",
                "name": client_name,
                "description": str(function.get("description") or ""),
                "input_schema": input_schema,
            }
        )
    return descriptors


def _client_registry_payload(registry: Any) -> Dict[str, Any]:
    context = _client_registry_context(registry)
    settings = get_bridge_settings()
    return {
        "status": "ok",
        "context": context,
        "mcp_servers": list(getattr(registry, "mcp_server_catalog", None) or []),
        "tools": [
            *_client_registry_tool_descriptors(registry),
            *scanner_tool_descriptors(context, settings),
        ],
    }


def _resolve_client_tool_registry_context(context: str):
    context = str(context or "").strip()
    if not context:
        return None
    broker = get_delegation_broker()
    broker.refresh_from_disk()
    for registry in broker.list_active_client_tool_registries():
        if _client_registry_context(registry) == context:
            return registry
    return None


def _client_tool_from_id(registry: Any, tool_id: str):
    tool_id = str(tool_id or "").strip()
    if not tool_id:
        return None, None
    context = _client_registry_context(registry)
    for index, tool in enumerate(registry.tools):
        if not isinstance(tool, dict) or tool.get("type") != "function":
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        client_name = str(function.get("name") or "").strip()
        if not client_name:
            continue
        if _client_tool_id(context, index, client_name) == tool_id:
            return client_name, tool
    return None, None


def _client_harness_result_delivery_mode(registry: Any) -> str:
    """Resolve the opt-in deferred lane without coupling it to Hub behavior."""

    try:
        from bridge_core.hosts import get_route_mode_for_settings
        from bridge_core.settings_manager import get_bridge_settings

        settings = get_bridge_settings()
        route_mode = get_route_mode_for_settings(settings)
        provider = str(getattr(registry, "provider", "") or "").strip().lower()
        if route_mode != "electron" or not provider.startswith("chatgpt"):
            return "browser_continuation"
        mode = str(
            settings.get("chatgpt_client_tool_result_mode") or "browser_continuation"
        ).strip().lower()
        if mode == "mcp_deferred_result":
            return mode
    except Exception:
        pass
    return "browser_continuation"


def _deferred_client_tool_timeout_seconds() -> float:
    raw = os.environ.get("BACKENDOS_MCP_DEFERRED_TOOL_TIMEOUT_SECONDS", "")
    try:
        value = float(raw) if raw.strip() else DEFAULT_DEFERRED_CLIENT_TOOL_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        value = DEFAULT_DEFERRED_CLIENT_TOOL_TIMEOUT_SECONDS
    return max(1.0, min(value, 1800.0))


def _mcp_text_result(output: Any, *, is_error: bool = False, error: str = "") -> Dict[str, Any]:
    if isinstance(output, str):
        text = output
    else:
        try:
            text = json.dumps(output, ensure_ascii=False)
        except Exception:
            text = str(output)
    if not text and error:
        text = error
    return {
        "content": [{"type": "text", "text": text}],
        "isError": bool(is_error),
    }


async def _await_deferred_client_tool_result(call_id: str) -> Dict[str, Any]:
    """Wait for the client-owned role=tool result persisted by the API process."""

    broker = get_delegation_broker()
    deadline = asyncio.get_running_loop().time() + _deferred_client_tool_timeout_seconds()
    try:
        while True:
            record = broker.get_direct_tool_call(call_id)
            if record is None:
                return _mcp_text_result(
                    "Deferred client tool correlation disappeared before completion.",
                    is_error=True,
                )
            if record.status == "completed":
                return _mcp_text_result(
                    record.result_output,
                    is_error=record.result_is_error,
                    error=record.result_error,
                )
            if record.status in {"cancelled", "timed_out"}:
                reason = record.result_error or (
                    "Deferred client tool result timed out."
                    if record.status == "timed_out"
                    else "Deferred client tool result was cancelled."
                )
                return _mcp_text_result(reason, is_error=True)
            if asyncio.get_running_loop().time() >= deadline:
                broker.cancel_direct_tool_call(
                    call_id,
                    reason="Deferred client tool result timed out before role=tool continuation arrived.",
                    timed_out=True,
                )
                return _mcp_text_result(
                    "Deferred client tool result timed out before role=tool continuation arrived.",
                    is_error=True,
                )
            await asyncio.sleep(DEFERRED_CLIENT_TOOL_POLL_SECONDS)
    except asyncio.CancelledError:
        broker.cancel_direct_tool_call(
            call_id,
            reason="Deferred MCP tool request was cancelled before the client result arrived.",
        )
        raise


def _relay_client_tool_request(
    client_name: str,
    tool_args: Any,
    request: Any,
    *,
    registry: Any = None,
    result_delivery_mode: str = "browser_continuation",
):
    registry = registry or _resolve_client_tool_registry(request)
    if registry is None:
        raise ValueError("No unambiguous active client tool registry is available")

    client_name = str(client_name or "").strip()
    if not client_name:
        raise ValueError("Client tool name is required")
    if not isinstance(tool_args, dict):
        raise ValueError("Client tool arguments must be an object")

    allowed_names = set(registry.mcp_name_to_client_name.values())
    if client_name not in allowed_names:
        raise ValueError(f"Client tool {client_name!r} is not available in the active request")

    broker = get_delegation_broker()
    call_id = f"call_{uuid.uuid4().hex[:12]}"
    broker.register_direct_tool_call(
        call_id=call_id,
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider=registry.provider,
        root_session_id=registry.root_session_id,
        tool_registry_id=registry.registry_id,
        tool_name=client_name,
        arguments=tool_args,
        result_delivery_mode=result_delivery_mode,
    )
    appended = append_stream_log(
        registry.job_id,
        {
            "kind": "tool_call",
            "text": "",
            "call_id": call_id,
            "name": client_name,
            "arguments": tool_args,
            "wire_type": "function",
            "provider": registry.provider,
            "root_session_id": registry.root_session_id,
            "tool_registry_id": registry.registry_id,
            "result_delivery_mode": result_delivery_mode,
        },
    )
    if not appended:
        broker.cancel_direct_tool_call(call_id)
        raise ValueError("Client tool request arrived after the provider stream became terminal")

    result = {
        "content": [{
            "type": "text",
            "text": json.dumps(
                {
                    "status": "client_execution_requested",
                    "execution_state": "dispatched",
                    "execution_complete": False,
                    "result_pending": True,
                    "call_id": call_id,
                    "tool": client_name,
                    "result_delivery": result_delivery_mode,
                },
                ensure_ascii=False,
            ),
        }],
        "isError": False,
    }
    return result, call_id


def _client_tool_call_result(tool_name: str, tool_args: Any, request: Any):
    """Relay one request-scoped MCP capability back to the OpenAI client owner."""
    registry = _resolve_client_tool_registry(request)
    if registry is None:
        return None
    client_name = registry.mcp_name_to_client_name.get(str(tool_name or "").strip())
    if not client_name:
        return None
    result, _call_id = _relay_client_tool_request(
        client_name,
        tool_args,
        request,
        result_delivery_mode="browser_continuation",
    )
    return result


async def _client_harness_broker_call_result(tool_name: str, tool_args: Any, request: Any):
    tool_name = str(tool_name or "").strip()
    if tool_name == "get_tools":
        registry = _resolve_client_tool_registry(request)
        if registry is None:
            # A connector may discover tools outside an OpenAI client request.
            # An empty/retired registry is a valid inactive state, not a tool
            # execution failure. Keep ambiguous active requests fail-closed:
            # never guess which client's tools or context to expose.
            broker = get_delegation_broker()
            broker.refresh_from_disk()
            if (
                not _request_root_session_id(request)
                and broker.list_active_client_tool_registries()
            ):
                raise ValueError("No unambiguous active client tool registry is available")
            payload = {
                "status": "no_active_client_request",
                "context": None,
                "mcp_servers": [],
                "tools": [],
            }
        else:
            payload = _client_registry_payload(registry)
        return {
            "content": [{
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False),
            }],
            "isError": False,
        }
    if tool_name == "action":
        if not isinstance(tool_args, dict):
            raise ValueError("action arguments must be an object")
        action_context = str(tool_args.get("context") or "").strip()
        registry = _resolve_client_tool_registry_context(action_context)
        if registry is None:
            raise ValueError("action context is stale, unknown, or no longer active")
        client_name, _source_tool = _client_tool_from_id(registry, tool_args.get("tool_id"))
        client_input = tool_args.get("input")
        if not isinstance(client_input, dict):
            raise ValueError("action input must be an object")
        if not client_name:
            scanner_name = scanner_tool_from_id(
                action_context,
                tool_args.get("tool_id"),
                get_bridge_settings(),
            )
            if not scanner_name:
                raise ValueError("action tool_id is not available in the supplied context")
            scanner_result = await dispatch_scanner_tool(
                scanner_name,
                client_input,
                settings=get_bridge_settings(),
            )
            return _mcp_text_result(scanner_result)
        schema_error = validate_tool_arguments(
            registry.tools,
            client_name,
            client_input,
            phase="resolved",
        )
        if schema_error is not None:
            raise ValueError(f"Client tool arguments failed schema validation: {schema_error}")
        result_delivery_mode = _client_harness_result_delivery_mode(registry)
        result, call_id = _relay_client_tool_request(
            client_name,
            client_input,
            request,
            registry=registry,
            result_delivery_mode=result_delivery_mode,
        )
        if result_delivery_mode == "mcp_deferred_result":
            return await _await_deferred_client_tool_result(call_id)
        return result
    return None


async def handle_mcp_jsonrpc(
    payload: Dict[str, Any],
    *,
    request: Any = None,
    profile: Optional[str] = None,
    logger: Optional[logging.Logger] = None,
) -> Optional[Dict[str, Any]]:
    """Handle one validated MCP JSON-RPC object.

    Notifications intentionally return ``None`` so each transport can apply
    its own acknowledgement semantics without inventing a JSON-RPC response.
    """
    method = payload.get("method")
    request_id = payload.get("id")
    if request_id is None:
        return None

    response: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
    request = request or default_mcp_request()

    try:
        if method == "initialize":
            response["result"] = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": dict(MCP_SERVER_INFO),
            }
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {"tools": resolve_mcp_tools(profile, request=request)}
        elif method == "resources/list":
            response["result"] = {"resources": list_mcp_resources()}
        elif method == "resources/read":
            params = payload.get("params") or {}
            response["result"] = {"contents": _read_resource(params.get("uri"))}
        elif method == "prompts/list":
            response["result"] = {"prompts": []}
        elif method == "tools/call":
            params = payload.get("params") or {}
            tool_name = params.get("name", "")
            tool_args = params.get("arguments", {})
            if _is_client_harness_surface(profile):
                broker_result = await _client_harness_broker_call_result(tool_name, tool_args, request)
                if broker_result is None:
                    raise ValueError(
                        f"Tool {tool_name!r} is not available in the client_harness MCP profile"
                    )
                response["result"] = broker_result
            else:
                client_result = _client_tool_call_result(tool_name, tool_args, request)
                if client_result is not None:
                    response["result"] = client_result
                else:
                    content_blocks, is_error = await execute_mcp_tool(tool_name, tool_args, request)
                    response["result"] = {"content": content_blocks, "isError": is_error}
        else:
            response["error"] = {
                "code": -32601,
                "message": f"Method not found: {method}",
            }
    except Exception as err:
        if logger is not None:
            logger.error("MCP JSON-RPC execution error: %s", err, exc_info=True)
        if method == "tools/call":
            response["result"] = {
                "content": [{"type": "text", "text": f"Error executing tool: {err}"}],
                "isError": True,
            }
        else:
            response["error"] = {
                "code": -32500,
                "message": f"Internal execution error: {err}",
            }
    return response
