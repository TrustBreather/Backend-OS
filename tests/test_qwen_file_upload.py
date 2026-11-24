import pytest
import threading

from bridge_core.pipeline import context, prompt_builder
import swarm_engine as swarm_engine_module
from bridge_core.pipeline.message_normalizer import MessageNormalizer
from bridge_core.settings_manager import (
    is_qwen_file_upload_enabled,
    is_qwen_multi_block_tool_enabled,
)
from bridge_core.prompt_formatter import build_companion_artifacts
from swarm.endpoints import _pending_task_response
from swarm_engine import SwarmEngine, SwarmTab


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_prompt_builder_omits_textual_contracts_when_qwen_file_upload_enabled(monkeypatch):
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {
        910004: SwarmTab(
            tab_id=910004,
            role="electron_qwen",
            last_seen=0.0,
            provider="qwen",
            include_system_prompt=True,
            registration_kind="electron",
        )
    }
    engine.pending_injections = {}
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(
        prompt_builder,
        "get_target_tab_id",
        lambda *_args, **_kwargs: _async_value(910004),
    )
    monkeypatch.setattr(prompt_builder, "initiated_tabs", set())
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = context.PipelineContext(
        request=None,
        request_id="req_qwen_upload_1",
        body={},
        system_msg="You are Cline, an AI coding agent.",
        messages=[
            {"role": "system", "content": "You are Cline, an AI coding agent."},
            {"role": "user", "content": "hi qwen"},
        ],
        model="backend-os-browser",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_files",
                    "description": "Read file contents",
                    "parameters": {"type": "object", "properties": {"paths": {"type": "array"}}},
                },
            }
        ],
        bridge_settings={
            "inject_line_numbers": False,
            "backend_system_prompt_enabled": False,
            "qwen_file_upload_enabled": True,
            "qwen_multi_block_tool_enabled": True,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
        },
    )
    ctx.route_mode = "electron"
    ctx.effective_provider = "qwen"
    MessageNormalizer.format_chat_history(ctx)
    ctx.last_raw = "hi qwen"

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    # When Qwen file upload mode is enabled, textual tool catalog is omitted
    # because tools, grammar, and prompt are uploaded as separate runtime files.
    assert "[AVAILABLE TOOLS]" not in result.final_prompt
    assert "⟶tool" not in result.final_prompt
    assert "You are Cline, an AI coding agent." in result.final_prompt
    assert "hi qwen" in result.final_prompt

    # Business Logic invariant: Qwen file upload MUST preserve MCP Scanner tools
    # in provider_tools and companion artifacts, NOT suppress them.
    provider_tool_names = [t["function"]["name"] for t in result.provider_tools]
    assert "read_files" in provider_tool_names
    assert "backendos_mcp_search" in provider_tool_names
    assert "backendos_mcp_get_schema" in provider_tool_names
    assert "backendos_mcp_call" in provider_tool_names

    companion_tools, companion_grammar = build_companion_artifacts(
        result.provider_tools,
        settings=ctx.bridge_settings,
        request_id=ctx.request_id,
    )
    assert "tool_count=4" in companion_tools or "tool_count=5" in companion_tools
    assert "backendos_mcp_search" in companion_tools
    assert "backendos_mcp_call" in companion_tools
    assert "[JSON_SCHEMAS]" not in companion_tools
    assert "--- JSON SCHEMA SPECIFICATION ---" not in companion_tools
    assert "backendos_mcp_search" in companion_grammar
    assert "backendos_mcp_call" in companion_grammar


def test_pending_task_response_preserves_qwen_file_upload_and_companion_artifacts():
    task = {
        "prompt": "Test Qwen prompt",
        "client_job_id": "job_qwen_123",
        "qwen_file_upload_enabled": True,
        "qwen_multi_block_tool_enabled": True,
        "companion_tools_content": "RUNTIME TOOL DEFINITIONS\ntool_count=2",
        "companion_grammar_content": "EBNF Grammar:\nActionBlock",
        "provider_model": "qwen4-max",
    }
    response = _pending_task_response(task, tab_id=910004)

    assert response["qwen_file_upload_enabled"] is True
    assert response["qwen_multi_block_tool_enabled"] is True
    assert response["companion_tools_content"] == "RUNTIME TOOL DEFINITIONS\ntool_count=2"
    assert response["companion_grammar_content"] == "EBNF Grammar:\nActionBlock"
    assert response["provider_model"] == "qwen4-max"


def test_swarm_engine_qwen_file_upload_propagation():
    assert is_qwen_file_upload_enabled(None) is True
    assert is_qwen_file_upload_enabled({}) is True
    assert is_qwen_file_upload_enabled({"qwen_file_upload_enabled": False}) is False

    engine = SwarmEngine()
    settings = {
        "qwen_file_upload_enabled": True,
        "qwen_multi_block_tool_enabled": True,
    }
    assert is_qwen_file_upload_enabled(settings) is True
    assert is_qwen_multi_block_tool_enabled(settings) is True

    engine.tabs[910004] = SwarmTab(
        tab_id=910004,
        role="electron_qwen",
        last_seen=0.0,
        provider="qwen",
        include_system_prompt=True,
        registration_kind="electron",
    )

    result = engine.enqueue_external_task(
        tab_id=910004,
        text="hello qwen",
        client_job_id="client_job_qwen_1",
        qwen_file_upload_enabled=True,
        qwen_multi_block_tool_enabled=True,
        companion_tools_content="companion tools",
        companion_grammar_content="companion grammar",
    )
    assert result["status"] == "ok"

    worker_task = engine.pending_injections[910004][0]
    worker_response = _pending_task_response(worker_task, tab_id=910004)
    assert worker_response["qwen_file_upload_enabled"] is True
    assert worker_response["qwen_multi_block_tool_enabled"] is True
    assert worker_response["companion_tools_content"] == "companion tools"
    assert worker_response["companion_grammar_content"] == "companion grammar"
