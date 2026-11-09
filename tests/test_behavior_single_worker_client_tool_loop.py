# tests/test_behavior_single_worker_client_tool_loop.py
"""Test Phase G2: Single worker, client-owned tool loop with exact correlation and resumption."""

import json
import pytest
import asyncio
from types import SimpleNamespace
from fastapi import HTTPException
from unittest.mock import AsyncMock, patch

from bridge_core.behavior import (
    get_delegation_broker,
    reset_delegation_broker,
    ToolCallEnvelope,
    ToolResultEnvelope,
)
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.prompt_builder import (
    PromptBuilder,
    STANDALONE_BOUNDARY_GRACE_REMINDER,
)
from bridge_core.pipeline.stream_orchestrator import _register_emitted_client_tool
from mcp_core.mcp_protocol import handle_mcp_jsonrpc


@pytest.fixture(autouse=True)
def clean_broker():
    reset_delegation_broker()
    yield
    reset_delegation_broker()


def test_single_worker_client_tool_call_registration_and_correlation():
    broker = get_delegation_broker()
    root = broker.create_root_session(
        owner_type="client_harness",
        hub_tab_id=100,
    )
    lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-worker-abc",
        provider="deepseek",
        provider_worker_id=200,
    )

    assert root.status == "waiting_worker"
    assert lease.state == "running"

    # Step 1: Worker emits client-owned tool call 'read_file'
    emitted_call_id = _register_emitted_client_tool(
        job_id="sub-worker-abc",
        tool_name="read_file",
        tool_args='{"path": "README.md"}',
    )

    assert emitted_call_id.startswith("call_")
    updated_lease = broker.get_worker_lease(lease.worker_session_id)
    assert updated_lease.state == "waiting_client_tool"
    assert emitted_call_id in updated_lease.pending_call_ids
    assert broker.get_root_session(root.root_session_id).status == "waiting_tool"

    # Step 2: Client sends continuation request with role=tool and matching tool_call_id
    continuation_messages = [
        {"role": "user", "content": "Check project readme"},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": emitted_call_id,
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path": "README.md"}'}
        }]},
        {"role": "tool", "tool_call_id": emitted_call_id, "content": "# Project Title\nWelcome."}
    ]

    ctx = PipelineContext(
        request=None,
        messages=continuation_messages,
        model="gpt-4o",
        stream=True,
        tools=[{"type": "function", "function": {"name": "read_file", "parameters": {}}}],
    )
    ctx.bridge_settings = {
        "electron_browser_host_enabled": True,
        "chatgpt_hub_enabled": True,
        "electron_provider_mode": "electron",
        "preferred_provider": "deepseek",
        "inject_line_numbers": False,
    }

    mock_client = AsyncMock()

    # Run PromptBuilder.build_final_payload
    import asyncio
    ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, mock_client))

    # Assert that PromptBuilder correlated the tool_call_id directly to the worker tab!
    assert ctx.target_tab_id == 200, f"Expected worker tab 200, got {ctx.target_tab_id}"

    # Assert that the tool result was registered in the broker and worker resumed to 'running'
    resumed_lease = broker.get_worker_lease(lease.worker_session_id)
    assert resumed_lease.state == "running"
    assert emitted_call_id not in resumed_lease.pending_call_ids
    assert broker.get_root_session(root.root_session_id).status == "active"

    # Step 3: Worker completes and calls swarmExternalHarvest
    broker.complete_worker_lease(lease.worker_session_id, result_id="harvest-123")
    final_lease = broker.get_worker_lease(lease.worker_session_id)
    assert final_lease.state == "completed"
    assert final_lease.result_id == "harvest-123"


