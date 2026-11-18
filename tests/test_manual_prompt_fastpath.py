import hashlib
import json
import threading
from pathlib import Path

import pytest

import bridge_core.behavior as behavior_module
import bridge_core.pipeline.prompt_builder as prompt_builder
import bridge_core.prompt_formatter as prompt_formatter
import openai_bridge
import swarm_engine as swarm_engine_module
from bridge_core.behavior.delegation_broker import DelegationBroker
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
from swarm_engine import SwarmEngine, SwarmTab


class _NoNetworkClient:
    def __init__(self):
        self.get_calls = []

    async def get(self, *args, **kwargs):
        self.get_calls.append((args, kwargs))
        raise AssertionError("cached stream routing must not call /swarm/workers")


def _minimal_engine(tab_id=7, role="backend-os-browser"):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        tab_id: SwarmTab(tab_id=tab_id, role=role, last_seen=0.0),
    }
    engine.pending_injections = {}
    return engine


@pytest.mark.asyncio
async def test_cached_stream_route_uses_local_role_check(monkeypatch):
    engine = _minimal_engine()
    engine.tabs[7].stream_external_enabled = True
    client = _NoNetworkClient()

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(openai_bridge, "cached_tab_id", 7)

    assert await openai_bridge.get_target_tab_id(client, require_stream_sync=True) == 7
    assert client.get_calls == []


@pytest.mark.asyncio
async def test_stable_manual_turn_skips_unused_prompt_builders(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(
        prompt_builder,
        "tab_grammar_signatures",
        {7: "protocol=True|batch=True|syntax=unicode_frame_v1"},
    )
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    calls = {"system": 0, "tools": 0}

    def build_system(*_args, **_kwargs):
        calls["system"] += 1
        return "unused system prompt"

    def build_tools(*_args, **_kwargs):
        calls["tools"] += 1
        return "unused tool guidance"

    monkeypatch.setattr(prompt_builder, "build_initial_system_prompt", build_system)
    monkeypatch.setattr(prompt_builder, "build_tool_guidance", build_tools)

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "first"}, {"role": "user", "content": "hi"}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={"inject_line_numbers": False},
    )
    ctx.last_raw = "hi"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == "hi"
    assert calls == {"system": 0, "tools": 0}


@pytest.mark.asyncio
async def test_native_grammar_setting_change_reinjects_prompt_contract(monkeypatch):
    engine = _minimal_engine()
    engine.tabs[7].provider = "gemini"
    engine.tabs[7].registration_kind = "electron"
    engine.tabs[7].include_system_prompt = True
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(
        prompt_builder,
        "tab_grammar_signatures",
        {7: "protocol=True|batch=True|syntax=unicode_frame_v1"},
    )
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setattr(prompt_builder, "get_route_mode_for_tab_or_settings", lambda *_args, **_kwargs: "electron")
    monkeypatch.setattr(prompt_builder, "get_route_mode_for_settings", lambda *_args, **_kwargs: "electron")
    monkeypatch.setattr(prompt_builder, "build_initial_system_prompt", lambda *_args, **_kwargs: "SYSTEM-GRAMMAR")
    monkeypatch.setattr(prompt_builder, "build_tool_guidance", lambda *_args, **_kwargs: "TOOLS-GRAMMAR")

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "continue"}],
        model="backend-os-browser",
        target_tab_id=7,
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "electron_provider_mode": "electron",
            "electron_browser_host_enabled": True,
            "preferred_provider": "gemini",
            "backend_system_prompt_enabled": True,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": False,
            "native_grammar_syntax_version": "unicode_frame_v1",
        },
    )
    ctx.last_raw = "continue"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.prompt_contract_changed is True
    assert "SYSTEM-GRAMMAR" in result.final_prompt
    assert "TOOLS-GRAMMAR" in result.final_prompt
    assert prompt_builder.tab_grammar_signatures[7] == (
        "protocol=True|batch=False|syntax=unicode_frame_v1"
    )


