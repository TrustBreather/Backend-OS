import threading

import pytest

import bridge_core.pipeline.prompt_builder as prompt_builder
import openai_bridge
import swarm_engine as swarm_engine_module
from bridge_core.pipeline.context import PipelineContext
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

    def build_tools(tools):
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


async def _async_value(value):
    return value
