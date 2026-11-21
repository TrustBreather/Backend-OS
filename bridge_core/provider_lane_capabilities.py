from __future__ import annotations

from dataclasses import dataclass


TOOL_GUIDANCE_TEXTUAL = "textual"
TOOL_GUIDANCE_MCP_DISCOVERY = "mcp_discovery"

MODEL_CONTROL_PROVIDER_SETTING = "provider_setting"
MODEL_CONTROL_BROWSER_OPTIONAL = "browser_optional"


@dataclass(frozen=True)
class ProviderLaneCapabilities:
    """Behavioral capabilities derived from the physical host lane and provider.

    This module intentionally describes the current contract rather than trying
    to normalize similar-looking conditions. Some existing semantics differ on
    purpose: for example, the Electron connector prompt is exact-ChatGPT-only,
    while the client-tool MCP registry accepts the broader ``chatgpt*`` family.
    """

    route_mode: str
    provider: str
    tool_guidance_mode: str
    client_tool_registry: bool
    direct_client_tool_continuation: bool
    deferred_provider_job_attach: bool
    model_control_mode: str


def resolve_provider_lane_capabilities(
    *,
    route_mode: object,
    provider: object = None,
    settings: object = None,
    gemini_mcp_enabled: object = None,
) -> ProviderLaneCapabilities:
    """Return the existing lane/provider behavior as an explicit capability set."""

    normalized_route = str(route_mode or "extension").strip().lower() or "extension"
    normalized_provider = str(provider or "").strip().lower()
    is_electron = normalized_route == "electron"
    is_exact_chatgpt = normalized_provider == "chatgpt"
    is_chatgpt_family = normalized_provider.startswith("chatgpt")
    is_gemini = normalized_provider == "gemini"

    if gemini_mcp_enabled is None:
        if settings is not None and isinstance(settings, dict):
            from bridge_core.settings_manager import is_gemini_mcp_enabled
            is_gemini_mcp = is_gemini and is_gemini_mcp_enabled(settings)
        else:
            is_gemini_mcp = False
    else:
        is_gemini_mcp = is_gemini and bool(gemini_mcp_enabled)

    return ProviderLaneCapabilities(
        route_mode=normalized_route,
        provider=normalized_provider,
        tool_guidance_mode=(
            TOOL_GUIDANCE_MCP_DISCOVERY
            if is_electron and (is_exact_chatgpt or is_gemini_mcp)
            else TOOL_GUIDANCE_TEXTUAL
        ),
        client_tool_registry=is_electron and (is_chatgpt_family or is_gemini_mcp),
        direct_client_tool_continuation=is_electron,
        deferred_provider_job_attach=is_electron,
        model_control_mode=(
            MODEL_CONTROL_BROWSER_OPTIONAL
            if is_exact_chatgpt
            else MODEL_CONTROL_PROVIDER_SETTING
        ),
    )
