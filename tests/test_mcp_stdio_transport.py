import io
import json
import sys

import pytest

from bridge_core.behavior.delegation_broker import DelegationBroker, reset_delegation_broker
from mcp_core import mcp_protocol
from mcp_core.mcp_protocol import handle_mcp_jsonrpc
from mcp_core.mcp_stdio import _write_message, serve_stdio
from mcp_sse_router import mcp_stateless


@pytest.fixture(autouse=True)
def isolated_stdio_broker_state(monkeypatch, tmp_path):
    reset_delegation_broker(clear_disk=False)
    monkeypatch.chdir(tmp_path)
    yield
    reset_delegation_broker()


class _HttpRequestFixture:
    def __init__(self, payload, *, profile="hub"):
        self._payload = payload
        self.query_params = {"profile": profile}
        self.headers = {}

    async def json(self):
        return self._payload


def test_stdio_writer_emits_utf8_bytes_independent_of_host_text_encoding():
    raw = io.BytesIO()
    host_text_stream = io.TextIOWrapper(
        raw,
        encoding="cp1252",
        errors="strict",
        write_through=True,
    )

    _write_message(
        host_text_stream,
        {
            "jsonrpc": "2.0",
            "id": "unicode-wire",
            "result": {"text": "Repository tools — ready"},
        },
    )

    wire_text = raw.getvalue().decode("utf-8", errors="strict")
    assert json.loads(wire_text)["result"]["text"] == "Repository tools — ready"


@pytest.mark.asyncio
async def test_stdio_initialize_notification_and_hub_tools_list_share_canonical_surface():
    incoming = io.StringIO(
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                "",
            ]
        )
    )
    outgoing = io.StringIO()

    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="hub")

    assert exit_code == 0
    messages = [json.loads(line) for line in outgoing.getvalue().splitlines()]
    assert [message["id"] for message in messages] == [1, 2]
    assert messages[0]["result"]["serverInfo"]["name"] == "backend-os-mcp-kernel"
    assert [tool["name"] for tool in messages[1]["result"]["tools"]] == [
        "launch_as_worker",
        "close_worker",
    ]


@pytest.mark.asyncio
async def test_client_harness_profile_has_stable_broker_surface_without_active_registry():
    incoming = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}) + "\n"
    )
    outgoing = io.StringIO()

    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="client_harness")
    response = json.loads(outgoing.getvalue().strip())

    assert exit_code == 0
    assert [tool["name"] for tool in response["result"]["tools"]] == [
        "get_tools",
        "action",
    ]
    assert all(tool["name"] != "fs_write" for tool in response["result"]["tools"])
    assert all(tool["name"] != "launch_as_worker" for tool in response["result"]["tools"])


@pytest.mark.asyncio
@pytest.mark.parametrize("has_retired_registry", [False, True])
async def test_client_harness_get_tools_reports_no_active_request_without_reusing_retired_tools(
    monkeypatch, tmp_path, has_retired_registry
):
    persistence = tmp_path / "behavior_sessions.json"
    backend_broker = DelegationBroker(str(persistence))
    tunnel_broker = DelegationBroker(str(persistence))
    if has_retired_registry:
        root = backend_broker.create_root_session(
            root_session_id="root-retired-client-tools", hub_tab_id=910003
        )
        registry = backend_broker.bind_client_tool_registry(
            job_id="req-retired-client-tools",
            provider_worker_id=910003,
            root_session_id=root.root_session_id,
            tools=[_client_tool("ask_question")],
        )
        backend_broker.deactivate_client_tool_registry(registry.registry_id)

    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_delegation_broker", lambda: tunnel_broker
    )
    incoming = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 101, "method": "tools/list"}) + "\n"
        + json.dumps({
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        }) + "\n"
    )
    outgoing = io.StringIO()

    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="client_harness")
    listed_surface, discovery = [json.loads(line) for line in outgoing.getvalue().splitlines()]

    assert exit_code == 0
    assert [tool["name"] for tool in listed_surface["result"]["tools"]] == [
        "get_tools", "action"
    ]
    assert discovery["result"]["isError"] is False
    payload = json.loads(discovery["result"]["content"][0]["text"])
    assert payload == {
        "status": "no_active_client_request",
        "context": None,
        "mcp_servers": [],
        "tools": [],
    }


