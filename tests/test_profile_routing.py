"""Request-scoped Electron profile selector contract tests."""

import pytest
from fastapi import HTTPException

from bridge_core.pipeline.gateway import GatewayPipeline


class _Request:
    def __init__(self, headers, body):
        self.headers = headers
        self._body = body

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
