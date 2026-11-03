# tests/test_behavior_canonical_contracts.py
"""Comprehensive contract tests for Behavior Layer Phase G1 canonical models and DelegationBroker."""

import os
import shutil
import tempfile
import pytest

from bridge_core.behavior.session_models import (
    RootInteractionSession,
    WorkerLease,
    ToolCallEnvelope,
    ToolResultEnvelope,
)
from bridge_core.behavior.delegation_broker import DelegationBroker


@pytest.fixture
def temp_broker():
    tmp_dir = tempfile.mkdtemp()
    persistence_file = os.path.join(tmp_dir, "behavior_sessions.json")
    broker = DelegationBroker(persistence_path=persistence_file)
    yield broker
    shutil.rmtree(tmp_dir, ignore_errors=True)


def test_session_and_envelope_serialization():
    root = RootInteractionSession(
        owner_type="client_harness",
        owner_id="test_client_1",
        entry_protocol="openai_chat_completions",
        connector_profile="backendos_hub",
        connector_name="Custom Native App",
    )
    data = root.model_dump()
    assert data["owner_type"] == "client_harness"
    assert data["connector_name"] == "Custom Native App"
    restored = RootInteractionSession.model_validate(data)
    assert restored.root_session_id == root.root_session_id

    lease = WorkerLease(
        root_session_id=root.root_session_id,
        job_id="sub-123456",
        provider="gemini",
        provider_worker_id=101,
    )
    lease_data = lease.model_dump()
    assert lease_data["provider"] == "gemini"
    restored_lease = WorkerLease.model_validate(lease_data)
    assert restored_lease.job_id == "sub-123456"

    call_env = ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_abc_123",
        tool_name="get_weather",
        arguments={"location": "Tokyo"},
    )
    call_data = call_env.model_dump()
    assert call_data["tool_name"] == "get_weather"
    assert call_data["arguments"] == {"location": "Tokyo"}

    res_env = ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_abc_123",
        status="completed",
        output="Sunny, 22C",
    )
    res_data = res_env.model_dump()
    assert res_data["output"] == "Sunny, 22C"
    assert res_data["is_error"] is False


def test_broker_lifecycle_and_multi_worker_leases(temp_broker):
    root = temp_broker.create_root_session(
        owner_type="client_harness",
        owner_id="harness_alpha",
        connector_name="Codex Native2",
    )
    assert root.status == "active"

    # Multi-worker fanout: lease Gemini and DeepSeek concurrently under same root
    lease_gemini = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-gemini-1",
        provider="gemini",
        provider_worker_id=201,
    )
    lease_deepseek = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-deepseek-2",
        provider="deepseek",
        provider_worker_id=202,
    )

    assert lease_gemini.worker_session_id != lease_deepseek.worker_session_id
    assert root.status == "waiting_worker"

    leases = temp_broker.get_worker_leases_for_root(root.root_session_id)
    assert len(leases) == 2
    assert {l.provider for l in leases} == {"gemini", "deepseek"}


def test_tool_call_and_result_correlation(temp_broker):
    root = temp_broker.create_root_session()
    lease = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-tool-job",
        provider="deepseek",
        provider_worker_id=301,
    )

    # Worker emits a client-owned tool call
    call = ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_read_file_99",
        tool_name="read_file",
        arguments={"path": "main.py"},
    )
    registered_call = temp_broker.register_tool_call(call)
    assert registered_call.status == "emitted"

    # Worker lease and root transition to waiting states
    updated_lease = temp_broker.get_worker_lease(lease.worker_session_id)
    assert updated_lease.state == "waiting_client_tool"
    assert "call_read_file_99" in updated_lease.pending_call_ids
    assert temp_broker.get_root_session(root.root_session_id).status == "waiting_tool"

    # Client harness delivers tool result
    result = ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_read_file_99",
        output="print('hello world')",
    )
    resumed_lease = temp_broker.deliver_tool_result(result)
    assert resumed_lease.state == "running"
    assert "call_read_file_99" not in resumed_lease.pending_call_ids
    assert temp_broker.get_root_session(root.root_session_id).status == "active"


def test_duplicate_result_idempotency(temp_broker):
    root = temp_broker.create_root_session()
    lease = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-idem-job",
        provider="gemini",
    )

    call = ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_idem_1",
        tool_name="test_tool",
    )
    temp_broker.register_tool_call(call)

    result = ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_idem_1",
        output="result 1",
    )
    # First delivery
    lease1 = temp_broker.deliver_tool_result(result)
    assert lease1.state == "running"

    # Second delivery with same call_id should be idempotent (no exception)
    lease2 = temp_broker.deliver_tool_result(result)
    assert lease2.worker_session_id == lease1.worker_session_id


