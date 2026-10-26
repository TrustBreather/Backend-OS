import json

import pytest

import jobs.prompt_trace as prompt_trace


def test_prompt_trace_is_written_as_atomic_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(prompt_trace, "PROMPT_TRACE_DIR", tmp_path / "prompt-traces")

    path = prompt_trace.write_prompt_trace(
        "req-abc123",
        {
            "version": 1,
            "final_prompt_mode": "turn_only",
            "final_prompt": {"bytes": 7, "sha256": "digest"},
        },
    )

    expected = tmp_path / "prompt-traces" / "req-abc123.json"
    assert path == "swarm/prompt-traces/req-abc123.json"
    assert expected.exists()
    assert json.loads(expected.read_text(encoding="utf-8"))["version"] == 1
    assert not list(expected.parent.glob("*.tmp"))


@pytest.mark.parametrize("request_id", ["", "../escape", "req/child", "req with spaces"])
def test_prompt_trace_rejects_unsafe_request_id(request_id):
    with pytest.raises(ValueError):
        prompt_trace.prompt_trace_path(request_id)
