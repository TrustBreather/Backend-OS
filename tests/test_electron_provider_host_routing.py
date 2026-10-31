"""Focused contract tests for the opt-in Electron provider route."""

import asyncio
import json
import sys
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

import openai_bridge
from swarm import endpoints
from api.models import SwarmRegisterRequest
from bridge_core.hosts import (
    get_host_driver_for_registration_kind,
    get_host_driver_for_settings,
    get_host_driver_for_tab,
    get_route_mode_for_settings,
    get_route_mode_for_tab_or_settings,
)
from bridge_core import settings_manager
from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _Client:
    async def get(self, path, **_kwargs):
        assert path == "/swarm/workers"
        return _Response({
            "workers": [
                {
                    "tab_id": 910002,
                    "role": "electron_deepseek",
                    "provider": "deepseek",
                    "registration_kind": "electron",
                    "status": "idle",
                    "current_task_payload": None,
                },
                {
                    "tab_id": 910001,
                    "role": "electron_gemini",
                    "provider": "gemini",
                    "registration_kind": "electron",
                    "status": "idle",
                    "current_task_payload": None,
                },
            ]
        })


def test_extension_settings_do_not_import_electron_driver():
    sys.modules.pop("bridge_core.hosts.electron_driver", None)

    settings = {
        "electron_browser_host_enabled": False,
        # Even a stale Electron mode must be ignored while the feature is OFF.
        "electron_provider_mode": "electron",
    }
    assert get_route_mode_for_settings(settings) == "extension"
    driver = get_host_driver_for_settings(settings)

    assert driver.name == "extension"
    assert "bridge_core.hosts.electron_driver" not in sys.modules


def test_registration_ownership_is_encapsulated_by_host_driver():
    extension_driver = get_host_driver_for_registration_kind("client")
    electron_driver = get_host_driver_for_registration_kind("electron")

    assert extension_driver.name == "extension"
    assert extension_driver.owns_registration_kind(None)
    assert extension_driver.owns_registration_kind("client")
    assert extension_driver.owns_registration_kind("worker")
    assert not extension_driver.owns_registration_kind("electron")

    assert electron_driver.name == "electron"
    assert electron_driver.owns_registration_kind("electron")
    assert not electron_driver.owns_registration_kind(None)
    assert not electron_driver.owns_registration_kind("worker")


def test_existing_tab_lifecycle_owner_ignores_stale_runtime_toggle(monkeypatch):
    """A feature-toggle change must not move an existing tab to another host."""

    import time
    from swarm_engine import SwarmTab, swarm_engine as engine

    monkeypatch.setattr(
        engine,
        "tabs",
        {
            7001: SwarmTab(
                tab_id=7001,
                role="backend-os-browser",
                last_seen=time.time(),
                provider="deepseek",
                registration_kind="client",
            ),
            910001: SwarmTab(
                tab_id=910001,
                role="electron_gemini",
                last_seen=time.time(),
                provider="gemini",
                registration_kind="electron",
            ),
        },
    )

    extension_owned = get_host_driver_for_tab(
        7001,
        settings={
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        },
    )
    electron_owned = get_host_driver_for_tab(
        910001,
        settings={
            "electron_browser_host_enabled": False,
            "electron_provider_mode": "extension",
            "electron_browser_host_url": "http://127.0.0.1:3220",
        },
    )

    assert extension_owned.name == "extension"
    assert electron_owned.name == "electron"
    assert extension_owned.owns_registered_tab(7001)
    assert not extension_owned.owns_registered_tab(910001)
    assert electron_owned.owns_registered_tab(910001)
    assert not electron_owned.owns_registered_tab(7001)
    assert get_route_mode_for_tab_or_settings(
        7001,
        settings={
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        },
    ) == "extension"
    assert get_route_mode_for_tab_or_settings(
        910001,
        settings={
            "electron_browser_host_enabled": False,
            "electron_provider_mode": "extension",
        },
    ) == "electron"


