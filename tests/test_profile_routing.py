"""Request-scoped Electron profile selector contract tests."""

import pytest
from fastapi import HTTPException
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bridge_core.auth import verify_bridge_auth
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.gateway import GatewayPipeline
from bridge_core.pipeline.prompt_builder import PromptBuilder
from bridge_core.profile_routing import derive_profile_token, profile_id_from_token


class _Request:
    def __init__(self, headers, body, *, profile_id=None):
        self.headers = headers
        self._body = body
        self.state = SimpleNamespace(backendos_profile_id=profile_id)

    async def json(self):
        return self._body


@pytest.mark.asyncio
async def test_gateway_carries_profile_and_provider_headers_into_pipeline_context(monkeypatch):
    monkeypatch.setattr("bridge_core.pipeline.gateway.verify_bridge_auth", lambda _request: None)
    monkeypatch.setattr("bridge_core.pipeline.gateway.get_bridge_settings", lambda: {})

    context = await GatewayPipeline.authenticate_and_parse(
        _Request(
            {
                "X-BackendOS-Profile-ID": "work",
                "X-BackendOS-Provider": "chatgpt",
            },
            {"model": "gpt-4o", "messages": []},
        )
    )

    assert context.requested_profile_id == "work"
    assert context.requested_provider == "chatgpt"
    assert context.model == "gpt-4o"


@pytest.mark.asyncio
async def test_gateway_uses_profile_api_key_identity_without_custom_headers(monkeypatch):
    profile_token = derive_profile_token("work", "root-token")

    def authenticate(request):
        request.state.backendos_profile_id = profile_id_from_token(profile_token, "root-token")
        return None

    monkeypatch.setattr("bridge_core.pipeline.gateway.verify_bridge_auth", authenticate)
    monkeypatch.setattr("bridge_core.pipeline.gateway.get_bridge_settings", lambda: {})

    context = await GatewayPipeline.authenticate_and_parse(
        _Request(
            {"authorization": f"Bearer {profile_token}"},
            {"model": "backend-os-browser", "messages": []},
        )
    )

    assert context.requested_profile_id == "work"
    assert context.requested_provider is None


def test_profile_key_authentication_sets_only_electron_profile_identity(monkeypatch):
    monkeypatch.setenv("GPT_AGENT_TOKEN", "root-token")
    profile_token = derive_profile_token("work", "root-token")
    request = _Request({"authorization": f"Bearer {profile_token}"}, {})

    assert verify_bridge_auth(request) is None
    assert request.state.backendos_profile_id == "work"

    request.state.backendos_profile_id = None
    assert verify_bridge_auth(_Request({"authorization": "Bearer wrong"}, {})).status_code == 401


@pytest.mark.asyncio
async def test_profile_api_key_fails_closed_on_extension_route_before_provider_work(monkeypatch):
    ctx = PipelineContext(
        request=_Request({}, {"messages": []}),
        body={"messages": []},
        messages=[],
        model="backend-os-browser",
        requested_profile_id="work",
    )
    ctx.bridge_settings = {
        "electron_browser_host_enabled": False,
        "electron_provider_mode": "extension",
    }

    with pytest.raises(HTTPException) as exc_info:
        await PromptBuilder.build_final_payload(ctx, object())

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "profile_routing_requires_electron"


@pytest.mark.asyncio
async def test_explicit_provider_override_does_not_reuse_global_worker_tab_preference():
    ctx = PipelineContext(
        request=_Request({}, {"messages": []}),
        body={"messages": [{"role": "user", "content": "route"}]},
        messages=[{"role": "user", "content": "route"}],
        model="backend-os-browser",
        stream=False,
        requested_provider="gemini",
    )
    ctx.bridge_settings = {
        "electron_browser_host_enabled": True,
        "electron_provider_mode": "electron",
        "preferred_provider": "chatgpt",
        "preferred_provider_worker_tab_id": 910003,
        "chatgpt_hub_enabled": False,
        "backend_system_prompt_enabled": False,
    }

    with patch(
        "bridge_core.pipeline.prompt_builder.get_target_tab_id",
        new=AsyncMock(return_value=910001),
    ) as target_resolver:
        await PromptBuilder.build_final_payload(ctx, AsyncMock())

    target_resolver.assert_awaited_once()
    assert target_resolver.await_args.kwargs["preferred_provider"] == "gemini"
    assert target_resolver.await_args.kwargs["preferred_worker_tab_id"] is None


@pytest.mark.asyncio
async def test_gateway_rejects_invalid_profile_selector_before_queueing(monkeypatch):
    monkeypatch.setattr("bridge_core.pipeline.gateway.verify_bridge_auth", lambda _request: None)
    monkeypatch.setattr("bridge_core.pipeline.gateway.get_bridge_settings", lambda: {})

    with pytest.raises(HTTPException) as exc_info:
        await GatewayPipeline.authenticate_and_parse(
            _Request(
                {"X-BackendOS-Profile-ID": "../../other-profile"},
                {"messages": []},
            )
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "invalid_electron_profile_id"


def test_electron_registration_persists_profile_metadata_in_worker_registry(tmp_path):
    from swarm_engine import SwarmEngine

    engine = SwarmEngine(persistence_path=tmp_path / "swarm-state.json")
    try:
        assert engine.register_tab(
            920011,
            "electron_chatgpt_profile_work",
            provider="chatgpt",
            registration_kind="electron",
            registration_id="work-chatgpt-1",
            profile_id="work",
            profile_name="Work",
        )
        worker = next(item for item in engine.list_workers() if item["tab_id"] == 920011)
        assert worker["profile_id"] == "work"
        assert worker["profile_name"] == "Work"
    finally:
        engine.stop_state_writer()
