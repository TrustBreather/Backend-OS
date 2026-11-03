import pytest
import json
import time
from unittest.mock import MagicMock, AsyncMock
from fastapi import Request

from mcp_core.mcp_schema import (
    get_client_harness_mcp_tools_list,
    get_hub_mcp_tools_list,
    get_mcp_tools_list,
)
from mcp_core.mcp_protocol import handle_mcp_jsonrpc, resolve_mcp_tools
from mcp_sse_router import _resolve_tools_for_request
from mcp_core.mcp_executor import execute_mcp_tool
from bridge_core.behavior.delegation_broker import get_delegation_broker, reset_delegation_broker


@pytest.fixture(autouse=True)
def isolated_hub_dispatch_state(monkeypatch, tmp_path):
    """Prevent Hub dispatch tests from touching the user's persistent swarm state."""
    from swarm_engine import swarm_engine as engine

    # DelegationBroker uses a CWD-relative persistence path. Its reset helper
    # deletes that path, so every test must have a private working directory.
    monkeypatch.chdir(tmp_path)
    # SwarmEngine, unlike the broker, loads a source-relative persisted state
    # during import. Replace only test-used collections and disable disk writes.
    for name in (
        "tabs", "pending_injections", "external_job_metadata",
        "external_results", "external_parent_tabs", "pending_tab_retirements",
    ):
        monkeypatch.setattr(engine, name, {})
    monkeypatch.setattr(engine, "save_state", lambda: None)


@pytest.fixture
def hub_worker_tabs():
    from swarm_engine import swarm_engine as engine, SwarmTab

    test_tabs = {9930: "gemini", 9931: "deepseek"}
    with engine.lock:
        for tab_id, provider in test_tabs.items():
            assert tab_id not in engine.tabs
            engine.tabs[tab_id] = SwarmTab(
                tab_id=tab_id, role="backend-os-browser", provider=provider,
                last_seen=time.time(), status="idle"
            )
    try:
        yield test_tabs
    finally:
        with engine.lock:
            for tab_id in test_tabs:
                engine.tabs.pop(tab_id, None)
                engine.pending_injections.pop(tab_id, None)


def test_hub_mcp_tools_list_contract():
    tools = get_hub_mcp_tools_list()
    assert len(tools) == 2
    tool_names = [t["name"] for t in tools]
    assert tool_names == ["launch_as_worker", "close_worker"]
    for t in tools:
        assert "inputSchema" in t
        assert "properties" in t["inputSchema"]


def test_client_harness_action_description_distinguishes_dispatch_from_completion():
    tools = get_client_harness_mcp_tools_list()
    assert [tool["name"] for tool in tools] == ["get_tools", "action"]

    action = next(tool for tool in tools if tool["name"] == "action")
    description = action["description"]
    assert "dispatch acknowledgement" in description
    assert "not an execution result" in description
    assert "same logical user task" in description
    assert "Ordinary user messages are not tool results" in description
    assert "one logical client action at a time" in description


def test_resolve_tools_by_profile():
    # Profile == "hub"
    req_hub = MagicMock(spec=Request)
    req_hub.query_params = {"profile": "hub"}
    req_hub.headers = {}
    tools_hub = _resolve_tools_for_request(req_hub)
    assert len(tools_hub) == 2
    assert [t["name"] for t in tools_hub] == ["launch_as_worker", "close_worker"]

    # Profile == "backendos_hub"
    req_b_hub = MagicMock(spec=Request)
    req_b_hub.query_params = {"profile": "backendos_hub"}
    req_b_hub.headers = {}
    tools_b_hub = _resolve_tools_for_request(req_b_hub)
    assert len(tools_b_hub) == 2
    assert [t["name"] for t in tools_b_hub] == ["launch_as_worker", "close_worker"]

    # Profile == "legacy" / "console"
    req_legacy = MagicMock(spec=Request)
    req_legacy.query_params = {"profile": "legacy"}
    req_legacy.headers = {}
    tools_legacy = _resolve_tools_for_request(req_legacy)
    assert len(tools_legacy) > 2
    assert any(t["name"] == "fs_write" for t in tools_legacy)


