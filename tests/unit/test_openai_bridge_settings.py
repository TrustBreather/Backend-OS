import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse

import openai_bridge
import swarm_engine as swarm_engine_module
from swarm_engine import SwarmEngine, SwarmTab
from bridge_core import settings_manager


def _request_with_ingress_manager(manager):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(mcp_ingress_manager=manager),
        ),
    )


@pytest.mark.asyncio
async def test_chatgpt_ngrok_request_ensures_ingress_after_resolved_route(monkeypatch):
    calls = []

    class Manager:
        def ensure_ngrok_running(self):
            calls.append("ensure")
            return {"ready": True, "background_started": True}

    monkeypatch.setattr(
        "bridge_core.profile_routing.registered_tab_route",
        lambda tab_id: {"tab_id": tab_id, "provider": "chatgpt"},
    )
    monkeypatch.setattr(
        "mcp_oauth.configured_chatgpt_mcp_tunnel_provider",
        lambda: "ngrok",
    )

    await openai_bridge._ensure_chatgpt_ngrok_ingress_for_request(
        SimpleNamespace(target_tab_id=77),
        _request_with_ingress_manager(Manager()),
    )

    assert calls == ["ensure"]


@pytest.mark.asyncio
async def test_chatgpt_openai_tunnel_request_never_starts_ngrok(monkeypatch):
    class Manager:
        def ensure_ngrok_running(self):
            raise AssertionError("openai_tunnel request must not touch ngrok")

    monkeypatch.setattr(
        "bridge_core.profile_routing.registered_tab_route",
        lambda tab_id: {"tab_id": tab_id, "provider": "chatgpt"},
    )
    monkeypatch.setattr(
        "mcp_oauth.configured_chatgpt_mcp_tunnel_provider",
        lambda: "openai_tunnel",
    )

    await openai_bridge._ensure_chatgpt_ngrok_ingress_for_request(
        SimpleNamespace(target_tab_id=77),
        _request_with_ingress_manager(Manager()),
    )


@pytest.mark.asyncio
async def test_non_chatgpt_request_never_starts_ngrok(monkeypatch):
    class Manager:
        def ensure_ngrok_running(self):
            raise AssertionError("non-ChatGPT request must not touch ngrok")

    monkeypatch.setattr(
        "bridge_core.profile_routing.registered_tab_route",
        lambda tab_id: {"tab_id": tab_id, "provider": "gemini"},
    )
    monkeypatch.setattr(
        "mcp_oauth.configured_chatgpt_mcp_tunnel_provider",
        lambda: "ngrok",
    )

    await openai_bridge._ensure_chatgpt_ngrok_ingress_for_request(
        SimpleNamespace(target_tab_id=88),
        _request_with_ingress_manager(Manager()),
    )


@pytest.mark.asyncio
async def test_chatgpt_ngrok_startup_failure_does_not_abort_chat_helper(monkeypatch):
    class Manager:
        def ensure_ngrok_running(self):
            raise RuntimeError("ngrok process failed")

    monkeypatch.setattr(
        "bridge_core.profile_routing.registered_tab_route",
        lambda tab_id: {"tab_id": tab_id, "provider": "chatgpt"},
    )
    monkeypatch.setattr(
        "mcp_oauth.configured_chatgpt_mcp_tunnel_provider",
        lambda: "ngrok",
    )

    await openai_bridge._ensure_chatgpt_ngrok_ingress_for_request(
        SimpleNamespace(target_tab_id=77),
        _request_with_ingress_manager(Manager()),
    )


@pytest.mark.asyncio
async def test_chat_completions_checks_ngrok_after_prompt_route_resolution_before_enqueue(monkeypatch):
    from bridge_core import pipeline

    events = []

    class Context(SimpleNamespace):
        def should_proxy_to_provider(self):
            return False

    ctx = Context(
        target_tab_id=None,
        final_prompt="hello",
        image_payloads=[],
        messages=[],
        tools=[],
        request_id="req-ngrok-order",
    )

    class Gateway:
        @staticmethod
        async def authenticate_and_parse(request):
            events.append("gateway")
            return ctx

    class Plugins:
        @staticmethod
        def resolve_tools(value):
            events.append("plugins")
            return value

    class Normalizer:
        @staticmethod
        def format_chat_history(value):
            events.append("normalize")
            return value

    class Prompt:
        @staticmethod
        async def build_final_payload(value, client):
            value.target_tab_id = 77
            events.append("prompt_resolved")
            return value

    class Dispatcher:
        @staticmethod
        async def enqueue_job(value, client):
            assert value.target_tab_id == 77
            events.append("enqueue")
            return value

    class Stream:
        @staticmethod
        async def generate_sse(value):
            events.append("stream")
            return "stream-ok"

    async def fake_ensure(value, request):
        assert value.target_tab_id == 77
        events.append("ngrok_check")

    async def fake_client(base_url):
        assert base_url == "http://unit"
        return object()

    monkeypatch.setattr(pipeline, "GatewayPipeline", Gateway)
    monkeypatch.setattr(pipeline, "PluginRegistry", Plugins)
    monkeypatch.setattr(pipeline, "MessageNormalizer", Normalizer)
    monkeypatch.setattr(pipeline, "PromptBuilder", Prompt)
    monkeypatch.setattr(pipeline, "KernelDispatcher", Dispatcher)
    monkeypatch.setattr(pipeline, "StreamOrchestrator", Stream)
    monkeypatch.setattr(openai_bridge, "_ensure_chatgpt_ngrok_ingress_for_request", fake_ensure)
    monkeypatch.setattr(openai_bridge, "get_base_url", lambda port: "http://unit")
    monkeypatch.setattr(openai_bridge, "get_bridge_http_client", fake_client)

    result = await openai_bridge.chat_completions(
        SimpleNamespace(headers={}, url=SimpleNamespace(port=3210)),
    )

    assert result == "stream-ok"
    assert events == [
        "gateway",
        "plugins",
        "normalize",
        "prompt_resolved",
        "ngrok_check",
        "enqueue",
        "stream",
    ]