def test_parallel_multiple_client_tool_calls_continuation():
    import asyncio
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness", hub_tab_id=100)
    lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-worker-parallel",
        provider="gemini",
        provider_worker_id=301,
    )

    # Worker emits two parallel tool calls
    call1_id = _register_emitted_client_tool(
        job_id="sub-worker-parallel",
        tool_name="read_file",
        tool_args='{"path": "a.txt"}',
    )
    call2_id = _register_emitted_client_tool(
        job_id="sub-worker-parallel",
        tool_name="read_file",
        tool_args='{"path": "b.txt"}',
    )

    lease_state = broker.get_worker_lease(lease.worker_session_id)
    assert call1_id in lease_state.pending_call_ids
    assert call2_id in lease_state.pending_call_ids
    assert lease_state.state == "waiting_client_tool"

    # Client returns BOTH tool outputs in the continuation turn
    messages = [
        {"role": "user", "content": "Read a and b"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": call1_id, "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}},
            {"id": call2_id, "type": "function", "function": {"name": "read_file", "arguments": '{"path": "b.txt"}'}},
        ]},
        {"role": "tool", "tool_call_id": call1_id, "content": "Content of a"},
        {"role": "tool", "tool_call_id": call2_id, "content": "Content of b"},
    ]

    ctx = PipelineContext(
        request=None,
        messages=messages,
        model="gpt-4o",
        stream=True,
    )
    ctx.bridge_settings = {
        "electron_browser_host_enabled": True,
        "chatgpt_hub_enabled": True,
        "electron_provider_mode": "electron",
        "preferred_provider": "gemini",
        "inject_line_numbers": False,
    }

    mock_client = AsyncMock()
    ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, mock_client))

    assert ctx.target_tab_id == 301
    resumed_lease = broker.get_worker_lease(lease.worker_session_id)
    # Both calls delivered -> pending_call_ids empty -> worker resumed to running
    assert len(resumed_lease.pending_call_ids) == 0
    assert resumed_lease.state == "running"
    assert broker.get_tool_result(call1_id).output == "Content of a"
    assert broker.get_tool_result(call2_id).output == "Content of b"


def test_hub_disabled_does_not_correlate_tool_continuation():
    import asyncio
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness", hub_tab_id=100)
    lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-worker-disabled",
        provider="gemini",
        provider_worker_id=302,
    )
    call_id = _register_emitted_client_tool(
        job_id="sub-worker-disabled",
        tool_name="read_file",
        tool_args='{"path": "c.txt"}',
    )

    # When chatgpt_hub_enabled is FALSE:
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "tool_call_id": call_id, "content": "data"}],
        model="gpt-4o",
        stream=True,
    )
    ctx.bridge_settings = {
        "electron_browser_host_enabled": True,
        "chatgpt_hub_enabled": False,  # DISABLED!
        "electron_provider_mode": "electron",
        "preferred_provider": "gemini",
    }

    mock_client = AsyncMock()
    with patch("bridge_core.pipeline.prompt_builder.get_target_tab_id", new=AsyncMock(return_value=99)):
        ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, mock_client))

    # Must NOT correlate to 302, must use standard route 99!
    assert ctx.target_tab_id == 99
    # The broker lease must NOT be updated because hub was disabled
    assert call_id in broker.get_worker_lease(lease.worker_session_id).pending_call_ids


def test_electron_launcher_opt_out_ignores_stale_hub_flag(monkeypatch):
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness", hub_tab_id=100)
    lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-worker-stale-hub",
        provider="gemini",
        provider_worker_id=303,
    )
    call_id = _register_emitted_client_tool(
        job_id="sub-worker-stale-hub",
        tool_name="read_file",
        tool_args='{"path": "stale.txt"}',
    )

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "tool_call_id": call_id, "content": "data"}],
        model="gpt-4o",
        stream=True,
    )
    ctx.bridge_settings = {
        "electron_browser_host_enabled": True,
        "chatgpt_hub_enabled": True,
        "electron_provider_mode": "electron",
        "preferred_provider": "gemini",
    }
    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "0")

    with patch(
        "bridge_core.pipeline.prompt_builder.get_target_tab_id",
        new=AsyncMock(return_value=99),
    ) as target_resolver:
        ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))

    assert ctx.route_mode == "extension"
    assert ctx.target_tab_id == 99
    target_resolver.assert_awaited_once()
    assert call_id in broker.get_worker_lease(lease.worker_session_id).pending_call_ids
    assert broker.get_tool_result(call_id) is None


def _continuation_context(tool_messages, model="gpt-4o"):
    ctx = PipelineContext(request=None, messages=[{"role": "user", "content": "Run tools"}, *tool_messages],
                          model=model, stream=True)
    ctx.bridge_settings = {
        "chatgpt_hub_enabled": True,
        "electron_browser_host_enabled": True,
        "electron_provider_mode": "electron",
        "preferred_provider": "gemini",
    }
    return ctx


