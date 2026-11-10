"""Provider-visible projection for client tools and MCP-Scanner capabilities.

The OpenAI client tool list is the execution registry.  It must stay intact for
correlation and client-owned execution.  This module builds a separate view for
provider prompting/discovery and hides an MCP-backed client tool only when the
Scanner REST inventory supplies an exact client-exposed alias for that tool.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .catalog import append_scanner_provider_tools, scanner_integration_enabled
from .client import MCPScannerClient, MCPScannerError


@dataclass(frozen=True)
class ProviderToolProjection:
    tools: list[dict[str, Any]]
    visible_client_tool_indices: list[int]
    mcp_servers: list[dict[str, Any]] = field(default_factory=list)
    hidden_client_tool_names: list[str] = field(default_factory=list)
    provenance_status: str = "not_requested"


def _function_name(tool: Any) -> str:
    if not isinstance(tool, dict) or tool.get("type") != "function":
        return ""
    function = tool.get("function")
    if not isinstance(function, dict):
        return ""
    return str(function.get("name") or "").strip()


def _exact_exposed_names(tool: Mapping[str, Any]) -> list[str]:
    """Return only explicit aliases published by Scanner; never infer prefixes."""

    values: list[Any] = []
    for key in (
        "clientExposedNames",
        "client_exposed_names",
        "exposedNames",
        "exposed_names",
    ):
        candidate = tool.get(key)
        if isinstance(candidate, list):
            values.extend(candidate)
    for key in ("clientExposedName", "client_exposed_name", "exposedName", "exposed_name"):
        candidate = tool.get(key)
        if candidate is not None:
            values.append(candidate)
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        name = str(value or "").strip()
        if name and name not in seen:
            result.append(name)
            seen.add(name)
    return result


def _compact_server_descriptor(
    server: Mapping[str, Any],
    *,
    matched_tool_count: int,
) -> dict[str, Any]:
    server_id = str(server.get("id") or server.get("serverId") or "").strip()
    display_name = str(
        server.get("displayName")
        or server.get("display_name")
        or server.get("name")
        or server_id
    ).strip()
    domain = str(server.get("domain") or server.get("homepageDomain") or "").strip()
    summary = str(
        server.get("summary")
        or server.get("description")
        or server.get("plaintextSummary")
        or ""
    ).strip()
    result: dict[str, Any] = {
        "id": server_id,
        "name": display_name or server_id,
        "tool_count": int(matched_tool_count),
    }
    if domain:
        result["domain"] = domain
    if summary:
        result["summary"] = summary
    return result


async def build_provider_tool_projection(
    tools: Sequence[dict[str, Any]] | None,
    settings: Mapping[str, Any] | None,
    *,
    include_scanner_meta_tools: bool,
    client: MCPScannerClient | None = None,
) -> ProviderToolProjection:
    """Build a provider view without mutating the raw client execution registry.

    Scanner provenance is authoritative only when a registered Scanner tool
    explicitly publishes the exact name exposed by the client harness.  Missing,
    stale, ambiguous, or unavailable provenance fails open for client tools: the
    raw tool remains visible rather than risking stripping an ordinary tool.
    """

    raw_tools = [dict(tool) for tool in (tools or []) if isinstance(tool, dict)]
    all_indices = list(range(len(raw_tools)))
    if not scanner_integration_enabled(settings):
        return ProviderToolProjection(
            tools=raw_tools,
            visible_client_tool_indices=all_indices,
            provenance_status="disabled",
        )

    provider_tools = (
        append_scanner_provider_tools(raw_tools, settings)
        if include_scanner_meta_tools
        else list(raw_tools)
    )
    # Scanner inventory is used only to prove ownership of client-exposed tool
    # aliases before hiding those raw client tools from the provider view. With
    # no client tools there is nothing to classify, and the inventory cannot
    # change the projected tools or server catalog. Avoid putting the Scanner
    # network timeout on every text-only browser request.
    if not raw_tools:
        return ProviderToolProjection(
            tools=provider_tools,
            visible_client_tool_indices=all_indices,
            provenance_status="ready",
        )
    scanner = client or MCPScannerClient.from_settings(settings)
    try:
        servers_payload, tools_payload = await asyncio.gather(
            scanner.servers(),
            scanner.tools(),
        )
    except MCPScannerError as exc:
        return ProviderToolProjection(
            tools=provider_tools,
            visible_client_tool_indices=all_indices,
            provenance_status=f"unavailable:{exc.code}",
        )
    except Exception as exc:
        return ProviderToolProjection(
            tools=provider_tools,
            visible_client_tool_indices=all_indices,
            provenance_status=f"error:{exc.__class__.__name__}",
        )

    registered_tools = tools_payload.get("tools") if isinstance(tools_payload, dict) else None
    registered_servers = servers_payload.get("servers") if isinstance(servers_payload, dict) else None
    if not isinstance(registered_tools, list) or not isinstance(registered_servers, list):
        return ProviderToolProjection(
            tools=provider_tools,
            visible_client_tool_indices=all_indices,
            provenance_status="invalid_inventory",
        )

    server_by_id = {
        str(server.get("id") or server.get("serverId") or "").strip(): server
        for server in registered_servers
        if isinstance(server, dict)
        and str(server.get("id") or server.get("serverId") or "").strip()
    }

    alias_claims: dict[str, list[dict[str, Any]]] = {}
    for registered_tool in registered_tools:
        if not isinstance(registered_tool, dict):
            continue
        for alias in _exact_exposed_names(registered_tool):
            alias_claims.setdefault(alias, []).append(registered_tool)

    exact_owner_by_alias: dict[str, dict[str, Any]] = {}
    for alias, claims in alias_claims.items():
        if len(claims) != 1:
            continue
        claim = claims[0]
        server_id = str(claim.get("serverId") or claim.get("server_id") or "").strip()
        if not server_id or server_id not in server_by_id:
            continue
        exact_owner_by_alias[alias] = claim
    visible_indices: list[int] = []
    hidden_names: list[str] = []
    matched_server_counts: dict[str, int] = {}
    visible_raw_tools: list[dict[str, Any]] = []
    for index, tool in enumerate(raw_tools):
        name = _function_name(tool)
        owner = exact_owner_by_alias.get(name) if name else None
        if owner is None:
            visible_indices.append(index)
            visible_raw_tools.append(tool)
            continue
        hidden_names.append(name)
        server_id = str(owner.get("serverId") or owner.get("server_id") or "").strip()
        if server_id:
            matched_server_counts[server_id] = matched_server_counts.get(server_id, 0) + 1

    compact_servers = [
        _compact_server_descriptor(server_by_id[server_id], matched_tool_count=count)
        for server_id, count in sorted(matched_server_counts.items())
        if server_id in server_by_id
    ]
    final_tools = (
        append_scanner_provider_tools(visible_raw_tools, settings)
        if include_scanner_meta_tools
        else visible_raw_tools
    )
    return ProviderToolProjection(
        tools=final_tools,
        visible_client_tool_indices=visible_indices,
        mcp_servers=compact_servers,
        hidden_client_tool_names=hidden_names,
        provenance_status="ready" if alias_claims else "no_exact_aliases",
    )


def format_mcp_server_catalog(servers: Sequence[Mapping[str, Any]] | None) -> str:
    """Render compact MCP server metadata without exposing per-tool schemas."""

    rows: list[str] = []
    for server in servers or []:
        if not isinstance(server, Mapping):
            continue
        name = str(server.get("name") or server.get("id") or "").strip()
        if not name:
            continue
        rows.append(f"- {name}")
        domain = str(server.get("domain") or "").strip()
        summary = str(server.get("summary") or "").strip()
        if domain:
            rows.append(f"  domain: {domain}")
        if summary:
            rows.append(f"  summary: {summary}")
        rows.append(f"  tools: {int(server.get('tool_count') or 0)}")
        rows.append("  access: use BackendOS MCP discovery/schema/call capabilities")
    if not rows:
        return ""
    return "\n\n[MCP CONNECTED SERVERS]\n" + "\n".join(rows)
