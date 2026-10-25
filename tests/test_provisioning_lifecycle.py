import asyncio

import pytest
from fastapi import HTTPException

from api.models import ProvisionCallbackRequest, SwarmRegisterRequest, SwarmUnregisterRequest
from core.config import LOCAL_TOKEN
from swarm import endpoints


class _Engine:
    def __init__(self):
        self.unregister_calls = []

    def unregister_tab(self, tab_id, registration_id=None):
        self.unregister_calls.append((tab_id, registration_id))
        return False


@pytest.mark.asyncio
async def test_closed_provision_resolves_waiter_without_timeout(monkeypatch):
    queue = asyncio.Queue()
    engine = _Engine()
    monkeypatch.setattr(endpoints, "provisioning_queues", {"test": queue})
    monkeypatch.setattr(endpoints.swarm_engine, "swarm_engine", engine)
    endpoints.pending_registrations.clear()
    endpoints.pending_registration_tabs.clear()

    provision_task = asyncio.create_task(
        endpoints._internal_provision_tab("backend-os-browser")
    )
    await asyncio.sleep(0)
    provision_id = next(iter(endpoints.pending_registrations))

    callback = await endpoints.provision_callback(
        ProvisionCallbackRequest(provision_id=provision_id, tab_id=701),
        authorization=f"Bearer {LOCAL_TOKEN}",
    )
    assert callback["registered"] is False
    assert endpoints.pending_registration_tabs[701] == provision_id

    response = await endpoints.swarm_unregister(
        SwarmUnregisterRequest(tab_id=701, provision_id=provision_id),
        authorization=f"Bearer {LOCAL_TOKEN}",
    )
    assert response == {
        "status": "ok",
        "pending_provision_cancelled": True,
    }

    with pytest.raises(HTTPException) as exc_info:
        await provision_task
    assert exc_info.value.status_code == 409
    assert "closed the tab" in str(exc_info.value.detail)
    assert endpoints.pending_registrations == {}
    assert endpoints.pending_registration_tabs == {}
    assert engine.unregister_calls == [(701, None)]


@pytest.mark.asyncio
async def test_successful_register_removes_pending_tab_correlation(monkeypatch):
    captured = {}

    class RegisteringEngine:
        def register_tab(self, **kwargs):
            captured.update(kwargs)
            return True

    monkeypatch.setattr(endpoints.swarm_engine, "swarm_engine", RegisteringEngine())
    endpoints.pending_registrations.clear()
    endpoints.pending_registration_tabs.clear()
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    provision_id = "provision-register-test"
    endpoints.pending_registrations[provision_id] = future
    endpoints.pending_registration_tabs[702] = provision_id

    response = await endpoints.swarm_register(
        SwarmRegisterRequest(
            tab_id=702,
            role="backend-os-browser",
            provision_id=provision_id,
            registration_id="incarnation-702",
            include_system_prompt=False,
        ),
        authorization=f"Bearer {LOCAL_TOKEN}",
    )

    assert response["status"] == "ok"
    assert await asyncio.wait_for(future, timeout=0.1) == 702
    assert endpoints.pending_registrations == {}
    assert endpoints.pending_registration_tabs == {}
    assert captured["include_system_prompt"] is False
    assert captured["registration_kind"] is None