def _register_continuation_call(broker, root_id, lease_id, call_id):
    broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root_id, worker_session_id=lease_id,
        call_id=call_id, tool_name="read_file"
    ))


def test_mixed_worker_continuation_rejected_without_partial_delivery():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness")
    gemini = broker.create_worker_lease(root.root_session_id, "job-mixed-g", "gemini", 333)
    deepseek = broker.create_worker_lease(root.root_session_id, "job-mixed-d", "deepseek", 334)
    _register_continuation_call(broker, root.root_session_id, gemini.worker_session_id, "call-mixed-g")
    _register_continuation_call(broker, root.root_session_id, deepseek.worker_session_id, "call-mixed-d")

    ctx = _continuation_context([
        {"role": "tool", "tool_call_id": "call-mixed-g", "content": "gemini output"},
        {"role": "tool", "tool_call_id": "call-mixed-d", "content": "deepseek output"},
    ])
    with pytest.raises(HTTPException) as caught:
        asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))
    assert caught.value.status_code == 409
    assert caught.value.detail["code"] == "TOOL_CONTINUATION_CONFLICT"
    assert broker.get_tool_result("call-mixed-g") is None
    assert broker.get_tool_result("call-mixed-d") is None
    assert broker.get_worker_lease(gemini.worker_session_id).pending_call_ids == ["call-mixed-g"]
    assert broker.get_worker_lease(deepseek.worker_session_id).pending_call_ids == ["call-mixed-d"]


def test_unknown_call_and_explicit_wrong_tab_fail_closed():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness")
    lease = broker.create_worker_lease(root.root_session_id, "job-tab-check", "gemini", 335)
    _register_continuation_call(broker, root.root_session_id, lease.worker_session_id, "call-tab-check")

    for messages, model in (
        ([{"role": "tool", "tool_call_id": "unknown-call", "content": "x"}], "gpt-4o"),
        ([{"role": "tool", "tool_call_id": "call-tab-check", "content": "x"}], "backend-os-tab-999"),
    ):
        with pytest.raises(HTTPException) as caught:
            asyncio.run(PromptBuilder.build_final_payload(_continuation_context(messages, model), AsyncMock()))
        assert caught.value.status_code == 409
        assert broker.get_tool_result("call-tab-check") is None
        assert broker.get_worker_lease(lease.worker_session_id).pending_call_ids == ["call-tab-check"]


def test_unknown_call_can_bypass_hub_broker_only_with_explicit_direct_tab():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness")
    lease = broker.create_worker_lease(root.root_session_id, "job-direct-bypass", "gemini", 337)
    _register_continuation_call(
        broker,
        root.root_session_id,
        lease.worker_session_id,
        "call-still-pending",
    )

    ctx = _continuation_context(
        [{"role": "tool", "tool_call_id": "direct-provider-call", "content": "ok"}],
        "backend-os-tab-777",
    )
    ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))

    assert ctx.target_tab_id == 777
    assert broker.get_tool_result("call-still-pending") is None
    assert broker.get_worker_lease(lease.worker_session_id).pending_call_ids == ["call-still-pending"]


def test_direct_electron_tool_continuation_correlates_without_worker_lease():
    broker = get_delegation_broker()
    call_id = _register_emitted_client_tool(
        job_id="req-direct-electron",
        tool_name="read_file",
        tool_args='{"path": "README.md"}',
        direct_tab_id=910002,
    )

    direct_call = broker.get_direct_tool_call(call_id)
    assert direct_call is not None
    assert direct_call.provider_worker_id == 910002
    assert direct_call.status == "emitted"

    ctx = _continuation_context([
        {"role": "tool", "tool_call_id": call_id, "content": "README contents"},
    ], model="deepseek_headless")
    with patch(
        "bridge_core.pipeline.prompt_builder.get_target_tab_id",
        new=AsyncMock(side_effect=AssertionError("direct continuation must not reroute")),
    ) as target_resolver:
        ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))

    assert ctx.target_tab_id == 910002
    assert ctx.client_pacing_mode == "continuation"
    target_resolver.assert_not_awaited()
    assert broker.get_direct_tool_call(call_id).status == "completed"

    with pytest.raises(HTTPException) as caught:
        asyncio.run(PromptBuilder.build_final_payload(_continuation_context([
            {"role": "tool", "tool_call_id": call_id, "content": "duplicate"},
        ], model="deepseek_headless"), AsyncMock()))
    assert caught.value.status_code == 409
    assert caught.value.detail["code"] == "TOOL_CONTINUATION_CONFLICT"


