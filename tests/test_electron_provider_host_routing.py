"""Focused contract tests for the opt-in Electron provider route."""

import asyncio
import json
import sys
import threading
import time
from pathlib import Path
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


@pytest.mark.asyncio
async def test_swarm_auth_async_gate_keeps_parallel_poll_auth_out_of_threadpool(monkeypatch):
    active = 0
    max_active = 0
    calls = 0
    counter_lock = threading.Lock()

    def slow_auth(_authorization):
        nonlocal active, max_active, calls
        with counter_lock:
            calls += 1
            active += 1
            max_active = max(max_active, active)
        try:
            time.sleep(0.02)
            return True
        finally:
            with counter_lock:
                active -= 1

    monkeypatch.setattr(endpoints, "auth_dep", slow_auth)
    monkeypatch.setattr(endpoints, "_auth_async_lock", None)
    monkeypatch.setattr(endpoints, "_auth_async_lock_loop", None)

    results = await asyncio.gather(*[
        endpoints._require_auth_async("Bearer test")
        for _ in range(8)
    ])

    assert results == [True] * 8
    assert calls == 8
    assert max_active == 1


def test_electron_long_poll_wakes_on_external_enqueue_without_idle_retry(tmp_path):
    """A queued Electron task must wake its existing wait immediately.

    This exercises the authoritative queue boundary rather than simulating a
    faster interval in the worker: an idle reader waits, ``enqueue_external``
    appends a real task, and the same reader atomically claims that FIFO head.
    """

    from swarm_engine import SwarmEngine

    engine = SwarmEngine(persistence_path=tmp_path / "swarm-state.json")
    tab_id = 919901
    result = []
    waiter = None
    try:
        assert engine.register_tab(
            tab_id,
            "electron_deepseek",
            provider="deepseek",
            registration_kind="electron",
        )

        waiter = threading.Thread(
            target=lambda: result.append(
                engine.get_pending_tasks_wait(tab_id, wait_seconds=1.0)
            ),
            daemon=True,
        )
        waiter.start()
        # Give the waiter time to claim the empty queue and enter the condition
        # wait. The assertion below verifies a notify, not merely the timeout.
        time.sleep(0.05)

        queued_at = time.monotonic()
        queued = engine.enqueue_external_task(
            tab_id=tab_id,
            text="wake the long poll",
            client_job_id="long-poll-wake",
            submit_enabled=False,
        )
        assert queued["status"] == "ok"

        waiter.join(timeout=0.5)
        assert not waiter.is_alive(), "queue notification did not wake the Electron long-poll"
        assert len(result) == 1
        assert result[0]["task_id"] == "long-poll-wake"
        assert result[0]["prompt"] == "wake the long poll"
        assert time.monotonic() - queued_at < 0.5
    finally:
        if waiter is not None and waiter.is_alive():
            waiter.join(timeout=1.1)
        engine.stop_state_writer()


def test_electron_long_poll_wakes_when_a_claimed_task_is_requeued(tmp_path):
    """Recovery requeue is another authoritative producer and must wake waiters."""

    from swarm_engine import SwarmEngine

    engine = SwarmEngine(persistence_path=tmp_path / "swarm-state.json")
    tab_id = 919903
    result = []
    waiter = None
    try:
        assert engine.register_tab(
            tab_id,
            "electron_chatgpt",
            provider="chatgpt",
            registration_kind="electron",
        )
        assert engine.enqueue_external_task(
            tab_id=tab_id,
            text="recover this task",
            client_job_id="long-poll-requeue",
            submit_enabled=False,
        )["status"] == "ok"
        assert engine.get_pending_tasks(tab_id)["task_id"] == "long-poll-requeue"

        waiter = threading.Thread(
            target=lambda: result.append(
                engine.get_pending_tasks_wait(tab_id, wait_seconds=1.0)
            ),
            daemon=True,
        )
        waiter.start()
        time.sleep(0.05)

        assert engine.recover_tab_task(tab_id, "requeue")["status"] == "ok"
        waiter.join(timeout=0.5)
        assert not waiter.is_alive(), "recovery requeue did not wake the Electron long-poll"
        assert result[0]["task_id"] == "long-poll-requeue"
    finally:
        if waiter is not None and waiter.is_alive():
            waiter.join(timeout=1.1)
        engine.stop_state_writer()


