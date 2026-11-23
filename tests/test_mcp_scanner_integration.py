import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import Request
import bridge_core.mcp_scanner.status as scanner_status_module

from bridge_core.behavior.delegation_broker import (
    get_delegation_broker,
    reset_delegation_broker,
)
from bridge_core.mcp_scanner import (
    MCPScannerClient,
    MCPScannerError,
    append_scanner_provider_tools,
    build_provider_tool_projection,
    dispatch_scanner_tool,
    format_mcp_server_catalog,
    get_scanner_provider_tool_definitions,
    get_scanner_status,
    scanner_logical_tool_from_provider_name,
)
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator
from bridge_core.settings_manager import _normalize_bridge_settings
from mcp_core.mcp_protocol import handle_mcp_jsonrpc


@pytest.fixture(autouse=True)
def isolated_broker(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    reset_delegation_broker()
    yield
    reset_delegation_broker()


def _client_tool(name: str):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"client-owned {name}",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    }


def _request(root_session_id: str):
    request = MagicMock(spec=Request)
    request.headers = {"x-root-session-id": root_session_id}
    request.query_params = {}
    return request


class _StreamResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


def _scanner_provider_stream_client(provider: str):
    class ScannerProviderStreamClient:
        instances = []

        def __init__(self, base_url=None, **_kwargs):
            self.base_url = base_url
            self.posts = []
            self.__class__.instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, path, **_kwargs):
            if "/swarm/external/result?task_id=" in path:
                task_id = path.split("task_id=", 1)[1]
                if task_id.startswith("scanner-tool-"):
                    return _StreamResponse({
                        "status": "ok",
                        "result": f"{provider} continued after Scanner result",
                    })
                return _StreamResponse({"status": "ok", "result": ""})
            if "/swarm/streams/" not in path:
                return _StreamResponse({"status": "ok"})

            job_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
            if job_id.startswith("scanner-tool-"):
                text = f"{provider} continued after Scanner result"
                return _StreamResponse({
                    "events": [
                        {"kind": "snapshot", "text": text},
                        {"kind": "done", "text": text},
                    ],
                    "next_offset": 2,
                })

            raw_text = '<call:backendos_mcp_search>{"query":"repo"}</call>'
            return _StreamResponse({
                "events": [
                    {
                        "kind": "tool_call",
                        "call_id": f"call_scanner_{provider}",
                        "name": "backendos_mcp_search",
                        "arguments": {"query": "repo"},
                        "wire_type": "function",
                        "provider": provider,
                    },
                    {"kind": "done", "text": raw_text},
                ],
                "next_offset": 2,
            })

        async def post(self, path, **kwargs):
            self.posts.append((path, kwargs.get("json") or {}))
            return _StreamResponse({"status": "ok", "cleared": True})

    return ScannerProviderStreamClient


def _scanner_provider_ctx(provider: str, *, stream: bool) -> PipelineContext:
    settings = {
        "preferred_provider": provider,
        "use_native_grammar_protocol": False,
        "native_grammar_syntax_version": "standard",
        "qa_daemon_enabled": False,
        "mcp_scanner_integration_enabled": True,
    }
    return PipelineContext(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        stream=stream,
        model="backend-os-browser",
        tools=append_scanner_provider_tools([_client_tool("client_probe")], settings),
        bridge_settings=settings,
        request_id=f"scanner-{provider}-{'stream' if stream else 'nonstream'}",
        target_tab_id=910001 if provider == "gemini" else 910002,
        job_id=f"scanner-{provider}-{'stream' if stream else 'nonstream'}",
    )


def _scanner_continuation_payload(text: str) -> dict:
    lines = str(text or "").splitlines()
    assert len(lines) >= 2
    assert lines[0].startswith("[BackendOS MCP-Scanner Tool Result (")
    return json.loads(lines[1])


def _scanner_continuation_request(client_type) -> dict:
    return next(
        payload
        for client in client_type.instances
        for path, payload in client.posts
        if path == "/swarm/external/enqueue"
        and str(payload.get("client_job_id") or "").startswith("scanner-tool-")
    )