@pytest.mark.parametrize("standalone_boundary_grace", [False, True])
def test_direct_tool_result_boundary_reminder_is_correlated_to_grace_call(
    standalone_boundary_grace,
):
    broker = get_delegation_broker()
    call_id = _register_emitted_client_tool(
        job_id="req-direct-boundary-reminder",
        tool_name="read_file",
        tool_args='{"path": "README.md"}',
        direct_tab_id=910004,
        standalone_boundary_grace=standalone_boundary_grace,
    )

    direct_call = broker.get_direct_tool_call(call_id)
    assert direct_call is not None
    assert direct_call.standalone_boundary_grace is standalone_boundary_grace

    ctx = _continuation_context(
        [{"role": "tool", "tool_call_id": call_id, "content": "README contents"}],
        model="deepseek_headless",
    )
    ctx.bridge_settings["tool_result_grammar_reminder_enabled"] = False
    ctx.last_raw = "README contents"
    with patch(
        "bridge_core.pipeline.prompt_builder.get_target_tab_id",
        new=AsyncMock(side_effect=AssertionError("direct continuation must not reroute")),
    ), patch(
        "bridge_core.pipeline.prompt_builder.get_route_mode_for_settings",
        return_value="electron",
    ):
        ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))

    if standalone_boundary_grace:
        assert ctx.final_prompt.endswith(STANDALONE_BOUNDARY_GRACE_REMINDER)
    else:
        assert STANDALONE_BOUNDARY_GRACE_REMINDER not in ctx.final_prompt


@pytest.mark.parametrize("standalone_boundary_grace", [False, True])
def test_delegated_tool_result_boundary_reminder_is_correlated_to_grace_call(
    standalone_boundary_grace,
):
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness")
    lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-delegated-boundary-reminder",
        provider="deepseek",
        provider_worker_id=910005,
    )
    call_id = _register_emitted_client_tool(
        job_id=lease.job_id,
        tool_name="read_file",
        tool_args='{"path": "README.md"}',
        standalone_boundary_grace=standalone_boundary_grace,
    )

    call_envelope = broker.get_tool_call(call_id)
    assert call_envelope is not None
    assert call_envelope.standalone_boundary_grace is standalone_boundary_grace

    ctx = _continuation_context(
        [{"role": "tool", "tool_call_id": call_id, "content": "README contents"}],
        model="gpt-4o",
    )
    ctx.bridge_settings["tool_result_grammar_reminder_enabled"] = False
    ctx.last_raw = "README contents"
    with patch(
        "bridge_core.pipeline.prompt_builder.get_target_tab_id",
        new=AsyncMock(side_effect=AssertionError("delegated continuation must not reroute")),
    ), patch(
        "bridge_core.pipeline.prompt_builder.get_route_mode_for_settings",
        return_value="electron",
    ), patch(
        "bridge_core.pipeline.prompt_builder.get_route_mode_for_tab_or_settings",
        return_value="electron",
    ):
        ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))

    assert ctx.target_tab_id == 910005
    if standalone_boundary_grace:
        assert ctx.final_prompt.endswith(STANDALONE_BOUNDARY_GRACE_REMINDER)
    else:
        assert STANDALONE_BOUNDARY_GRACE_REMINDER not in ctx.final_prompt


