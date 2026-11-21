from bridge_core.provider_lane_capabilities import (
    MODEL_CONTROL_BROWSER_OPTIONAL,
    MODEL_CONTROL_PROVIDER_SETTING,
    TOOL_GUIDANCE_MCP_DISCOVERY,
    TOOL_GUIDANCE_TEXTUAL,
    resolve_provider_lane_capabilities,
)


def test_extension_chatgpt_keeps_textual_guidance_and_no_client_tool_registry():
    caps = resolve_provider_lane_capabilities(route_mode="extension", provider="chatgpt")

    assert caps.tool_guidance_mode == TOOL_GUIDANCE_TEXTUAL
    assert caps.client_tool_registry is False
    assert caps.direct_client_tool_continuation is False
    assert caps.deferred_provider_job_attach is False
    assert caps.model_control_mode == MODEL_CONTROL_BROWSER_OPTIONAL


def test_electron_chatgpt_uses_connector_discovery_and_electron_continuation():
    caps = resolve_provider_lane_capabilities(route_mode="electron", provider="chatgpt")

    assert caps.tool_guidance_mode == TOOL_GUIDANCE_MCP_DISCOVERY
    assert caps.client_tool_registry is True
    assert caps.direct_client_tool_continuation is True
    assert caps.deferred_provider_job_attach is True
    assert caps.model_control_mode == MODEL_CONTROL_BROWSER_OPTIONAL


def test_electron_non_chatgpt_providers_keep_textual_guidance_and_host_continuation():
    for provider in ("gemini", "deepseek"):
        caps = resolve_provider_lane_capabilities(route_mode="electron", provider=provider)

        assert caps.tool_guidance_mode == TOOL_GUIDANCE_TEXTUAL
        assert caps.client_tool_registry is False
        assert caps.direct_client_tool_continuation is True
        assert caps.deferred_provider_job_attach is True
        assert caps.model_control_mode == MODEL_CONTROL_PROVIDER_SETTING


def test_chatgpt_family_registry_gate_remains_broader_than_exact_connector_prompt():
    caps = resolve_provider_lane_capabilities(
        route_mode="electron",
        provider="chatgpt-enterprise",
    )

    assert caps.client_tool_registry is True
    assert caps.tool_guidance_mode == TOOL_GUIDANCE_TEXTUAL
    assert caps.model_control_mode == MODEL_CONTROL_PROVIDER_SETTING


def test_unknown_provider_still_preserves_electron_host_lifecycle_capabilities():
    caps = resolve_provider_lane_capabilities(route_mode="electron", provider=None)

    assert caps.tool_guidance_mode == TOOL_GUIDANCE_TEXTUAL
    assert caps.client_tool_registry is False
    assert caps.direct_client_tool_continuation is True
    assert caps.deferred_provider_job_attach is True
    assert caps.model_control_mode == MODEL_CONTROL_PROVIDER_SETTING


def test_electron_gemini_mcp_uses_connector_discovery_and_registry_when_enabled():
    caps = resolve_provider_lane_capabilities(
        route_mode="electron",
        provider="gemini",
        gemini_mcp_enabled=True,
    )

    assert caps.tool_guidance_mode == TOOL_GUIDANCE_MCP_DISCOVERY
    assert caps.client_tool_registry is True
    assert caps.direct_client_tool_continuation is True
    assert caps.deferred_provider_job_attach is True
    assert caps.model_control_mode == MODEL_CONTROL_PROVIDER_SETTING


def test_electron_gemini_mcp_honors_explicit_false_setting():
    caps = resolve_provider_lane_capabilities(
        route_mode="electron",
        provider="gemini",
        settings={"gemini_mcp_enabled": False},
    )

    assert caps.tool_guidance_mode == TOOL_GUIDANCE_TEXTUAL
    assert caps.client_tool_registry is False
    assert caps.direct_client_tool_continuation is True
    assert caps.deferred_provider_job_attach is True


def test_extension_gemini_keeps_textual_guidance_even_if_mcp_flag_set():
    caps = resolve_provider_lane_capabilities(
        route_mode="extension",
        provider="gemini",
        gemini_mcp_enabled=True,
    )

    assert caps.tool_guidance_mode == TOOL_GUIDANCE_TEXTUAL
    assert caps.client_tool_registry is False