def test_electron_rotation_promotes_only_electron_route_cache(monkeypatch):
    from bridge_core.hosts.electron_driver import (
        _ELECTRON_ROUTE_CACHE,
        reset_electron_route_cache,
    )

    old_tab_id = 910002
    new_tab_id = 910012
    monkeypatch.setattr(openai_bridge, "cached_tab_id", 7001)
    openai_bridge.retiring_tab_ids.discard(old_tab_id)
    openai_bridge.retiring_tab_ids.add(new_tab_id)
    openai_bridge.routing_fence_reasons[new_tab_id] = openai_bridge.ROUTING_FENCE_STREAM_TIMEOUT
    reset_electron_route_cache()
    try:
        driver = get_host_driver_for_registration_kind(
            "electron",
            settings={"electron_browser_host_url": "http://127.0.0.1:3220"},
        )
        driver.activate_replacement_route(
            old_tab_id=old_tab_id,
            new_tab_id=new_tab_id,
            provider="deepseek",
        )

        assert openai_bridge.cached_tab_id == 7001
        assert _ELECTRON_ROUTE_CACHE["deepseek"] == new_tab_id
        assert old_tab_id in openai_bridge.retiring_tab_ids
        assert new_tab_id not in openai_bridge.retiring_tab_ids
        assert new_tab_id not in openai_bridge.routing_fence_reasons
    finally:
        reset_electron_route_cache()
        openai_bridge.retiring_tab_ids.discard(old_tab_id)
        openai_bridge.retiring_tab_ids.discard(new_tab_id)
        openai_bridge.routing_fence_reasons.pop(old_tab_id, None)
        openai_bridge.routing_fence_reasons.pop(new_tab_id, None)


@pytest.mark.asyncio
async def test_extension_cached_route_rejects_registered_electron_owner(monkeypatch):
    import time
    from swarm_engine import SwarmTab, swarm_engine as engine

    class ExtensionClient:
        async def get(self, path, **_kwargs):
            assert path == "/swarm/workers"
            return _Response({
                "workers": [{
                    "tab_id": 7001,
                    "role": openai_bridge.BRIDGE_WORKER_ROLE,
                    "registration_kind": "worker",
                    "status": "idle",
                    "current_task_payload": None,
                }]
            })

    with engine.lock:
        previous_tabs = engine.tabs
        engine.tabs = {
            910002: SwarmTab(
                tab_id=910002,
                role="electron_deepseek",
                last_seen=time.time(),
                provider="deepseek",
                registration_kind="electron",
            ),
        }
    monkeypatch.setattr(openai_bridge, "cached_tab_id", 910002)
    monkeypatch.setattr(openai_bridge, "_restore_active_hijacks_from_engine", lambda: None)
    try:
        selected = await openai_bridge.get_target_tab_id(
            ExtensionClient(),
            route_mode="extension",
        )
        assert selected == 7001
        assert openai_bridge.cached_tab_id == 7001
    finally:
        with engine.lock:
            engine.tabs = previous_tabs
        openai_bridge.cached_tab_id = None