@pytest.mark.asyncio
async def test_pending_endpoint_bounds_electron_long_poll_without_changing_legacy_default(monkeypatch):
    calls = []

    class _Engine:
        def get_pending_tasks(self, tab_id):
            calls.append(("immediate", tab_id))
            return {"registered": True, "prompt": None}

        def get_pending_tasks_wait(self, tab_id, wait_seconds):
            calls.append(("wait", tab_id, wait_seconds))
            return {"registered": True, "prompt": None}

    engine = _Engine()

    async def allow_auth(_authorization):
        return True

    monkeypatch.setattr(endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(endpoints, "_require_auth_async", allow_auth)

    await endpoints.swarm_pending(910002, authorization="Bearer fixture")
    await endpoints.swarm_pending(910002, wait_ms=99_999, authorization="Bearer fixture")

    assert calls == [
        ("immediate", 910002),
        ("wait", 910002, 25.0),
    ]


@pytest.mark.asyncio
async def test_pending_endpoint_delivers_external_enqueue_through_long_poll(monkeypatch, tmp_path):
    """Exercise enqueue -> endpoint worker-thread wait -> projected task wire shape."""

    from swarm_engine import SwarmEngine

    engine = SwarmEngine(persistence_path=tmp_path / "swarm-state.json")
    tab_id = 919902

    async def allow_auth(_authorization):
        return True

    monkeypatch.setattr(endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(endpoints, "_require_auth_async", allow_auth)
    try:
        assert engine.register_tab(
            tab_id,
            "electron_gemini",
            provider="gemini",
            registration_kind="electron",
        )
        waiting_response = asyncio.create_task(
            endpoints.swarm_pending(tab_id, wait_ms=1_000, authorization="Bearer fixture")
        )
        await asyncio.sleep(0.05)
        queued = engine.enqueue_external_task(
            tab_id=tab_id,
            text="enqueue-to-long-poll",
            client_job_id="endpoint-long-poll-wake",
            submit_enabled=False,
        )
        assert queued["status"] == "ok"

        response = await asyncio.wait_for(waiting_response, timeout=0.5)
        assert response["task_id"] == "endpoint-long-poll-wake"
        assert response["prompt"] == "enqueue-to-long-poll"
        assert response["client_pacing_mode"] == "paced"
    finally:
        engine.stop_state_writer()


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


@pytest.mark.parametrize("driver_filename", ["extension_driver.py", "electron_driver.py"])
def test_host_drivers_do_not_reach_back_into_openai_bridge(driver_filename):
    driver_path = Path(__file__).resolve().parents[1] / "bridge_core" / "hosts" / driver_filename
    source = driver_path.read_text(encoding="utf-8")

    assert "import openai_bridge" not in source
    assert "from openai_bridge" not in source


def test_host_driver_factory_injects_host_services_boundary():
    services = object()

    extension_driver = get_host_driver_for_settings(
        {"electron_browser_host_enabled": False},
        services=services,
    )
    electron_driver = get_host_driver_for_settings(
        {
            "electron_browser_host_enabled": True,
            "electron_provider_mode": "electron",
        },
        services=services,
    )

    assert extension_driver._services is services
    assert electron_driver._services is services


def test_electron_provider_worker_ids_preserve_valid_extension_provider_metadata():
    normalized = settings_manager._normalize_bridge_settings({
        **settings_manager.DEFAULT_BRIDGE_SETTINGS,
        "electron_provider_worker_ids": {
            **settings_manager.DEFAULT_BRIDGE_SETTINGS["electron_provider_worker_ids"],
            "future_provider": 910004,
            "INVALID PROVIDER": 910005,
        },
    })

    assert normalized["electron_provider_worker_ids"]["future_provider"] == 910004
    assert "INVALID PROVIDER" not in normalized["electron_provider_worker_ids"]


@pytest.mark.asyncio
async def test_electron_driver_defers_future_provider_support_to_electron_host(monkeypatch):
    from bridge_core.hosts.electron_driver import ElectronHostDriver

    driver = ElectronHostDriver(settings={})
    calls = []

    async def _control_request(method, path, *, payload=None):
        calls.append((method, path, payload))
        return {"status": "ok", "tab_id": 910041}

    monkeypatch.setattr(driver, "_control_request", _control_request)

    assert await driver.provision_worker(
        object(),
        role="electron_future_provider",
        enable_stream_sync=True,
        provider="future_provider",
        tab_id=910041,
    ) == 910041
    assert calls == [(
        "POST",
        "/v1/lifecycle/workers/provision",
        {
            "provider": "future_provider",
            "role": "electron_future_provider",
            "tab_id": 910041,
        },
    )]


def test_launcher_electron_opt_out_caps_stale_persisted_route(monkeypatch):
    sys.modules.pop("bridge_core.hosts.electron_driver", None)
    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "0")

    settings = {
        "electron_browser_host_enabled": True,
        "electron_provider_mode": "electron",
    }

    assert get_route_mode_for_settings(settings) == "extension"
    driver = get_host_driver_for_settings(settings)
    assert driver.name == "extension"
    assert "bridge_core.hosts.electron_driver" not in sys.modules


def test_launcher_electron_opt_in_allows_persisted_electron_route(monkeypatch):
    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "1")

    settings = {
        "electron_browser_host_enabled": True,
        "electron_provider_mode": "electron",
    }

    assert get_route_mode_for_settings(settings) == "electron"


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
                "workers": [
                    {
                        "tab_id": 910003,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "electron",
                        "status": "idle",
                        "current_task_payload": None,
                    },
                    {
                        "tab_id": 7001,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "registration_kind": "worker",
                        "status": "idle",
                        "current_task_payload": None,
                    },
                ]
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
async def test_extension_compatibility_route_does_not_inherit_local_chatgpt_preference(monkeypatch):
    class ExtensionClient:
        async def get(self, path, **_kwargs):
            assert path == "/swarm/workers"
            return _Response({
                "workers": [{
                    "tab_id": 7001,
                    "role": openai_bridge.BRIDGE_WORKER_ROLE,
                    "registration_kind": "client",
                    "status": "idle",
                    "current_task_payload": None,
                    "current_mission": None,
                }]
            })

    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    monkeypatch.setattr(openai_bridge, "_restore_active_hijacks_from_engine", lambda: None)
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": False, "preferred_provider": "chatgpt"},
    )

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
async def test_extension_route_keeps_base_resolution_for_explicit_provider(monkeypatch):
    class ExtensionClient:
        async def get(self, path, **_kwargs):
            assert path == "/swarm/workers"
            return _Response({
                "workers": [{
                    "tab_id": 7003,
                    "role": openai_bridge.BRIDGE_WORKER_ROLE,
                    "registration_kind": "client",
                    "status": "idle",
                    "current_task_payload": None,
                    "current_mission": None,
                }]
            })

    monkeypatch.setattr(openai_bridge, "cached_tab_id", None)
    monkeypatch.setattr(openai_bridge, "_restore_active_hijacks_from_engine", lambda: None)

    selected = await openai_bridge.get_target_tab_id(
        ExtensionClient(),
        preferred_provider="chatgpt",
        route_mode="extension",
    )

    assert selected == 7003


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

    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "1")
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
async def test_job_status_projects_deferred_tool_progress_without_payload(monkeypatch):
    from bridge_core import behavior as behavior_module
    from swarm_engine import swarm_engine as engine

    job_id = "deferred-status-fixture"
    previous_result = engine.external_results.get(job_id)
    engine.external_results[job_id] = {"tab_id": 910003, "result": "done"}

    class ProgressBroker:
        def get_direct_tool_job_progress(self, requested_job_id):
            assert requested_job_id == job_id
            return {
                "mode": "mcp_deferred_result",
                "revision": "call_fixture:completed:7:1.000000000",
                "updated_at": 1.0,
                "pending_count": 0,
                "completed_count": 1,
                "call_count": 1,
            }

    async def allow_auth(_authorization):
        return None

    monkeypatch.setattr(endpoints, "_require_auth_async", allow_auth)
    monkeypatch.setattr(behavior_module, "get_delegation_broker", lambda: ProgressBroker())
    try:
        result = await endpoints.swarm_job_status(job_id, authorization="Bearer fixture")
    finally:
        if previous_result is None:
            engine.external_results.pop(job_id, None)
        else:
            engine.external_results[job_id] = previous_result

    assert result["status"] == "finished"
    assert result["client_tool_progress"]["mode"] == "mcp_deferred_result"
    assert result["client_tool_progress"]["revision"].startswith("call_fixture:completed")


