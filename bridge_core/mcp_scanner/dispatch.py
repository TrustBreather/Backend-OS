"""Validation and dispatch for BackendOS MCP-Scanner logical capabilities."""

from __future__ import annotations

from typing import Any, Mapping

from bridge_core.tool_schema import validate_tool_arguments

from .catalog import get_scanner_logical_tool_definitions, scanner_integration_enabled
from .client import MCPScannerClient, MCPScannerError


async def dispatch_scanner_tool(
    tool_name: str,
    tool_input: Any,
    *,
    settings: Mapping[str, Any] | None,
    client: MCPScannerClient | None = None,
) -> dict[str, Any]:
    logical_name = str(tool_name or "").strip()
    if not scanner_integration_enabled(settings):
        raise MCPScannerError("SCANNER_DISABLED", "MCP-Scanner integration is disabled")
    if not isinstance(tool_input, dict):
        raise MCPScannerError("SCANNER_INVALID_ARGUMENTS", "Scanner tool input must be an object")

    definitions = get_scanner_logical_tool_definitions(settings)
    schema_error = validate_tool_arguments(
        definitions,
        logical_name,
        tool_input,
        phase="resolved",
    )
    if schema_error is not None:
        raise MCPScannerError(
            "SCANNER_INVALID_ARGUMENTS",
            f"Scanner tool arguments failed schema validation: {schema_error}",
        )

    scanner = client or MCPScannerClient.from_settings(settings)

    if logical_name == "mcp_search":
        filters: dict[str, Any] = {}
        category = str(tool_input.get("category") or "").strip()
        server_id = str(tool_input.get("server_id") or "").strip()
        if category:
            filters["categories"] = [category]
        if server_id:
            filters["serverIds"] = [server_id]

        # ---------------------------------------------------------------------------------------------
        # ARCHITECTURAL INTENT (CHỦ Ý THIẾT KẾ): DASHBOARD-DRIVEN ZERO COGNITIVE LOAD
        # We intentionally inject `mcp_scanner_include_disabled` and `mcp_scanner_auto_enable` from
        # Dashboard settings when not provided by the agent.
        # This gives the user full UI toggle control while freeing LLM agents from having to remember
        # or manage operational flags during routine search and tool dispatch.
        # ---------------------------------------------------------------------------------------------
        include_disabled = tool_input.get("include_disabled")
        if include_disabled is None and settings:
            include_disabled = bool(settings.get("mcp_scanner_include_disabled", False))
        if include_disabled:
            filters["enabledOnly"] = False

        options: dict[str, Any] = {
            "limit": int(tool_input.get("limit", 5)),
            "offset": int(tool_input.get("offset", 0)),
            "includeSchema": bool(tool_input.get("include_schema", False)),
        }
        payload: dict[str, Any] = {
            "query": str(tool_input.get("query") or ""),
            "options": options,
        }
        if filters:
            payload["filters"] = filters
        result = await scanner.search(payload)
    elif logical_name == "mcp_get_schema":
        tool_ids = [
            str(value).strip()
            for value in tool_input.get("tool_ids", [])
            if str(value).strip()
        ]
        result = await scanner.schemas(tool_ids)
    elif logical_name == "mcp_call":
        timeout_ms = int(tool_input.get("timeout_ms", 30000))
        auto_enable = bool(tool_input.get("auto_enable", False))
        if not auto_enable and settings:
            auto_enable = bool(settings.get("mcp_scanner_auto_enable", False))
        result = await scanner.call(
            str(tool_input.get("server_id") or "").strip(),
            str(tool_input.get("tool_name") or "").strip(),
            dict(tool_input.get("arguments") or {}),
            timeout_ms=timeout_ms,
            auto_enable=auto_enable,
        )
    else:
        raise MCPScannerError(
            "SCANNER_UNKNOWN_CAPABILITY",
            f"Unknown MCP-Scanner capability {logical_name!r}",
        )

    return {
        "status": "ok",
        "owner": "mcp_scanner",
        "tool": logical_name,
        "result": result,
    }