@pytest.mark.asyncio
async def test_role_only_reregistration_preserves_authoritative_electron_owner(monkeypatch):
    """Changing a tab role must not erase its physical-host incarnation."""

    from swarm_engine import swarm_engine as engine
    import bridge_core.hosts as hosts

    monkeypatch.setattr(engine, "tabs", {})
    monkeypatch.setattr(engine, "role_map", {})
    monkeypatch.setattr(engine, "pending_injections", {})
    monkeypatch.setattr(engine, "hub_tab_id", None)
    monkeypatch.setattr(engine, "save_state", lambda: None)
    monkeypatch.setattr(engine, "_cleanup_stale_tabs_no_lock", lambda: [])

    engine.register_tab(
        tab_id=910001,
        role="electron_chatgpt",
        provider="chatgpt",
        registration_kind="electron",
        registration_id="electron-instance:chatgpt:1",
        stream_external_enabled=True,
    )

    captured = {}

    class Driver:
        def on_registration_transition(self, **kwargs):
            captured.update(kwargs)

    def resolve_driver(registration_kind, **_kwargs):
        captured["resolved_kind"] = registration_kind
        return Driver()

    async def allow_auth(_authorization):
        return None

    monkeypatch.setattr(hosts, "get_host_driver_for_registration_kind", resolve_driver)
    monkeypatch.setattr(endpoints, "_require_auth_async", allow_auth)

    response = await endpoints.swarm_register(
        SwarmRegisterRequest(
            tab_id=910001,
            role="hub",
        ),
        authorization="Bearer test",
    )

    registered = engine.tabs[910001]
    assert registered.registration_kind == "electron"
    assert registered.registration_id == "electron-instance:chatgpt:1"
    assert registered.provider == "chatgpt"
    assert response["registration_kind"] == "electron"
    assert response["registration_id"] == "electron-instance:chatgpt:1"
    assert captured["resolved_kind"] == "electron"
    assert captured["registration_kind"] == "electron"
    assert captured["registration_id"] == "electron-instance:chatgpt:1"


@pytest.mark.asyncio
async def test_extension_route_preserves_manual_client_precedence(monkeypatch):
    class ExtensionClient:
        async def get(self, path, **_kwargs):
            assert path == "/swarm/workers"
            return _Response({
                "workers": [
                    {
                        "tab_id": 7002,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": None,
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    },
                    {
                        "tab_id": 7001,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "client",
                        "status": "busy",
                        "current_task_payload": {"task_id": "active"},
                    },
                ]
            })

    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    monkeypatch.setattr(openai_bridge, "_restore_active_hijacks_from_engine", lambda: None)

    selected = await openai_bridge.get_target_tab_id(
        ExtensionClient(),
        route_mode="extension",
    )
    assert selected == 7001


@pytest.mark.asyncio
async def test_extension_route_preserves_auto_provision_fallback(monkeypatch):
    class EmptyExtensionClient:
        async def get(self, path, **_kwargs):
            assert path == "/swarm/workers"
            return _Response({"workers": []})

    class _Lock:
        async def __aenter__(self):
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            return False

    provision_args = {}

    async def _provision(_client, **kwargs):
        provision_args.update(kwargs)
        return 7010

    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    monkeypatch.setattr(openai_bridge, "_restore_active_hijacks_from_engine", lambda: None)
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    monkeypatch.setattr(openai_bridge, "_get_auto_provision_lock", lambda: _Lock())
    monkeypatch.setattr(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        _provision,
    )

    selected = await openai_bridge.get_target_tab_id(
        EmptyExtensionClient(),
        route_mode="extension",
    )

    assert selected == 7010
    assert provision_args["role"] == openai_bridge.BRIDGE_WORKER_ROLE
    assert provision_args["enable_stream_sync"] is True
    assert provision_args["provider"] == "deepseek"


@pytest.mark.asyncio
async def test_extension_driver_provisioning_owns_sse_primitive(monkeypatch):
    captured = {}

    async def _provision(client, **kwargs):
        captured["client"] = client
        captured.update(kwargs)
        return 7020

    client = object()
    monkeypatch.setattr(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        _provision,
    )
    driver = get_host_driver_for_settings({"electron_browser_host_enabled": False})

    assert await driver.provision_worker(
        client,
        role="qa_worker",
        enable_stream_sync=True,
        provider="deepseek",
    ) == 7020
    assert captured == {
        "client": client,
        "role": "qa_worker",
        "enable_stream_sync": True,
        "provider": "deepseek",
    }


