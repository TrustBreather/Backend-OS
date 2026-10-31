import threading

import pytest

import openai_bridge
import swarm_engine as swarm_engine_module
from bridge_core.backend_tool_registry import backend_tool_registry
from bridge_core import prompt_formatter
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.native_protocol import find_native_tool_block
from bridge_core.settings_manager import get_bridge_settings
from bridge_core.qa_tools import extract_qa_tool_calls
from bridge_core.watchdog import (
    _build_qa_continuation_prompt,
    _dispatch_qa_task,
    build_qa_worker_prompt,
)


@pytest.fixture(autouse=True)
def clear_qa_dispatch_claims():
    import bridge_core.watchdog as watchdog

    watchdog._qa_dispatch_claims.clear()
    yield
    watchdog._qa_dispatch_claims.clear()


def test_qa_worker_prompt_contains_protocol_specific_final_handoff():
    prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_7_test",
        use_native_grammar=True,
    )

    profile = resolve_native_grammar_profile(
        get_bridge_settings().get("native_grammar_syntax_version")
    )
    block = find_native_tool_block(prompt, profile=profile)
    assert block is not None
    assert block.tool_name == "swarmExternalHarvest"
    assert "qa_tab_7_test" in block.body
    assert "close_after_harvest=true" in block.body
    assert "NEVER call or request multiple tools in parallel" in prompt


def test_direct_api_qa_prompt_does_not_emit_browser_handoff():
    prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_7_test",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": "Run a command",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
        use_native_grammar=True,
        include_handoff=False,
    )

    assert "swarmExternalHarvest" not in prompt
    assert "run_command" in prompt


def test_qa_prompt_uses_backend_internal_tools_not_client_tools():
    prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_7_test",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "client_private_delegator",
                    "description": "Client-only delegation tool",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
        use_native_grammar=True,
    )

    assert "client_private_delegator" not in prompt
    assert "run_command" in prompt
    assert "fs_read" in prompt
    assert "fs_search" in prompt
    assert "Use only BackendOS tools" in prompt


def test_qa_prompt_treats_main_intent_as_scope_and_resolves_tool_call_mismatch():
    prompt = build_qa_worker_prompt(
        "Gọi checkpoint, sau đó gọi DUY NHẤT 1 tool fs_read để đọc vài file và báo cáo.",
        "qa_tab_7_scope",
        use_native_grammar=True,
    )

    assert "[MAIN LLM CHECKPOINT INTENT — AUTHORITATIVE SCOPE]" in prompt
    assert "DUY NHẤT 1 tool fs_read" in prompt
    assert "Obey every explicit intent limit" in prompt
    assert "Make one work call, wait for its result" in prompt
    assert "do not broaden it" in prompt
    assert "Never emit bare [PASS]" in prompt
    assert "Intent checked:" in prompt
    assert "Evidence:" in prompt
    assert "Findings:" in prompt
    assert "Conclusion:" in prompt


def test_reused_qa_worker_prompt_reuses_context_without_replaying_tool_schema():
    full_prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_full",
        use_native_grammar=True,
    )
    reused_prompt = build_qa_worker_prompt(
        "Review the next change",
        "qa_tab_reused",
        use_native_grammar=True,
        reuse_context=True,
    )

    assert len(reused_prompt) < len(full_prompt)
    assert "EXISTING QA TAB" in reused_prompt
    assert "internal tool schema" in reused_prompt
    assert "run_command" not in reused_prompt
    assert "swarmExternalHarvest" in reused_prompt
    assert "qa_tab_reused" in reused_prompt


def test_qa_continuation_prompt_is_neutral_and_job_scoped():
    prompt = _build_qa_continuation_prompt(
        ["[Tool result: fs_read]\nREADME content"],
        close_after_harvest=False,
    )

    assert "[CHECKPOINT TOOL RESULTS]" not in prompt
    assert prompt.endswith(
        "After verification, submit exactly one final swarmExternalHarvest "
        "with the original job_id and close_after_harvest=false."
    )
    assert "Continue the original checkpoint intent" not in prompt
    assert "QA review" not in prompt