@pytest.mark.asyncio
async def test_chatgpt_oversized_tool_result_is_pointer_only(monkeypatch, tmp_path):
    engine = _minimal_engine()
    engine.tabs[7].provider = "chatgpt"
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setattr(prompt_builder, "get_route_mode_for_tab_or_settings", lambda *_args, **_kwargs: "electron")
    monkeypatch.setattr(prompt_builder, "get_route_mode_for_settings", lambda *_args, **_kwargs: "electron")
    monkeypatch.setattr(
        "bridge_core.tool_result_artifacts.artifacts_dir",
        lambda _job_id: tmp_path / "artifacts",
    )

    first_result = "tool-result-secret-a-" * 6_000
    second_result = "tool-result-secret-b-" * 6_000
    result_body = first_result + second_result
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "continue"}],
        model="backend-os-browser",
        target_tab_id=7,
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "electron_provider_mode": "electron",
            "electron_browser_host_enabled": True,
            "preferred_provider": "chatgpt",
            "backend_system_prompt_enabled": False,
            "gemini_prompt_profile_enabled": False,
            "qa_daemon_enabled": False,
        },
    )
    ctx.last_raw = result_body
    ctx.last_raw_is_tool_result = True
    ctx.tool_result_artifact_entries = [
        {
            "index": 1,
            "tool_call_id": "call-a",
            "tool_name": "read",
            "content": first_result,
        },
        {
            "index": 2,
            "tool_call_id": "call-b",
            "tool_name": "grep",
            "content": second_result,
        },
    ]

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "tool-result-secret" not in result.final_prompt
    assert "manifest_path=" in result.final_prompt
    assert result.tool_result_artifact_manifest_path
    assert result.tool_result_artifact_part_count > 1
    manifest = json.loads(Path(result.tool_result_artifact_manifest_path).read_text(encoding="utf-8"))
    assert manifest["total_chars"] == len(result_body)
    assert [item["tool_call_id"] for item in manifest["results"]] == ["call-a", "call-b"]
    assert [item["tool_name"] for item in manifest["results"]] == ["read", "grep"]
    assert "BackendOS will not choose or fetch a part automatically" in result.final_prompt


@pytest.mark.asyncio
async def test_correlated_chatgpt_tool_result_externalizes_after_broker_route(monkeypatch, tmp_path):
    engine = _minimal_engine()
    engine.tabs[7].provider = "chatgpt"
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setattr(prompt_builder, "get_route_mode_for_tab_or_settings", lambda *_args, **_kwargs: "electron")
    monkeypatch.setattr(prompt_builder, "get_route_mode_for_settings", lambda *_args, **_kwargs: "electron")
    monkeypatch.setattr(
        "bridge_core.tool_result_artifacts.artifacts_dir",
        lambda _job_id: tmp_path / "artifacts",
    )

    broker = DelegationBroker(str(tmp_path / "broker.json"))
    call = broker.register_direct_tool_call(
        call_id="call-large-result",
        job_id="chatgpt-job",
        provider_worker_id=7,
        provider="chatgpt",
        tool_name="read",
        arguments={"path": "README.md"},
        result_delivery_mode="browser_continuation",
    )
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: broker)
    monkeypatch.setattr(prompt_builder, "ensure_manual_client_tab_not_quarantined", lambda _tab_id: None)

    result_body = "correlated-tool-result-" * 12_000
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "tool_call_id": call.call_id, "content": result_body}],
        model="backend-os-tab-7",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "electron_provider_mode": "electron",
            "electron_browser_host_enabled": True,
            "preferred_provider": "chatgpt",
            "backend_system_prompt_enabled": False,
            "gemini_prompt_profile_enabled": False,
            "qa_daemon_enabled": False,
        },
    )
    ctx.last_raw = result_body
    ctx.last_raw_is_tool_result = True

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.target_tab_id == 7
    assert result.client_pacing_mode == "continuation"
    assert broker.get_direct_tool_call(call.call_id).status == "completed"
    assert "correlated-tool-result" not in result.final_prompt
    assert "manifest_path=" in result.final_prompt
    assert result.tool_result_artifact_part_count > 1


def test_prompt_trace_is_opt_in(monkeypatch):
    monkeypatch.delenv("BRIDGE_PROMPT_TRACE", raising=False)
    assert prompt_builder._prompt_trace_enabled() is False

    monkeypatch.setenv("BRIDGE_PROMPT_TRACE", "1")
    assert prompt_builder._prompt_trace_enabled() is True