@pytest.mark.asyncio
async def test_electron_lifecycle_fails_closed_without_host_token(monkeypatch):
    monkeypatch.setenv("BACKENDOS_ELECTRON_AUTO_START", "1")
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
async def test_electron_route_honors_explicit_preferred_worker_tab(monkeypatch):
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
            ),
            910011: SwarmTab(
                tab_id=910011,
                role="electron_gemini",
                last_seen=time.time(),
                provider="gemini",
                status="idle",
                registration_kind="electron",
            ),
        }

    class NoHttpDiscoveryClient:
        async def get(self, *_args, **_kwargs):
            raise AssertionError("explicit Electron worker target must not discover another worker")

    try:
        selected = await openai_bridge.get_target_tab_id(
            NoHttpDiscoveryClient(),
            preferred_provider="gemini",
            preferred_worker_tab_id=910011,
            route_mode="electron",
        )
        assert selected == 910011
    finally:
        with engine.lock:
            engine.tabs = previous_tabs


@pytest.mark.asyncio
async def test_electron_route_queues_behind_busy_explicit_preferred_worker(monkeypatch, tmp_path):
    """A recreated preferred worker stays routable while it finishes its first turn.

    This covers the actual cross-layer boundary: route selection must preserve
    the exact live provider tab, enqueue must not replace its active task, and
    the next FIFO task is only claimable after the stream-completion ACK.
    """
    from bridge_core.hosts.electron_driver import (
        ElectronHostDriver,
        reset_electron_route_cache,
    )
    import swarm_engine as swarm_engine_module
    from swarm_engine import SwarmEngine

    tab_id = 919904
    active_task_id = "recreated-gemini-active"
    queued_task_id = "recreated-gemini-queued"
    engine = SwarmEngine(persistence_path=tmp_path / "swarm-state.json")
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)

    class NoHttpDiscoveryClient:
        async def get(self, *_args, **_kwargs):
            raise AssertionError("a live preferred worker must not fall back to discovery")

    openai_bridge.clear_tab_routing_state(tab_id)
    reset_electron_route_cache(provider="gemini")
    try:
        assert engine.register_tab(
            tab_id,
            "electron_gemini",
            provider="gemini",
            registration_kind="electron",
            registration_id="gemini:recreated-incarnation",
        )
        assert engine.enqueue_external_task(
            tab_id=tab_id,
            text="first request on recreated Gemini",
            client_job_id=active_task_id,
            submit_enabled=False,
        )["status"] == "ok"
        assert engine.get_pending_tasks(tab_id)["task_id"] == active_task_id

        selected = await ElectronHostDriver().resolve_target_tab(
            NoHttpDiscoveryClient(),
            preferred_provider="gemini",
            preferred_worker_tab_id=tab_id,
        )
        assert selected == tab_id

        assert engine.enqueue_external_task(
            tab_id=selected,
            text="second request while recreated Gemini is busy",
            client_job_id=queued_task_id,
            submit_enabled=False,
        )["status"] == "ok"
        with engine.lock:
            assert engine.tabs[tab_id].current_task_payload["task_id"] == active_task_id
            assert [task["task_id"] for task in engine.pending_injections[tab_id]] == [
                queued_task_id,
            ]

        assert engine.complete_stream_task(active_task_id, tab_id)["cleared"] is True
        assert engine.get_pending_tasks(tab_id)["task_id"] == queued_task_id
    finally:
        reset_electron_route_cache(provider="gemini")
        openai_bridge.clear_tab_routing_state(tab_id)
        engine.stop_state_writer()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "role", "old_tab_id", "replacement_tab_id"),
    [
        ("chatgpt", "electron_chatgpt", 910003, 910011),
        ("gemini", "electron_gemini", 910001, 910012),
        ("deepseek", "electron_deepseek", 910002, 910013),
    ],
)
async def test_electron_route_recovers_recreated_provider_after_stale_preferred_tab(
    monkeypatch, provider, role, old_tab_id, replacement_tab_id
):
    """Closing/recreating any Electron provider must not leave its old ID sticky."""
    from bridge_core.hosts.electron_driver import ElectronHostDriver
    from swarm_engine import SwarmTab, swarm_engine as engine

    import time

    settings = {
        "preferred_provider": provider,
        "preferred_provider_worker_tab_id": old_tab_id,
        "electron_provider_worker_ids": {
            "chatgpt": 910003,
            "gemini": 910001,
            "deepseek": 910002,
        },
    }
    saved = []
    monkeypatch.setattr(
        "bridge_core.settings_manager.save_bridge_settings",
        lambda patch: saved.append(dict(patch)) or {**settings, **patch},
    )
    with engine.lock:
        previous_tabs = engine.tabs
        engine.tabs = {
            replacement_tab_id: SwarmTab(
                tab_id=replacement_tab_id,
                role=role,
                last_seen=time.time(),
                provider=provider,
                status="idle",
                registration_kind="electron",
            )
        }

    class NoHttpDiscoveryClient:
        async def get(self, *_args, **_kwargs):
            raise AssertionError("live in-process Electron registry should recover the replacement")

    try:
        selected = await ElectronHostDriver(settings=settings).resolve_target_tab(
            NoHttpDiscoveryClient(),
            preferred_provider=provider,
            preferred_worker_tab_id=old_tab_id,
        )
    finally:
        with engine.lock:
            engine.tabs = previous_tabs

    assert selected == replacement_tab_id
    assert saved
    assert saved[-1]["preferred_provider_worker_tab_id"] == replacement_tab_id
    assert saved[-1]["electron_provider_worker_ids"][provider] == replacement_tab_id