def test_scanner_settings_default_on_and_sanitized():
    defaulted = _normalize_bridge_settings({})
    assert defaulted["mcp_scanner_integration_enabled"] is True
    assert defaulted["mcp_scanner_base_url"] == "http://127.0.0.1:38450/api/v1"
    assert defaulted["mcp_scanner_timeout_ms"] == 10000

    normalized = _normalize_bridge_settings(
        {
            "mcp_scanner_integration_enabled": False,
            "mcp_scanner_base_url": "file:///tmp/scanner",
            "mcp_scanner_timeout_ms": 999999,
        }
    )
    assert normalized["mcp_scanner_integration_enabled"] is False
    assert normalized["mcp_scanner_base_url"] == "http://127.0.0.1:38450/api/v1"
    assert normalized["mcp_scanner_timeout_ms"] == 120000


def test_provider_catalog_augments_client_tools_without_mcp_search_collision():
    client_tools = [_client_tool("mcp_search")]
    tools = append_scanner_provider_tools(
        client_tools,
        {"mcp_scanner_integration_enabled": True},
    )
    names = [tool["function"]["name"] for tool in tools]
    assert names == [
        "mcp_search",
        "backendos_mcp_search",
        "backendos_mcp_get_schema",
        "backendos_mcp_call",
    ]
    assert append_scanner_provider_tools(
        client_tools,
        {"mcp_scanner_integration_enabled": False},
    ) == client_tools


@pytest.mark.asyncio
async def test_provider_projection_without_client_tools_skips_scanner_inventory():
    scanner = MagicMock()
    scanner.servers = AsyncMock(side_effect=AssertionError("scanner servers should not be queried"))
    scanner.tools = AsyncMock(side_effect=AssertionError("scanner tools should not be queried"))

    projection = await build_provider_tool_projection(
        [],
        {"mcp_scanner_integration_enabled": True},
        include_scanner_meta_tools=True,
        client=scanner,
    )

    assert [tool["function"]["name"] for tool in projection.tools] == [
        "backendos_mcp_search",
        "backendos_mcp_get_schema",
        "backendos_mcp_call",
    ]
    assert projection.visible_client_tool_indices == []
    assert projection.hidden_client_tool_names == []
    assert projection.mcp_servers == []
    assert projection.provenance_status == "ready"
    scanner.servers.assert_not_awaited()
    scanner.tools.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_projection_hides_only_exact_scanner_exposed_aliases():
    raw_tools = [
        _client_tool("read_files"),
        _client_tool("google-bigquery__execute_sql"),
        _client_tool("ordinary__double_underscore_name"),
    ]
    scanner = MagicMock()
    scanner.servers = AsyncMock(return_value={
        "servers": [{
            "id": "cline:google-bigquery",
            "name": "Google BigQuery",
            "domain": "cloud.google.com/bigquery",
            "summary": "BigQuery datasets, tables, SQL queries and jobs",
        }]
    })
    scanner.tools = AsyncMock(return_value={
        "tools": [{
            "id": "host:cline:google-bigquery:execute_sql",
            "serverId": "cline:google-bigquery",
            "originalName": "execute_sql",
            "clientExposedNames": ["google-bigquery__execute_sql"],
        }]
    })

    projection = await build_provider_tool_projection(
        raw_tools,
        {"mcp_scanner_integration_enabled": True},
        include_scanner_meta_tools=True,
        client=scanner,
    )

    projected_names = [tool["function"]["name"] for tool in projection.tools]
    assert projected_names == [
        "read_files",
        "ordinary__double_underscore_name",
        "backendos_mcp_search",
        "backendos_mcp_get_schema",
        "backendos_mcp_call",
    ]
    assert projection.visible_client_tool_indices == [0, 2]
    assert projection.hidden_client_tool_names == ["google-bigquery__execute_sql"]
    assert projection.mcp_servers == [{
        "id": "cline:google-bigquery",
        "name": "Google BigQuery",
        "tool_count": 1,
        "domain": "cloud.google.com/bigquery",
        "summary": "BigQuery datasets, tables, SQL queries and jobs",
    }]
    # The raw execution registry is intentionally untouched.
    assert [tool["function"]["name"] for tool in raw_tools] == [
        "read_files",
        "google-bigquery__execute_sql",
        "ordinary__double_underscore_name",
    ]
    catalog_text = format_mcp_server_catalog(projection.mcp_servers)
    assert "Google BigQuery" in catalog_text
    assert "cloud.google.com/bigquery" in catalog_text
    assert "execute_sql" not in catalog_text