@pytest.mark.asyncio
async def test_extension_driver_retirement_keeps_durable_sse_contract(monkeypatch):
    queue = asyncio.Queue()
    previous_queues = dict(endpoints.provisioning_queues)
    endpoints.provisioning_queues.clear()
    endpoints.provisioning_queues[123] = queue
    message = {
        "old_tab_id": 7020,
        "replacement_tab_id": 7021,
        "reason": "context_compaction",
    }
    monkeypatch.setattr(
        endpoints.swarm_engine.swarm_engine,
        "schedule_tab_retirement",
        lambda **kwargs: {**message, **kwargs},
    )
    driver = get_host_driver_for_settings({"electron_browser_host_enabled": False})
    try:
        result = await driver.retire_worker(
            tab_id=7020,
            replacement_tab_id=7021,
            reason="context_compaction",
        )
        event = await queue.get()
    finally:
        endpoints.provisioning_queues.clear()
        endpoints.provisioning_queues.update(previous_queues)

    assert result["status"] == "queued"
    assert result["delivered"] == 1
    assert event["event"] == "RETIRE"
    assert json.loads(event["data"])["old_tab_id"] == 7020
    assert json.loads(event["data"])["replacement_tab_id"] == 7021


@pytest.mark.asyncio
async def test_electron_secondary_lifecycle_uses_authenticated_host_api_without_extension_fallback(monkeypatch):
    import bridge_core.hosts.electron_driver as electron_driver

    calls = []
    extension_control_queue = asyncio.Queue()
    previous_queues = dict(endpoints.provisioning_queues)
    endpoints.provisioning_queues.clear()
    endpoints.provisioning_queues[999] = extension_control_queue

    class HostResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class HostClient:
        def __init__(self, **kwargs):
            assert kwargs["base_url"] == "http://127.0.0.1:3220"
            assert kwargs["headers"] == {"Authorization": "Bearer host-secret"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def request(self, method, path, json=None):
            calls.append((method, path, json))
            if path == "/v1/lifecycle/workers/provision":
                return HostResponse(201, {"status": "ok", "tab_id": 910021})
            if path.endswith("/retire"):
                return HostResponse(200, {"status": "ok", "retired": True, "tab_id": 910021})
            if path.endswith("/cancel"):
                return HostResponse(200, {"status": "ok", "success": True, "tab_id": 910021})
            raise AssertionError(path)

    async def extension_fallback(*_args, **_kwargs):
        raise AssertionError("Electron lifecycle must never fall back to Extension provisioning")

    monkeypatch.setenv("BACKENDOS_ELECTRON_HOST_TOKEN", "host-secret")
    monkeypatch.setattr(electron_driver.httpx, "AsyncClient", HostClient)
    monkeypatch.setattr(
        "bridge_core.hosts.extension_driver._provision_via_extension_sse",
        extension_fallback,
    )
    driver = get_host_driver_for_settings({
        "electron_browser_host_enabled": True,
        "electron_provider_mode": "electron",
        "electron_browser_host_url": "http://127.0.0.1:3220",
    })

    try:
        assert await driver.provision_worker(
            object(),
            role="qa_worker",
            enable_stream_sync=True,
            provider="deepseek",
            tab_id=910021,
        ) == 910021
        retirement = await driver.retire_worker(
            tab_id=910021,
            replacement_tab_id=910022,
            reason="qa_harvest",
        )
        assert retirement["retired"] is True
        cancellation = await driver.cancel_task(
            tab_id=910021,
            task_id="task-1",
            provider="deepseek",
        )
        assert cancellation["success"] is True
        assert extension_control_queue.empty()
    finally:
        endpoints.provisioning_queues.clear()
        endpoints.provisioning_queues.update(previous_queues)
    assert calls == [
        (
            "POST",
            "/v1/lifecycle/workers/provision",
            {"provider": "deepseek", "role": "qa_worker", "tab_id": 910021},
        ),
        (
            "POST",
            "/v1/lifecycle/workers/910021/retire",
            {"reason": "qa_harvest", "replacement_tab_id": 910022},
        ),
        (
            "POST",
            "/v1/lifecycle/workers/910021/cancel",
            {"task_id": "task-1", "provider": "deepseek"},
        ),
    ]


def test_pending_projection_omits_extension_retire_metadata_when_absent():
    task = {
        "registered": True,
        "prompt": "hello",
        "task_id": "electron-task",
        "retire_tab_id": None,
    }

    response = endpoints._pending_task_response(task, 910001)

    assert "retire_tab_id" not in response


def test_pending_projection_preserves_legacy_extension_retire_metadata():
    task = {
        "registered": True,
        "prompt": "hello",
        "task_id": "extension-task",
        "retire_tab_id": 7001,
    }

    response = endpoints._pending_task_response(task, 7002)

    assert response["retire_tab_id"] == 7001


@pytest.mark.asyncio
async def test_electron_lifecycle_fails_closed_without_host_token(monkeypatch):
    monkeypatch.delenv("BACKENDOS_ELECTRON_HOST_TOKEN", raising=False)
    driver = get_host_driver_for_settings({
        "electron_browser_host_enabled": True,
        "electron_provider_mode": "electron",
        "electron_browser_host_url": "http://127.0.0.1:3220",
    })
    with pytest.raises(HTTPException) as exc_info:
        await driver.reset_session(tab_id=910003, provider="chatgpt")
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["code"] == "electron_host_token_missing"


@pytest.mark.asyncio
async def test_electron_route_selects_only_matching_provider(monkeypatch):
    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    selected = await openai_bridge.get_target_tab_id(
        _Client(),
        preferred_provider="gemini",
        route_mode="electron",
    )
    assert selected == 910001


@pytest.mark.asyncio
async def test_electron_route_uses_in_process_registration_before_http_discovery(monkeypatch):
    from swarm_engine import swarm_engine as engine, SwarmTab
    import time

    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    with engine.lock:
        previous_tabs = engine.tabs
        engine.tabs = {
            910001: SwarmTab(
                tab_id=910001,
                role="electron_gemini",
                last_seen=time.time(),
                provider="gemini",
                status="idle",
                registration_kind="electron",
            )
        }

    class NoHttpDiscoveryClient:
        async def get(self, *_args, **_kwargs):
            raise AssertionError("first Electron route lookup must not call /swarm/workers")

    try:
        selected = await openai_bridge.get_target_tab_id(
            NoHttpDiscoveryClient(),
            preferred_provider="gemini",
            route_mode="electron",
        )
        assert selected == 910001
    finally:
        with engine.lock:
            engine.tabs = previous_tabs


@pytest.mark.asyncio
async def test_electron_route_fails_closed_when_provider_worker_missing(monkeypatch):
    from swarm_engine import swarm_engine as engine

    class EmptyClient:
        async def get(self, path, **_kwargs):
            return _Response({"workers": []})

    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    with engine.lock:
        previous_tabs = engine.tabs
        engine.tabs = {}
    try:
        with pytest.raises(HTTPException) as exc_info:
            await openai_bridge.get_target_tab_id(
                EmptyClient(),
                preferred_provider="deepseek",
                route_mode="electron",
            )
    finally:
        with engine.lock:
            engine.tabs = previous_tabs
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["code"] == "electron_provider_unavailable"


@pytest.mark.asyncio
async def test_electron_route_accepts_reused_chatgpt_runtime(monkeypatch):
    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    class ChatGPTClient:
        async def get(self, path, **_kwargs):
            assert path == "/swarm/workers"
            return _Response({"workers": [{
                "tab_id": 910003,
                "role": "electron_chatgpt",
                "provider": "chatgpt",
                "registration_kind": "electron",
                "status": "idle",
                "current_task_payload": None,
            }]})
    assert await openai_bridge.get_target_tab_id(
        ChatGPTClient(), preferred_provider="chatgpt", route_mode="electron"
    ) == 910003


@pytest.mark.asyncio
async def test_dual_shadow_mode_fails_closed_until_implemented(monkeypatch):
    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    with pytest.raises(HTTPException) as exc_info:
        await openai_bridge.get_target_tab_id(
            _Client(),
            preferred_provider="gemini",
            route_mode="dual_shadow",
        )
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "electron_dual_shadow_unsupported"


def test_electron_settings_are_off_and_extension_first_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(tmp_path / "settings.json"))
    settings = settings_manager.get_bridge_settings()
    assert settings["electron_browser_host_enabled"] is False
    assert settings["electron_provider_mode"] == "extension"
    assert settings["electron_provider_worker_ids"] == {
        "gemini": 910001,
        "deepseek": 910002,
        "chatgpt": 910003,
    }