def test_bridge_settings_default_includes_backend_prompt_fields(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    settings = settings_manager.get_bridge_settings()

    assert settings["inject_line_numbers"] is False
    assert settings["image_analysis_policy_enabled"] is True
    assert settings["auto_provision_on_missing"] is True
    assert settings["backend_system_prompt_enabled"] is False
    assert settings["backend_system_prompt_second_turn_enabled"] is False
    assert settings["backend_system_prompt_explain_merge_enabled"] is True
    assert settings["backend_system_prompt"] == ""
    assert settings["gemini_initial_chat_draft_enabled"] is True
    assert settings["override_client_instructions"] is False
    assert settings["client_override_prompt"] == ""
    assert settings["provider_prompt_overrides"] == {
        provider: {
            "enabled": False,
            "backend_system_prompt": "",
            "client_override_prompt": "",
        }
        for provider in settings_manager.PROMPT_OVERRIDE_PROVIDERS
    }
    assert settings["preferred_provider"] == "deepseek"
    assert settings["native_hub_agent_enabled"] is False
    assert settings["block_client_delegation_when_hub_disabled"] is True
    assert settings["native_sub_agent_enabled"] is False
    assert settings["native_context_compaction_enabled"] is True
    assert settings["context_compaction_turn_threshold"] == 50
    assert settings["qa_daemon_enabled"] is False
    assert settings["qa_worker_reuse_enabled"] is True
    assert settings["use_native_grammar_protocol"] is True
    assert settings["use_native_grammar_batch_mode"] is False
    assert settings["native_grammar_syntax_version"] == "unicode_frame_v1"
    assert settings["tool_result_grammar_reminder_enabled"] is True
    assert settings["tool_result_grammar_reminder_prompt"] == (
        settings_manager.DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER
    )
    assert settings["use_output_compression"] is True
    assert settings["aecon_compress_result"] is True
    assert settings["aecon_compress_error"] is True
    assert settings["vision_fallback_enabled"] is False
    assert settings["chatgpt_client_tool_result_mode"] == "mcp_deferred_result"
    assert settings["deepseek_deepthink"] is True
    assert settings["backendos_connector_display_name"] == "backend os"


def test_context_compaction_turn_threshold_is_bounded_and_integerized(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    low = settings_manager.save_bridge_settings({"context_compaction_turn_threshold": -10})
    assert low["context_compaction_turn_threshold"] == 1

    high = settings_manager.save_bridge_settings({"context_compaction_turn_threshold": 999999})
    assert high["context_compaction_turn_threshold"] == 10000

    invalid = settings_manager.save_bridge_settings({"context_compaction_turn_threshold": "bad"})
    assert invalid["context_compaction_turn_threshold"] == 100


def test_save_bridge_settings_sanitizes_backend_prompt_and_provider(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    saved = settings_manager.save_bridge_settings({
        "image_analysis_policy_enabled": False,
        "block_client_delegation_when_hub_disabled": True,
        "qa_worker_reuse_enabled": True,
        "backend_system_prompt_enabled": True,
        "backend_system_prompt_second_turn_enabled": True,
        "backend_system_prompt_explain_merge_enabled": False,
        "backend_system_prompt": "a" * (settings_manager.MAX_BACKEND_SYSTEM_PROMPT_CHARS + 10),
        "override_client_instructions": True,
        "client_override_prompt": "b" * (settings_manager.MAX_CLIENT_OVERRIDE_PROMPT_CHARS + 10),
        "preferred_provider": "../bad-provider",
        "tool_result_grammar_reminder_prompt": "  Use grammar X.  ",
    })

    assert saved["image_analysis_policy_enabled"] is False
    assert saved["block_client_delegation_when_hub_disabled"] is True
    assert saved["qa_worker_reuse_enabled"] is True
    assert saved["backend_system_prompt_enabled"] is True
    assert saved["backend_system_prompt_second_turn_enabled"] is True
    assert saved["backend_system_prompt_explain_merge_enabled"] is False
    assert len(saved["backend_system_prompt"]) == settings_manager.MAX_BACKEND_SYSTEM_PROMPT_CHARS
    assert saved["override_client_instructions"] is True
    assert len(saved["client_override_prompt"]) == settings_manager.MAX_CLIENT_OVERRIDE_PROMPT_CHARS
    assert saved["preferred_provider"] == "deepseek"
    assert saved["gemini_initial_chat_draft_enabled"] is True
    assert saved["tool_result_grammar_reminder_prompt"] == "Use grammar X."
    assert json.loads(settings_file.read_text(encoding="utf-8")) == saved


def test_provider_prompt_overrides_are_bounded_and_replace_only_the_selected_provider(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    saved = settings_manager.save_bridge_settings({
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Shared system instruction",
        "override_client_instructions": True,
        "client_override_prompt": "Shared client override",
        "provider_prompt_overrides": {
            "gemini": {
                "enabled": True,
                "backend_system_prompt": "g" * (settings_manager.MAX_BACKEND_SYSTEM_PROMPT_CHARS + 1),
                "client_override_prompt": "c" * (settings_manager.MAX_CLIENT_OVERRIDE_PROMPT_CHARS + 1),
            },
            "unknown": {
                "enabled": True,
                "backend_system_prompt": "must not persist",
                "client_override_prompt": "must not persist",
            },
        },
    })

    assert set(saved["provider_prompt_overrides"]) == set(settings_manager.PROMPT_OVERRIDE_PROVIDERS)
    gemini = saved["provider_prompt_overrides"]["gemini"]
    assert gemini["enabled"] is True
    assert len(gemini["backend_system_prompt"]) == settings_manager.MAX_BACKEND_SYSTEM_PROMPT_CHARS
    assert len(gemini["client_override_prompt"]) == settings_manager.MAX_CLIENT_OVERRIDE_PROMPT_CHARS

    effective_gemini = settings_manager.get_effective_provider_prompt_settings(saved, "gemini")
    assert effective_gemini["backend_system_prompt"] == gemini["backend_system_prompt"]
    assert effective_gemini["override_client_instructions"] is True

    effective_chatgpt = settings_manager.get_effective_provider_prompt_settings(saved, "chatgpt")
    assert effective_chatgpt["backend_system_prompt"] == "Shared system instruction"
    assert effective_chatgpt["client_override_prompt"] == "Shared client override"


def test_provider_prompt_override_partial_save_preserves_other_providers_and_fields(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    first = settings_manager.save_bridge_settings({
        "provider_prompt_overrides": {
            "chatgpt": {
                "enabled": True,
                "backend_system_prompt": "ChatGPT system",
                "client_override_prompt": "ChatGPT client",
            },
            "gemini": {
                "enabled": False,
                "backend_system_prompt": "Gemini draft system",
                "client_override_prompt": "Gemini draft client",
            },
        },
    })
    assert first["provider_prompt_overrides"]["chatgpt"]["enabled"] is True

    saved = settings_manager.save_bridge_settings({
        "provider_prompt_overrides": {
            "gemini": {"enabled": True},
        },
    })

    assert saved["provider_prompt_overrides"]["chatgpt"] == {
        "enabled": True,
        "backend_system_prompt": "ChatGPT system",
        "client_override_prompt": "ChatGPT client",
    }
    assert saved["provider_prompt_overrides"]["gemini"] == {
        "enabled": True,
        "backend_system_prompt": "Gemini draft system",
        "client_override_prompt": "Gemini draft client",
    }


def test_gemini_initial_chat_draft_setting_is_strict_boolean():
    assert settings_manager._normalize_bridge_settings({})[
        "gemini_initial_chat_draft_enabled"
    ] is True
    assert settings_manager._normalize_bridge_settings({
        "gemini_initial_chat_draft_enabled": True,
    })["gemini_initial_chat_draft_enabled"] is True
    assert settings_manager._normalize_bridge_settings({
        "gemini_initial_chat_draft_enabled": "true",
    })["gemini_initial_chat_draft_enabled"] is True
    assert settings_manager._normalize_bridge_settings({
        "gemini_initial_chat_draft_enabled": False,
    })["gemini_initial_chat_draft_enabled"] is False


def test_gemini_multi_block_tool_defaults_on_and_preserves_explicit_opt_out(monkeypatch):
    monkeypatch.delenv("BACKENDOS_GEMINI_MULTI_BLOCK_TOOL_ENABLED", raising=False)

    assert settings_manager.DEFAULT_BRIDGE_SETTINGS[
        "gemini_multi_block_tool_enabled"
    ] is True
    assert settings_manager._normalize_bridge_settings({})[
        "gemini_multi_block_tool_enabled"
    ] is True
    assert settings_manager.is_gemini_multi_block_tool_enabled() is True
    assert settings_manager._normalize_bridge_settings({
        "gemini_multi_block_tool_enabled": False,
    })["gemini_multi_block_tool_enabled"] is False
    assert settings_manager.is_gemini_multi_block_tool_enabled({
        "gemini_multi_block_tool_enabled": False,
    }) is False


def test_chatgpt_reasoning_effort_is_normalized_to_supported_values():
    normalized = settings_manager._normalize_bridge_settings({})
    assert normalized["chatgpt_model_control_mode"] == "auto"
    assert normalized["chatgpt_model"] == ""
    assert settings_manager._normalize_bridge_settings({})[
        "chatgpt_reasoning_effort"
    ] == "high"
    for effort in ("low", "medium", "high", "xhigh", "max"):
        assert settings_manager._normalize_bridge_settings({
            "chatgpt_reasoning_effort": effort.upper(),
        })["chatgpt_reasoning_effort"] == effort
    assert settings_manager._normalize_bridge_settings({
        "chatgpt_reasoning_effort": "turbo",
    })["chatgpt_reasoning_effort"] == "high"


def test_chatgpt_model_control_mode_is_explicit_and_legacy_safe():
    legacy = settings_manager._normalize_bridge_settings({
        "chatgpt_model": "gpt-5.6-sol",
        "chatgpt_reasoning_effort": "high",
    })
    assert legacy["chatgpt_model_control_mode"] == "auto"
    assert legacy["chatgpt_model"] == "gpt-5.6-sol"
    assert settings_manager._normalize_bridge_settings({
        "chatgpt_model_control_mode": "PINNED",
        "chatgpt_model": "gpt-6-sol",
    })["chatgpt_model_control_mode"] == "pinned"
    assert settings_manager._normalize_bridge_settings({
        "chatgpt_model_control_mode": "unknown",
    })["chatgpt_model_control_mode"] == "auto"


def test_chatgpt_client_tool_result_mode_is_opt_in_and_normalized():
    assert settings_manager._normalize_bridge_settings({})[
        "chatgpt_client_tool_result_mode"
    ] == "mcp_deferred_result"
    assert settings_manager._normalize_bridge_settings({
        "chatgpt_client_tool_result_mode": "MCP_DEFERRED_RESULT",
    })["chatgpt_client_tool_result_mode"] == "mcp_deferred_result"
    assert settings_manager._normalize_bridge_settings({
        "chatgpt_client_tool_result_mode": "browser_continuation",
    })["chatgpt_client_tool_result_mode"] == "browser_continuation"
    assert settings_manager._normalize_bridge_settings({
        "chatgpt_client_tool_result_mode": "unknown",
    })["chatgpt_client_tool_result_mode"] == "mcp_deferred_result"


def test_backendos_connector_display_name_defaults_to_backend_os():
    assert settings_manager.DEFAULT_BRIDGE_SETTINGS["backendos_connector_display_name"] == "backend os"
    assert settings_manager._normalize_bridge_settings({})[
        "backendos_connector_display_name"
    ] == "backend os"
    assert settings_manager._normalize_bridge_settings({
        "backendos_connector_display_name": "   ",
    })["backendos_connector_display_name"] == "backend os"


def test_deepseek_deepthink_defaults_to_true_and_normalizes():
    assert settings_manager.DEFAULT_BRIDGE_SETTINGS["deepseek_deepthink"] is True
    assert settings_manager._normalize_bridge_settings({})["deepseek_deepthink"] is True
    assert settings_manager._normalize_bridge_settings({
        "deepseek_deepthink": False,
    })["deepseek_deepthink"] is False
    assert settings_manager._normalize_bridge_settings({
        "deepseek_deepthink": "not_a_bool",
    })["deepseek_deepthink"] is True


def test_native_grammar_syntax_version_defaults_to_unicode_frame_and_rejects_unknown(
    tmp_path, monkeypatch
):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    beta = settings_manager.save_bridge_settings({"native_grammar_syntax_version": "beta"})
    invalid = settings_manager.save_bridge_settings({"native_grammar_syntax_version": "unknown"})

    assert beta["native_grammar_syntax_version"] == "beta"
    assert invalid["error"]["code"] == "UNSUPPORTED_NATIVE_GRAMMAR_PROFILE"
    assert settings_manager.get_bridge_settings()["native_grammar_syntax_version"] == "beta"


def test_native_grammar_toggles_reject_string_truthiness(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    saved = settings_manager.save_bridge_settings(
        {
            "use_native_grammar_protocol": "true",
            "use_native_grammar_batch_mode": "false",
            "tool_result_grammar_reminder_enabled": "true",
        }
    )

    assert saved["use_native_grammar_protocol"] is False
    assert saved["use_native_grammar_batch_mode"] is False
    assert saved["tool_result_grammar_reminder_enabled"] is False


def test_tool_result_grammar_reminder_prompt_is_bounded_and_defaults_when_empty(
    tmp_path, monkeypatch
):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    oversized = "x" * (settings_manager.MAX_TOOL_RESULT_GRAMMAR_REMINDER_CHARS + 50)
    saved = settings_manager.save_bridge_settings(
        {"tool_result_grammar_reminder_prompt": oversized}
    )
    assert len(saved["tool_result_grammar_reminder_prompt"]) == (
        settings_manager.MAX_TOOL_RESULT_GRAMMAR_REMINDER_CHARS
    )

    restored = settings_manager.save_bridge_settings(
        {"tool_result_grammar_reminder_prompt": "   "}
    )
    assert restored["tool_result_grammar_reminder_prompt"] == (
        settings_manager.DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER
    )


@pytest.mark.asyncio
async def test_native_grammar_profile_metadata_endpoint_exposes_registry():
    payload = await openai_bridge.api_get_native_grammar_profiles(SimpleNamespace())

    assert all(
        isinstance(profile.get("id"), str)
        and bool(profile["id"])
        and isinstance(profile.get("label"), str)
        and bool(profile["label"])
        and isinstance(profile.get("supports_batch"), bool)
        for profile in payload["profiles"]
    )
    assert [profile["id"] for profile in payload["profiles"]] == [
        "standard",
        "beta",
        "unicode_batch_v1",
        "unicode_frame_v1",
    ]
    frame = payload["profiles"][-1]
    assert frame["tool_open_marker"] == "⟶tool"
    assert frame["tool_close_marker"] == "⟵"
    assert frame["checkpoint_open_marker"] == "⟶checkpoint"
    assert frame["example_open_marker"] == "⟶#"


@pytest.mark.asyncio
async def test_context_compaction_status_endpoint_is_read_only(monkeypatch):
    from bridge_core.context_compactor import (
        register_client_turn_and_maybe_prompt,
        reset_client_turns,
    )

    conversation_key = "status-endpoint-test"
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {
            "native_context_compaction_enabled": True,
            "context_compaction_turn_threshold": 3,
        },
    )
    try:
        register_client_turn_and_maybe_prompt(conversation_key, 3, tab_id=812)
        first = await openai_bridge.api_get_context_compaction_status(
            SimpleNamespace(),
            tab_id=812,
        )
        second = await openai_bridge.api_get_context_compaction_status(
            SimpleNamespace(),
            tab_id=812,
        )
        assert first["turns"] == 1
        assert first["progress"] == pytest.approx(1 / 3)
        assert first["state"] == "tracking"
        assert second["turns"] == first["turns"]
        assert second["updated_at"] == first["updated_at"]
    finally:
        reset_client_turns(conversation_key)


@pytest.mark.asyncio
async def test_context_compaction_status_endpoint_defaults_to_latest_v1_client(monkeypatch):
    from bridge_core.context_compactor import (
        register_client_turn_and_maybe_prompt,
        reset_client_turns,
    )

    conversation_key = "latest-v1-client-status-test"
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {
            "native_context_compaction_enabled": True,
            "context_compaction_turn_threshold": 50,
        },
    )
    try:
        register_client_turn_and_maybe_prompt(conversation_key, 50, tab_id=913)
        payload = await openai_bridge.api_get_context_compaction_status(SimpleNamespace())
        assert payload["available"] is True
        assert payload["tab_id"] == 913
        assert payload["source"] == "v1_chat_completion"
        assert payload["turns"] == 1
    finally:
        reset_client_turns(conversation_key)


@pytest.mark.asyncio
async def test_bridge_settings_api_rejects_unknown_native_profile(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    async def request_json():
        return {"native_grammar_syntax_version": "unknown"}

    response = await openai_bridge.api_set_bridge_settings(
        SimpleNamespace(json=request_json)
    )

    assert response.status_code == 400
    assert json.loads(response.body)["error"]["code"] == (
        "UNSUPPORTED_NATIVE_GRAMMAR_PROFILE"
    )


def test_build_initial_system_prompt_combines_backend_before_third_party():
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend goal",
        "backend_system_prompt_explain_merge_enabled": True,
    }

    prompt = openai_bridge.build_initial_system_prompt("Third party prompt", settings)

    assert prompt.startswith("[USER-DEFINED PERSONA & BEHAVIOR]\nBackend goal")
    assert "[USER-DEFINED PERSONA & BEHAVIOR]\nBackend goal\n\nThird party prompt" in prompt
    assert "[CRITICAL MERGE INSTRUCTIONS]" in prompt
    assert "Your persona must NEVER break or alter the required tool-call formatting." in prompt


def test_build_initial_system_prompt_omits_disabled_backend_prompt():
    settings = {
        "backend_system_prompt_enabled": False,
        "backend_system_prompt": "Backend goal",
    }

    prompt = openai_bridge.build_initial_system_prompt("Third party prompt", settings)

    assert "Backend goal" not in prompt
    assert prompt == "[USER-DEFINED PERSONA & BEHAVIOR]\nThird party prompt"


# ---------------------------------------------------------------------------
# Regression tests for Bug Fix: second_turn + backend restart / disabled guard
# ---------------------------------------------------------------------------

def test_second_turn_does_not_inject_backend_prompt_on_new_tab_with_msg_count_2():
    """
    Regression: backend restart at turn 2 → is_new_tab=True AND user_msg_count=2.
    With second_turn_enabled=True, the old code would inject the backend prompt
    on this recovery turn because (True and 2==2) evaluated to True.
    After fix: not is_new_tab guard prevents this; only 3rd-party prompt is added.
    """
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend persona",
        "backend_system_prompt_second_turn_enabled": True,
        "backend_system_prompt_explain_merge_enabled": False,
    }

    # Simulates backend restart: is_new_tab=True but Cline already sent 2 messages.
    prompt = openai_bridge.build_initial_system_prompt(
        "3rd party system",
        settings,
        is_new_tab=True,
        user_msg_count=2,
    )

    # Backend prompt must NOT be injected when is_new_tab=True (recovery turn)
    assert "Backend persona" not in prompt
    # 3rd-party prompt IS injected because is_new_tab=True
    assert "[USER-DEFINED PERSONA & BEHAVIOR]\n3rd party system" in prompt


def test_second_turn_injects_backend_prompt_on_established_tab_turn_2():
    """
    Happy path: is_new_tab=False (tab already initiated) AND user_msg_count=2.
    Backend prompt must be injected.
    """
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend persona",
        "backend_system_prompt_second_turn_enabled": True,
        "backend_system_prompt_explain_merge_enabled": False,
    }

    prompt = openai_bridge.build_initial_system_prompt(
        "3rd party system",
        settings,
        is_new_tab=False,
        user_msg_count=2,
    )

    assert "Backend persona" in prompt
    # 3rd-party is NOT re-injected (is_new_tab=False)
    assert "3rd party system" not in prompt


def test_second_turn_does_not_inject_backend_prompt_on_first_established_tab_turn():
    """
    Happy path: second_turn=True, is_new_tab=False, user_msg_count=1 (turn 3+).
    Backend prompt must NOT be injected.
    """
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend persona",
        "backend_system_prompt_second_turn_enabled": True,
    }

    prompt = openai_bridge.build_initial_system_prompt(
        "",
        settings,
        is_new_tab=False,
        user_msg_count=3,
    )

    assert "Backend persona" not in prompt
    assert prompt == ""


def test_disabled_backend_prompt_is_never_injected_even_with_second_turn():
    """
    Regression: when backend_system_prompt_enabled=False but second_turn=True,
    the backend prompt must never appear in the output regardless of turn number.
    """
    settings = {
        "backend_system_prompt_enabled": False,
        "backend_system_prompt": "Secret persona",
        "backend_system_prompt_second_turn_enabled": True,
    }

    for user_msg_count in [1, 2, 3]:
        for is_new_tab in [True, False]:
            prompt = openai_bridge.build_initial_system_prompt(
                "3rd party",
                settings,
                is_new_tab=is_new_tab,
                user_msg_count=user_msg_count,
            )
            assert "Secret persona" not in prompt, (
                f"Backend prompt leaked: is_new_tab={is_new_tab}, user_msg_count={user_msg_count}"
            )


@pytest.mark.asyncio
async def test_get_target_tab_id_reuses_cached_bridge_worker_without_preflight(monkeypatch):
    class Client:
        async def get(self, path, headers=None):
            raise AssertionError("cached routing must not preflight /swarm/workers")

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = 1048745138

    assert await openai_bridge.get_target_tab_id(Client()) == 1048745138


@pytest.mark.asyncio
async def test_stream_request_rejects_cached_legacy_worker_without_sidecar(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"workers": []}

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return Response()

    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role=openai_bridge.BRIDGE_WORKER_ROLE,
            last_seen=0.0,
            status="busy",
            current_task_payload={"task_id": "active-turn"},
            stream_external_enabled=False,
        )
    }
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": False},
    )
    openai_bridge.cached_tab_id = 7

    try:
        with pytest.raises(HTTPException) as exc_info:
            await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True)
        assert exc_info.value.status_code == 503
    finally:
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_stream_request_reuses_cached_worker_when_capability_is_present(monkeypatch):
    class Client:
        async def get(self, path, headers=None):
            raise AssertionError("cached stream routing must not call /swarm/workers")

    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role=openai_bridge.BRIDGE_WORKER_ROLE,
            last_seen=0.0,
            status="busy",
            current_task_payload={"task_id": "active"},
            stream_external_enabled=True,
        )
    }
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = 7

    try:
        assert await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True) == 7
    finally:
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_stream_request_reuses_cached_hub_during_active_hijack(monkeypatch):
    class Client:
        async def get(self, path, headers=None):
            raise AssertionError("active Hub routing must not auto-provision a new tab")

    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role="hub",
            last_seen=0.0,
            status="idle",
            current_task_payload=None,
            stream_external_enabled=True,
        )
    }
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = 7
    openai_bridge.hijacked_sessions[7] = (99, "sub-active")

    try:
        assert await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True) == 7
    finally:
        openai_bridge.cached_tab_id = None
        openai_bridge.hijacked_sessions.pop(7, None)