def test_electron_registration_reconciles_default_provider_route_immediately(monkeypatch):
    from bridge_core.hosts.electron_driver import ElectronHostDriver
    from swarm_engine import SwarmTab, swarm_engine as engine

    import time

    settings = {
        "preferred_provider": "chatgpt",
        "preferred_provider_worker_tab_id": 910003,
        "electron_provider_worker_ids": {
            "chatgpt": 910003,
            "gemini": 910001,
            "deepseek": 910002,
        },
    }
    saved = []
    monkeypatch.setattr(
        "bridge_core.settings_manager.save_bridge_settings",
        lambda patch: saved.append(dict(patch)) or {**settings, **patch},
    )
    with engine.lock:
        previous_tabs = engine.tabs
        engine.tabs = {
            910011: SwarmTab(
                tab_id=910011,
                role="electron_chatgpt",
                last_seen=time.time(),
                provider="chatgpt",
                status="idle",
                registration_kind="electron",
                profile_id="default",
            )
        }

    try:
        ElectronHostDriver(settings=settings).on_registration_transition(
            tab_id=910011,
            registration_kind="electron",
            registration_id="chatgpt:new-incarnation",
            previous_registration_kind=None,
            previous_registration_id=None,
            provider="chatgpt",
            profile_id="default",
        )
    finally:
        with engine.lock:
            engine.tabs = previous_tabs

    assert saved
    assert saved[-1]["preferred_provider_worker_tab_id"] == 910011
    assert saved[-1]["electron_provider_worker_ids"]["chatgpt"] == 910011


def test_electron_unregistration_clears_preferred_route_without_replacement(monkeypatch):
    from bridge_core.hosts.electron_driver import ElectronHostDriver

    settings = {
        "preferred_provider": "chatgpt",
        "preferred_provider_worker_tab_id": 910003,
        "electron_provider_worker_ids": {
            "chatgpt": 910003,
            "gemini": 910001,
            "deepseek": 910002,
        },
    }
    saved = []
    monkeypatch.setattr(
        "bridge_core.settings_manager.save_bridge_settings",
        lambda patch: saved.append(dict(patch)) or {**settings, **patch},
    )

    ElectronHostDriver(settings=settings).on_unregistration(
        tab_id=910003,
        registration_kind="electron",
        registration_id="chatgpt:old",
        provider="chatgpt",
        profile_id="default",
    )

    assert saved == [{"preferred_provider_worker_tab_id": None}]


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
async def test_request_scoped_electron_profile_route_selects_exact_worker_without_global_fallback(monkeypatch):
    from bridge_core.hosts.electron_driver import ElectronHostDriver
    from swarm_engine import SwarmTab, swarm_engine as engine

    with engine.lock:
        previous_tabs = engine.tabs
        engine.tabs = {
            910011: SwarmTab(
                tab_id=910011,
                role="electron_chatgpt_profile_work",
                last_seen=time.time(),
                provider="chatgpt",
                registration_kind="electron",
                registration_id="work-chatgpt",
                profile_id="work",
                profile_name="Work",
            ),
            910014: SwarmTab(
                tab_id=910014,
                role="electron_chatgpt_profile_personal",
                last_seen=time.time(),
                provider="chatgpt",
                registration_kind="electron",
                registration_id="personal-chatgpt",
                profile_id="personal",
                profile_name="Personal",
            ),
        }
    try:
        driver = ElectronHostDriver(settings={"electron_provider_mode": "electron"})
        assert await driver.resolve_target_tab(
            object(),
            preferred_provider="chatgpt",
            requested_profile_id="personal",
        ) == 910014

        with engine.lock:
            engine.tabs[910011].status = "busy"
            engine.tabs[910011].current_task_payload = {"task_id": "work-active"}
        with pytest.raises(HTTPException) as exc_info:
            await driver.resolve_target_tab(
                object(),
                preferred_provider="chatgpt",
                requested_profile_id="work",
            )
        assert exc_info.value.status_code == 409
        assert exc_info.value.detail["code"] == "profile_provider_worker_busy"
        assert exc_info.value.detail["tab_id"] == 910011
    finally:
        with engine.lock:
            engine.tabs = previous_tabs


@pytest.mark.asyncio
async def test_profile_route_uses_electron_profile_preference_when_request_has_no_provider(monkeypatch):
    from bridge_core.hosts.electron_driver import ElectronHostDriver
    from swarm_engine import SwarmTab, swarm_engine as engine

    with engine.lock:
        previous_tabs = engine.tabs
        engine.tabs = {
            910021: SwarmTab(
                tab_id=910021,
                role="electron_gemini_profile_work",
                last_seen=time.time(),
                provider="gemini",
                registration_kind="electron",
                registration_id="work-gemini",
                profile_id="work",
                profile_name="Work",
            )
        }
    try:
        driver = ElectronHostDriver(settings={"electron_provider_mode": "electron"})

        async def profile_route(_profile_id):
            return {"id": "work", "preferred_provider": "gemini"}

        monkeypatch.setattr(driver, "_profile_route", profile_route)
        assert await driver.resolve_target_tab(
            object(),
            requested_profile_id="work",
        ) == 910021
    finally:
        with engine.lock:
            engine.tabs = previous_tabs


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
        "qwen": 910004,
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