def test_empty_qa_continuation_keeps_dynamic_handoff_contract():
    prompt = _build_qa_continuation_prompt([], True)

    assert "no valid work-tool call" in prompt
    assert "close_after_harvest=true" in prompt


def test_backend_registry_owns_only_the_qa_safe_internal_set():
    names = {
        tool["function"]["name"] for tool in get_qa_internal_tools_for_test()
    }

    assert names == {"run_command", "fs_list", "fs_read", "fs_search"}
    assert not backend_tool_registry.has("set_as_hub")
    assert not backend_tool_registry.has("launch_as_worker")


def test_qa_fs_read_schema_uses_larger_bounded_preview():
    from bridge_core.qa_tools import (
        QA_FS_READ_DEFAULT_BYTES,
        QA_FS_READ_MAX_BYTES,
        get_qa_internal_tools,
    )

    fs_read = next(
        tool for tool in get_qa_internal_tools()
        if tool["function"]["name"] == "fs_read"
    )
    max_bytes = fs_read["function"]["parameters"]["properties"]["max_bytes"]

    assert max_bytes["default"] == QA_FS_READ_DEFAULT_BYTES == 256 * 1024
    assert max_bytes["maximum"] == QA_FS_READ_MAX_BYTES == 4 * 1024 * 1024


@pytest.mark.asyncio
async def test_qa_fs_read_clamps_oversized_request(monkeypatch):
    from bridge_core.qa_tools import QA_FS_READ_MAX_BYTES, execute_qa_internal_tool

    captured = []

    async def execute(tool_name, args, request):
        captured.append((tool_name, args, request))
        return ([{"type": "text", "text": "read"}], False)

    monkeypatch.setattr(
        "bridge_core.backend_tool_registry.backend_tool_registry.execute",
        execute,
    )

    await execute_qa_internal_tool(
        "fs_read",
        {"path": "large.txt", "max_bytes": 100 * 1024 * 1024},
        object(),
        job_id="qa_tab_7_read",
    )

    assert captured[0][1]["max_bytes"] == QA_FS_READ_MAX_BYTES


def test_qa_continuation_bound_preserves_edges():
    from bridge_core.watchdog import _bound_utf8_text

    value = "HEAD\n" + ("x" * 10000) + "\nTAIL"
    bounded = _bound_utf8_text(value, 512)

    assert len(bounded.encode("utf-8")) <= 512
    assert bounded.startswith("HEAD")
    assert bounded.endswith("TAIL")
    assert "QA RESULT COMPACTED" in bounded


@pytest.mark.asyncio
async def test_qa_continuation_retries_413_with_smaller_payload(monkeypatch):
    import bridge_core.watchdog as watchdog

    class Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.external_job_metadata = {
                "qa_tab_7_payload": {"tab_id": 99, "one_shot": True}
            }
            self.external_parent_tabs = {}
            self.external_callbacks = {}
            self.external_webhook_secrets = {}

        def save_state(self):
            return None

    class Response:
        def __init__(self, status_code):
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class Client:
        def __init__(self):
            self.calls = []

        async def post(self, path, json=None, **kwargs):
            self.calls.append((path, json))
            return Response(413 if len(self.calls) == 1 else 200)

    engine = Engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    client = Client()

    await watchdog._enqueue_qa_continuation(
        client,
        "qa_tab_7_payload",
        99,
        7,
        "payload=" + ("x" * 5_000_000),
        "token",
    )

    assert len(client.calls) == 2
    assert len(client.calls[0][1]["text"].encode("utf-8")) <= watchdog.QA_CONTINUATION_MAX_BYTES
    assert len(client.calls[1][1]["text"].encode("utf-8")) <= 2_000_000