@pytest.mark.asyncio
async def test_provider_projection_does_not_strip_by_prefix_or_ambiguous_alias():
    raw_tools = [
        _client_tool("google-bigquery__execute_sql"),
        _client_tool("custom__native_tool"),
    ]
    scanner = MagicMock()
    scanner.servers = AsyncMock(return_value={
        "servers": [
            {"id": "server-a", "name": "A"},
            {"id": "server-b", "name": "B"},
        ]
    })
    scanner.tools = AsyncMock(return_value={
        "tools": [
            {
                "serverId": "server-a",
                "originalName": "execute_sql",
                "clientExposedNames": ["google-bigquery__execute_sql"],
            },
            {
                "serverId": "server-b",
                "originalName": "execute_sql",
                "clientExposedNames": ["google-bigquery__execute_sql"],
            },
        ]
    })

    projection = await build_provider_tool_projection(
        raw_tools,
        {"mcp_scanner_integration_enabled": True},
        include_scanner_meta_tools=False,
        client=scanner,
    )
    assert projection.hidden_client_tool_names == []
    assert projection.visible_client_tool_indices == [0, 1]
    assert [tool["function"]["name"] for tool in projection.tools] == [
        "google-bigquery__execute_sql",
        "custom__native_tool",
    ]


@pytest.mark.asyncio
async def test_provider_projection_fails_open_for_orphaned_alias_provenance():
    raw_tools = [_client_tool("google-bigquery__execute_sql")]
    scanner = MagicMock()
    scanner.servers = AsyncMock(return_value={"servers": []})
    scanner.tools = AsyncMock(return_value={
        "tools": [{
            "serverId": "missing-server",
            "originalName": "execute_sql",
            "clientExposedNames": ["google-bigquery__execute_sql"],
        }]
    })

    projection = await build_provider_tool_projection(
        raw_tools,
        {"mcp_scanner_integration_enabled": True},
        include_scanner_meta_tools=False,
        client=scanner,
    )

    assert projection.hidden_client_tool_names == []
    assert projection.visible_client_tool_indices == [0]
    assert [tool["function"]["name"] for tool in projection.tools] == [
        "google-bigquery__execute_sql"
    ]
    assert projection.mcp_servers == []


@pytest.mark.asyncio
async def test_scanner_status_disabled_does_not_probe():
    client = MagicMock()
    status = await get_scanner_status(
        {"mcp_scanner_integration_enabled": False},
        client=client,
    )
    assert status == {
        "enabled": False,
        "ready": False,
        "healthy": False,
        "status": "disabled",
        "error": None,
    }
    client.health.assert_not_called()


@pytest.mark.asyncio
async def test_scanner_status_ready_and_unavailable_are_distinct_from_enabled():
    healthy_client = MagicMock()
    healthy_client.health = AsyncMock(return_value={"status": "ok", "version": "1"})
    ready = await get_scanner_status(
        {"mcp_scanner_integration_enabled": True},
        client=healthy_client,
    )
    assert ready["enabled"] is True
    assert ready["ready"] is True
    assert ready["healthy"] is True
    assert ready["status"] == "ready"
    assert ready["health"]["status"] == "ok"

    down_client = MagicMock()
    down_client.health = AsyncMock(
        side_effect=MCPScannerError("SCANNER_UNAVAILABLE", "MCP-Scanner is unavailable: ConnectError")
    )
    down = await get_scanner_status(
        {"mcp_scanner_integration_enabled": True},
        client=down_client,
    )
    assert down["enabled"] is True
    assert down["ready"] is False
    assert down["healthy"] is False
    assert down["status"] == "unavailable"
    assert down["error"]["code"] == "SCANNER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_scanner_status_dashboard_cache_reuses_recent_probe(monkeypatch):
    scanner_status_module._status_cache = None
    client = MagicMock()
    client.health = AsyncMock(return_value={"status": "ok", "version": "cache-test"})
    monkeypatch.setattr(
        scanner_status_module.MCPScannerClient,
        "from_settings",
        staticmethod(lambda _settings: client),
    )
    settings = {
        "mcp_scanner_integration_enabled": True,
        "mcp_scanner_base_url": "http://scanner-cache-test.local/api/v1",
    }

    first = await get_scanner_status(settings)
    second = await get_scanner_status(settings)

    assert first["status"] == "ready"
    assert second == first
    client.health.assert_awaited_once()
    scanner_status_module._status_cache = None