def test_chatgpt_client_registry_binding_is_electron_provider_scoped(tmp_path, monkeypatch):
    from bridge_core.behavior.delegation_broker import DelegationBroker
    from swarm_engine import SwarmTab, swarm_engine as engine

    broker = DelegationBroker(tmp_path / "behavior_sessions.json")
    monkeypatch.setattr("bridge_core.behavior.get_delegation_broker", lambda: broker)
    chatgpt_tab = 910091
    gemini_tab = 910092
    with engine.lock:
        previous_chatgpt = engine.tabs.get(chatgpt_tab)
        previous_gemini = engine.tabs.get(gemini_tab)
        engine.tabs[chatgpt_tab] = SwarmTab(
            tab_id=chatgpt_tab,
            role="electron_chatgpt",
            provider="chatgpt",
            last_seen=__import__("time").time(),
            registration_kind="electron",
        )
        engine.tabs[gemini_tab] = SwarmTab(
            tab_id=gemini_tab,
            role="electron_gemini",
            provider="gemini",
            last_seen=__import__("time").time(),
            registration_kind="electron",
        )

    tool = {
        "type": "function",
        "function": {
            "name": "lookup",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    ctx = SimpleNamespace(
        route_mode="electron",
        bridge_settings={
            "chatgpt_hub_enabled": False,
            "preferred_provider": "chatgpt",
            "backendos_connector_display_name": "BackendOS Fixture",
        },
        request_id="registry-gate-fixture",
        conversation_key="conversation-fixture",
        tools=[tool],
    )
    try:
        registry = KernelDispatcher._bind_chatgpt_client_tool_registry(ctx, chatgpt_tab)
        assert registry is not None
        assert registry.provider_worker_id == chatgpt_tab
        assert registry.tools == [tool]

        assert KernelDispatcher._bind_chatgpt_client_tool_registry(ctx, gemini_tab) is None

        ctx.route_mode = "extension"
        assert KernelDispatcher._bind_chatgpt_client_tool_registry(ctx, chatgpt_tab) is None

        ctx.route_mode = "electron"
        ctx.tools = []
        ctx.request_id = "registry-gate-scanner-only"
        scanner_registry = KernelDispatcher._bind_chatgpt_client_tool_registry(ctx, chatgpt_tab)
        assert scanner_registry is not None
        assert scanner_registry.tools == []

        ctx.bridge_settings["mcp_scanner_integration_enabled"] = False
        ctx.request_id = "registry-gate-empty"
        assert KernelDispatcher._bind_chatgpt_client_tool_registry(ctx, chatgpt_tab) is None
    finally:
        with engine.lock:
            if previous_chatgpt is None:
                engine.tabs.pop(chatgpt_tab, None)
            else:
                engine.tabs[chatgpt_tab] = previous_chatgpt
            if previous_gemini is None:
                engine.tabs.pop(gemini_tab, None)
            else:
                engine.tabs[gemini_tab] = previous_gemini


@pytest.mark.asyncio
async def test_failed_chatgpt_enqueue_deactivates_request_tool_registry(tmp_path, monkeypatch):
    from bridge_core.behavior.delegation_broker import DelegationBroker
    from swarm_engine import SwarmTab, swarm_engine as engine

    broker = DelegationBroker(tmp_path / "behavior_sessions.json")
    monkeypatch.setattr("bridge_core.behavior.get_delegation_broker", lambda: broker)
    tab_id = 910093
    with engine.lock:
        previous_tab = engine.tabs.get(tab_id)
        engine.tabs[tab_id] = SwarmTab(
            tab_id=tab_id,
            role="electron_chatgpt",
            provider="chatgpt",
            last_seen=__import__("time").time(),
            registration_kind="electron",
        )

    class FailClient:
        def __init__(self):
            self.payload = None

        async def post(self, _path, **_kwargs):
            self.payload = _kwargs["json"]
            return httpx.Response(
                500,
                json={"detail": "fixture failure"},
                request=httpx.Request("POST", "http://127.0.0.1:3210/swarm/external/enqueue"),
            )

    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(hostname="fixture", port=3210)),
        route_mode="electron",
        final_prompt="fixture",
        request_id="registry-cleanup-fixture",
        actual_enqueue_tab_id=tab_id,
        target_tab_id=tab_id,
        is_hijacked=False,
        is_new_tab=False,
        client_pacing_mode="continuation",
        stream=True,
        tools=[{
            "type": "function",
            "function": {
                "name": "lookup",
                "parameters": {"type": "object", "properties": {}},
            },
        }],
        bridge_settings={
            "chatgpt_hub_enabled": True,
            "preferred_provider": "chatgpt",
            "use_native_grammar_protocol": False,
            "backendos_connector_display_name": "BackendOS Fixture",
            "chatgpt_client_tool_result_mode": "mcp_deferred_result",
        },
        body={"tool_choice": None, "parallel_tool_calls": None},
        conversation_key="conversation-cleanup",
        qa_gate_claim_id=None,
    )
    try:
        client = FailClient()
        response = await KernelDispatcher.enqueue_job(ctx, client)
        assert response.status_code == 500
        assert client.payload["client_pacing_mode"] == "continuation"
        assert client.payload["client_tool_mcp_lane"] is True
        assert client.payload["client_tool_result_mode"] == "mcp_deferred_result"
        registry = broker.get_client_tool_registry("toolreg-registry-cleanup-fixture")
        assert registry is not None
        assert registry.status == "cancelled"
        assert broker.get_client_tool_registry_for_root(registry.root_session_id) is None
    finally:
        with engine.lock:
            if previous_tab is None:
                engine.tabs.pop(tab_id, None)
            else:
                engine.tabs[tab_id] = previous_tab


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
            "backendos_connector_display_name": "BackendOS Fixture",
            "preferred_provider": "chatgpt",
            "chatgpt_model_control_mode": "pinned",
            "chatgpt_model": "gpt-6-sol",
            "chatgpt_reasoning_effort": "xhigh",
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
    assert client.payload["mention_connector"] is True
    assert client.payload["connector_name"] == "BackendOS Fixture"
    assert client.payload["provider_model"] == "gpt-6-sol"
    assert client.payload["reasoning_effort"] == "xhigh"

    projected = endpoints._pending_task_response({
        "prompt": "rendered prompt",
        "tools": [tool],
        "tool_choice": ctx.body["tool_choice"],
        "parallel_tool_calls": False,
        "native_grammar_syntax_version": client.payload["native_grammar_syntax_version"],
        "is_new_tab": client.payload["is_new_tab"],
        "mention_connector": client.payload["mention_connector"],
        "connector_name": client.payload["connector_name"],
        "client_tool_mcp_lane": client.payload.get("client_tool_mcp_lane", False),
        "client_tool_result_mode": client.payload.get("client_tool_result_mode", "browser_continuation"),
        "provider_model": client.payload["provider_model"],
        "reasoning_effort": client.payload["reasoning_effort"],
        "task_id": "fixture-tool-preservation",
    }, 910003)
    assert projected["tools"] == [tool]
    assert projected["tool_choice"] == ctx.body["tool_choice"]
    assert projected["parallel_tool_calls"] is False
    assert projected["native_grammar_syntax_version"] == "unicode_frame_v1"
    assert projected["is_new_tab"] is True
    assert projected["mention_connector"] is True
    assert projected["connector_name"] == "BackendOS Fixture"
    assert projected["client_tool_mcp_lane"] is False
    assert projected["client_tool_result_mode"] == "browser_continuation"
    assert projected["provider_model"] == "gpt-6-sol"
    assert projected["reasoning_effort"] == "xhigh"