def test_restores_active_hijack_from_persisted_external_metadata(monkeypatch):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        7: SwarmTab(tab_id=7, role="hub", last_seen=0.0),
        99: SwarmTab(tab_id=99, role=openai_bridge.BRIDGE_WORKER_ROLE, last_seen=0.0),
    }
    engine.external_job_metadata = {
        "sub-active": {"tab_id": 99, "one_shot": False},
    }
    engine.external_parent_tabs = {"sub-active": 7}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    openai_bridge.hijacked_sessions.clear()

    try:
        assert openai_bridge._restore_active_hijacks_from_engine() == 7
        assert openai_bridge.hijacked_sessions[7] == (99, "sub-active")
    finally:
        openai_bridge.hijacked_sessions.pop(7, None)


@pytest.mark.asyncio
async def test_stream_request_skips_idle_primary_without_sidecar_capability(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 11,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                        "stream_external_enabled": False,
                    }
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return Response()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": False},
    )
    openai_bridge.cached_tab_id = None

    with pytest.raises(HTTPException) as exc_info:
        await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True)
    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_get_target_tab_id_discovers_idle_bridge_worker_when_cache_empty(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 11,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    }
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return Response()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = None

    assert await openai_bridge.get_target_tab_id(Client()) == 11


@pytest.mark.asyncio
async def test_get_target_tab_id_prefers_manual_client_over_provisioned_worker(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 11,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    },
                    {
                        "tab_id": 22,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    },
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return Response()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = None

    # The explicit Client remains the primary conversation owner while it is
    # idle. This is the restart/cache-miss path that previously depended on
    # registration ordering.
    assert await openai_bridge.get_target_tab_id(Client()) == 22