@pytest.mark.asyncio
async def test_client_harness_get_tools_does_not_borrow_other_roots_active_registry(
    monkeypatch, tmp_path
):
    persistence = tmp_path / "behavior_sessions.json"
    backend_broker = DelegationBroker(str(persistence))
    tunnel_broker = DelegationBroker(str(persistence))
    root = backend_broker.create_root_session(
        root_session_id="root-other-client", hub_tab_id=910003
    )
    backend_broker.bind_client_tool_registry(
        job_id="req-other-client",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool("ask_question")],
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_delegation_broker", lambda: tunnel_broker
    )
    request = _HttpRequestFixture({}, profile="client_harness")
    request.query_params["root_session_id"] = "root-not-bound"

    response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 103,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        request=request,
        profile="client_harness",
    )

    assert response["result"]["isError"] is False
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload == {
        "status": "no_active_client_request",
        "context": None,
        "mcp_servers": [],
        "tools": [],
    }


@pytest.mark.asyncio
async def test_stdio_rejects_malformed_json_but_remains_usable():
    incoming = io.StringIO(
        "{not-json}\n"
        + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"})
        + "\n"
    )
    outgoing = io.StringIO()

    await serve_stdio(stdin=incoming, stdout=outgoing, profile="standard")

    messages = [json.loads(line) for line in outgoing.getvalue().splitlines()]
    assert messages[0]["error"]["code"] == -32700
    assert messages[1] == {"jsonrpc": "2.0", "id": 7, "result": {}}


@pytest.mark.asyncio
async def test_real_stdio_keeps_non_protocol_prints_off_stdout(monkeypatch):
    incoming = io.StringIO(
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize"}),
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
                "",
            ]
        )
    )
    protocol_stdout = io.StringIO()
    diagnostics_stderr = io.StringIO()

    async def noisy_handler(payload, **_kwargs):
        print(f"human diagnostic for rpc {payload['id']}")
        return {"jsonrpc": "2.0", "id": payload["id"], "result": {}}

    monkeypatch.setattr("mcp_core.mcp_stdio.handle_mcp_jsonrpc", noisy_handler)
    monkeypatch.setattr(sys, "stdin", incoming)
    monkeypatch.setattr(sys, "stdout", protocol_stdout)
    monkeypatch.setattr(sys, "stderr", diagnostics_stderr)

    exit_code = await serve_stdio(profile="hub")

    assert exit_code == 0
    messages = [json.loads(line) for line in protocol_stdout.getvalue().splitlines()]
    assert [message["id"] for message in messages] == [0, 1]
    assert "human diagnostic" not in protocol_stdout.getvalue()
    assert "human diagnostic for rpc 0" in diagnostics_stderr.getvalue()
    assert "human diagnostic for rpc 1" in diagnostics_stderr.getvalue()


@pytest.mark.asyncio
async def test_transport_neutral_handler_preserves_tools_call_result(monkeypatch):
    calls = []

    async def fake_execute(name, arguments, request):
        calls.append((name, arguments, request.headers))
        return [{"type": "text", "text": "ok"}], False

    monkeypatch.setattr("mcp_core.mcp_protocol.execute_mcp_tool", fake_execute)
    request = type("Request", (), {"headers": {"x-root-session-id": "root-1"}})()

    result = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": "call-1",
            "method": "tools/call",
            "params": {"name": "launch_as_worker", "arguments": {"task": "inspect"}},
        },
        request=request,
        profile="hub",
    )

    assert result == {
        "jsonrpc": "2.0",
        "id": "call-1",
        "result": {"content": [{"type": "text", "text": "ok"}], "isError": False},
    }
    assert calls == [("launch_as_worker", {"task": "inspect"}, {"x-root-session-id": "root-1"})]


@pytest.mark.asyncio
async def test_http_stateless_and_stdio_tools_list_are_semantically_identical():
    payload = {"jsonrpc": "2.0", "id": "tools-1", "method": "tools/list"}
    http_result = await mcp_stateless(_HttpRequestFixture(payload, profile="hub"))

    incoming = io.StringIO(json.dumps(payload) + "\n")
    outgoing = io.StringIO()
    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="hub")
    stdio_result = json.loads(outgoing.getvalue().strip())

    assert exit_code == 0
    assert stdio_result == http_result
    assert [tool["name"] for tool in http_result["result"]["tools"]] == [
        "launch_as_worker",
        "close_worker",
    ]