@pytest.mark.asyncio
async def test_chatgpt_auto_model_control_omits_stale_model_and_effort_from_enqueue():
    class CaptureClient:
        def __init__(self):
            self.payload = None

        async def post(self, _path, **kwargs):
            self.payload = kwargs["json"]
            return _Response({"job_id": "fixture-chatgpt-auto-model"})

    client = CaptureClient()
    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(port=3210)),
        final_prompt="rendered prompt",
        request_id="fixture-chatgpt-auto-model",
        actual_enqueue_tab_id=910003,
        target_tab_id=910003,
        is_hijacked=False,
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "unicode_frame_v1",
            "backendos_connector_display_name": "BackendOS Fixture",
            "preferred_provider": "chatgpt",
            "chatgpt_model_control_mode": "auto",
            # Historical persisted values may still exist; auto must make them inert.
            "chatgpt_model": "gpt-5.6-sol",
            "chatgpt_reasoning_effort": "high",
        },
        body={"tool_choice": None, "parallel_tool_calls": None},
        is_new_tab=False,
        qa_gate_claim_id=None,
    )

    await KernelDispatcher.enqueue_job(ctx, client)

    assert "provider_model" not in client.payload
    assert "reasoning_effort" not in client.payload


@pytest.mark.asyncio
async def test_dispatcher_uses_registered_tab_provider_for_model_controls():
    from swarm_engine import SwarmTab, swarm_engine as engine

    tab_id = 910194
    with engine.lock:
        previous_tab = engine.tabs.get(tab_id)
        engine.tabs[tab_id] = SwarmTab(
            tab_id=tab_id,
            role="electron_gemini",
            provider="gemini",
            last_seen=time.time(),
            status="idle",
            registration_kind="electron",
        )

    class CaptureResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"job_id": "fixture-gemini-model-routing"}

        def raise_for_status(self):
            return None

    class CaptureClient:
        def __init__(self):
            self.payload = None

        async def post(self, _path, **kwargs):
            self.payload = dict(kwargs["json"])
            return CaptureResponse()

    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(hostname="fixture", port=3210)),
        route_mode="electron",
        final_prompt="gemini model routing fixture",
        request_id="fixture-gemini-model-routing",
        actual_enqueue_tab_id=tab_id,
        target_tab_id=tab_id,
        is_hijacked=False,
        tools=[],
        bridge_settings={
            "preferred_provider": "chatgpt",
            "chatgpt_model_control_mode": "pinned",
            "chatgpt_model": "gpt-6-sol",
            "chatgpt_reasoning_effort": "xhigh",
            "gemini_model": "3.8 Flash",
            "gemini_reasoning_effort": "high",
        },
        body={"tool_choice": None, "parallel_tool_calls": None},
        is_new_tab=False,
        qa_gate_claim_id=None,
    )

    try:
        client = CaptureClient()
        result = await KernelDispatcher.enqueue_job(ctx, client)

        assert result is ctx
        assert result.job_id == "fixture-gemini-model-routing"
        assert client.payload["provider_model"] == "3.8 Flash"
        assert client.payload["reasoning_effort"] == "high"
    finally:
        with engine.lock:
            if previous_tab is None:
                engine.tabs.pop(tab_id, None)
            else:
                engine.tabs[tab_id] = previous_tab


@pytest.mark.asyncio
async def test_dispatcher_recomputes_model_controls_for_replacement_tab(monkeypatch):
    from bridge_core.pipeline.prompt_builder import PromptBuilder
    from swarm_engine import SwarmTab, swarm_engine as engine

    old_tab_id = 910195
    new_tab_id = 910196
    with engine.lock:
        previous_old_tab = engine.tabs.get(old_tab_id)
        previous_new_tab = engine.tabs.get(new_tab_id)
        engine.tabs[old_tab_id] = SwarmTab(
            tab_id=old_tab_id,
            role="electron_gemini",
            provider="gemini",
            last_seen=time.time(),
            status="idle",
            registration_kind="electron",
        )
        engine.tabs[new_tab_id] = SwarmTab(
            tab_id=new_tab_id,
            role="electron_deepseek",
            provider="deepseek",
            last_seen=time.time(),
            status="idle",
            registration_kind="electron",
        )

    class CaptureResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = ""

        def json(self):
            return self._payload

        def raise_for_status(self):
            return None

    class CaptureClient:
        def __init__(self):
            self.payloads = []

        async def post(self, _path, **kwargs):
            self.payloads.append(dict(kwargs["json"]))
            if len(self.payloads) == 1:
                return CaptureResponse(404, {"detail": "old tab missing"})
            return CaptureResponse(200, {"job_id": "fixture-replacement-provider-model"})

    class ReplacementDriver:
        name = "fixture"

        async def recover_missing_target(self, *_args, **_kwargs):
            return new_tab_id

    async def rebuild(ctx, _client):
        ctx.target_tab_id = new_tab_id
        ctx.actual_enqueue_tab_id = new_tab_id
        ctx.final_prompt = "replacement provider routing fixture"
        return ctx

    monkeypatch.setattr("bridge_core.hosts.get_host_driver", lambda *_args, **_kwargs: ReplacementDriver())
    monkeypatch.setattr(PromptBuilder, "build_final_payload", staticmethod(rebuild))

    ctx = SimpleNamespace(
        request=SimpleNamespace(url=SimpleNamespace(hostname="fixture", port=3210)),
        route_mode="electron",
        final_prompt="initial provider routing fixture",
        request_id="fixture-replacement-provider-model",
        actual_enqueue_tab_id=old_tab_id,
        target_tab_id=old_tab_id,
        is_hijacked=False,
        stream=False,
        tools=[],
        bridge_settings={
            "preferred_provider": "chatgpt",
            "chatgpt_model_control_mode": "pinned",
            "chatgpt_model": "gpt-6-sol",
            "chatgpt_reasoning_effort": "xhigh",
            "gemini_model": "3.8 Flash",
            "gemini_reasoning_effort": "high",
            "deepseek_model": "deepseek-browser-fixture",
            "deepseek_reasoning_effort": "medium",
        },
        body={"tool_choice": None, "parallel_tool_calls": None},
        is_new_tab=False,
        qa_gate_claim_id=None,
        qa_gate_prompt="",
    )

    try:
        client = CaptureClient()
        result = await KernelDispatcher.enqueue_job(ctx, client)

        assert result is ctx
        assert result.job_id == "fixture-replacement-provider-model"
        assert client.payloads[0]["provider_model"] == "3.8 Flash"
        assert client.payloads[0]["reasoning_effort"] == "high"
        assert client.payloads[1]["provider_model"] == "deepseek-browser-fixture"
        assert client.payloads[1]["reasoning_effort"] == "medium"
    finally:
        with engine.lock:
            if previous_old_tab is None:
                engine.tabs.pop(old_tab_id, None)
            else:
                engine.tabs[old_tab_id] = previous_old_tab
            if previous_new_tab is None:
                engine.tabs.pop(new_tab_id, None)
            else:
                engine.tabs[new_tab_id] = previous_new_tab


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
            "backendos_connector_display_name": "BackendOS Direct Fixture",
            "preferred_provider": "chatgpt",
            "chatgpt_model_control_mode": "pinned",
            "chatgpt_model": "gpt-6-sol",
            "chatgpt_reasoning_effort": "xhigh",
            "deepseek_model": "deepseek-browser-fixture",
            "deepseek_reasoning_effort": "medium",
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
            assert engine.pending_injections[tab_id][0]["mention_connector"] is True
            assert engine.pending_injections[tab_id][0]["connector_name"] == "BackendOS Direct Fixture"
            assert engine.pending_injections[tab_id][0]["provider_model"] == "deepseek-browser-fixture"
            assert engine.pending_injections[tab_id][0]["reasoning_effort"] == "medium"
        claimed = engine.get_pending_tasks(tab_id)
        assert claimed["native_grammar_syntax_version"] == "unicode_frame_v1"
        assert claimed["provider_model"] == "deepseek-browser-fixture"
        assert claimed["reasoning_effort"] == "medium"
        projected = endpoints._pending_task_response(claimed, tab_id)
        assert projected["native_grammar_syntax_version"] == "unicode_frame_v1"
        assert projected["mention_connector"] is True
        assert projected["connector_name"] == "BackendOS Direct Fixture"
        assert projected["client_tool_result_mode"] == "browser_continuation"
        assert projected["provider_model"] == "deepseek-browser-fixture"
        assert projected["reasoning_effort"] == "medium"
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