def _client_tool(name: str, properties: dict):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"Client tool {name}",
            "parameters": {
                "type": "object",
                "properties": properties,
                "additionalProperties": False,
            },
        },
    }


def test_request_scoped_client_tool_registry_isolates_same_name_schemas():
    reset_delegation_broker()
    broker = get_delegation_broker()
    root_a = broker.create_root_session(root_session_id="root-tools-a", hub_tab_id=910101)
    root_b = broker.create_root_session(root_session_id="root-tools-b", hub_tab_id=910102)
    broker.bind_client_tool_registry(
        job_id="job-tools-a",
        provider_worker_id=910101,
        root_session_id=root_a.root_session_id,
        tools=[_client_tool("lookup", {"query": {"type": "string"}})],
    )
    broker.bind_client_tool_registry(
        job_id="job-tools-b",
        provider_worker_id=910102,
        root_session_id=root_b.root_session_id,
        tools=[_client_tool("lookup", {"record_id": {"type": "integer"}})],
    )

    request_a = MagicMock(spec=Request)
    request_a.headers = {"x-root-session-id": root_a.root_session_id}
    request_a.query_params = {}
    request_b = MagicMock(spec=Request)
    request_b.headers = {"x-root-session-id": root_b.root_session_id}
    request_b.query_params = {}

    tools_a = resolve_mcp_tools("backendos_hub", request=request_a)
    tools_b = resolve_mcp_tools("backendos_hub", request=request_b)
    lookup_a = next(tool for tool in tools_a if tool["name"] == "lookup")
    lookup_b = next(tool for tool in tools_b if tool["name"] == "lookup")

    assert [tool["name"] for tool in tools_a] == ["lookup"]
    assert [tool["name"] for tool in tools_b] == ["lookup"]
    assert set(lookup_a["inputSchema"]["properties"]) == {"query"}
    assert set(lookup_b["inputSchema"]["properties"]) == {"record_id"}
    assert len([tool for tool in tools_a if tool["name"] == "lookup"]) == 1
    assert len([tool for tool in tools_b if tool["name"] == "lookup"]) == 1


def test_request_scoped_client_tools_override_native_surface_when_hub_disabled():
    reset_delegation_broker()
    broker = get_delegation_broker()
    root = broker.create_root_session(root_session_id="root-tools-hub-off", hub_tab_id=910105)
    broker.bind_client_tool_registry(
        job_id="job-tools-hub-off",
        provider_worker_id=910105,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe", {"value": {"type": "string"}})],
    )

    request = MagicMock(spec=Request)
    request.headers = {"x-root-session-id": root.root_session_id}
    request.query_params = {}
    tools = resolve_mcp_tools(
        settings={
            "chatgpt_hub_enabled": False,
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        },
        route_mode="electron",
        request=request,
    )

    assert [tool["name"] for tool in tools] == ["client_probe"]
    assert all(tool["name"] != "fs_write" for tool in tools)
    assert all(tool["name"] not in {"launch_as_worker", "close_worker"} for tool in tools)


@pytest.mark.asyncio
async def test_client_mcp_call_aliases_reserved_name_and_relays_to_openai_owner(monkeypatch):
    reset_delegation_broker()
    broker = get_delegation_broker()
    root = broker.create_root_session(root_session_id="root-reserved", hub_tab_id=910103)
    registry = broker.bind_client_tool_registry(
        job_id="job-reserved",
        provider_worker_id=910103,
        root_session_id=root.root_session_id,
        tools=[_client_tool("launch_as_worker", {"path": {"type": "string"}})],
    )
    alias = next(
        name
        for name, client_name in registry.mcp_name_to_client_name.items()
        if client_name == "launch_as_worker"
    )
    assert alias != "launch_as_worker"

    request = MagicMock(spec=Request)
    request.headers = {"x-root-session-id": root.root_session_id}
    request.query_params = {}
    projected = resolve_mcp_tools("backendos_hub", request=request)
    assert [tool["name"] for tool in projected] == [alias]
    assert all(tool["name"] != "close_worker" for tool in projected)

    appended = []
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.append_stream_log",
        lambda job_id, event: appended.append((job_id, event)) or True,
    )
    executor = AsyncMock(side_effect=AssertionError("client-owned tool must not execute in BackendOS"))
    monkeypatch.setattr("mcp_core.mcp_protocol.execute_mcp_tool", executor)

    response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": alias, "arguments": {"path": "README.md"}},
        },
        request=request,
        profile="backendos_hub",
    )

    assert executor.await_count == 0
    assert response["result"]["isError"] is False
    ack = json.loads(response["result"]["content"][0]["text"])
    assert ack["status"] == "client_execution_requested"
    assert ack["tool"] == "launch_as_worker"
    assert len(appended) == 1
    job_id, event = appended[0]
    assert job_id == "job-reserved"
    assert event["kind"] == "tool_call"
    assert event["name"] == "launch_as_worker"
    assert event["arguments"] == {"path": "README.md"}
    assert event["root_session_id"] == root.root_session_id
    direct = broker.get_direct_tool_call(event["call_id"])
    assert direct is not None
    assert direct.root_session_id == root.root_session_id
    assert direct.tool_registry_id == registry.registry_id
    assert direct.provider_worker_id == 910103
    assert broker.get_root_session(root.root_session_id).status == "waiting_tool"