def test_electron_host_token_is_environment_only(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(tmp_path / "settings.json"))
    saved = settings_manager.save_bridge_settings({"electron_browser_host_token": "secret"})
    assert saved["error"]["code"] == "ELECTRON_HOST_TOKEN_ENV_ONLY"
    assert not (tmp_path / "settings.json").exists()


def test_electron_registration_kind_is_explicitly_supported():
    request = SwarmRegisterRequest(
        tab_id=910001,
        role="electron_gemini",
        provider="gemini",
        registration_kind="electron",
        registration_id="test-instance:gemini:1",
        stream_external_enabled=True,
    )
    assert request.registration_kind == "electron"


@pytest.mark.asyncio
async def test_structured_tools_survive_external_enqueue_and_pending_projection():
    tool = {
        "type": "function",
        "function": {
            "name": "fixture_echo",
            "description": "Fixture function",
            "parameters": {"type": "object", "properties": {"value": {"type": "string"}}},
        },
    }

    class CaptureClient:
        def __init__(self):
            self.payload = None

        async def post(self, _path, **kwargs):
            self.payload = kwargs["json"]
            return _Response({"job_id": "fixture-tool-preservation"})

    client = CaptureClient()
    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        final_prompt="rendered prompt",
        request_id="fixture-tool-preservation",
        actual_enqueue_tab_id=910003,
        target_tab_id=910003,
        is_hijacked=False,
        tools=[tool],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
        },
        body={
            "tool_choice": {"type": "function", "function": {"name": "fixture_echo"}},
            "parallel_tool_calls": False,
        },
        is_new_tab=True,
        qa_gate_claim_id=None,
    )
    await KernelDispatcher.enqueue_job(ctx, client)
    assert client.payload["tools"] == [tool]
    assert client.payload["tool_choice"] == ctx.body["tool_choice"]
    assert client.payload["parallel_tool_calls"] is False
    assert client.payload["native_grammar_syntax_version"] == "unicode_frame_v1"
    assert client.payload["is_new_tab"] is True

    projected = endpoints._pending_task_response({
        "prompt": "rendered prompt",
        "tools": [tool],
        "tool_choice": ctx.body["tool_choice"],
        "parallel_tool_calls": False,
        "native_grammar_syntax_version": client.payload["native_grammar_syntax_version"],
        "is_new_tab": client.payload["is_new_tab"],
        "task_id": "fixture-tool-preservation",
    }, 910003)
    assert projected["tools"] == [tool]
    assert projected["tool_choice"] == ctx.body["tool_choice"]
    assert projected["parallel_tool_calls"] is False
    assert projected["native_grammar_syntax_version"] == "unicode_frame_v1"
    assert projected["is_new_tab"] is True