@pytest.mark.asyncio
async def test_get_target_tab_id_keeps_busy_manual_client_over_idle_worker(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 11,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    },
                    {
                        "tab_id": 22,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "busy",
                        "current_task_payload": {"task_id": "in-flight"},
                        "current_mission": None,
                    },
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return Response()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = None

    # A popup Client owns the blind V1 conversation while it is healthy. Its
    # task queue serializes the next request; an idle worker must not split
    # that conversation onto another browser tab.
    assert await openai_bridge.get_target_tab_id(Client()) == 22


@pytest.mark.asyncio
async def test_cached_busy_manual_client_remains_primary_route(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 11,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    },
                    {
                        "tab_id": 22,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "busy",
                        "current_task_payload": {"task_id": "in-flight"},
                        "current_mission": None,
                    },
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return Response()

    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        22: SwarmTab(
            tab_id=22,
            role=openai_bridge.BRIDGE_WORKER_ROLE,
            last_seen=0.0,
            status="busy",
            current_task_payload={"task_id": "in-flight"},
            current_mission=None,
            registration_kind="client",
        )
    }
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = 22

    # The cached Client remains valid while busy. Route ownership and current
    # task capacity are intentionally separate states.
    assert await openai_bridge.get_target_tab_id(Client()) == 22


@pytest.mark.asyncio
async def test_busy_manual_client_blocks_auto_provision_and_stays_primary(monkeypatch):
    calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 22,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "busy",
                        "current_task_payload": {"task_id": "in-flight"},
                        "current_mission": None,
                        "stream_external_enabled": True,
                    }
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append((path, json))
            raise AssertionError("busy manual Client must not auto-provision")

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    openai_bridge.cached_tab_id = None

    assert await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True) == 22
    assert calls == []