def test_client_tool_registry_cannot_deactivate_while_direct_call_is_pending():
    reset_delegation_broker()
    broker = get_delegation_broker()
    root = broker.create_root_session(root_session_id="root-pending-registry", hub_tab_id=910104)
    registry = broker.bind_client_tool_registry(
        job_id="job-pending-registry",
        provider_worker_id=910104,
        root_session_id=root.root_session_id,
        tools=[_client_tool("lookup", {"query": {"type": "string"}})],
    )
    broker.register_direct_tool_call(
        call_id="call-pending-registry",
        job_id=registry.job_id,
        provider_worker_id=registry.provider_worker_id,
        provider="chatgpt",
        tool_name="lookup",
        arguments={"query": "backendos"},
        root_session_id=root.root_session_id,
        tool_registry_id=registry.registry_id,
    )

    with pytest.raises(ValueError, match="while calls are pending"):
        broker.deactivate_client_tool_registry(registry.registry_id)

    assert broker.get_client_tool_registry(registry.registry_id).status == "active"
    assert broker.get_client_tool_registry_for_root(root.root_session_id).registry_id == registry.registry_id
    assert broker.get_root_session(root.root_session_id).status == "waiting_tool"


def test_resolve_tools_by_bridge_settings(monkeypatch):
    req_default = MagicMock(spec=Request)
    req_default.query_params = {}
    req_default.headers = {}
    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "1")

    # Hub disabled -> standard tools
    monkeypatch.setattr(
        "mcp_sse_router.get_bridge_settings",
        lambda: {
            "chatgpt_hub_enabled": False,
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        }
    )
    tools_off = _resolve_tools_for_request(req_default)
    assert len(tools_off) > 2
    assert any(t["name"] == "fs_write" for t in tools_off)

    # Hub enabled -> Hub tools only
    monkeypatch.setattr(
        "mcp_sse_router.get_bridge_settings",
        lambda: {
            "chatgpt_hub_enabled": True,
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        }
    )
    tools_on = _resolve_tools_for_request(req_default)
    assert len(tools_on) == 2
    assert [t["name"] for t in tools_on] == ["launch_as_worker", "close_worker"]


def test_default_mcp_surface_ignores_stale_hub_flag_when_electron_runtime_is_off(monkeypatch):
    req_default = MagicMock(spec=Request)
    req_default.query_params = {}
    req_default.headers = {}
    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "0")
    monkeypatch.setattr(
        "mcp_sse_router.get_bridge_settings",
        lambda: {
            "chatgpt_hub_enabled": True,
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        },
    )

    tools = _resolve_tools_for_request(req_default)

    assert len(tools) > 2
    assert any(t["name"] == "fs_write" for t in tools)
    assert not any(t["name"] == "launch_as_worker" for t in tools)