@pytest.mark.asyncio
async def test_electron_timeout_fence_requires_new_registration_incarnation(monkeypatch):
    """A replacement host can reclaim its route, but a refresh cannot."""
    from bridge_core.hosts.electron_driver import ElectronHostDriver
    from swarm_engine import SwarmTab, swarm_engine as engine

    tab_id = 910003
    monkeypatch.setattr(engine, "tabs", {
        tab_id: SwarmTab(
            tab_id=tab_id,
            role="electron_chatgpt",
            provider="chatgpt",
            registration_kind="electron",
            registration_id="old-incarnation",
            last_seen=time.time(),
        ),
    })
    monkeypatch.setattr(engine, "role_map", {"electron_chatgpt": tab_id})
    monkeypatch.setattr(engine, "pending_injections", {})
    monkeypatch.setattr(engine, "save_state", lambda: None)
    monkeypatch.setattr(engine, "_cleanup_stale_tabs_no_lock", lambda: [])

    async def allow_auth(_authorization):
        return None

    monkeypatch.setattr(endpoints, "_require_auth_async", allow_auth)
    driver = ElectronHostDriver()

    async def route():
        return await driver.resolve_target_tab(
            object(),
            preferred_provider="chatgpt",
            preferred_worker_tab_id=tab_id,
        )

    async def register(registration_id):
        return await endpoints.swarm_register(
            SwarmRegisterRequest(
                tab_id=tab_id,
                role="electron_chatgpt",
                provider="chatgpt",
                registration_kind="electron",
                registration_id=registration_id,
                stream_external_enabled=True,
            ),
            authorization="Bearer fixture",
        )

    openai_bridge.quarantine_tab_routing_state(tab_id)
    try:
        with pytest.raises(HTTPException) as before:
            await route()
        assert before.value.status_code == 503
        assert before.value.detail["code"] == "preferred_electron_worker_unavailable"

        assert (await register("old-incarnation"))["status"] == "ok"
        with pytest.raises(HTTPException) as same_incarnation:
            await route()
        assert same_incarnation.value.status_code == 503

        assert (await register("new-incarnation"))["status"] == "ok"
        assert await route() == tab_id
        assert tab_id not in openai_bridge.retiring_tab_ids

        # Planned context rotation remains fenced even when the physical host
        # re-registers: only timeout recovery is part of this transition.
        openai_bridge.retiring_tab_ids.add(tab_id)
        openai_bridge.routing_fence_reasons[tab_id] = openai_bridge.ROUTING_FENCE_CONTEXT_ROTATION
        assert (await register("later-incarnation"))["status"] == "ok"
        with pytest.raises(HTTPException) as rotation:
            await route()
        assert rotation.value.status_code == 503
    finally:
        openai_bridge.clear_tab_routing_state(tab_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_before_ack", [False, True])
async def test_electron_timeout_cleanup_cannot_fence_replacement_after_ack(
    monkeypatch, replace_before_ack
):
    """Timeout ACK may yield while a fresh physical host takes over the tab."""
    from bridge_core.hosts.electron_driver import ElectronHostDriver
    from bridge_core.pipeline.stream_orchestrator import cleanup_timed_out_stream_task
    from swarm_engine import SwarmTab, swarm_engine as engine

    tab_id = 910004
    task_id = "timeout-before-new-incarnation"
    monkeypatch.setattr(engine, "tabs", {
        tab_id: SwarmTab(
            tab_id=tab_id,
            role="electron_chatgpt",
            provider="chatgpt",
            registration_kind="electron",
            registration_id="old-incarnation",
            last_seen=time.time(),
            current_task_payload={"task_id": task_id, "submit_enabled": False},
        ),
    })
    monkeypatch.setattr(engine, "role_map", {"electron_chatgpt": tab_id})
    monkeypatch.setattr(engine, "pending_injections", {tab_id: []})
    monkeypatch.setattr(engine, "external_job_metadata", {
        task_id: {
            "tab_id": tab_id,
            "registration_kind": "electron",
            "registration_id": "old-incarnation",
        },
    })
    monkeypatch.setattr(engine, "save_state", lambda: None)
    monkeypatch.setattr(engine, "_cleanup_stale_tabs_no_lock", lambda: [])
    monkeypatch.setattr("bridge_core.pipeline.stream_orchestrator.get_app_token", lambda: "fixture")

    async def allow_auth(_authorization):
        return None

    monkeypatch.setattr(endpoints, "_require_auth_async", allow_auth)

    class HeldAckClient:
        def __init__(self):
            self.started = asyncio.Event()
            self.resume = asyncio.Event()
            self.completion = None

        async def post(self, path, *, json, **_kwargs):
            assert path == "/swarm/streams/complete"
            assert json == {"task_id": task_id, "tab_id": tab_id}
            self.started.set()
            await self.resume.wait()
            self.completion = engine.complete_stream_task(task_id, tab_id)
            return SimpleNamespace(status_code=200)

    driver = ElectronHostDriver()
    client = HeldAckClient()

    async def route():
        return await driver.resolve_target_tab(
            object(),
            preferred_provider="chatgpt",
            preferred_worker_tab_id=tab_id,
        )

    openai_bridge.clear_tab_routing_state(tab_id)
    try:
        cleanup = asyncio.create_task(cleanup_timed_out_stream_task(
            client, task_id, tab_id, quarantine_tab=True
        ))
        await asyncio.wait_for(client.started.wait(), timeout=2)

        if replace_before_ack:
            registration = await endpoints.swarm_register(
                SwarmRegisterRequest(
                    tab_id=tab_id,
                    role="electron_chatgpt",
                    provider="chatgpt",
                    registration_kind="electron",
                    registration_id="new-incarnation",
                    stream_external_enabled=True,
                ),
                authorization="Bearer fixture",
            )
            assert registration["status"] == "ok"
            assert await route() == tab_id

        client.resume.set()
        await asyncio.wait_for(cleanup, timeout=2)
        assert client.completion["status"] == "ok"
        assert task_id not in engine.external_job_metadata

        if replace_before_ack:
            assert tab_id not in openai_bridge.retiring_tab_ids
            assert await route() == tab_id
        else:
            assert tab_id in openai_bridge.retiring_tab_ids
            with pytest.raises(HTTPException) as fenced:
                await route()
            assert fenced.value.detail["code"] == "preferred_electron_worker_unavailable"
    finally:
        client.resume.set()
        openai_bridge.clear_tab_routing_state(tab_id)


@pytest.mark.asyncio
async def test_electron_new_incarnation_clears_stuck_tasks(monkeypatch):
    class _Tab:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class _Engine:
        def __init__(self):
            self.lock = threading.RLock()
            self.forgotten = []
            self.saved = False
            self.tabs = {
                910001: _Tab(
                    tab_id=910001,
                    role="electron_gemini",
                    provider="gemini",
                    registration_kind="electron",
                    registration_id="old-incarnation-uuid",
                    current_task_payload={"task_id": "req-stale-123", "prompt": "old prompt"},
                )
            }
            self.pending_injections = {
                910001: [
                    {"task_id": "req-stale-pending", "submit_enabled": False},
                    {"task_id": "mission-keep", "submit_enabled": True},
                ]
            }

        def register_tab(self, **kwargs):
            # register_tab preserves the existing object or creates a new one
            tab = self.tabs.get(kwargs["tab_id"])
            if tab:
                tab.registration_kind = kwargs["registration_kind"]
                tab.registration_id = kwargs["registration_id"]
            return True

        def _forget_external_job_no_lock(self, job_id):
            self.forgotten.append(job_id)

        def save_state(self):
            self.saved = True

    engine = _Engine()
    monkeypatch.setattr(endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(endpoints, "auth_dep", lambda _authorization: None)

    response = await endpoints.swarm_register(
        SwarmRegisterRequest(
            tab_id=910001,
            role="electron_gemini",
            provider="gemini",
            registration_kind="electron",
            registration_id="new-incarnation-uuid",
            stream_external_enabled=True,
            include_system_prompt=True,
        ),
        authorization="Bearer fixture",
    )

    assert response["status"] == "ok"
    assert engine.tabs[910001].current_task_payload is None
    assert "req-stale-123" in engine.forgotten
    assert [t["task_id"] for t in engine.pending_injections[910001]] == ["mission-keep"]
    assert "req-stale-pending" in engine.forgotten
    assert engine.saved is True


def test_stale_electron_registration_hook_preserves_newer_owner(monkeypatch):
    """Out-of-order lifecycle hooks cannot clear work of a newer incarnation."""
    from bridge_core.hosts.electron_driver import ElectronHostDriver
    from swarm_engine import SwarmTab, swarm_engine as engine

    tab_id = 910005
    active_task = {"task_id": "new-owner-task", "submit_enabled": False}
    pending_task = {"task_id": "new-owner-pending", "submit_enabled": False}
    monkeypatch.setattr(engine, "tabs", {
        tab_id: SwarmTab(
            tab_id=tab_id,
            role="electron_chatgpt",
            provider="chatgpt",
            registration_kind="electron",
            registration_id="newest-incarnation",
            last_seen=time.time(),
            current_task_payload=active_task,
        ),
    })
    monkeypatch.setattr(engine, "pending_injections", {tab_id: [pending_task]})
    forgotten = []
    saved = []
    reset = []
    monkeypatch.setattr(engine, "_forget_external_job_no_lock", forgotten.append)
    monkeypatch.setattr(engine, "save_state", lambda: saved.append(True))
    monkeypatch.setattr(openai_bridge, "reset_tab_prompt_contract_state", reset.append)

    openai_bridge.clear_tab_routing_state(tab_id)
    openai_bridge.retiring_tab_ids.add(tab_id)
    openai_bridge.routing_fence_reasons[tab_id] = openai_bridge.ROUTING_FENCE_STREAM_TIMEOUT
    reset.clear()  # Initial test isolation also clears the prompt cache.
    try:
        ElectronHostDriver().on_registration_transition(
            tab_id=tab_id,
            registration_kind="electron",
            registration_id="superseded-incarnation",
            previous_registration_kind="electron",
            previous_registration_id="oldest-incarnation",
        )
        assert engine.tabs[tab_id].current_task_payload == active_task
        assert engine.pending_injections[tab_id] == [pending_task]
        assert forgotten == []
        assert saved == []
        assert reset == []
        assert openai_bridge.routing_fence_reasons[tab_id] == openai_bridge.ROUTING_FENCE_STREAM_TIMEOUT
    finally:
        openai_bridge.clear_tab_routing_state(tab_id)