@pytest.mark.asyncio
async def test_kernel_dispatcher_uses_direct_local_enqueue_for_real_httpx_client(monkeypatch):
    from swarm_engine import swarm_engine as engine, SwarmTab

    tab_id = 919999
    with engine.lock:
        previous_tabs = engine.tabs
        previous_pending = engine.pending_injections
        previous_metadata = engine.external_job_metadata
        previous_parent_tabs = engine.external_parent_tabs
        engine.tabs = {
            tab_id: SwarmTab(
                tab_id=tab_id,
                role="electron_deepseek",
                last_seen=__import__("time").time(),
                provider="deepseek",
                status="idle",
                registration_kind="electron",
            )
        }
        engine.pending_injections = {tab_id: []}
        engine.external_job_metadata = {}
        engine.external_parent_tabs = {}
    monkeypatch.setattr(engine, "save_state", lambda: None)

    ctx = SimpleNamespace(
        request=SimpleNamespace(
            url=SimpleNamespace(hostname="127.0.0.1", port=3210)
        ),
        final_prompt="direct enqueue fixture",
        request_id="direct-enqueue-fixture",
        actual_enqueue_tab_id=tab_id,
        target_tab_id=tab_id,
        is_hijacked=False,
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
        },
        body={"tool_choice": None, "parallel_tool_calls": None},
        qa_gate_claim_id=None,
    )
    try:
        async with httpx.AsyncClient() as client:
            await KernelDispatcher.enqueue_job(ctx, client)
        with engine.lock:
            assert ctx.job_id == "direct-enqueue-fixture"
            assert engine.pending_injections[tab_id][0]["task_id"] == ctx.job_id
            assert engine.pending_injections[tab_id][0]["native_grammar_syntax_version"] == "unicode_frame_v1"
        claimed = engine.get_pending_tasks(tab_id)
        assert claimed["native_grammar_syntax_version"] == "unicode_frame_v1"
        projected = endpoints._pending_task_response(claimed, tab_id)
        assert projected["native_grammar_syntax_version"] == "unicode_frame_v1"
    finally:
        with engine.lock:
            engine.tabs = previous_tabs
            engine.pending_injections = previous_pending
            engine.external_job_metadata = previous_metadata
            engine.external_parent_tabs = previous_parent_tabs