@pytest.mark.asyncio
async def test_execute_hub_mcp_tools(hub_worker_tabs):
    reset_delegation_broker()
    broker = get_delegation_broker()

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {}

    # 1. Execute launch_as_worker
    launch_args = {
        "provider": "gemini",
        "task": "Review authentication flow in auth.py",
        "job_id": "job_gemini_test_01"
    }
    blocks, is_error = await execute_mcp_tool("launch_as_worker", launch_args, mock_request)
    assert not is_error
    assert len(blocks) == 1
    result_data = json.loads(blocks[0]["text"])
    assert result_data["status"] == "success"
    assert result_data["provider"] == "gemini"
    assert result_data["job_id"] == "job_gemini_test_01"
    lease_id = result_data["lease_id"]
    assert lease_id is not None

    # Verify lease exists in broker
    lease = broker.get_worker_lease(lease_id)
    assert lease is not None
    assert lease.provider == "gemini"
    assert lease.state == "running"

    # 2. Execute close_worker
    close_args = {"lease_id": lease_id}
    c_blocks, c_err = await execute_mcp_tool("close_worker", close_args, mock_request)
    assert not c_err
    assert len(c_blocks) == 1
    c_result = json.loads(c_blocks[0]["text"])
    assert c_result["status"] == "closed"
    assert c_result["lease_id"] == lease_id
    assert c_result["state"] == "cancelled"
    assert c_result["retirement"]["status"] == "queued"
    assert c_result["retirement"]["old_tab_id"] == 9930

    # Verify lease is now cancelled in broker
    lease_after = broker.get_worker_lease(lease_id)
    assert lease_after.state == "cancelled"


@pytest.mark.asyncio
async def test_hub_mcp_schema_properties_and_alias_execution(hub_worker_tabs):
    tools = get_hub_mcp_tools_list()
    launch_tool = next(t for t in tools if t["name"] == "launch_as_worker")
    close_tool = next(t for t in tools if t["name"] == "close_worker")

    # Verify launch_as_worker declares provider with enum and task as required
    launch_props = launch_tool["inputSchema"]["properties"]
    assert "task" in launch_props
    assert "provider" in launch_props
    assert launch_props["provider"]["enum"] == ["gemini", "deepseek"]
    assert launch_tool["inputSchema"]["required"] == ["task"]

    # Verify close_worker declares both lease_id and worker_session_id
    close_props = close_tool["inputSchema"]["properties"]
    assert "lease_id" in close_props
    assert "worker_session_id" in close_props
    assert "reason" in close_props

    reset_delegation_broker()
    broker = get_delegation_broker()
    mock_request = MagicMock(spec=Request)
    mock_request.headers = {}

    # Test missing task argument fails cleanly
    err_blocks, _ = await execute_mcp_tool("launch_as_worker", {}, mock_request)
    assert len(err_blocks) == 1
    err_data = json.loads(err_blocks[0]["text"])
    assert err_data["status"] == "error"

    # Test launch deepseek worker
    blocks, is_err = await execute_mcp_tool(
        "launch_as_worker",
        {"task": "Analyze algorithms", "provider": "deepseek"},
        mock_request
    )
    assert not is_err
    ds_data = json.loads(blocks[0]["text"])
    assert ds_data["status"] == "success"
    assert ds_data["provider"] == "deepseek"
    ds_lease_id = ds_data["lease_id"]

    # Test close using worker_session_id alias
    c_blocks, _ = await execute_mcp_tool(
        "close_worker",
        {"worker_session_id": ds_lease_id, "reason": "hub_done"},
        mock_request
    )
    c_data = json.loads(c_blocks[0]["text"])
    assert c_data["status"] == "closed"
    assert c_data["lease_id"] == ds_lease_id
    assert c_data["reason"] == "hub_done"
    assert c_data["retirement"]["status"] == "queued"
    assert broker.get_worker_lease(ds_lease_id).state == "cancelled"