def test_stale_or_wrong_call_rejection(temp_broker):
    root = temp_broker.create_root_session()
    lease = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-rej-job",
        provider="deepseek",
    )

    # Delivering result for nonexistent call_id raises ValueError
    fake_result = ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="nonexistent_call_id",
        output="fake",
    )
    with pytest.raises(ValueError, match="No pending tool call found"):
        temp_broker.deliver_tool_result(fake_result)


def test_mismatched_session_rejection(temp_broker):
    root1 = temp_broker.create_root_session()
    root2 = temp_broker.create_root_session()
    lease1 = temp_broker.create_worker_lease(
        root_session_id=root1.root_session_id,
        job_id="job-1",
        provider="gemini",
    )

    call = ToolCallEnvelope(
        root_session_id=root1.root_session_id,
        worker_session_id=lease1.worker_session_id,
        call_id="call_scoped_1",
        tool_name="scope_test",
    )
    temp_broker.register_tool_call(call)

    # Result attempting to deliver under wrong root_session_id must fail
    tampered_result = ToolResultEnvelope(
        root_session_id=root2.root_session_id,  # Mismatched!
        worker_session_id=lease1.worker_session_id,
        call_id="call_scoped_1",
        output="tampered",
    )
    with pytest.raises(ValueError, match="Root session mismatch"):
        temp_broker.deliver_tool_result(tampered_result)


def test_cancellation_cascade(temp_broker):
    root = temp_broker.create_root_session()
    lease1 = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-cancel-1",
        provider="gemini",
    )
    lease2 = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-cancel-2",
        provider="deepseek",
    )

    assert lease1.state == "running"
    assert lease2.state == "running"

    temp_broker.cancel_root_session(root.root_session_id)

    assert temp_broker.get_root_session(root.root_session_id).status == "cancelled"
    assert temp_broker.get_worker_lease(lease1.worker_session_id).state == "cancelled"
    assert temp_broker.get_worker_lease(lease2.worker_session_id).state == "cancelled"


def test_restart_recovery_persistence(temp_broker):
    persist_path = temp_broker._persistence_path
    root = temp_broker.create_root_session(owner_id="recovery_owner")
    lease = temp_broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-persist-1",
        provider="deepseek",
        provider_worker_id=777,
    )
    call = ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_persist_1",
        tool_name="write_file",
        arguments={"path": "out.txt"},
    )
    temp_broker.register_tool_call(call)

    # Simulate restart by instantiating fresh DelegationBroker pointing to same disk file
    fresh_broker = DelegationBroker(persistence_path=str(persist_path))

    recovered_root = fresh_broker.get_root_session(root.root_session_id)
    assert recovered_root is not None
    assert recovered_root.owner_id == "recovery_owner"
    assert recovered_root.status == "waiting_tool"

    recovered_lease = fresh_broker.get_worker_lease(lease.worker_session_id)
    assert recovered_lease is not None
    assert recovered_lease.provider_worker_id == 777
    assert "call_persist_1" in recovered_lease.pending_call_ids
    assert recovered_lease.state == "waiting_client_tool"

    # Ensure continuation can resolve after restart
    result = ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call_persist_1",
        output="File written",
    )
    resumed = fresh_broker.deliver_tool_result(result)
    assert resumed.state == "running"
    assert fresh_broker.get_root_session(root.root_session_id).status == "active"

    direct = temp_broker.register_direct_tool_call(
        call_id="call_direct_persist_1",
        job_id="req-direct-persist",
        provider_worker_id=910002,
        provider="deepseek",
        tool_name="read_file",
        arguments={"path": "README.md"},
    )
    assert direct.status == "emitted"

    fresh_broker = DelegationBroker(persistence_path=str(persist_path))
    recovered_direct = fresh_broker.get_direct_tool_call("call_direct_persist_1")
    assert recovered_direct is not None
    assert recovered_direct.provider_worker_id == 910002
    assert recovered_direct.status == "emitted"
    assert fresh_broker.complete_direct_tool_calls_batch(["call_direct_persist_1"]) == 910002
    assert fresh_broker.get_direct_tool_call("call_direct_persist_1").status == "completed"
