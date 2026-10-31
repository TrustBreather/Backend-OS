# tests/test_behavior_multi_worker_fanout.py
"""Test Phase G3: Concurrent multi-worker fan-out (Gemini + DeepSeek) under one root session."""

import pytest
from bridge_core.behavior import (
    get_delegation_broker,
    reset_delegation_broker,
    ToolCallEnvelope,
    ToolResultEnvelope,
)


@pytest.fixture(autouse=True)
def clean_broker():
    reset_delegation_broker()
    yield
    reset_delegation_broker()


def test_concurrent_gemini_and_deepseek_fanout_with_shared_tool():
    broker = get_delegation_broker()
    root = broker.create_root_session(
        owner_type="client_harness",
        hub_tab_id=100,
    )

    # 1. Lease Gemini worker
    gemini_lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-job-gemini-1",
        provider="gemini",
        provider_worker_id=101,
    )

    # 2. Lease DeepSeek worker concurrently
    deepseek_lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="sub-job-deepseek-2",
        provider="deepseek",
        provider_worker_id=102,
    )

    assert gemini_lease.worker_session_id != deepseek_lease.worker_session_id
    assert gemini_lease.state == "running"
    assert deepseek_lease.state == "running"
    assert root.status == "waiting_worker"

    # 3. Both workers call the SAME client tool 'read_file' with distinct call_ids
    call_gemini = broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=gemini_lease.worker_session_id,
        call_id="call-gemini-read-1",
        tool_name="read_file",
        arguments={"path": "package.json"},
    ))

    call_deepseek = broker.register_tool_call(ToolCallEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=deepseek_lease.worker_session_id,
        call_id="call-deepseek-read-2",
        tool_name="read_file",
        arguments={"path": "package.json"},
    ))

    assert call_gemini.call_id != call_deepseek.call_id
    assert broker.get_worker_lease(gemini_lease.worker_session_id).state == "waiting_client_tool"
    assert broker.get_worker_lease(deepseek_lease.worker_session_id).state == "waiting_client_tool"
    assert broker.get_root_session(root.root_session_id).status == "waiting_tool"

    # 4. Result for Gemini arrives first: Gemini resumes, DeepSeek STILL waiting
    resumed_gemini = broker.deliver_tool_result(ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=gemini_lease.worker_session_id,
        call_id="call-gemini-read-1",
        output='{"name": "test-pkg"}',
    ))
    assert resumed_gemini.state == "running"
    assert broker.get_worker_lease(deepseek_lease.worker_session_id).state == "waiting_client_tool"
    # Root remains waiting_tool because DeepSeek still has pending call
    assert broker.get_root_session(root.root_session_id).status == "waiting_tool"

    # 5. Result for DeepSeek arrives: DeepSeek resumes, root returns to active
    resumed_deepseek = broker.deliver_tool_result(ToolResultEnvelope(
        root_session_id=root.root_session_id,
        worker_session_id=deepseek_lease.worker_session_id,
        call_id="call-deepseek-read-2",
        output='{"name": "test-pkg"}',
    ))
    assert resumed_deepseek.state == "running"
    assert broker.get_root_session(root.root_session_id).status == "active"

    # 6. Gemini finishes harvest first
    broker.complete_worker_lease(gemini_lease.worker_session_id, result_id="harvest-gemini")
    assert broker.get_worker_lease(gemini_lease.worker_session_id).state == "completed"
    assert broker.get_worker_lease(deepseek_lease.worker_session_id).state == "running"

    # 7. DeepSeek finishes harvest second
    broker.complete_worker_lease(deepseek_lease.worker_session_id, result_id="harvest-deepseek")
    assert broker.get_worker_lease(deepseek_lease.worker_session_id).state == "completed"


def test_multi_worker_cancellation_cascade():
    broker = get_delegation_broker()
    root = broker.create_root_session()

    l_gemini = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-g-cancel",
        provider="gemini",
        provider_worker_id=111,
    )
    l_deepseek = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="job-ds-cancel",
        provider="deepseek",
        provider_worker_id=112,
    )

    broker.cancel_root_session(root.root_session_id)

    assert broker.get_root_session(root.root_session_id).status == "cancelled"
    assert broker.get_worker_lease(l_gemini.worker_session_id).state == "cancelled"
    assert broker.get_worker_lease(l_deepseek.worker_session_id).state == "cancelled"