@pytest.mark.asyncio
async def test_stream_request_fails_closed_for_manual_client_without_sidecar(monkeypatch):
    calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 22,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                        "stream_external_enabled": False,
                    }
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append((path, json))
            raise AssertionError("manual Client without stream sync must fail closed")

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "gemini"},
    )
    openai_bridge.cached_tab_id = None

    with pytest.raises(HTTPException) as exc_info:
        await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True)

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == {
        "code": "EXTENSION_STREAM_SYNC_REQUIRED",
        "message": (
            "The manually attached Client tab cannot deliver the provider stream "
            "required by this request. Disconnect and Register the Client again "
            "so stream sync is enabled."
        ),
        "tab_id": 22,
        "recovery": "disconnect_and_register_client",
    }
    assert calls == []


@pytest.mark.asyncio
async def test_retiring_manual_client_keeps_legacy_auto_provision_fallback(monkeypatch):
    retiring_tab_id = 22
    rotation_replacement_tab_id = 32
    provisioned_tab_id = 33
    calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": retiring_tab_id,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "busy",
                        "current_task_payload": {"task_id": "timed-out"},
                        "current_mission": None,
                    }
                ]
            }

    class ProvisionResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"tab_id": provisioned_tab_id}

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append((path, json))
            return ProvisionResponse()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    openai_bridge.cached_tab_id = None
    # Context rotation remains a planned replacement lifecycle. It is not the
    # fail-closed stream-timeout quarantine applied to a manual Client.
    openai_bridge.activate_tab_rotation(
        retiring_tab_id,
        rotation_replacement_tab_id,
    )
    openai_bridge.set_cached_tab_id(None)
    assert (
        openai_bridge.routing_fence_reasons[retiring_tab_id]
        == openai_bridge.ROUTING_FENCE_CONTEXT_ROTATION
    )

    try:
        assert await openai_bridge.get_target_tab_id(Client()) == provisioned_tab_id
        assert calls == [
            (
                "/swarm/tabs/provision",
                {
                    "role": openai_bridge.BRIDGE_WORKER_ROLE,
                    "enable_stream_sync": True,
                    "provider": "deepseek",
                },
            )
        ]
    finally:
        openai_bridge.clear_tab_routing_state(retiring_tab_id)
        openai_bridge.clear_tab_routing_state(rotation_replacement_tab_id)
        openai_bridge.clear_tab_routing_state(provisioned_tab_id)
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_quarantined_manual_client_fails_closed_without_auto_provision(monkeypatch):
    tab_id = 22
    provision_calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": tab_id,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "busy",
                        "current_task_payload": {"task_id": "timed-out"},
                        "current_mission": None,
                    }
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            provision_calls.append((path, json))
            raise AssertionError("quarantined manual Client must fail closed")

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    openai_bridge.cached_tab_id = None
    openai_bridge.quarantine_tab_routing_state(tab_id)

    try:
        with pytest.raises(HTTPException) as exc_info:
            await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True)

        assert exc_info.value.status_code == 503
        assert exc_info.value.detail == {
            "code": "MANUAL_CLIENT_QUARANTINED",
            "message": (
                "The manually attached Client tab timed out before producing a "
                "provider stream. BackendOS will not auto-provision another "
                "provider tab for this Client route. Restore the provider tab, "
                "then Disconnect and Register the Client again."
            ),
            "tab_id": tab_id,
            "recovery": "disconnect_and_register_client",
        }
        assert provision_calls == []
    finally:
        openai_bridge.clear_tab_routing_state(tab_id)
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_explicit_manual_client_recovery_clears_timeout_fence(monkeypatch):
    tab_id = 22

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": tab_id,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    }
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return WorkersResponse()

        async def post(self, *_args, **_kwargs):
            raise AssertionError("recovered manual Client must not provision")

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = None
    openai_bridge.quarantine_tab_routing_state(tab_id)

    try:
        # This is the process-local transition performed by the successful
        # unregister half of popup Disconnect → Register.
        openai_bridge.clear_tab_routing_state(tab_id)

        assert await openai_bridge.get_target_tab_id(Client()) == tab_id
        assert tab_id not in openai_bridge.retiring_tab_ids
        assert tab_id not in openai_bridge.routing_fence_reasons
    finally:
        openai_bridge.clear_tab_routing_state(tab_id)
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_get_target_tab_id_provisions_when_only_foreign_workers_exist(monkeypatch):
    calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 10,
                        "role": "worker-subagent",
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    }
                ]
            }

    class ProvisionResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"tab_id": 12}

    class Client:
        async def get(self, path, headers=None):
            calls.append(("GET", path, None))
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append(("POST", path, json))
            return ProvisionResponse()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    openai_bridge.cached_tab_id = None

    assert await openai_bridge.get_target_tab_id(Client()) == 12
    assert calls[-1] == (
        "POST",
        "/swarm/tabs/provision",
        {
            "role": openai_bridge.BRIDGE_WORKER_ROLE,
            "enable_stream_sync": True,
            "provider": "deepseek",
        },
    )