@pytest.mark.asyncio
async def test_scanner_rest_adapter_uses_contract_and_bearer_auth():
    seen = []

    async def handler(request: httpx.Request):
        seen.append(request)
        if request.url.path.endswith("/tools/search"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "results": [
                            {
                                "toolId": "srv:tool",
                                "name": "tool",
                                "serverId": "srv",
                                "description": "",
                                "category": "test",
                                "score": 1,
                                "schemaAvailable": True,
                            }
                        ],
                        "pagination": {"total": 1, "limit": 5, "offset": 0, "hasMore": False},
                    },
                },
            )
        if request.url.path.endswith("/tools/schemas"):
            return httpx.Response(
                200,
                json={"success": True, "data": {"schemas": [{"toolId": "srv:tool"}]}},
            )
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "serverId": "srv",
                    "toolName": "tool",
                    "isError": False,
                    "content": [{"type": "text", "text": "ok"}],
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport_client:
        client = MCPScannerClient(
            base_url="http://127.0.0.1:38450/api/v1",
            auth_token="test-token",
            client=transport_client,
        )
        search = await dispatch_scanner_tool(
            "mcp_search",
            {"query": "filesystem", "limit": 5},
            settings={"mcp_scanner_integration_enabled": True},
            client=client,
        )
        schema = await dispatch_scanner_tool(
            "mcp_get_schema",
            {"tool_ids": ["srv:tool"]},
            settings={"mcp_scanner_integration_enabled": True},
            client=client,
        )
        call = await dispatch_scanner_tool(
            "mcp_call",
            {"server_id": "srv", "tool_name": "tool", "arguments": {"x": 1}},
            settings={"mcp_scanner_integration_enabled": True},
            client=client,
        )

    assert search["tool"] == "mcp_search"
    assert schema["tool"] == "mcp_get_schema"
    assert call["tool"] == "mcp_call"
    assert [request.url.path for request in seen] == [
        "/api/v1/tools/search",
        "/api/v1/tools/schemas",
        "/api/v1/servers/srv/tools/tool/call",
    ]
    assert all(request.headers["Authorization"] == "Bearer test-token" for request in seen)