def test_reusable_qa_worker_selection_requires_idle_matching_provider(monkeypatch):
    import threading
    from types import SimpleNamespace
    import bridge_core.watchdog as watchdog

    class Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.tabs = {
                10: SimpleNamespace(
                    tab_id=10,
                    role="qa_worker",
                    status="idle",
                    current_task_payload=None,
                    provider="deepseek",
                    last_seen=__import__("time").time(),
                ),
                11: SimpleNamespace(
                    tab_id=11,
                    role="qa_worker",
                    status="busy",
                    current_task_payload={"task_id": "busy"},
                    provider="deepseek",
                    last_seen=0,
                ),
                12: SimpleNamespace(
                    tab_id=12,
                    role="qa_worker",
                    status="idle",
                    current_task_payload=None,
                    provider="chatgpt",
                    last_seen=0,
                ),
            }

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", Engine())

    assert watchdog._find_reusable_qa_worker("deepseek") == 10
    assert watchdog._find_reusable_qa_worker("gemini") is None


@pytest.mark.asyncio
async def test_reuse_mode_keeps_worker_alive_when_qa_monitor_fails(monkeypatch):
    import threading
    import bridge_core.watchdog as watchdog

    class Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.external_job_metadata = {
                "qa_tab_7_failed": {
                    "qa_root_job_id": "qa_tab_7_failed",
                    "tab_id": 99,
                }
            }
            self.external_parent_tabs = {"qa_tab_7_failed": 7}
            self.external_callbacks = {}
            self.external_webhook_secrets = {}
            self.qa_handoffs = []
            self.recoveries = []

        def save_state(self):
            return None

        def recover_tab_task(self, tab_id, action="requeue"):
            self.recoveries.append((tab_id, action))
            return {"status": "ok", "action": action}

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, *_args, **_kwargs):
            raise RuntimeError("continuation endpoint unavailable")

    engine = Engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(watchdog.httpx, "AsyncClient", Client)
    monkeypatch.setattr(watchdog, "get_base_url", lambda _port: "http://127.0.0.1:3210")
    monkeypatch.setattr(watchdog, "get_app_token", lambda: "token")

    retired = []

    class Driver:
        async def retire_worker(self, **kwargs):
            retired.append(kwargs)

    monkeypatch.setattr(
        "bridge_core.hosts.get_host_driver_for_tab",
        lambda *_args, **_kwargs: Driver(),
    )

    await watchdog._monitor_browser_qa_stream(
        "qa_tab_7_failed",
        "qa_tab_7_failed",
        99,
        7,
        3210,
        request=object(),
        close_after_harvest=False,
    )

    assert engine.recoveries == [(99, "cancel")]
    assert retired == []
    assert engine.qa_handoffs[0]["job_id"] == "qa_tab_7_failed"


def test_qa_dispatch_claim_deduplicates_same_parent_and_persisted_job(monkeypatch):
    import bridge_core.watchdog as watchdog

    class Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.external_job_metadata = {}
            self.external_parent_tabs = {}
            self.external_results = {}

    engine = Engine()
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    watchdog._qa_dispatch_claims.clear()

    first_job, existing = watchdog._claim_qa_dispatch(7)
    assert first_job is not None
    assert existing is None

    duplicate_job, existing = watchdog._claim_qa_dispatch(7)
    assert duplicate_job is None
    assert existing == first_job

    watchdog._release_qa_dispatch_claim(first_job)
    engine.external_job_metadata["qa_tab_7_persisted"] = {
        "tab_id": 99,
        "qa_root_job_id": "qa_tab_7_persisted",
        "qa_parent_tab_id": 7,
    }
    engine.external_parent_tabs["qa_tab_7_persisted"] = 7

    persisted_job, existing = watchdog._claim_qa_dispatch(7)
    assert persisted_job is None
    assert existing == "qa_tab_7_persisted"
    watchdog._qa_dispatch_claims.clear()


def get_qa_internal_tools_for_test():
    from bridge_core.qa_tools import get_qa_internal_tools

    return get_qa_internal_tools()


@pytest.mark.asyncio
async def test_mcp_adapter_delegates_qa_safe_tool_to_core_registry(monkeypatch):
    calls = []

    async def execute(tool_name, args, request):
        calls.append((tool_name, args, request))
        return ([{"type": "text", "text": "registry result"}], False)

    monkeypatch.setattr(
        "bridge_core.backend_tool_registry.backend_tool_registry.execute",
        execute,
    )
    from mcp_core.mcp_executor import execute_mcp_tool

    request = object()
    result = await execute_mcp_tool(
        "fs_read",
        {"job_id": "mcp_default_session", "path": "README.md"},
        request,
    )

    assert result == ([{"type": "text", "text": "registry result"}], False)
    assert calls == [
        ("fs_read", {"job_id": "mcp_default_session", "path": "README.md"}, request)
    ]


