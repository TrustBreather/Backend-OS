from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_internal_hub_registration_uses_public_register_route():
    source = (ROOT / "bridge_core" / "pipeline" / "stream_orchestrator.py").read_text(
        encoding="utf-8"
    )

    assert '"/swarm/register"' in source
    assert '"/swarm/tabs/register"' not in source