@pytest.mark.asyncio
async def test_prompt_trace_emits_routing_metadata_without_plaintext(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(
        prompt_builder,
        "tab_grammar_signatures",
        {7: "protocol=True|batch=True|syntax=unicode_frame_v1"},
    )
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setenv("BRIDGE_PROMPT_TRACE", "true")

    log_lines = []
    trace_events = []
    trace_artifacts = []
    monkeypatch.setattr(prompt_builder, "log_to_file", log_lines.append)
    monkeypatch.setattr(prompt_builder, "log_prompt_trace", trace_events.append)
    monkeypatch.setattr(
        prompt_builder,
        "write_prompt_trace",
        lambda request_id, event: trace_artifacts.append((request_id, event))
        or "swarm/prompt-traces/req-test.json",
    )

    secret_user_text = "do not write this user content to the diagnostic log"
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": secret_user_text}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "override_client_instructions": False,
        },
    )
    ctx.last_raw = secret_user_text

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert len(trace_events) == 1
    payload = trace_events[0]
    trace_serialized = json.dumps(payload, ensure_ascii=True, sort_keys=True)

    assert secret_user_text not in trace_serialized
    assert trace_artifacts[0][0] == ctx.request_id
    assert trace_artifacts[0][1]["final_prompt"]["sha256"] == payload["final_prompt"]["sha256"]
    assert payload["version"] == 1
    assert payload["tab_id"] == 7
    assert payload["actual_enqueue_tab_id"] == 7
    assert payload["is_new_tab"] is False
    assert payload["tools_changed"] is False
    assert payload["tool_count"] == 0
    assert payload["prompt_triggers"] == []
    assert payload["final_prompt_mode"] == "turn_only"
    assert payload["initial_system_prompt"]["bytes"] == 0
    assert payload["tool_guidance"]["bytes"] == 0
    assert payload["final_prompt"]["bytes"] == len(result.final_prompt.encode("utf-8"))
    assert payload["final_prompt"]["sha256"] == hashlib.sha256(
        result.final_prompt.encode("utf-8")
    ).hexdigest()
    assert payload["final_prompt_markers"]["turn_input"] is False
    assert payload["settings"]["use_native_grammar_protocol"] is True
    assert payload["settings"]["use_native_grammar_batch_mode"] is True
    assert payload["settings"]["native_grammar_syntax_version"] == "unicode_frame_v1"
    assert payload["settings"]["override_client_instructions"] is False


@pytest.mark.asyncio
async def test_explicit_tab_prompt_policy_can_skip_initial_contract(monkeypatch):
    engine = _minimal_engine()
    engine.tabs[7].include_system_prompt = False
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: "old-signature"})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    calls = {"system": 0, "tools": 0}

    def build_system(*_args, **_kwargs):
        calls["system"] += 1
        return "must not be injected"

    def build_tools(*_args, **_kwargs):
        calls["tools"] += 1
        return "must not be injected"

    monkeypatch.setattr(prompt_builder, "build_initial_system_prompt", build_system)
    monkeypatch.setattr(prompt_builder, "build_tool_guidance", build_tools)

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "continue this session"}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={"inject_line_numbers": False},
    )
    ctx.last_raw = "continue this session"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == "continue this session"
    assert calls == {"system": 0, "tools": 0}


@pytest.mark.asyncio
async def test_client_override_is_delivered_when_client_opted_out_of_general_contract(monkeypatch):
    """A Dashboard override is explicit, while the tab opt-out still blocks tools/persona."""
    engine = _minimal_engine()
    engine.tabs[7].include_system_prompt = False
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setattr(
        prompt_builder,
        "build_tool_guidance",
        lambda _tools, **_kwargs: (_ for _ in ()).throw(AssertionError("opted-out tab must not receive tool guidance")),
    )

    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "Original client instruction"},
            {"role": "user", "content": "continue this session"},
        ],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": True,
            "backend_system_prompt": "Backend persona must remain opted out.",
            "override_client_instructions": True,
            "client_override_prompt": "Use the Dashboard override.",
        },
    )
    MessageNormalizer.format_chat_history(ctx)

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "Use the Dashboard override." in result.final_prompt
    assert "Original client instruction" not in result.final_prompt
    assert "Backend persona must remain opted out." not in result.final_prompt
    assert "[AVAILABLE TOOLS]" not in result.final_prompt
    assert result.final_prompt.endswith("[TURN INPUT]\ncontinue this session")


    # A stable override is delivered once, rather than being repeated on every
    # user turn in the same browser conversation.
    repeat_ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "follow-up"}],
        model="backend-os-browser",
        tools=[],
        bridge_settings=ctx.bridge_settings,
    )
    MessageNormalizer.format_chat_history(repeat_ctx)
    repeat = await prompt_builder.PromptBuilder.build_final_payload(repeat_ctx, client=None)
    assert repeat.final_prompt == "follow-up"

    # Editing the override is an explicit new instruction transition and must
    # be delivered once to this already-initialized tab.
    changed_ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "Original client instruction"},
            {"role": "user", "content": "apply the revised policy"},
        ],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            **ctx.bridge_settings,
            "client_override_prompt": "Use the revised Dashboard override.",
        },
    )
    MessageNormalizer.format_chat_history(changed_ctx)
    changed = await prompt_builder.PromptBuilder.build_final_payload(changed_ctx, client=None)
    assert "Use the revised Dashboard override." in changed.final_prompt
    assert "Use the Dashboard override." not in changed.final_prompt
    assert "Original client instruction" not in changed.final_prompt

    # A real disabled turn clears the in-memory delivery marker. Re-enabling
    # the same saved content must therefore deliver it once again.
    disabled_ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "use normal client behavior"}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            **changed_ctx.bridge_settings,
            "override_client_instructions": False,
        },
    )
    MessageNormalizer.format_chat_history(disabled_ctx)
    disabled = await prompt_builder.PromptBuilder.build_final_payload(disabled_ctx, client=None)
    assert disabled.final_prompt == "use normal client behavior"
    assert prompt_builder.tab_client_override_signatures == {}

    reenabled_ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "apply the restored policy"}],
        model="backend-os-browser",
        tools=[],
        bridge_settings=changed_ctx.bridge_settings,
    )
    MessageNormalizer.format_chat_history(reenabled_ctx)
    reenabled = await prompt_builder.PromptBuilder.build_final_payload(reenabled_ctx, client=None)
    assert "Use the revised Dashboard override." in reenabled.final_prompt
    assert reenabled.final_prompt.endswith("[TURN INPUT]\napply the restored policy")