@pytest.mark.parametrize("use_native_grammar", [False, True])
def test_qa_worker_prompt_never_instructs_reviewer_to_emit_checkpoint(
    monkeypatch,
    use_native_grammar,
):
    settings = {
        "qa_daemon_enabled": True,
        "use_native_grammar_protocol": use_native_grammar,
        "use_native_grammar_batch_mode": False,
        "native_hub_agent_enabled": True,
        "native_sub_agent_enabled": False,
        "native_context_compaction_enabled": True,
    }
    tools = [{
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a command",
            "parameters": {"type": "object", "properties": {}},
        },
    }]
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)

    ordinary_prompt = prompt_formatter.build_tool_guidance(tools)
    qa_prompt = build_qa_worker_prompt(
        "Review the latest change",
        "qa_tab_7_test",
        tools=tools,
        use_native_grammar=use_native_grammar,
    )

    assert "- checkpoint:" in ordinary_prompt
    assert "checkpoint control tool" in ordinary_prompt
    assert ":::checkpoint" not in qa_prompt
    assert "CheckpointCall" not in qa_prompt
    assert "swarmExternalHarvest" in qa_prompt


@pytest.mark.asyncio
async def test_qa_dispatch_enables_external_harvest(monkeypatch):
    captured = []
    base_urls = []
    monkeypatch.setattr(
        swarm_engine_module.swarm_engine,
        "tabs",
        {
            7: swarm_engine_module.SwarmTab(
                tab_id=7,
                role="backend-os-browser",
                last_seen=0.0,
                provider="deepseek",
                registration_kind="client",
            )
        },
    )

    class FakeClient:
        def __init__(self, **kwargs):
            base_urls.append(kwargs.get("base_url"))

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, path, json=None, headers=None, timeout=None):
            captured.append((path, json))
            return Response()

    async def ready(*args, **kwargs):
        return True

    monkeypatch.setattr("bridge_core.watchdog._wait_for_worker_registration", ready)

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

    provision_calls = []

    async def provision(*args, **kwargs):
        provision_calls.append(kwargs)
        return 99

    monkeypatch.setattr("bridge_core.watchdog.httpx.AsyncClient", lambda **kwargs: FakeClient(**kwargs))
    monkeypatch.setattr(
        "bridge_core.watchdog.get_base_url",
        lambda req_port: f"http://127.0.0.1:{req_port}/v1",
    )
    monkeypatch.setattr("bridge_core.watchdog.get_app_token", lambda: "token")
    monkeypatch.setattr(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        provision,
    )
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {
            "qa_daemon_provider": "deepseek",
            "plugins": [],
            "use_native_grammar_protocol": True,
        },
    )

    await _dispatch_qa_task(7, "hub-job", "Review this", tools=[], req_port=4321)

    assert len(captured) == 1
    assert base_urls == ["http://127.0.0.1:4321/v1"]
    path, payload = captured[0]
    assert path == "/swarm/external/enqueue"
    assert payload["tab_id"] == 99
    assert payload["submit_enabled"] is True
    assert payload["one_shot"] is True
    profile = resolve_native_grammar_profile(
        get_bridge_settings().get("native_grammar_syntax_version")
    )
    assert f"{profile.tool_open_marker} swarmExternalHarvest" in payload["text"]
    assert "qa_tab_7_" in payload["text"]
    assert "close_after_harvest=true" in payload["text"]
    assert provision_calls[0]["enable_stream_sync"] is True