@pytest.mark.asyncio
async def test_close_worker_routes_physical_retirement_through_tab_owner(monkeypatch):
    from swarm_engine import SwarmTab, swarm_engine as engine

    reset_delegation_broker()
    broker = get_delegation_broker()
    root = broker.create_root_session(owner_type="client_harness")
    tab_id = 910021
    engine.tabs[tab_id] = SwarmTab(
        tab_id=tab_id,
        role="electron_deepseek",
        provider="deepseek",
        last_seen=time.time(),
        status="idle",
        registration_kind="electron",
    )
    lease = broker.create_worker_lease(
        root_session_id=root.root_session_id,
        job_id="electron-close-job",
        provider="deepseek",
        provider_worker_id=tab_id,
    )
    retired = []

    class Driver:
        async def retire_worker(self, **kwargs):
            retired.append(kwargs)
            return {"status": "ok", "retired": True, "tab_id": kwargs["tab_id"]}

    monkeypatch.setattr(
        "bridge_core.hosts.get_host_driver_for_tab",
        lambda resolved_tab_id, **_kwargs: Driver() if resolved_tab_id == tab_id else None,
    )
    monkeypatch.setattr(
        "bridge_core.settings_manager.get_bridge_settings",
        lambda: {
            "electron_browser_host_enabled": False,
            "electron_provider_mode": "extension",
        },
    )

    request = MagicMock(spec=Request)
    request.headers = {}
    blocks, is_error = await execute_mcp_tool(
        "close_worker",
        {"lease_id": lease.worker_session_id, "reason": "hub_done"},
        request,
    )

    assert not is_error
    result = json.loads(blocks[0]["text"])
    assert result["status"] == "closed"
    assert result["retirement"]["retired"] is True
    assert retired == [{
        "tab_id": tab_id,
        "replacement_tab_id": None,
        "reason": "hub_done",
    }]
    assert broker.get_worker_lease(lease.worker_session_id).state == "cancelled"


@pytest.mark.asyncio
async def test_launch_as_worker_dispatches_to_swarm():
    from swarm_engine import swarm_engine as engine, SwarmTab
    reset_delegation_broker()
    broker = get_delegation_broker()
    mock_request = MagicMock(spec=Request)
    mock_request.headers = {}

    # Register an idle mock worker tab in engine
    import time
    test_tab_id = 9999
    with engine.lock:
        engine.tabs[test_tab_id] = SwarmTab(
            tab_id=test_tab_id,
            role="backend-os-browser",
            last_seen=time.time(),
            provider="gemini",
            status="idle"
        )

    try:
        blocks, is_err = await execute_mcp_tool(
            "launch_as_worker",
            {"task": "Perform security scan", "provider": "gemini", "tab_id": test_tab_id},
            mock_request
        )
        assert not is_err
        data = json.loads(blocks[0]["text"])
        assert data["status"] == "success"
        assert data["dispatched"] is True
        assert data["tab_id"] == test_tab_id

        # Verify task is queued in swarm engine
        with engine.lock:
            pending = engine.pending_injections.get(test_tab_id, [])
            assert len(pending) > 0
            assert pending[0]["task_id"] == data["job_id"]
            assert pending[0]["prompt"] == "Perform security scan"
    finally:
        with engine.lock:
            engine.tabs.pop(test_tab_id, None)
            engine.pending_injections.pop(test_tab_id, None)


@pytest.mark.asyncio
async def test_launch_as_worker_respects_active_host_registration_kind(monkeypatch):
    from swarm_engine import swarm_engine as engine, SwarmTab

    reset_delegation_broker()
    request = MagicMock(spec=Request)
    request.headers = {}
    extension_tab_id = 9940
    electron_tab_id = 9941

    with engine.lock:
        engine.tabs[extension_tab_id] = SwarmTab(
            tab_id=extension_tab_id,
            role="backend-os-browser",
            last_seen=time.time(),
            provider="gemini",
            status="idle",
        )
        engine.tabs[electron_tab_id] = SwarmTab(
            tab_id=electron_tab_id,
            role="electron_gemini",
            last_seen=time.time(),
            provider="gemini",
            status="idle",
            registration_kind="electron",
        )

    monkeypatch.setattr(
        "bridge_core.settings_manager.get_bridge_settings",
        lambda: {
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        },
    )

    wrong_host, wrong_host_error = await execute_mcp_tool(
        "launch_as_worker",
        {"provider": "gemini", "task": "electron-only", "tab_id": extension_tab_id},
        request,
    )
    assert wrong_host_error is True
    assert json.loads(wrong_host[0]["text"])["code"] == "NO_IDLE_WORKER"

    selected, selected_error = await execute_mcp_tool(
        "launch_as_worker",
        {"provider": "gemini", "task": "electron-only", "tab_id": electron_tab_id},
        request,
    )
    assert selected_error is False
    assert json.loads(selected[0]["text"])["tab_id"] == electron_tab_id


