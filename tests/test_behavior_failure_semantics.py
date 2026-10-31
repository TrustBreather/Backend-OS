# tests/test_behavior_failure_semantics.py
"""Test Phase G7 failure semantics from Section 8 and Section 10E."""

import pytest
import tempfile
import os
from pathlib import Path

from bridge_core.behavior import (
    DelegationBroker,
    get_delegation_broker,
    reset_delegation_broker,
    ToolCallEnvelope,
    ToolResultEnvelope,
)


@pytest.fixture(autouse=True)
def clean_broker():
    reset_delegation_broker(clear_disk=True)
    yield
    reset_delegation_broker(clear_disk=True)


def test_failure_wrong_call_id():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_id="c1")
    lease = broker.create_worker_lease(root_session_id=root.root_session_id, job_id="j1", provider="gemini")

    # Attempting to deliver a result with an unknown call_id must raise ValueError
    with pytest.raises(ValueError, match="No pending tool call found"):
        broker.deliver_tool_result(ToolResultEnvelope(
            root_session_id=root.root_session_id,
            worker_session_id=lease.worker_session_id,
            call_id="non-existent-call-id",
            output="data"
        ))


def test_duplicate_tool_result_idempotent():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_id="c1")
    lease = broker.create_worker_lease(root_session_id=root.root_session_id, job_id="j1", provider="gemini")

    broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call-dup-1",
        tool_name="test_tool",
    ))

    # First delivery succeeds
    res1 = broker.deliver_tool_result(ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call-dup-1",
        output="result_1"
    ))
    assert res1.state == "running"

    # Second delivery with the identical output and error state is safely idempotent
    res2 = broker.deliver_tool_result(ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call-dup-1",
        output="result_1"
    ))
    assert res2.worker_session_id == lease.worker_session_id
    assert broker.get_tool_result("call-dup-1").output == "result_1"

    # Conflicting duplicate result must be rejected with ValueError
    with pytest.raises(ValueError, match="Conflicting duplicate result"):
        broker.deliver_tool_result(ToolResultEnvelope(
            root_session_id=root.root_session_id,
            worker_session_id=lease.worker_session_id,
            call_id="call-dup-1",
            output="conflicting_result_2"
        ))


def test_duplicate_call_id_across_roots_rejected():
    broker = get_delegation_broker()
    root1 = broker.create_root_session(owner_id="c1")
    root2 = broker.create_root_session(owner_id="c2")

    lease1 = broker.create_worker_lease(root_session_id=root1.root_session_id, job_id="j1", provider="gemini")
    lease2 = broker.create_worker_lease(root_session_id=root2.root_session_id, job_id="j2", provider="deepseek")

    broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root1.root_session_id,
        worker_session_id=lease1.worker_session_id,
        call_id="global-call-xyz",
        tool_name="tool_1"
    ))

    # Attempting to register the same call_id on root2 must fail immediately
    with pytest.raises(ValueError, match="Duplicate call_id 'global-call-xyz' already registered"):
        broker.register_tool_call(ToolCallEnvelope(
            root_session_id=root2.root_session_id,
            worker_session_id=lease2.worker_session_id,
            call_id="global-call-xyz",
            tool_name="tool_2"
        ))


def test_pending_calls_cancelled_on_complete_and_close():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_id="c1")
    lease = broker.create_worker_lease(root_session_id=root.root_session_id, job_id="j1", provider="gemini")

    call1 = broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease.worker_session_id,
        call_id="call-pending-1",
        tool_name="tool_1"
    ))
    assert call1.status == "emitted"
    assert "call-pending-1" in lease.pending_call_ids

    # Completing lease while calls are pending must transition pending calls to cancelled
    broker.complete_worker_lease(lease.worker_session_id)
    assert len(lease.pending_call_ids) == 0
    assert broker.get_tool_call("call-pending-1").status == "cancelled"

    # Now test close_worker_lease with pending calls
    lease2 = broker.create_worker_lease(root_session_id=root.root_session_id, job_id="j2", provider="deepseek")
    call2 = broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=lease2.worker_session_id,
        call_id="call-pending-2",
        tool_name="tool_2"
    ))
    broker.close_worker_lease(lease2.worker_session_id, reason="user_cancelled")
    assert len(lease2.pending_call_ids) == 0
    assert broker.get_tool_call("call-pending-2").status == "cancelled"
    assert lease2.state == "cancelled"
    assert lease2.error == "user_cancelled"