@pytest.mark.asyncio
async def test_provider_client_override_is_delivered_when_client_opted_out_of_general_contract(monkeypatch):
    """Provider override must survive the tab-level persona/tool opt-out boundary."""
    engine = _minimal_engine()
    engine.tabs[7].include_system_prompt = False
    engine.tabs[7].provider = "gemini"
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setattr(
        prompt_builder,
        "build_tool_guidance",
        lambda _tools, **_kwargs: (_ for _ in ()).throw(AssertionError("opted-out tab must not receive tool guidance")),
    )

    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "Original client instruction"},
            {"role": "user", "content": "continue this session"},
        ],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": True,
            "backend_system_prompt": "Shared persona must remain opted out.",
            "override_client_instructions": True,
            "client_override_prompt": "Shared client override must not leak.",
            "provider_prompt_overrides": {
                "gemini": {
                    "enabled": True,
                    "backend_system_prompt": "Gemini persona must remain opted out.",
                    "client_override_prompt": "Use the Gemini-specific client override.",
                },
            },
        },
    )
    MessageNormalizer.format_chat_history(ctx)

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "Use the Gemini-specific client override." in result.final_prompt
    assert "Shared client override must not leak." not in result.final_prompt
    assert "Original client instruction" not in result.final_prompt
    assert "Shared persona must remain opted out." not in result.final_prompt
    assert "Gemini persona must remain opted out." not in result.final_prompt
    assert "[AVAILABLE TOOLS]" not in result.final_prompt
    assert result.final_prompt.endswith("[TURN INPUT]\ncontinue this session")


@pytest.mark.asyncio
async def test_client_override_replaces_roles_and_preserves_opted_in_tool_contract(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setattr(
        prompt_builder,
        "build_tool_guidance",
        lambda _tools, **_kwargs: "[AVAILABLE TOOLS]\n- read_files\n\n[EXPECTED BEHAVIOR]\nwire contract",
    )

    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "system",
                "content": (
                    "Original system instruction\n"
                    "Workspace: C:\\Users\\NCO\\workspace\n"
                    "Web GUI URL: http://127.0.0.1:3000/chat#/workspace\n"
                    "Do not keep this original behavior."
                ),
            },
            {"role": "developer", "content": "Original developer instruction"},
            {"role": "user", "content": "inspect the project"},
        ],
        model="backend-os-browser",
        tools=[{"type": "function", "function": {"name": "read_files"}}],
        bridge_settings={
            "inject_line_numbers": False,
            "override_client_instructions": True,
            "client_override_prompt": "Use only the Dashboard instruction.",
        },
    )
    MessageNormalizer.format_chat_history(ctx)

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "Use only the Dashboard instruction." in result.final_prompt
    assert "Original system instruction" not in result.final_prompt
    assert r"C:\Users\NCO\workspace" in result.final_prompt
    assert "http://127.0.0.1:3000/chat#/workspace" in result.final_prompt
    assert "Do not keep this original behavior." not in result.final_prompt
    assert "Original developer instruction" not in result.final_prompt
    assert "[AVAILABLE TOOLS]\n- read_files" in result.final_prompt
    assert result.final_prompt.endswith("[TURN INPUT]\ninspect the project")


