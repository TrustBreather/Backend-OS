"""Provider-specific selection regressions for the Extension host lane."""

from __future__ import annotations

import pytest

from bridge_core.hosts.extension_driver import ExtensionHostDriver


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _Client:
    def __init__(self, workers):
        self.workers = workers

    async def get(self, path, **_kwargs):
        assert path == "/swarm/workers"
        return _Response({"workers": self.workers})


class _Services:
    def __init__(self):
        self.cached_tab_id = None

    def get_extension_cached_tab_id(self):
        return self.cached_tab_id

    def set_extension_cached_tab_id(self, tab_id):
        self.cached_tab_id = tab_id

    def restore_active_delegation_route(self):
        return None

    def is_tab_retiring(self, _tab_id):
        return False

    def is_primary_bridge_role(self, role):
        return str(role or "").strip().lower() == "backend-os-browser"

    def has_active_hijacked_session(self, _tab_id):
        return False

    async def find_registered_manual_client_tab_id(self, _client):
        return None

    def is_registered_manual_client(self, worker):
        return str(worker.get("registration_kind") or "").lower() == "client"

    def quarantined_manual_client_tab_id(self, _workers):
        return None

    def is_idle_bridge_worker(self, worker):
        return (
            worker.get("status") == "idle"
            and str(worker.get("role") or "").lower() == "backend-os-browser"
        )

    def auto_provision_lock(self):
        raise AssertionError("provider-specific idle worker should be selected before provisioning")


@pytest.mark.asyncio
async def test_extension_route_selects_matching_preferred_provider_and_invalidates_stale_cache():
    services = _Services()
    services.cached_tab_id = 101
    workers = [
        {
            "tab_id": 101,
            "role": "backend-os-browser",
            "provider": "gemini",
            "registration_kind": None,
            "status": "idle",
            "stream_external_enabled": True,
        },
        {
            "tab_id": 102,
            "role": "backend-os-browser",
            "provider": "deepseek",
            "registration_kind": None,
            "status": "idle",
            "stream_external_enabled": True,
        },
    ]
    driver = ExtensionHostDriver(
        settings={"auto_provision_on_missing": False},
        services=services,
    )

    selected = await driver.resolve_target_tab(
        _Client(workers),
        require_stream_sync=True,
        preferred_provider="deepseek",
    )

    assert selected == 102
    assert services.cached_tab_id == 102


@pytest.mark.asyncio
async def test_extension_manual_client_remains_primary_even_when_provider_differs():
    services = _Services()
    workers = [
        {
            "tab_id": 201,
            "role": "backend-os-browser",
            "provider": "gemini",
            "registration_kind": "client",
            "status": "idle",
            "stream_external_enabled": True,
        },
        {
            "tab_id": 202,
            "role": "backend-os-browser",
            "provider": "deepseek",
            "registration_kind": None,
            "status": "idle",
            "stream_external_enabled": True,
        },
    ]
    driver = ExtensionHostDriver(
        settings={"auto_provision_on_missing": False},
        services=services,
    )

    selected = await driver.resolve_target_tab(
        _Client(workers),
        require_stream_sync=True,
        preferred_provider="deepseek",
    )

    assert selected == 201
    assert services.cached_tab_id == 201