@pytest.mark.asyncio
async def test_http_stateless_and_stdio_tools_call_share_executor_input_and_result(monkeypatch):
    calls = []

    async def fake_execute(name, arguments, request):
        calls.append((name, arguments))
        return [{"type": "text", "text": "shared-result"}], False

    monkeypatch.setattr("mcp_core.mcp_protocol.execute_mcp_tool", fake_execute)
    payload = {
        "jsonrpc": "2.0",
        "id": "call-shared",
        "method": "tools/call",
        "params": {"name": "launch_as_worker", "arguments": {"task": "inspect"}},
    }

    http_result = await mcp_stateless(_HttpRequestFixture(payload, profile="hub"))
    incoming = io.StringIO(json.dumps(payload) + "\n")
    outgoing = io.StringIO()
    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="hub")
    stdio_result = json.loads(outgoing.getvalue().strip())

    assert exit_code == 0
    assert stdio_result == http_result
    assert calls == [
        ("launch_as_worker", {"task": "inspect"}),
        ("launch_as_worker", {"task": "inspect"}),
    ]


def _client_tool(name: str):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"Client tool {name}",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
        },
    }


@pytest.mark.asyncio
async def test_stdio_refreshes_registry_written_after_tunnel_broker_started(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    root = backend_broker.create_root_session(
        root_session_id="root-stdio-client-tools",
        hub_tab_id=910003,
    )
    backend_broker.bind_client_tool_registry(
        job_id="req-stdio-client-tools",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe")],
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_delegation_broker",
        lambda: tunnel_broker,
    )
    incoming = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/list"}) + "\n"
    )
    outgoing = io.StringIO()

    # Client-owned tools must win even when the transport would otherwise
    # expose BackendOS' legacy/native MCP surface (Hub is disabled in the
    # Electron ChatGPT client-harness lane).
    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="legacy")
    response = json.loads(outgoing.getvalue().strip())

    assert exit_code == 0
    assert [tool["name"] for tool in response["result"]["tools"]] == ["client_probe"]
    assert response["result"]["tools"][0]["inputSchema"]["required"] == ["value"]


@pytest.mark.asyncio
async def test_client_harness_broker_lists_exact_active_openai_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_bridge_settings",
        lambda: {"mcp_scanner_integration_enabled": False},
    )
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    root = backend_broker.create_root_session(
        root_session_id="root-client-broker-list",
        hub_tab_id=910003,
    )
    registry = backend_broker.bind_client_tool_registry(
        job_id="req-client-broker-list",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe")],
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_delegation_broker",
        lambda: tunnel_broker,
    )
    incoming = io.StringIO(
        json.dumps({
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        }) + "\n"
    )
    outgoing = io.StringIO()

    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="client_harness")
    response = json.loads(outgoing.getvalue().strip())
    payload = json.loads(response["result"]["content"][0]["text"])

    assert exit_code == 0
    assert response["result"]["isError"] is False
    assert payload["context"].startswith("ctx_")
    assert [tool["name"] for tool in payload["tools"]] == ["client_probe"]
    assert payload["tools"][0]["tool_id"].startswith("tool_")
    assert payload["tools"][0]["input_schema"]["required"] == ["value"]


@pytest.mark.asyncio
@pytest.mark.parametrize("client_tool_name", ["client_probe", "ask_question"])
async def test_client_harness_broker_relays_selected_tool_to_openai_owner(
    monkeypatch, tmp_path, client_tool_name
):
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    root = backend_broker.create_root_session(
        root_session_id="root-client-broker-call",
        hub_tab_id=910003,
    )
    registry = backend_broker.bind_client_tool_registry(
        job_id="req-client-broker-call",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool(client_tool_name)],
    )
    appended = []
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_delegation_broker",
        lambda: tunnel_broker,
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.append_stream_log",
        lambda job_id, event: appended.append((job_id, event)) or True,
    )
    async def _unexpected_native_executor(*_args, **_kwargs):
        raise AssertionError("client_harness action must not call BackendOS native executor")

    monkeypatch.setattr(
        "mcp_core.mcp_protocol.execute_mcp_tool",
        _unexpected_native_executor,
    )
    list_response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 220,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        profile="client_harness",
    )
    listed = json.loads(list_response["result"]["content"][0]["text"])
    incoming = io.StringIO(
        json.dumps({
            "jsonrpc": "2.0",
            "id": 22,
            "method": "tools/call",
            "params": {
                "name": "action",
                "arguments": {
                    "context": listed["context"],
                    "tool_id": listed["tools"][0]["tool_id"],
                    "input": {"value": "CANARY_BROKER"},
                },
            },
        }) + "\n"
    )
    outgoing = io.StringIO()

    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="client_harness")
    response = json.loads(outgoing.getvalue().strip())
    ack = json.loads(response["result"]["content"][0]["text"])

    assert exit_code == 0
    assert response["result"]["isError"] is False
    assert ack["status"] == "client_execution_requested"
    assert ack["execution_state"] == "dispatched"
    assert ack["execution_complete"] is False
    assert ack["result_pending"] is True
    assert ack["tool"] == client_tool_name
    assert ack["result_delivery"] == "browser_continuation"
    assert appended[0][0] == registry.job_id
    assert appended[0][1]["name"] == client_tool_name
    assert appended[0][1]["arguments"] == {"value": "CANARY_BROKER"}