@pytest.mark.asyncio
async def test_qa_dispatch_retires_worker_when_enqueue_fails(monkeypatch):
    calls = []
    base_urls = []
    retired = []

    class Response:
        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, **kwargs):
            base_urls.append(kwargs.get("base_url"))

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append((path, json))
            if path == "/swarm/external/enqueue":
                raise RuntimeError("enqueue unavailable")
            return Response()

    class Driver:
        async def provision_worker(self, *_args, **_kwargs):
            return 99

        async def retire_worker(self, **kwargs):
            retired.append(kwargs)
            return {"status": "ok", "retired": True}

    monkeypatch.setattr(
        "bridge_core.watchdog.httpx.AsyncClient",
        lambda **kwargs: FakeClient(**kwargs),
    )
    monkeypatch.setattr(
        "bridge_core.watchdog.get_base_url",
        lambda req_port: f"http://127.0.0.1:{req_port}/v1",
    )
    monkeypatch.setattr("bridge_core.watchdog.get_app_token", lambda: "token")
    async def ready(*args, **kwargs):
        return True

    monkeypatch.setattr("bridge_core.watchdog._wait_for_worker_registration", ready)
    monkeypatch.setattr(
        "bridge_core.hosts.get_host_driver_for_tab",
        lambda *_args, **_kwargs: Driver(),
    )
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {
            "qa_daemon_provider": "deepseek",
            "plugins": [],
            "use_native_grammar_protocol": True,
        },
    )

    await _dispatch_qa_task(7, "hub-job", "Review this", tools=[], req_port=4321)

    assert [path for path, _ in calls] == ["/swarm/external/enqueue"]
    assert retired == [{
        "tab_id": 99,
        "replacement_tab_id": None,
        "reason": "qa_dispatch_failed",
    }]
    assert base_urls == ["http://127.0.0.1:4321/v1"]


@pytest.mark.asyncio
async def test_qa_registration_wait_retries_until_extension_registers():
    responses = [
        type("Response", (), {"status_code": 200, "json": lambda self: {"registered": False}})(),
        type("Response", (), {"status_code": 200, "json": lambda self: {"registered": True}})(),
    ]
    calls = []

    class FakeClient:
        async def get(self, path, headers=None, timeout=None):
            calls.append(path)
            return responses.pop(0)

    from bridge_core.watchdog import _wait_for_worker_registration

    assert await _wait_for_worker_registration(
        FakeClient(), 99, "token", timeout_seconds=1
    ) is True
    assert calls == [
        "/swarm/pending_tasks?tab_id=99",
        "/swarm/pending_tasks?tab_id=99",
    ]


@pytest.mark.asyncio
async def test_direct_api_qa_does_not_require_browser_base_url(monkeypatch):
    calls = []

    class Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.qa_handoffs = []

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", Engine())

    class Response:
        status_code = 200
        text = "[PASS]"

    class FakeDirectClient:
        def __init__(self, **kwargs):
            assert kwargs == {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return Response()

    monkeypatch.setattr(
        "bridge_core.watchdog.httpx.AsyncClient",
        lambda **kwargs: FakeDirectClient(**kwargs),
    )
    monkeypatch.setattr(
        "bridge_core.watchdog.get_base_url",
        lambda _req_port: (_ for _ in ()).throw(
            AssertionError("direct API QA must not resolve browser base_url")
        ),
    )
    monkeypatch.setattr("bridge_core.watchdog.get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {
            "qa_daemon_provider": "qa-api",
            "qa_daemon_provider_action": "review",
            "plugins": [
                {
                    "id": "qa-api",
                    "execute_endpoint": "http://127.0.0.1:9900/review",
                    "execute_format": "generic",
                }
            ],
            "use_native_grammar_protocol": True,
        },
    )

    await _dispatch_qa_task(7, "hub-job", "Review this", tools=[], req_port=4321)

    assert len(calls) == 1
    assert calls[0][0:2] == ("POST", "http://127.0.0.1:9900/review")
    assert swarm_engine_module.swarm_engine.qa_handoffs[0]["content"] == "[PASS]"