@pytest.mark.asyncio
async def test_detected_image_adds_generic_plain_text_policy(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    content = [
        {"type": "text", "text": "phân tích ảnh"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": content}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={"inject_line_numbers": False},
    )
    ctx.last_raw = content

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "[3RD_PARTY_IMAGE: data:image/png;base64,QUJD]" in result.final_prompt
    assert prompt_builder.IMAGE_ANALYSIS_POLICY in result.final_prompt
    assert "answer the image part in plain text" in result.final_prompt
    assert "image/file-reading tool" in result.final_prompt
    assert "Other non-image tools remain allowed when needed." in result.final_prompt


@pytest.mark.asyncio
async def test_disabled_image_policy_keeps_image_marker_without_policy(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    content = [
        {"type": "text", "text": "phân tích ảnh"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": content}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "image_analysis_policy_enabled": False,
        },
    )
    ctx.last_raw = content

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "[3RD_PARTY_IMAGE: data:image/png;base64,QUJD]" in result.final_prompt
    assert prompt_builder.IMAGE_ANALYSIS_POLICY not in result.final_prompt


@pytest.mark.asyncio
async def test_tool_description_change_rebuilds_guidance(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    original_tools = [
        {
            "type": "function",
            "function": {
                "name": "lookup",
                "description": "Find an item",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    changed_tools = [
        {
            "type": "function",
            "function": {
                "name": "lookup",
                "description": "Find an item by its exact identifier",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    monkeypatch.setattr(
        prompt_builder,
        "tab_tool_signatures",
        {7: prompt_builder.get_tool_signature(original_tools)},
    )
    monkeypatch.setattr(prompt_builder, "build_initial_system_prompt", lambda *_args, **_kwargs: "")
    guidance_calls = []

    def build_tools(tools, **_kwargs):
        guidance_calls.append(tools)
        return "[UPDATED TOOL GUIDANCE]"

    monkeypatch.setattr(prompt_builder, "build_tool_guidance", build_tools)

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "hi"}],
        model="backend-os-browser",
        tools=changed_tools,
        bridge_settings={"inject_line_numbers": False},
    )
    ctx.last_raw = "hi"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert ctx.tools_changed is True
    assert guidance_calls == [changed_tools]
    assert "[UPDATED TOOL GUIDANCE]" in result.final_prompt


@pytest.mark.asyncio
async def test_role_based_client_instructions_keep_tool_contract_and_turn_input(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})
    monkeypatch.setattr(
        prompt_builder,
        "build_tool_guidance",
        lambda _tools, **_kwargs: "[AVAILABLE TOOLS]\n- read_files\n\n[EXPECTED BEHAVIOR]\nwire contract",
    )

    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "system",
                "content": (
                    "Use tools deliberately.\n"
                    "Working directory: C:\\Users\\NCO\\workspace.\n\n"
                    "Prefer concise reports."
                ),
            },
            {"role": "user", "content": "inspect the project"},
        ],
        model="backend-os-browser",
        tools=[{"type": "function", "function": {"name": "read_files"}}],
        bridge_settings={"inject_line_numbers": False},
    )
    ctx.system_msg = ctx.messages[0]["content"]
    ctx.last_raw = "inspect the project"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert "[USER-DEFINED PERSONA & BEHAVIOR]" in result.final_prompt
    assert "Use tools deliberately." in result.final_prompt
    assert "Prefer concise reports." in result.final_prompt
    assert "[AVAILABLE TOOLS]\n- read_files\n\n[EXPECTED BEHAVIOR]\nwire contract" in result.final_prompt
    assert "[TURN INPUT]\ninspect the project" in result.final_prompt


@pytest.mark.asyncio
async def test_hijacked_turn_does_not_reinject_worker_directive(monkeypatch):
    engine = _minimal_engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "get_target_tab_id", lambda *_args, **_kwargs: _async_value(7))
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {7: prompt_builder.get_tool_signature([])})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {7: (99, "sub-test123")})

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "content": "tool result"}],
        model="backend-os-browser",
        tools=[],
        bridge_settings={"inject_line_numbers": False},
    )
    ctx.last_raw = "tool result"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.is_hijacked is True
    assert result.final_prompt == "tool result"
    assert "WORKER MODE" not in result.final_prompt