@pytest.mark.asyncio
async def test_client_harness_broker_rejects_native_and_unknown_client_tools(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    root = backend_broker.create_root_session(root_session_id="root-client-broker-reject", hub_tab_id=910003)
    backend_broker.bind_client_tool_registry(
        job_id="req-client-broker-reject",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe")],
    )
    monkeypatch.setattr("mcp_core.mcp_protocol.get_delegation_broker", lambda: tunnel_broker)

    list_response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 300,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        profile="client_harness",
    )
    listed = json.loads(list_response["result"]["content"][0]["text"])

    for request_id, name, arguments in [
        (31, "fs_write", {"path": "x", "content": "y"}),
        (
            32,
            "action",
            {
                "context": listed["context"],
                "tool_id": "tool_not_in_client",
                "input": {},
            },
        ),
    ]:
        incoming = io.StringIO(json.dumps({
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }) + "\n")
        outgoing = io.StringIO()
        await serve_stdio(stdin=incoming, stdout=outgoing, profile="client_harness")
        response = json.loads(outgoing.getvalue().strip())
        assert response["result"]["isError"] is True


@pytest.mark.asyncio
async def test_client_harness_action_rejects_wrong_context_tool_pair_and_invalid_schema(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    root_a = backend_broker.create_root_session(root_session_id="root-action-a", hub_tab_id=910003)
    registry_a = backend_broker.bind_client_tool_registry(
        job_id="req-action-a",
        provider_worker_id=910003,
        root_session_id=root_a.root_session_id,
        tools=[_client_tool("tool_a")],
    )
    monkeypatch.setattr("mcp_core.mcp_protocol.get_delegation_broker", lambda: tunnel_broker)

    request_a = type("Request", (), {"headers": {"x-root-session-id": root_a.root_session_id}, "query_params": {}})()
    listed_a_response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 40,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        request=request_a,
        profile="client_harness",
    )
    listed_a = json.loads(listed_a_response["result"]["content"][0]["text"])

    root_b = backend_broker.create_root_session(root_session_id="root-action-b", hub_tab_id=910004)
    backend_broker.bind_client_tool_registry(
        job_id="req-action-b",
        provider_worker_id=910004,
        root_session_id=root_b.root_session_id,
        tools=[_client_tool("tool_b")],
    )
    request_b = type("Request", (), {"headers": {"x-root-session-id": root_b.root_session_id}, "query_params": {}})()
    listed_b_response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 41,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        request=request_b,
        profile="client_harness",
    )
    listed_b = json.loads(listed_b_response["result"]["content"][0]["text"])

    wrong_pair = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 42,
            "method": "tools/call",
            "params": {
                "name": "action",
                "arguments": {
                    "context": listed_b["context"],
                    "tool_id": listed_a["tools"][0]["tool_id"],
                    "input": {"value": "x"},
                },
            },
        },
        profile="client_harness",
    )
    invalid_schema = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 43,
            "method": "tools/call",
            "params": {
                "name": "action",
                "arguments": {
                    "context": listed_a["context"],
                    "tool_id": listed_a["tools"][0]["tool_id"],
                    "input": {},
                },
            },
        },
        profile="client_harness",
    )
    backend_broker.deactivate_client_tool_registry(registry_a.registry_id)
    stale_context = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 45,
            "method": "tools/call",
            "params": {
                "name": "action",
                "arguments": {
                    "context": listed_a["context"],
                    "tool_id": listed_a["tools"][0]["tool_id"],
                    "input": {"value": "x"},
                },
            },
        },
        profile="client_harness",
    )

    assert wrong_pair["result"]["isError"] is True
    assert "tool_id is not available" in wrong_pair["result"]["content"][0]["text"]
    assert invalid_schema["result"]["isError"] is True
    assert "schema validation" in invalid_schema["result"]["content"][0]["text"]
    assert stale_context["result"]["isError"] is True
    assert "stale, unknown, or no longer active" in stale_context["result"]["content"][0]["text"]