@pytest.mark.asyncio
async def test_scanner_transport_failure_is_scoped_to_scanner():
    async def handler(_request: httpx.Request):
        raise httpx.ConnectError("offline")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport_client:
        client = MCPScannerClient(client=transport_client)
        with pytest.raises(MCPScannerError) as exc:
            await dispatch_scanner_tool(
                "mcp_search",
                {"query": "x"},
                settings={"mcp_scanner_integration_enabled": True},
                client=client,
            )
    assert exc.value.code == "SCANNER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_chatgpt_get_tools_keeps_client_and_scanner_owners_distinct(monkeypatch):
    broker = get_delegation_broker()
    root = broker.create_root_session(root_session_id="root-scanner", hub_tab_id=910201)
    broker.bind_client_tool_registry(
        job_id="job-scanner",
        provider_worker_id=910201,
        root_session_id=root.root_session_id,
        tools=[_client_tool("mcp_search")],
    )
    request = _request(root.root_session_id)

    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_bridge_settings",
        lambda: {"mcp_scanner_integration_enabled": True},
    )
    get_tools_response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        request=request,
        profile="client_harness",
    )
    payload = json.loads(get_tools_response["result"]["content"][0]["text"])
    assert [tool["name"] for tool in payload["tools"]] == [
        "mcp_search",
        "mcp_search",
        "mcp_get_schema",
        "mcp_call",
    ]
    assert [tool["owner"] for tool in payload["tools"]] == [
        "client",
        "mcp_scanner",
        "mcp_scanner",
        "mcp_scanner",
    ]
    assert len({tool["tool_id"] for tool in payload["tools"]}) == 4

    scanner_descriptor = next(
        tool for tool in payload["tools"]
        if tool["owner"] == "mcp_scanner" and tool["name"] == "mcp_search"
    )
    scanner_dispatch = AsyncMock(
        return_value={
            "status": "ok",
            "owner": "mcp_scanner",
            "tool": "mcp_search",
            "result": {"success": True, "data": {"results": []}},
        }
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.dispatch_scanner_tool",
        scanner_dispatch,
    )
    append_stream = MagicMock(return_value=True)
    monkeypatch.setattr("mcp_core.mcp_protocol.append_stream_log", append_stream)

    scanner_response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "action",
                "arguments": {
                    "context": payload["context"],
                    "tool_id": scanner_descriptor["tool_id"],
                    "input": {"query": "repo"},
                },
            },
        },
        request=request,
        profile="client_harness",
    )
    assert scanner_response["result"]["isError"] is False
    scanner_dispatch.assert_awaited_once()
    append_stream.assert_not_called()

    client_descriptor = next(
        tool for tool in payload["tools"]
        if tool["owner"] == "client" and tool["name"] == "mcp_search"
    )
    client_response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "action",
                "arguments": {
                    "context": payload["context"],
                    "tool_id": client_descriptor["tool_id"],
                    "input": {"query": "repo"},
                },
            },
        },
        request=request,
        profile="client_harness",
    )
    ack = json.loads(client_response["result"]["content"][0]["text"])
    assert ack["status"] == "client_execution_requested"
    assert ack["tool"] == "mcp_search"
    append_stream.assert_called_once()
    assert scanner_dispatch.await_count == 1


@pytest.mark.asyncio
async def test_chatgpt_get_tools_uses_projection_but_keeps_raw_execution_registry(monkeypatch):
    broker = get_delegation_broker()
    root = broker.create_root_session(root_session_id="root-projected", hub_tab_id=910211)
    registry = broker.bind_client_tool_registry(
        job_id="job-projected",
        provider_worker_id=910211,
        root_session_id=root.root_session_id,
        tools=[
            _client_tool("read_files"),
            _client_tool("google-bigquery__execute_sql"),
        ],
        visible_tool_indices=[0],
        mcp_server_catalog=[{
            "id": "cline:google-bigquery",
            "name": "Google BigQuery",
            "domain": "cloud.google.com/bigquery",
            "summary": "BigQuery SQL and jobs",
            "tool_count": 1,
        }],
    )
    request = _request(root.root_session_id)
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_bridge_settings",
        lambda: {"mcp_scanner_integration_enabled": True},
    )

    response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 77,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        request=request,
        profile="client_harness",
    )
    payload = json.loads(response["result"]["content"][0]["text"])
    assert [tool["name"] for tool in payload["tools"]] == [
        "read_files",
        "mcp_search",
        "mcp_get_schema",
        "mcp_call",
    ]
    assert all(tool["name"] != "google-bigquery__execute_sql" for tool in payload["tools"])
    assert payload["mcp_servers"] == registry.mcp_server_catalog
    # Execution/correlation retains the complete client contract even though
    # one schema is deliberately absent from provider discovery.
    assert [tool["function"]["name"] for tool in registry.tools] == [
        "read_files",
        "google-bigquery__execute_sql",
    ]


@pytest.mark.asyncio
async def test_chatgpt_scanner_does_not_expand_native_connector_surface(monkeypatch):
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_bridge_settings",
        lambda: {"mcp_scanner_integration_enabled": True},
    )
    response = await handle_mcp_jsonrpc(
        {"jsonrpc": "2.0", "id": 31, "method": "tools/list", "params": {}},
        request=_request("root-scanner-surface"),
        profile="client_harness",
    )
    assert [tool["name"] for tool in response["result"]["tools"]] == [
        "get_tools",
        "action",
    ]


