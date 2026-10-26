import json

from bridge_core import logger as bridge_logger


def test_log_prompt_trace_serializes_structured_event_without_ansi(monkeypatch):
    info_calls = []
    monkeypatch.setattr(bridge_logger.logger, "info", lambda *args: info_calls.append(args))

    bridge_logger.log_prompt_trace(
        {
            "version": 1,
            "final_prompt": {"bytes": 12, "sha256": "abc"},
            "final_prompt_mode": "turn_only",
        }
    )

    assert len(info_calls) == 1
    format_string, payload = info_calls[0]
    assert format_string == "[Bridge][PROMPT_TRACE] %s"
    assert "\033[" not in payload
    assert json.loads(payload) == {
        "final_prompt": {"bytes": 12, "sha256": "abc"},
        "final_prompt_mode": "turn_only",
        "version": 1,
    }


def test_log_prompt_trace_serialization_failure_is_visible_and_non_fatal(monkeypatch):
    warning_calls = []
    monkeypatch.setattr(
        bridge_logger.logger,
        "warning",
        lambda *args: warning_calls.append(args),
    )

    bridge_logger.log_prompt_trace({"not_json_serializable": object()})

    assert len(warning_calls) == 1
    assert "PROMPT_TRACE_ERROR" in warning_calls[0][0]
    assert warning_calls[0][1] == "TypeError"