@pytest.mark.asyncio
async def test_openai_qa_provider_executes_internal_tools_before_final_report(monkeypatch):
    calls = []

    class Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.qa_handoffs = []

    monkeypatch.setattr(swarm_engine_module, "swarm_engine", Engine())

    class Response:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class FakeDirectClient:
        def __init__(self, **kwargs):
            assert kwargs == {}
            self.responses = [
                Response(
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "tool-call-1",
                                            "type": "function",
                                            "function": {
                                                "name": "fs_read",
                                                "arguments": '{"path":"README.md"}',
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ),
                Response(
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "[PASS]",
                                }
                            }
                        ]
                    }
                ),
            ]

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return self.responses.pop(0)

    tool_executions = []

    async def execute(tool_name, args, request):
        tool_executions.append((tool_name, args, request))
        assert tool_name == "fs_read"
        assert args["path"] == "README.md"
        assert args["job_id"].startswith("qa_tab_7_")
        return ([{"type": "text", "text": "backend README content"}], False)

    monkeypatch.setattr(
        "bridge_core.watchdog.httpx.AsyncClient",
        lambda **kwargs: FakeDirectClient(**kwargs),
    )
    monkeypatch.setattr(
        "bridge_core.watchdog.get_base_url",
        lambda _req_port: (_ for _ in ()).throw(
            AssertionError("OpenAI QA must not resolve browser base_url")
        ),
    )
    monkeypatch.setattr("bridge_core.watchdog.get_app_token", lambda: "token")
    monkeypatch.setattr("bridge_core.backend_tool_registry.backend_tool_registry.execute", execute)
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {
            "qa_daemon_provider": "qa-api",
            "qa_daemon_provider_action": "review",
            "plugins": [
                {
                    "id": "qa-api",
                    "execute_endpoint": "http://127.0.0.1:9900/review",
                    "execute_format": "openai",
                    "model": "qa-model",
                }
            ],
            "use_native_grammar_protocol": True,
        },
    )

    await _dispatch_qa_task(
        7,
        "hub-job",
        "Review this",
        tools=[{"type": "function", "function": {"name": "client_tool"}}],
        req_port=4321,
        request=object(),
    )

    assert len(calls) == 2
    first_payload = calls[0][2]["json"]
    assert {tool["function"]["name"] for tool in first_payload["tools"]} >= {
        "run_command",
        "fs_read",
        "fs_search",
    }
    assert "client_tool" not in {
        tool["function"]["name"] for tool in first_payload["tools"]
    }
    assert len(tool_executions) == 1
    assert swarm_engine_module.swarm_engine.qa_handoffs[0]["content"] == "[PASS]"


def test_browser_qa_tool_extractor_supports_native_and_xml_calls():
    native = (
        ":::tool fs_list\n"
        "path=.\n"
        "recursive=true\n"
        ":::\n"
    )
    xml = '<call:fs_read>{"path":"README.md"}</call:fs_read>'

    assert extract_qa_tool_calls(native) == [
        {"name": "fs_list", "args": {"path": ".", "recursive": True}}
    ]
    assert extract_qa_tool_calls(xml) == [
        {"name": "fs_read", "args": {"path": "README.md"}}
    ]