@pytest.mark.asyncio
async def test_chatgpt_electron_uses_connector_prompt_while_other_routes_keep_grammar_snapshot(monkeypatch):
    engine = _minimal_engine(7)
    engine.tabs[7].provider = "deepseek"
    engine.tabs[7].registration_kind = "client"
    engine.tabs[7].include_system_prompt = True
    engine.tabs[8] = SwarmTab(
        tab_id=8,
        role="backend-os-browser",
        last_seen=0.0,
        provider="deepseek",
        registration_kind="electron",
        include_system_prompt=True,
    )
    engine.tabs[9] = SwarmTab(
        tab_id=9,
        role="backend-os-browser",
        last_seen=0.0,
        provider="chatgpt",
        registration_kind="electron",
        include_system_prompt=True,
    )
    engine.tabs[10] = SwarmTab(
        tab_id=10,
        role="backend-os-browser",
        last_seen=0.0,
        provider="chatgpt",
        registration_kind="client",
        include_system_prompt=True,
    )
    engine.tabs[11] = SwarmTab(
        tab_id=11,
        role="backend-os-browser",
        last_seen=0.0,
        provider="gemini",
        registration_kind="electron",
        include_system_prompt=True,
    )
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "tab_client_override_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    # Simulate a Dashboard write after Gateway captured the request. The
    # active request must keep its original Unicode Frame + Batch snapshot
    # even though a fresh global read would now select Standard/direct mode.
    later_global = {
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": False,
        "native_grammar_syntax_version": "standard",
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "qa_daemon_enabled": False,
    }
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: later_global,
    )

    request_snapshot = {
        "inject_line_numbers": False,
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": True,
        "native_grammar_syntax_version": "unicode_frame_v1",
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "qa_daemon_enabled": False,
        "backend_system_prompt_enabled": False,
        "gemini_prompt_profile_enabled": False,
        "tool_result_grammar_reminder_prompt": "[Tool grammar reminder] use the active grammar.",
    }
    tools = [
        {
            "type": "function",
            "function": {
                "name": "demo",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {"type": "string"},
                        }
                    },
                },
            },
        }
    ]

    async def render(tab_id):
        ctx = PipelineContext(
            request=None,
            messages=[{"role": "user", "content": "inspect"}],
            model=f"backend-os-tab-{tab_id}",
            tools=tools,
            bridge_settings=dict(request_snapshot),
        )
        ctx.last_raw = "inspect"
        ctx.tool_result_grammar_reminder_enabled = True
        return await prompt_builder.PromptBuilder.build_final_payload(
            ctx,
            client=None,
        )

    extension = await render(7)
    electron_deepseek = await render(8)
    electron_chatgpt = await render(9)
    extension_chatgpt = await render(10)
    electron_gemini = await render(11)

    assert extension.route_mode == "extension"
    assert electron_deepseek.route_mode == "electron"
    assert electron_chatgpt.route_mode == "electron"
    assert extension_chatgpt.route_mode == "extension"
    assert electron_gemini.route_mode == "electron"
    assert extension.final_prompt == electron_deepseek.final_prompt
    assert extension.final_prompt == extension_chatgpt.final_prompt
    assert extension.final_prompt == electron_gemini.final_prompt
    assert 'NativeOpen ::= "⟶tool " ToolName' in extension.final_prompt
    assert "RESULT CONTEXT: ⟶tool_result <tool_name> ... ⟵" in extension.final_prompt
    assert "[Tool grammar reminder] use the active grammar." in extension.final_prompt
    assert "direct path=value assignments" not in extension.final_prompt
    assert ":::tool <tool_name>" not in extension.final_prompt
    assert "<array_field>=＠" in extension.final_prompt
    assert "＋<item>" in extension.final_prompt
    assert "standalone －" in extension.final_prompt
    assert electron_chatgpt.final_prompt == "inspect"
    assert "[AVAILABLE TOOLS]" not in electron_chatgpt.final_prompt
    assert "[EXPECTED BEHAVIOR]" not in electron_chatgpt.final_prompt
    assert "EBNF Grammar:" not in electron_chatgpt.final_prompt
    assert "NativeOpen ::=" not in electron_chatgpt.final_prompt
    assert "[Tool grammar reminder]" not in electron_chatgpt.final_prompt


async def _async_value(value):
    return value