@pytest.mark.asyncio
async def test_get_target_tab_id_singleflights_concurrent_auto_provision(monkeypatch):
    calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"workers": []}

    class ProvisionResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"tab_id": 12}

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append((path, json))
            await asyncio.sleep(0.01)
            return ProvisionResponse()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    openai_bridge.cached_tab_id = None

    try:
        selected = await asyncio.gather(
            openai_bridge.get_target_tab_id(Client()),
            openai_bridge.get_target_tab_id(Client()),
        )
        assert selected == [12, 12]
        assert calls == [
            (
                "/swarm/tabs/provision",
                {
                    "role": openai_bridge.BRIDGE_WORKER_ROLE,
                    "enable_stream_sync": True,
                    "provider": "deepseek",
                },
            )
        ]
    finally:
        openai_bridge.cached_tab_id = None


def test_clear_tab_routing_state_forgets_dynamic_tab_state():
    tab_id = 987654
    openai_bridge.cached_tab_id = tab_id
    openai_bridge.initiated_tabs.add(tab_id)
    openai_bridge.tab_tool_signatures[tab_id] = "signature"
    openai_bridge.tab_client_override_signatures[tab_id] = "override-signature"
    openai_bridge.second_turn_injected_tabs.add(tab_id)
    openai_bridge.hijacked_sessions[123] = (tab_id, "job-1")

    try:
        openai_bridge.clear_tab_routing_state(tab_id)

        assert openai_bridge.cached_tab_id is None
        assert tab_id not in openai_bridge.initiated_tabs
        assert tab_id not in openai_bridge.tab_tool_signatures
        assert tab_id not in openai_bridge.tab_client_override_signatures
        assert tab_id not in openai_bridge.second_turn_injected_tabs
        assert 123 not in openai_bridge.hijacked_sessions
    finally:
        openai_bridge.cached_tab_id = None
        openai_bridge.initiated_tabs.discard(tab_id)
        openai_bridge.tab_tool_signatures.pop(tab_id, None)
        openai_bridge.tab_client_override_signatures.pop(tab_id, None)
        openai_bridge.second_turn_injected_tabs.discard(tab_id)
        openai_bridge.hijacked_sessions.pop(123, None)