def test_direct_electron_tool_continuation_correlates_with_hub_disabled():
    broker = get_delegation_broker()
    call_id = _register_emitted_client_tool(
        job_id="req-direct-electron-hub-off",
        tool_name="read_file",
        tool_args='{"path": "README.md"}',
        direct_tab_id=910003,
    )

    ctx = _continuation_context([
        {"role": "tool", "tool_call_id": call_id, "content": "README contents"},
    ], model="gpt-4o")
    ctx.bridge_settings["chatgpt_hub_enabled"] = False
    ctx.bridge_settings["preferred_provider"] = "chatgpt"

    with patch(
        "bridge_core.pipeline.prompt_builder.get_target_tab_id",
        new=AsyncMock(side_effect=AssertionError("direct continuation must not reroute")),
    ) as target_resolver:
        ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))

    assert ctx.target_tab_id == 910003
    assert ctx.client_pacing_mode == "continuation"
    target_resolver.assert_not_awaited()
    assert broker.get_direct_tool_call(call_id).status == "completed"

    with pytest.raises(HTTPException) as caught:
        duplicate = _continuation_context([
            {"role": "tool", "tool_call_id": call_id, "content": "duplicate"},
        ], model="gpt-4o")
        duplicate.bridge_settings["chatgpt_hub_enabled"] = False
        duplicate.bridge_settings["preferred_provider"] = "chatgpt"
        asyncio.run(PromptBuilder.build_final_payload(duplicate, AsyncMock()))
    assert caught.value.status_code == 409
    assert caught.value.detail["code"] == "TOOL_CONTINUATION_CONFLICT"


def test_mcp_client_tool_round_trip_resumes_same_chatgpt_root(monkeypatch):
    broker = get_delegation_broker()
    root = broker.create_root_session(
        root_session_id="root-mcp-client-roundtrip",
        owner_type="client_harness",
        hub_tab_id=910105,
    )
    registry = broker.bind_client_tool_registry(
        job_id="job-mcp-client-roundtrip",
        provider_worker_id=910105,
        root_session_id=root.root_session_id,
        tools=[{
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read one file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            },
        }],
    )
    request = SimpleNamespace(
        headers={"x-root-session-id": root.root_session_id},
        query_params={},
    )
    appended = []
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.append_stream_log",
        lambda job_id, event: appended.append((job_id, event)) or True,
    )

    response = asyncio.run(handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "read_file",
                "arguments": {"path": "README.md"},
            },
        },
        request=request,
        profile="backendos_hub",
    ))
    ack = json.loads(response["result"]["content"][0]["text"])
    call_id = ack["call_id"]
    assert appended[0][0] == registry.job_id
    assert appended[0][1]["call_id"] == call_id
    assert appended[0][1]["kind"] == "tool_call"
    assert broker.get_direct_tool_call(call_id).status == "emitted"
    assert broker.get_root_session(root.root_session_id).status == "waiting_tool"

    ctx = _continuation_context([
        {"role": "tool", "tool_call_id": call_id, "content": "README contents"},
    ])
    with patch(
        "bridge_core.pipeline.prompt_builder.get_target_tab_id",
        new=AsyncMock(side_effect=AssertionError("MCP continuation must keep its bound ChatGPT tab")),
    ) as target_resolver:
        ctx = asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))

    assert ctx.target_tab_id == 910105
    target_resolver.assert_not_awaited()
    assert broker.get_direct_tool_call(call_id).status == "completed"
    assert broker.get_root_session(root.root_session_id).status == "active"
    assert broker.get_client_tool_registry_for_root(root.root_session_id).registry_id == registry.registry_id


def test_batch_with_stale_call_does_not_deliver_valid_call():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness")
    lease = broker.create_worker_lease(root.root_session_id, "job-stale", "gemini", 336)
    _register_continuation_call(broker, root.root_session_id, lease.worker_session_id, "call-valid")
    _register_continuation_call(broker, root.root_session_id, lease.worker_session_id, "call-stale")
    broker.deliver_tool_result(ToolResultEnvelope(
        root_session_id=root.root_session_id, worker_session_id=lease.worker_session_id,
        call_id="call-stale", output="first result"
    ))

    ctx = _continuation_context([
        {"role": "tool", "tool_call_id": "call-valid", "content": "valid result"},
        {"role": "tool", "tool_call_id": "call-stale", "content": "changed result"},
    ])
    with pytest.raises(HTTPException) as caught:
        asyncio.run(PromptBuilder.build_final_payload(ctx, AsyncMock()))
    assert caught.value.status_code == 409
    assert broker.get_tool_result("call-valid") is None
    assert broker.get_tool_result("call-stale").output == "first result"
    assert broker.get_worker_lease(lease.worker_session_id).pending_call_ids == ["call-valid"]
