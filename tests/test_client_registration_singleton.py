"""Regression coverage for the popup-owned manual Client registration."""

import threading
import time

import pytest
from fastapi import HTTPException

import openai_bridge
import swarm_engine as swarm_engine_module
from api.models import SwarmRegisterRequest
from core.config import LOCAL_TOKEN
from swarm import endpoints
from swarm_engine import (
    ClientRegistrationConflict,
    SwarmEngine,
    WORKER_STALE_TTL_SECONDS,
)


def _isolated_engine():
    """Construct the minimal engine state used by registration without disk I/O."""
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine.tabs = {}
    engine.role_map = {}
    engine.hub_tab_id = None
    engine.active_mission = None
    engine.pending_injections = {}
    engine.pending_tab_retirements = {}
    engine.mission_queue = []
    engine.external_results = {}
    engine.external_callbacks = {}
    engine.external_webhook_secrets = {}
    engine.external_parent_tabs = {}
    engine.external_job_metadata = {}
    engine.save_state = lambda: None
    return engine


def test_manual_client_is_singleton_while_workers_remain_unrestricted():
    engine = _isolated_engine()

    assert engine.register_tab(
        101,
        "backend-os-browser",
        registration_kind="client",
        provider="gemini",
    )
    assert engine.register_tab(
        202,
        "backend-os-browser",
        registration_kind="worker",
        provider="gemini",
    )

    with pytest.raises(ClientRegistrationConflict) as exc_info:
        engine.register_tab(
            303,
            "backend-os-browser",
            registration_kind="client",
            provider="gemini",
        )

    assert exc_info.value.active_tab_id == 101
    assert exc_info.value.provider == "gemini"
    assert set(engine.tabs) == {101, 202}
    assert engine.tabs[101].registration_kind == "client"
    assert engine.tabs[202].registration_kind == "worker"


def test_same_client_tab_can_reregister_and_preserves_its_manual_ownership():
    engine = _isolated_engine()

    engine.register_tab(
        101,
        "backend-os-browser",
        registration_kind="client",
    )

    # Native delegation temporarily changes the primary tab's role to Hub and
    # does not carry popup-only metadata. That role-only registration must not
    # free the manual Client slot.
    engine.register_tab(101, "hub")

    assert engine.tabs[101].role == "hub"
    assert engine.tabs[101].registration_kind == "client"
    with pytest.raises(ClientRegistrationConflict):
        engine.register_tab(202, "backend-os-browser", registration_kind="client")


def test_expired_manual_client_does_not_block_replacement_client():
    engine = _isolated_engine()
    engine.register_tab(101, "backend-os-browser", registration_kind="client")
    engine.tabs[101].last_seen = time.time() - WORKER_STALE_TTL_SECONDS - 1

    engine.register_tab(202, "backend-os-browser", registration_kind="client")

    assert set(engine.tabs) == {202}
    assert engine.tabs[202].registration_kind == "client"


@pytest.mark.asyncio
async def test_register_endpoint_reports_conflict_and_promotes_only_manual_client(monkeypatch):
    engine = _isolated_engine()
    promoted_tabs = []
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    monkeypatch.setattr(openai_bridge, "set_cached_tab_id", promoted_tabs.append)

    first = await endpoints.swarm_register(
        SwarmRegisterRequest(
            tab_id=101,
            role="backend-os-browser",
            registration_kind="client",
            provider="gemini",
        ),
        authorization=f"Bearer {LOCAL_TOKEN}",
    )
    assert first == {
        "status": "ok",
        "tab_id": 101,
        "role": "backend-os-browser",
        "registration_kind": "client",
    }
    assert promoted_tabs == [101]

    with pytest.raises(HTTPException) as exc_info:
        await endpoints.swarm_register(
            SwarmRegisterRequest(
                tab_id=202,
                role="backend-os-browser",
                registration_kind="client",
                provider="gemini",
            ),
            authorization=f"Bearer {LOCAL_TOKEN}",
        )
    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == {
        "code": "CLIENT_ALREADY_REGISTERED",
        "active_tab_id": 101,
        "provider": "gemini",
    }

    provisioned_worker = await endpoints.swarm_register(
        SwarmRegisterRequest(
            tab_id=303,
            role="backend-os-browser",
            provider="gemini",
        ),
        authorization=f"Bearer {LOCAL_TOKEN}",
    )
    assert provisioned_worker["status"] == "ok"
    assert provisioned_worker["registration_kind"] is None
    assert 303 in engine.tabs
    assert promoted_tabs == [101]