def test_quarantine_tab_routing_state_fences_failed_worker():
    tab_id = 987655
    openai_bridge.cached_tab_id = tab_id
    openai_bridge.retiring_tab_ids.discard(tab_id)
    openai_bridge.initiated_tabs.add(tab_id)
    openai_bridge.tab_tool_signatures[tab_id] = "signature"
    openai_bridge.tab_client_override_signatures[tab_id] = "override-signature"
    openai_bridge.second_turn_injected_tabs.add(tab_id)
    openai_bridge.hijacked_sessions[123] = (tab_id, "job-1")

    try:
        openai_bridge.quarantine_tab_routing_state(tab_id)

        assert openai_bridge.cached_tab_id is None
        assert tab_id in openai_bridge.retiring_tab_ids
        assert (
            openai_bridge.routing_fence_reasons[tab_id]
            == openai_bridge.ROUTING_FENCE_STREAM_TIMEOUT
        )
        assert tab_id not in openai_bridge.initiated_tabs
        assert tab_id not in openai_bridge.tab_tool_signatures
        assert tab_id not in openai_bridge.tab_client_override_signatures
        assert tab_id not in openai_bridge.second_turn_injected_tabs
        assert 123 not in openai_bridge.hijacked_sessions
        assert openai_bridge.is_idle_bridge_worker({
            "tab_id": tab_id,
            "role": openai_bridge.BRIDGE_WORKER_ROLE,
            "status": "idle",
        }) is False
    finally:
        openai_bridge.clear_tab_routing_state(tab_id)
        openai_bridge.cached_tab_id = None
        openai_bridge.initiated_tabs.discard(tab_id)
        openai_bridge.tab_tool_signatures.pop(tab_id, None)
        openai_bridge.tab_client_override_signatures.pop(tab_id, None)
        openai_bridge.second_turn_injected_tabs.discard(tab_id)
        openai_bridge.hijacked_sessions.pop(123, None)