@pytest.mark.asyncio
async def test_launch_rejects_invalid_provider_and_missing_worker():
    reset_delegation_broker()
    broker = get_delegation_broker()
    request = MagicMock(spec=Request)
    request.headers = {}

    invalid, invalid_err = await execute_mcp_tool(
        "launch_as_worker", {"provider": "invalid", "task": "test"}, request
    )
    assert invalid_err is True
    assert json.loads(invalid[0]["text"])["code"] == "INVALID_PROVIDER"

    missing, missing_err = await execute_mcp_tool(
        "launch_as_worker", {"provider": "gemini", "task": "test", "tab_id": 987654321}, request
    )
    assert missing_err is True
    assert json.loads(missing[0]["text"])["code"] == "NO_IDLE_WORKER"
    assert not broker._worker_leases
    assert not broker._roots


@pytest.mark.asyncio
async def test_launch_rejects_wrong_provider_busy_pending_and_duplicate(hub_worker_tabs):
    from swarm_engine import swarm_engine as engine

    reset_delegation_broker()
    broker = get_delegation_broker()
    request = MagicMock(spec=Request)
    request.headers = {}

    wrong, wrong_err = await execute_mcp_tool(
        "launch_as_worker", {"provider": "gemini", "task": "test", "tab_id": 9931}, request
    )
    assert wrong_err and json.loads(wrong[0]["text"])["code"] == "NO_IDLE_WORKER"

    with engine.lock:
        engine.tabs[9930].current_task_payload = {"task_id": "another-job"}
    busy, busy_err = await execute_mcp_tool(
        "launch_as_worker", {"provider": "gemini", "task": "test", "tab_id": 9930}, request
    )
    assert busy_err and json.loads(busy[0]["text"])["code"] == "NO_IDLE_WORKER"

    with engine.lock:
        engine.tabs[9930].current_task_payload = None
        engine.pending_injections[9930] = [{"task_id": "queued-job"}]
    pending, pending_err = await execute_mcp_tool(
        "launch_as_worker", {"provider": "gemini", "task": "test", "tab_id": 9930}, request
    )
    assert pending_err and json.loads(pending[0]["text"])["code"] == "NO_IDLE_WORKER"

    with engine.lock:
        engine.pending_injections.pop(9930)
    first, first_err = await execute_mcp_tool(
        "launch_as_worker", {"provider": "gemini", "task": "test", "tab_id": 9930,
                             "job_id": "unique-job"}, request
    )
    assert not first_err
    duplicate, duplicate_err = await execute_mcp_tool(
        "launch_as_worker", {"provider": "gemini", "task": "test", "tab_id": 9930,
                             "job_id": "unique-job"}, request
    )
    assert duplicate_err and json.loads(duplicate[0]["text"])["code"] == "DUPLICATE_JOB_ID"
    assert broker.get_worker_lease_by_job_id("unique-job") is not None
    with engine.lock:
        assert [entry["task_id"] for entry in engine.pending_injections[9930]] == ["unique-job"]


@pytest.mark.asyncio
async def test_launch_enqueue_failure_has_no_lease_or_root(monkeypatch, hub_worker_tabs):
    from swarm_engine import swarm_engine as engine

    reset_delegation_broker()
    broker = get_delegation_broker()
    request = MagicMock(spec=Request)
    request.headers = {}

    def fail_enqueue(**kwargs):
        raise RuntimeError("injected enqueue failure")

    monkeypatch.setattr(engine, "_queue_injection_no_lock", fail_enqueue)
    blocks, is_error = await execute_mcp_tool(
        "launch_as_worker", {"provider": "gemini", "task": "test", "tab_id": 9930}, request
    )
    assert is_error
    assert json.loads(blocks[0]["text"])["code"] == "WORKER_DISPATCH_FAILED"
    assert not broker._worker_leases
    assert not broker._roots
    with engine.lock:
        assert not engine.pending_injections.get(9930)