@pytest.mark.asyncio
async def test_chatgpt_get_tools_scanner_off_is_client_only(monkeypatch):
    broker = get_delegation_broker()
    root = broker.create_root_session(root_session_id="root-scanner-off", hub_tab_id=910202)
    broker.bind_client_tool_registry(
        job_id="job-scanner-off",
        provider_worker_id=910202,
        root_session_id=root.root_session_id,
        tools=[_client_tool("client_probe")],
    )
    monkeypatch.setattr(
        "mcp_core.mcp_protocol.get_bridge_settings",
        lambda: {"mcp_scanner_integration_enabled": False},
    )
    response = await handle_mcp_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_tools", "arguments": {}},
        },
        request=_request(root.root_session_id),
        profile="client_harness",
    )
    payload = json.loads(response["result"]["content"][0]["text"])
    assert [(tool["owner"], tool["name"]) for tool in payload["tools"]] == [
        ("client", "client_probe")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gemini", "deepseek"])
@pytest.mark.parametrize("stream", [True, False])
async def test_provider_scanner_call_stays_internal_and_resumes_same_tab(
    monkeypatch,
    provider,
    stream,
):
    ctx = _scanner_provider_ctx(provider, stream=stream)
    client_type = _scanner_provider_stream_client(provider)
    scanner_dispatch = AsyncMock(
        return_value={
            "status": "ok",
            "owner": "mcp_scanner",
            "tool": "mcp_search",
            "result": {"success": True, "data": {"results": []}},
        }
    )

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        client_type,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        lambda _port: "http://127.0.0.1:3210",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        lambda: "test-token",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        lambda: ctx.bridge_settings,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.dispatch_scanner_tool",
        scanner_dispatch,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator._read_terminal_stream_text",
        lambda _job_id: None,
    )

    response = await StreamOrchestrator.generate_sse(ctx)
    if stream:
        messages = []
        async for raw in response.body_iterator:
            line = raw.decode() if isinstance(raw, bytes) else raw
            for event_line in line.splitlines():
                if event_line.startswith("data: {"):
                    messages.append(json.loads(event_line[6:]))
        emitted_tool_calls = [
            call
            for message in messages
            for call in message["choices"][0]["delta"].get("tool_calls", [])
        ]
        assert emitted_tool_calls == []
        assert any(
            f"{provider} continued after Scanner result"
            in message["choices"][0]["delta"].get("content", "")
            for message in messages
        )
    else:
        choice = response["choices"][0]
        assert choice["finish_reason"] == "stop"
        assert choice["message"].get("tool_calls") in (None, [])
        assert f"{provider} continued after Scanner result" in choice["message"]["content"]

    scanner_dispatch.assert_awaited_once_with(
        "mcp_search",
        {"query": "repo"},
        settings=ctx.bridge_settings,
    )
    continuation = _scanner_continuation_request(client_type)
    assert continuation["tab_id"] == ctx.target_tab_id
    assert continuation["submit_enabled"] is False
    assert "[BackendOS MCP-Scanner Tool Result (mcp_search)]" in continuation["text"]
    continuation_payload = _scanner_continuation_payload(continuation["text"])
    assert continuation_payload["owner"] == "mcp_scanner"
    assert continuation_payload["status"] == "ok"


@pytest.mark.asyncio
async def test_provider_scanner_failure_is_scoped_and_still_resumes_provider(monkeypatch):
    provider = "gemini"
    ctx = _scanner_provider_ctx(provider, stream=True)
    client_type = _scanner_provider_stream_client(provider)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient",
        client_type,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        lambda _port: "http://127.0.0.1:3210",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        lambda: "test-token",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        lambda: ctx.bridge_settings,
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.dispatch_scanner_tool",
        AsyncMock(
            side_effect=MCPScannerError(
                "SCANNER_UNAVAILABLE",
                "MCP-Scanner is unavailable: ConnectError",
            )
        ),
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.asyncio.sleep",
        no_sleep,
    )

    response = await StreamOrchestrator.generate_sse(ctx)
    messages = []
    async for raw in response.body_iterator:
        line = raw.decode() if isinstance(raw, bytes) else raw
        for event_line in line.splitlines():
            if event_line.startswith("data: {"):
                messages.append(json.loads(event_line[6:]))

    assert not any(
        message["choices"][0]["delta"].get("tool_calls")
        for message in messages
    )
    continuation = _scanner_continuation_request(client_type)
    assert continuation["tab_id"] == ctx.target_tab_id
    continuation_payload = _scanner_continuation_payload(continuation["text"])
    assert continuation_payload["status"] == "error"
    assert continuation_payload["error"]["code"] == "SCANNER_UNAVAILABLE"
    assert continuation_payload["error"]["message"] == "MCP-Scanner is unavailable: ConnectError"


