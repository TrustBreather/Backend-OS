"""Stable logical MCP-Scanner capabilities exposed through BackendOS.

MCP-Scanner owns discovery/runtime state. BackendOS only projects three stable
logical capabilities and routes them through the Scanner REST contract.
"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from typing import Any, Mapping, Sequence


SCANNER_OWNER = "mcp_scanner"
SCANNER_LOGICAL_TOOL_NAMES = (
    "mcp_search",
    "mcp_get_schema",
    "mcp_call",
)

# Gemini/DeepSeek use ordinary prompt/native-grammar tool names, so keep the
# Scanner wire names in a reserved BackendOS namespace. ChatGPT does not use
# these names: its stable connector remains get_tools/action and dispatches by
# opaque tool_id instead.
_CANONICAL_SCANNER_PROVIDER_NAME_BY_LOGICAL = {
    "mcp_search": "backendos_mcp_search",
    "mcp_get_schema": "backendos_mcp_get_schema",
    "mcp_call": "backendos_mcp_call",
}

# LOGIC NGHIỆP VỤ:
# Ánh xạ tên wire công cụ từ LLM về tên hàm logic nội bộ của MCP Scanner.
# Hỗ trợ cả tên wire chuẩn (backendos_mcp_*) và bí danh tha thứ (mcp_*) phòng trường hợp
# LLM (Gemini/DeepSeek) gọi trực tiếp bằng tên logic mà nó nhìn thấy trong mô tả hoặc prompt.
SCANNER_PROVIDER_TOOL_NAMES = {
    "backendos_mcp_search": "mcp_search",
    "backendos_mcp_get_schema": "mcp_get_schema",
    "backendos_mcp_call": "mcp_call",
    # Bí danh tha thứ (Forgiving aliases)
    "mcp_search": "mcp_search",
    "mcp_get_schema": "mcp_get_schema",
    "mcp_call": "mcp_call",
}
_SCANNER_PROVIDER_NAME_BY_LOGICAL = dict(_CANONICAL_SCANNER_PROVIDER_NAME_BY_LOGICAL)


def scanner_integration_enabled(settings: Mapping[str, Any] | None) -> bool:
    settings = settings or {}
    return settings.get("mcp_scanner_integration_enabled", True) is not False


def _logical_definitions() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "mcp_search",
                "description": (
                    "Search the independent MCP-Scanner registry for MCP tools. "
                    "Use this to discover tool IDs before requesting schemas or calls."
                ),
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                        "offset": {"type": "integer", "minimum": 0},
                        "category": {"type": "string"},
                        "server_id": {"type": "string"},
                        "include_schema": {"type": "boolean"},
                        "include_disabled": {"type": "boolean"},
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mcp_get_schema",
                "description": (
                    "Fetch input schemas for exact MCP-Scanner tool IDs returned by mcp_search. "
                    "Prefer stable tool IDs instead of display names."
                ),
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "tool_ids": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 50,
                            "items": {"type": "string", "minLength": 1},
                        }
                    },
                    "required": ["tool_ids"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mcp_call",
                "description": (
                    "Execute one MCP tool through MCP-Scanner using its authoritative "
                    "server ID, tool name, and arguments."
                ),
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "server_id": {"type": "string", "minLength": 1},
                        "tool_name": {"type": "string", "minLength": 1},
                        "arguments": {"type": "object", "additionalProperties": True},
                        "auto_enable": {"type": "boolean"},
                        "timeout_ms": {
                            "type": "integer",
                            "minimum": 100,
                            "maximum": 120000,
                        },
                    },
                    "required": ["server_id", "tool_name", "arguments"],
                },
            },
        },
    ]


def get_scanner_logical_tool_definitions(
    settings: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if not scanner_integration_enabled(settings):
        return []
    return deepcopy(_logical_definitions())


def get_scanner_provider_tool_definitions(
    settings: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    definitions = get_scanner_logical_tool_definitions(settings)
    for definition in definitions:
        function = definition["function"]
        logical_name = function["name"]
        function["name"] = _SCANNER_PROVIDER_NAME_BY_LOGICAL[logical_name]
        function["description"] = (
            f"[BackendOS MCP-Scanner logical capability: {logical_name}] "
            + function["description"]
        )
    return definitions


def append_scanner_provider_tools(
    tools: Sequence[dict[str, Any]] | None,
    settings: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Append Scanner tools without replacing or mutating client-owned tools."""

    result = list(tools or [])
    if not scanner_integration_enabled(settings):
        return result
    existing_names = {
        str(tool.get("function", {}).get("name") or "").strip()
        for tool in result
        if isinstance(tool, dict) and isinstance(tool.get("function"), dict)
    }
    for definition in get_scanner_provider_tool_definitions(settings):
        name = str(definition["function"]["name"])
        if name in existing_names:
            # Fail closed on the Scanner capability only. Never replace a
            # client-owned function that already owns the same wire name.
            continue
        result.append(definition)
        existing_names.add(name)
    return result


def scanner_logical_tool_from_provider_name(tool_name: str) -> str | None:
    return SCANNER_PROVIDER_TOOL_NAMES.get(str(tool_name or "").strip())


def _scanner_tool_id(context: str, logical_name: str) -> str:
    seed = f"{context}\0{SCANNER_OWNER}\0{logical_name}"
    return f"tool_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:24]}"


def scanner_tool_descriptors(
    context: str,
    settings: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    descriptors: list[dict[str, Any]] = []
    for definition in get_scanner_logical_tool_definitions(settings):
        function = definition["function"]
        logical_name = str(function["name"])
        descriptors.append(
            {
                "tool_id": _scanner_tool_id(context, logical_name),
                "owner": SCANNER_OWNER,
                "name": logical_name,
                "description": str(function.get("description") or ""),
                "input_schema": deepcopy(function.get("parameters") or {}),
            }
        )
    return descriptors


def scanner_tool_from_id(
    context: str,
    tool_id: str,
    settings: Mapping[str, Any] | None,
) -> str | None:
    if not scanner_integration_enabled(settings):
        return None
    candidate = str(tool_id or "").strip()
    if not candidate:
        return None
    for logical_name in SCANNER_LOGICAL_TOOL_NAMES:
        if _scanner_tool_id(context, logical_name) == candidate:
            return logical_name
    return None