@pytest.mark.asyncio
async def test_client_harness_get_tools_fails_closed_when_multiple_requests_are_ambiguous(monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace

    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    for suffix, tab_id in [("a", 910003), ("b", 910004)]:
        root = backend_broker.create_root_session(root_session_id=f"root-ambiguous-{suffix}", hub_tab_id=tab_id)
        backend_broker.bind_client_tool_registry(
            job_id=f"req-ambiguous-{suffix}",
            provider_worker_id=tab_id,
            root_session_id=root.root_session_id,
            tools=[_client_tool(f"tool_{suffix}")],
        )
    monkeypatch.setattr("mcp_core.mcp_protocol.get_delegation_broker", lambda: tunnel_broker)
    import swarm_engine as swarm_engine_module

    monkeypatch.setattr(
        swarm_engine_module,
        "swarm_engine",
        SimpleNamespace(lock=threading.RLock(), tabs={}),
    )

    response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 44,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        profile="client_harness",
    )

    assert response["result"]["isError"] is True
    assert "No unambiguous active client tool registry" in response["result"]["content"][0]["text"]


@pytest.mark.asyncio
async def test_packaged_stdio_uses_executable_scoped_broker_across_different_cwds(monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace

    install_root = tmp_path / "packaged-install"
    backend_cwd = tmp_path / "backend-cwd"
    tunnel_cwd = tmp_path / "tunnel-cwd"
    install_root.mkdir()
    backend_cwd.mkdir()
    tunnel_cwd.mkdir()
    executable = install_root / "gpt_agent.exe"

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))

    monkeypatch.chdir(backend_cwd)
    backend_broker = DelegationBroker()
    root = backend_broker.create_root_session(
        root_session_id="root-packaged-cross-cwd",
        hub_tab_id=910003,
    )
    registry = backend_broker.bind_client_tool_registry(
        job_id="req-packaged-cross-cwd",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe")],
    )

    monkeypatch.chdir(tunnel_cwd)
    tunnel_broker = DelegationBroker()
    expected_state = install_root / ".gpt-agent" / "swarm" / "behavior_sessions.json"
    assert backend_broker._persistence_path == expected_state
    assert tunnel_broker._persistence_path == expected_state

    monkeypatch.setattr("mcp_core.mcp_protocol.get_delegation_broker", lambda: tunnel_broker)
    import swarm_engine as swarm_engine_module

    monkeypatch.setattr(
        swarm_engine_module,
        "swarm_engine",
        SimpleNamespace(lock=threading.RLock(), tabs={}),
    )

    response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 441,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        profile="client_harness",
    )

    assert response["result"]["isError"] is False
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["context"] == mcp_protocol._client_registry_context(registry)
    assert [tool["name"] for tool in payload["tools"] if tool["owner"] == "client"] == [
        "client_probe"
    ]


