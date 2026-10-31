# tests/test_behavior_single_worker_client_tool_loop.py
"""Test Phase G2: Single worker, client-owned tool loop with exact correlation and resumption."""

import json
import pytest
import asyncio
from fastapi import HTTPException
from unittest.mock import AsyncMock, patch

from bridge_core.behavior import (
    get_delegation_broker,
    reset_delegation_broker,
    ToolCallEnvelope,
    ToolResultEnvelope,
)
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.prompt_builder import PromptBuilder
from bridge_core.pipeline.stream_orchestrator import _register_emitted_client_tool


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