@pytest.mark.asyncio
async def test_browser_qa_stream_round_trips_tool_results_to_same_worker(monkeypatch):
    import bridge_core.watchdog as watchdog

    root_job_id = "qa_tab_7_browser"
    continuation_job_id = "qa_turn_test123"
    enqueued = []
    executed = []
    completed = []

    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, **kwargs):
            self.calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, path, **kwargs):
            self.calls += 1
            if continuation_job_id in path:
                text = (
                    ":::tool swarmExternalHarvest\n"
                    f"job_id={root_job_id}\n"
                    "close_after_harvest=true\n"
                    "content=<![CDATA[\n"
                    "[PASS]\n"
                    "]]>\n"
                    ":::\n"
                )
            else:
                text = (
                    ":::tool run_command\n"
                    "command=git status\n"
                    ":::\n"
                    ":::tool run_command\n"
                    "command=git diff HEAD\n"
                    ":::\n"
                    ":::tool fs_list\n"
                    "path=.\n"
                    "recursive=true\n"
                    ":::\n"
                )
            return Response(
                {
                    "events": [
                        {"kind": "snapshot", "text": text},
                        {"kind": "done", "text": text},
                    ],
                    "next_offset": 1,
                }
            )

        async def post(self, path, json=None, **kwargs):
            enqueued.append((path, json))
            return Response({"status": "ok"})

    async def execute(tool_name, args, request, job_id):
        executed.append((tool_name, args, request, job_id))
        return "Status: OK\nEntries: README.md"

    async def enqueue(client, root, worker, parent, prompt, token):
        enqueued.append(("continuation", prompt))
        assert root == root_job_id
        assert worker == 99
        assert parent == 7
        assert "README.md" in prompt
        return continuation_job_id

    async def complete(root, worker, report, close):
        completed.append((root, worker, report, close))
        return True

    monkeypatch.setattr(watchdog.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(watchdog, "get_base_url", lambda port: "http://127.0.0.1:3210/v1")
    monkeypatch.setattr(watchdog, "get_app_token", lambda: "token")
    monkeypatch.setattr(watchdog, "execute_qa_internal_tool", execute)
    monkeypatch.setattr(watchdog, "_enqueue_qa_continuation", enqueue)
    monkeypatch.setattr(watchdog, "_complete_browser_qa_handoff", complete)

    await watchdog._monitor_browser_qa_stream(
        root_job_id,
        root_job_id,
        99,
        7,
        3210,
        request=object(),
    )

    assert [item[0] for item in executed] == [
        "run_command",
        "run_command",
        "fs_list",
    ]
    assert executed[0][1] == {"command": "git status"}
    assert executed[1][1] == {"command": "git diff HEAD"}
    assert executed[2][1] == {"path": ".", "recursive": True}
    assert all(item[3] == root_job_id for item in executed)
    assert len(enqueued) == 1
    assert completed == [(root_job_id, 99, "[PASS]", True)]


@pytest.mark.asyncio
async def test_browser_qa_stream_continues_without_turn_cap(monkeypatch):
    import bridge_core.watchdog as watchdog

    root_job_id = "qa_tab_7_finalize"
    stream_ids = ["qa_turn_finalize_1", "qa_turn_finalize_2"]
    prompts = []
    completed = []

    class Response:
        status_code = 200

        def __init__(self, text):
            self.text_value = text

        def json(self):
            return {
                "events": [
                    {"kind": "snapshot", "text": self.text_value},
                    {"kind": "done", "text": self.text_value},
                ],
                "next_offset": 1,
            }

        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, path, **kwargs):
            stream_id = path.split("/swarm/streams/", 1)[1].split("?", 1)[0]
            if stream_id == root_job_id or stream_id == stream_ids[0]:
                text = (
                    ":::tool fs_list\n"
                    "path=.\n"
                    ":::\n"
                )
            else:
                text = (
                    ":::tool swarmExternalHarvest\n"
                    f"job_id={root_job_id}\n"
                    "close_after_harvest=true\n"
                    "content=<![CDATA[\n"
                    "[PASS] forced finalization\n"
                    "]]>\n"
                    ":::\n"
                )
            return Response(text)

    async def enqueue(client, root, worker, parent, prompt, token):
        prompts.append(prompt)
        return stream_ids[len(prompts) - 1]

    async def execute(tool_name, args, request, job_id):
        return "Status: OK"

    async def complete(root, worker, report, close):
        completed.append((root, worker, report, close))
        return True

    monkeypatch.setattr(watchdog.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(watchdog, "get_base_url", lambda port: "http://127.0.0.1:3210/v1")
    monkeypatch.setattr(watchdog, "get_app_token", lambda: "token")
    monkeypatch.setattr(watchdog, "_enqueue_qa_continuation", enqueue)
    monkeypatch.setattr(watchdog, "execute_qa_internal_tool", execute)
    monkeypatch.setattr(watchdog, "_complete_browser_qa_handoff", complete)

    await watchdog._monitor_browser_qa_stream(
        root_job_id,
        root_job_id,
        99,
        7,
        3210,
        request=object(),
    )

    assert len(prompts) == 2
    assert completed == [(root_job_id, 99, "[PASS] forced finalization", True)]