def test_session_mismatch_rejection():
    broker = get_delegation_broker()
    root1 = broker.create_root_session(owner_id="c1")
    root2 = broker.create_root_session(owner_id="c2")

    lease1 = broker.create_worker_lease(root_session_id=root1.root_session_id, job_id="j1", provider="gemini")
    lease2 = broker.create_worker_lease(root_session_id=root2.root_session_id, job_id="j2", provider="deepseek")

    broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root1.root_session_id,
        worker_session_id=lease1.worker_session_id,
        call_id="call-mismatch-1",
        tool_name="tool_a",
    ))

    # Delivering result with root2 instead of root1 must raise ValueError
    with pytest.raises(ValueError, match="Root session mismatch"):
        broker.deliver_tool_result(ToolResultEnvelope(
            root_session_id=root2.root_session_id,
            worker_session_id=lease1.worker_session_id,
            call_id="call-mismatch-1",
            output="bad"
        ))


def test_cancellation_cascade_and_quarantine():
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_id="c1")
    lease_gem = broker.create_worker_lease(root_session_id=root.root_session_id, job_id="j-gem", provider="gemini")
    lease_ds = broker.create_worker_lease(root_session_id=root.root_session_id, job_id="j-ds", provider="deepseek")

    # Cancel root session
    broker.cancel_root_session(root.root_session_id)

    assert broker.get_root_session(root.root_session_id).status == "cancelled"
    assert broker.get_worker_lease(lease_gem.worker_session_id).state == "cancelled"
    assert broker.get_worker_lease(lease_ds.worker_session_id).state == "cancelled"

    # Further lease creation on cancelled root must fail closed
    with pytest.raises(ValueError, match="Cannot lease worker under settled root"):
        broker.create_worker_lease(root_session_id=root.root_session_id, job_id="j-late", provider="gemini")


def test_persistence_reload_preserves_state():
    with tempfile.TemporaryDirectory() as tmp_dir:
        store_path = os.path.join(tmp_dir, "behavior_sessions.json")
        broker1 = DelegationBroker(persistence_path=store_path)

        root = broker1.create_root_session(owner_id="client_persisted")
        lease = broker1.create_worker_lease(
            root_session_id=root.root_session_id,
            job_id="job_persisted",
            provider="gemini",
            provider_worker_id=999
        )
        broker1.register_tool_call(ToolCallEnvelope(
            root_session_id=root.root_session_id,
            worker_session_id=lease.worker_session_id,
            call_id="call_persisted_1",
            tool_name="persisted_tool"
        ))

        # Instantiate brand-new broker instance pointing to same file
        broker2 = DelegationBroker(persistence_path=store_path)
        reloaded_root = broker2.get_root_session(root.root_session_id)
        assert reloaded_root is not None
        assert reloaded_root.owner_id == "client_persisted"

        reloaded_lease = broker2.get_worker_lease(lease.worker_session_id)
        assert reloaded_lease is not None
        assert reloaded_lease.provider == "gemini"
        assert reloaded_lease.state == "waiting_client_tool"

        # Resume call on reloaded broker
        resumed = broker2.deliver_tool_result(ToolResultEnvelope(
            root_session_id=root.root_session_id,
            worker_session_id=lease.worker_session_id,
            call_id="call_persisted_1",
            output="resumed_successfully"
        ))
        assert resumed.state == "running"