@pytest.mark.asyncio
async def test_client_harness_get_tools_ignores_registry_for_dead_worker(monkeypatch, tmp_path):
    import threading
    import time
    from types import SimpleNamespace

    persistence = tmp_path / "behavior_sessions.json"
    broker = DelegationBroker(str(persistence))
    stale_root = broker.create_root_session(
        root_session_id="root-stale-worker",
        hub_tab_id=910099,
    )
    broker.bind_client_tool_registry(
        job_id="req-stale-worker",
        provider_worker_id=910099,
        root_session_id=stale_root.root_session_id,
        tools=[_client_tool("stale_tool")],
    )
    live_root = broker.create_root_session(
        root_session_id="root-live-worker",
        hub_tab_id=910003,
    )
    live_registry = broker.bind_client_tool_registry(
        job_id="req-live-worker",
        provider_worker_id=910003,
        root_session_id=live_root.root_session_id,
        tools=[_client_tool("live_tool")],
    )

    engine = SimpleNamespace(
        lock=threading.RLock(),
        tabs={
            910099: SimpleNamespace(
                last_seen=time.time() - 300,
                current_task_payload=None,
            ),
            910003: SimpleNamespace(
                last_seen=time.time(),
                current_task_payload=None,
            ),
        },
    )
    import swarm_engine as swarm_engine_module

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr("mcp_core.mcp_protocol.get_delegation_broker", lambda: broker)

    selected = mcp_protocol._resolve_client_tool_registry(SimpleNamespace(headers={}, query_params={}))

    assert selected is not None
    assert selected.registry_id == live_registry.registry_id


@pytest.mark.asyncio
async def test_stdio_client_tool_call_is_visible_to_backend_continuation(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    root = backend_broker.create_root_session(
        root_session_id="root-stdio-client-call",
        hub_tab_id=910003,
    )
    registry = backend_broker.bind_client_tool_registry(
        job_id="req-stdio-client-call",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe")],
    )
    appended = []
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_delegation_broker",
        lambda: tunnel_broker,
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.append_stream_log",
        lambda job_id, event: appended.append((job_id, event)) or True,
    )
    incoming = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "client_probe",
                    "arguments": {"value": "CANARY_1102"},
                },
            }
        ) + "\n"
    )
    outgoing = io.StringIO()

    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="hub")
    response = json.loads(outgoing.getvalue().strip())
    ack = json.loads(response["result"]["content"][0]["text"])
    call_id = ack["call_id"]

    assert exit_code == 0
    assert response["result"]["isError"] is False
    assert ack["status"] == "client_execution_requested"
    assert ack["tool"] == "client_probe"
    assert appended[0][0] == registry.job_id
    assert appended[0][1]["call_id"] == call_id
    assert appended[0][1]["arguments"] == {"value": "CANARY_1102"}

    direct = backend_broker.get_direct_tool_call(call_id)
    assert direct is not None
    assert direct.root_session_id == root.root_session_id
    assert direct.tool_registry_id == registry.registry_id
    assert direct.provider_worker_id == 910003
    assert backend_broker.complete_direct_tool_calls_batch([call_id]) == 910003
    assert tunnel_broker.get_direct_tool_call(call_id).status == "completed"


@pytest.mark.asyncio
async def test_stdio_client_tool_call_is_visible_to_backend_continuation(monkeypatch, tmp_path):
    persistence = tmp_path / "behavior_sessions.json"
    tunnel_broker = DelegationBroker(str(persistence))
    backend_broker = DelegationBroker(str(persistence))
    root = backend_broker.create_root_session(
        root_session_id="root-stdio-client-call",
        hub_tab_id=910003,
    )
    registry = backend_broker.bind_client_tool_registry(
        job_id="req-stdio-client-call",
        provider_worker_id=910003,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe")],
    )
    appended = []
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_delegation_broker",
        lambda: tunnel_broker,
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.append_stream_log",
        lambda job_id, event: appended.append((job_id, event)) or True,
    )
    incoming = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "client_probe",
                    "arguments": {"value": "CANARY_1102"},
                },
            }
        ) + "\n"
    )
    outgoing = io.StringIO()

    exit_code = await serve_stdio(stdin=incoming, stdout=outgoing, profile="hub")
    response = json.loads(outgoing.getvalue().strip())
    ack = json.loads(response["result"]["content"][0]["text"])
    call_id = ack["call_id"]

    assert exit_code == 0
    assert response["result"]["isError"] is False
    assert ack["status"] == "client_execution_requested"
    assert ack["tool"] == "client_probe"
    assert appended[0][0] == registry.job_id
    assert appended[0][1]["call_id"] == call_id
    assert appended[0][1]["arguments"] == {"value": "CANARY_1102"}

    direct = backend_broker.get_direct_tool_call(call_id)
    assert direct is not None
    assert direct.root_session_id == root.root_session_id
    assert direct.tool_registry_id == registry.registry_id
    assert direct.provider_worker_id == 910003
    assert backend_broker.complete_direct_tool_calls_batch([call_id]) == 910003
    assert tunnel_broker.get_direct_tool_call(call_id).status == "completed"