def test_electron_incarnation_reset_clears_only_prompt_contract_cache():
    tab_id = 910002
    openai_bridge.initiated_tabs.add(tab_id)
    openai_bridge.tab_tool_signatures[tab_id] = "tool-signature"
    openai_bridge.tab_client_override_signatures[tab_id] = "override-signature"
    openai_bridge.second_turn_injected_tabs.add(tab_id)
    openai_bridge.retiring_tab_ids.add(tab_id)
    openai_bridge.hijacked_sessions[77] = (tab_id, "active-job")
    try:
        openai_bridge.reset_tab_prompt_contract_state(tab_id)
        assert tab_id not in openai_bridge.initiated_tabs
        assert tab_id not in openai_bridge.tab_tool_signatures
        assert tab_id not in openai_bridge.tab_client_override_signatures
        assert tab_id not in openai_bridge.second_turn_injected_tabs
        # Prompt reset does not retire the route or interfere with active
        # delegation; those are separate lifecycle owners.
        assert tab_id in openai_bridge.retiring_tab_ids
        assert openai_bridge.hijacked_sessions[77] == (tab_id, "active-job")
    finally:
        openai_bridge.clear_tab_routing_state(tab_id)
        openai_bridge.hijacked_sessions.pop(77, None)


@pytest.mark.asyncio
async def test_electron_new_registration_incarnation_resets_prompt_cache(monkeypatch):
    class _Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.tabs = {
                910002: SimpleNamespace(registration_kind="electron", registration_id="old-incarnation")
            }

        def register_tab(self, **kwargs):
            self.tabs[kwargs["tab_id"]] = SimpleNamespace(
                registration_kind=kwargs["registration_kind"],
                registration_id=kwargs["registration_id"],
            )
            return True

    engine = _Engine()
    calls = []
    monkeypatch.setattr(endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(endpoints, "auth_dep", lambda _authorization: None)
    monkeypatch.setattr(openai_bridge, "reset_tab_prompt_contract_state", lambda tab_id: calls.append(tab_id))

    response = await endpoints.swarm_register(
        SwarmRegisterRequest(
            tab_id=910002,
            role="electron_deepseek",
            provider="deepseek",
            registration_kind="electron",
            registration_id="new-incarnation",
            stream_external_enabled=True,
            include_system_prompt=True,
        ),
        authorization="Bearer fixture",
    )

    assert response["status"] == "ok"
    assert calls == [910002]