@pytest.mark.asyncio
async def test_quarantined_bridge_worker_is_skipped_before_auto_provision(monkeypatch):
    old_tab_id = 987656
    new_tab_id = 987657
    calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [{
                    "tab_id": old_tab_id,
                    "role": openai_bridge.BRIDGE_WORKER_ROLE,
                    "status": "idle",
                    "current_task_payload": None,
                    "current_mission": None,
                }]
            }

    class ProvisionResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"tab_id": new_tab_id}

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append((path, json))
            return ProvisionResponse()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    monkeypatch.setattr(openai_bridge, "_restore_active_hijacks_from_engine", lambda: None)
    openai_bridge.cached_tab_id = None
    openai_bridge.retiring_tab_ids.add(old_tab_id)

    try:
        selected = await openai_bridge.get_target_tab_id(Client(), require_stream_sync=True)

        assert selected == new_tab_id
        assert calls == [
            (
                "/swarm/tabs/provision",
                {
                    "role": openai_bridge.BRIDGE_WORKER_ROLE,
                    "enable_stream_sync": True,
                    "provider": "deepseek",
                },
            )
        ]
    finally:
        openai_bridge.clear_tab_routing_state(old_tab_id)
        openai_bridge.clear_tab_routing_state(new_tab_id)
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_enqueue_rebuilds_prompt_and_returns_after_reprovision(monkeypatch):
    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher
    from bridge_core.pipeline.prompt_builder import PromptBuilder

    class Response:
        def __init__(self, status_code, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self):
            self.calls = []

        async def post(self, path, json=None, headers=None, timeout=None):
            self.calls.append((path, json))
            if len(self.calls) == 1:
                return Response(404, {"detail": "Tab not found"})
            return Response(200, {"job_id": "job-reprovisioned"})

    async def provision(*args, **kwargs):
        return 99

    async def rebuild(ctx, client):
        ctx.request_id = "req-rebuilt-internally"
        ctx.target_tab_id = 99
        ctx.actual_enqueue_tab_id = 99
        ctx.final_prompt = "[SYSTEM CONTRACT]\nhi"
        return ctx

    monkeypatch.setattr(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        provision,
    )
    monkeypatch.setattr("bridge_core.pipeline.kernel_dispatcher.get_app_token", lambda: "token")
    monkeypatch.setattr("bridge_core.pipeline.kernel_dispatcher.log_to_file", lambda *args: None)
    monkeypatch.setattr(PromptBuilder, "build_final_payload", staticmethod(rebuild))
    openai_bridge.cached_tab_id = 7

    try:
        ctx = PipelineContext(
            request=SimpleNamespace(url=SimpleNamespace(port=3210)),
            bridge_settings={"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
            stream=False,
            request_id="req-original",
            final_prompt="hi",
            target_tab_id=7,
            actual_enqueue_tab_id=7,
        )
        client = Client()

        result = await KernelDispatcher.enqueue_job(ctx, client)

        assert result is ctx
        assert result.job_id == "job-reprovisioned"
        assert result.request_id == "req-original"
        assert openai_bridge.cached_tab_id == 99
        assert client.calls[1][1]["tab_id"] == 99
        assert client.calls[1][1]["text"] == "[SYSTEM CONTRACT]\nhi"
        assert client.calls[1][1]["client_job_id"] == "req-original"
    finally:
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_enqueue_404_reuses_manual_client_before_auto_provision(monkeypatch):
    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher
    from bridge_core.pipeline.prompt_builder import PromptBuilder

    class Response:
        def __init__(self, status_code, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self):
            self.calls = []

        async def post(self, path, json=None, headers=None, timeout=None):
            self.calls.append((path, json))
            if len(self.calls) == 1:
                return Response(404, {"detail": "Old target tab not found"})
            return Response(200, {"job_id": "job-manual-client"})

    async def find_manual_client(*_args, **_kwargs):
        return 22

    async def provision(*_args, **_kwargs):
        raise AssertionError("live manual Client must win before auto-provision")

    async def rebuild(ctx, client):
        ctx.request_id = "req-rebuilt-internally"
        ctx.target_tab_id = 22
        ctx.actual_enqueue_tab_id = 22
        ctx.final_prompt = "[CLIENT ROUTE]\nhi"
        return ctx

    monkeypatch.setattr(
        openai_bridge,
        "find_registered_manual_client_tab_id",
        find_manual_client,
    )
    monkeypatch.setattr(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        provision,
    )
    monkeypatch.setattr("bridge_core.pipeline.kernel_dispatcher.get_app_token", lambda: "token")
    monkeypatch.setattr("bridge_core.pipeline.kernel_dispatcher.log_to_file", lambda *args: None)
    monkeypatch.setattr(PromptBuilder, "build_final_payload", staticmethod(rebuild))
    openai_bridge.cached_tab_id = 7

    try:
        ctx = PipelineContext(
            request=SimpleNamespace(url=SimpleNamespace(port=3210)),
            # The re-discovered manual Client is usable even if auto-provision
            # is disabled; it is an existing route, not a provision fallback.
            bridge_settings={"auto_provision_on_missing": False, "preferred_provider": "deepseek"},
            stream=False,
            request_id="req-original",
            final_prompt="hi",
            target_tab_id=7,
            actual_enqueue_tab_id=7,
        )
        client = Client()

        result = await KernelDispatcher.enqueue_job(ctx, client)

        assert result is ctx
        assert result.job_id == "job-manual-client"
        assert result.request_id == "req-original"
        assert openai_bridge.cached_tab_id == 22
        assert client.calls[1][1]["tab_id"] == 22
        assert client.calls[1][1]["text"] == "[CLIENT ROUTE]\nhi"
        assert client.calls[1][1]["client_job_id"] == "req-original"
    finally:
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_enqueue_404_quarantined_manual_client_never_provisions(monkeypatch):
    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher

    class Response:
        status_code = 404
        text = "old target missing"

        def json(self):
            return {"detail": "Old target tab not found"}

        def raise_for_status(self):
            return None

    class Client:
        async def post(self, path, json=None, headers=None, timeout=None):
            assert path == "/swarm/external/enqueue"
            return Response()

    async def quarantined_manual_client(*_args, **_kwargs):
        raise openai_bridge.ManualClientQuarantined(22)

    async def provision(*_args, **_kwargs):
        raise AssertionError("quarantined manual Client must not auto-provision")

    monkeypatch.setattr(
        openai_bridge,
        "find_registered_manual_client_tab_id",
        quarantined_manual_client,
    )
    monkeypatch.setattr(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        provision,
    )
    monkeypatch.setattr("bridge_core.pipeline.kernel_dispatcher.get_app_token", lambda: "token")
    monkeypatch.setattr("bridge_core.pipeline.kernel_dispatcher.log_to_file", lambda *args: None)

    ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        bridge_settings={"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
        request_id="req-quarantined",
        final_prompt="hi",
        target_tab_id=7,
        actual_enqueue_tab_id=7,
    )

    result = await KernelDispatcher.enqueue_job(ctx, Client())

    assert isinstance(result, JSONResponse)
    assert result.status_code == 503
    assert json.loads(result.body)["error"] == {
        "message": (
            "The manually attached Client tab timed out before producing a "
            "provider stream. BackendOS will not auto-provision another "
            "provider tab for this Client route. Restore the provider tab, "
            "then Disconnect and Register the Client again."
        ),
        "type": "api_error",
        "code": "manual_client_quarantined",
        "tab_id": 22,
        "recovery": "disconnect_and_register_client",
    }


@pytest.mark.asyncio
async def test_enqueue_retries_transport_failure_with_fresh_connection(monkeypatch):
    import httpx

    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher

    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {"job_id": "job-after-reconnect"}

        def raise_for_status(self):
            return None

    class SharedClient:
        def __init__(self):
            self.calls = 0

        async def post(self, *_args, **_kwargs):
            self.calls += 1
            raise httpx.ConnectError("pooled loopback connection was closed")

    class FreshClient:
        instances = []

        def __init__(self, *, base_url):
            self.base_url = base_url
            self.calls = []
            self.closed = False
            FreshClient.instances.append(self)

        async def post(self, path, json=None, headers=None, timeout=None):
            self.calls.append((path, json, headers, timeout))
            return Response()

        async def aclose(self):
            self.closed = True

    logs = []
    monkeypatch.setattr(
        "bridge_core.pipeline.kernel_dispatcher.httpx.AsyncClient",
        FreshClient,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.kernel_dispatcher.get_app_token",
        lambda: "token",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.kernel_dispatcher.log_to_file",
        logs.append,
    )

    ctx = PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        request_id="req-reconnect",
        final_prompt="continue this turn",
        target_tab_id=17,
        actual_enqueue_tab_id=17,
    )

    result = await KernelDispatcher.enqueue_job(ctx, SharedClient())

    assert result is ctx
    assert result.job_id == "job-after-reconnect"
    assert len(FreshClient.instances) == 1
    assert FreshClient.instances[0].closed is True
    assert len(FreshClient.instances[0].calls) == 1
    assert any("retrying with a fresh connection" in message for message in logs)
    assert any("Internal enqueue recovered" in message for message in logs)