@pytest.mark.asyncio
async def test_scanner_error_preserves_structured_code_and_remediation():
    async def handler(_request: httpx.Request):
        return httpx.Response(
            403,
            json={
                "success": False,
                "error": {
                    "code": "SERVER_NOT_APPROVED",
                    "message": "Security Policy: MCP Server 'test-server' is not approved.",
                    "remediation": "Call POST /api/v1/servers/test-server/approve to approve it.",
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport_client:
        client = MCPScannerClient(client=transport_client)
        with pytest.raises(MCPScannerError) as exc:
            await client.call("test-server", "some_tool", {}, timeout_ms=30000)

        err = exc.value
        assert err.code == "SERVER_NOT_APPROVED"
        assert err.status_code == 403
        assert "Security Policy: MCP Server 'test-server' is not approved." in str(err)
        assert "Call POST /api/v1/servers/test-server/approve" in err.remediation
        assert err.remediation == "Call POST /api/v1/servers/test-server/approve to approve it."

        pub = err.public_dict()
        assert pub["code"] == "SERVER_NOT_APPROVED"
        assert pub["status_code"] == 403
        assert pub["remediation"] == "Call POST /api/v1/servers/test-server/approve to approve it."


@pytest.mark.asyncio
async def test_dispatch_honors_include_disabled_and_auto_enable_settings():
    scanner = MagicMock()
    scanner.search = AsyncMock(return_value={"total": 1, "tools": []})
    scanner.call = AsyncMock(return_value={"status": "executed"})

    # 1. Search with settings mcp_scanner_include_disabled = True
    settings = {
        "mcp_scanner_integration_enabled": True,
        "mcp_scanner_include_disabled": True,
        "mcp_scanner_auto_enable": True,
    }

    await dispatch_scanner_tool(
        "mcp_search",
        {"query": "sql"},
        settings=settings,
        client=scanner,
    )
    scanner.search.assert_awaited_once()
    search_payload = scanner.search.call_args[0][0]
    assert search_payload["filters"]["enabledOnly"] is False

    # 2. Call with settings mcp_scanner_auto_enable = True
    await dispatch_scanner_tool(
        "mcp_call",
        {
            "server_id": "test-srv",
            "tool_name": "exec_tool",
            "arguments": {"q": "SELECT 1"},
        },
        settings=settings,
        client=scanner,
    )
    scanner.call.assert_awaited_once_with(
        "test-srv",
        "exec_tool",
        {"q": "SELECT 1"},
        timeout_ms=30000,
        auto_enable=True,
    )


def test_scanner_logical_tool_resolution_with_forgiving_aliases():
    # Canonical wire names
    assert scanner_logical_tool_from_provider_name("backendos_mcp_search") == "mcp_search"
    assert scanner_logical_tool_from_provider_name("backendos_mcp_get_schema") == "mcp_get_schema"
    assert scanner_logical_tool_from_provider_name("backendos_mcp_call") == "mcp_call"

    # Forgiving aliases for models/prompts emitting logical names directly
    assert scanner_logical_tool_from_provider_name("mcp_search") == "mcp_search"
    assert scanner_logical_tool_from_provider_name("mcp_get_schema") == "mcp_get_schema"
    assert scanner_logical_tool_from_provider_name("mcp_call") == "mcp_call"

    # Unknown tools
    assert scanner_logical_tool_from_provider_name("read_files") is None
    assert scanner_logical_tool_from_provider_name("unknown_tool") is None

    # Verify provider tool definitions use canonical wire names
    provider_defs = get_scanner_provider_tool_definitions({"mcp_scanner_integration_enabled": True})
    names = [d["function"]["name"] for d in provider_defs]
    assert names == [
        "backendos_mcp_search",
        "backendos_mcp_get_schema",
        "backendos_mcp_call",
    ]
