from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_internal_hub_registration_uses_public_register_route():
    source = (ROOT / "bridge_core" / "pipeline" / "stream_orchestrator.py").read_text(
        encoding="utf-8"
    )

    assert '"/swarm/register"' in source
    assert '"/swarm/tabs/register"' not in source


@pytest.mark.asyncio
async def test_swarm_update_tab_capabilities_stores_vision_and_capabilities(monkeypatch):
    import swarm_engine
    from swarm.endpoints import swarm_update_tab_capabilities

    async def fake_auth(_auth):
        return True

    monkeypatch.setattr("swarm.endpoints._require_auth_async", fake_auth)
    swarm_engine.swarm_engine.register_tab(
        tab_id=9876,
        role="deepseek",
        provider="deepseek",
    )
    res = await swarm_update_tab_capabilities(
        9876, {"supportsVision": True, "customCap": 123}
    )
    assert res["status"] == "ok"
    assert res["tab_id"] == 9876
    assert res["capabilities"]["supportsVision"] is True
    assert res["capabilities"]["customCap"] == 123
    tab = swarm_engine.swarm_engine.tabs.get(9876)
    assert tab.supports_vision is True
