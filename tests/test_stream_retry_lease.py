import pytest

from api.models import SwarmStreamAppendRequest
from bridge_core.pipeline.stream_orchestrator import (
    _provider_failure_message,
    _safe_continuation_failure_reason,
    _set_retry_window_deadline,
)
from bridge_core.retry_policy import (
    get_retry_policy_capabilities,
    RETRY_MODE_UNTIL_SUCCESS,
    retry_lease_expiry_reason,
    start_or_refresh_retry_lease,
)
from jobs import manager
from swarm import endpoints


def test_retry_window_is_bounded_and_not_extended_by_duplicate_markers():
    first = _set_retry_window_deadline(None, 100.0, 100000)
    assert first == 200.0
    assert _set_retry_window_deadline(first, 130.0, 100000) == first
    assert _set_retry_window_deadline(None, 200.0, 300000) == 500.0
    assert _set_retry_window_deadline(None, 200.0, 600000) == 500.0


@pytest.mark.parametrize(
    ("requested_window_ms", "expected_deadline"),
    [
        (15000, 115.0),
        (100000, 200.0),
        (300000, 400.0),
        (300001, 400.0),
    ],
)
def test_bounded_retry_slider_values_are_clamped_by_backend_cap(
    requested_window_ms, expected_deadline
):
    lease, state = start_or_refresh_retry_lease(
        None,
        now=100.0,
        requested_window_ms=requested_window_ms,
        requested_mode="bounded",
        attempt=1,
    )
    assert state == "started"
    assert lease.deadline == expected_deadline
    assert retry_lease_expiry_reason(lease, expected_deadline - 0.001) is None
    assert retry_lease_expiry_reason(lease, expected_deadline) == (
        "Provider retry window expired before the worker created a stream"
    )


def test_until_success_retry_lease_renews_only_for_a_new_attempt_and_stalls_closed():
    lease, state = start_or_refresh_retry_lease(
        None,
        now=100.0,
        requested_window_ms=300000,
        requested_mode=RETRY_MODE_UNTIL_SUCCESS,
        attempt=1,
    )
    assert state == "started"
    assert lease.mode == RETRY_MODE_UNTIL_SUCCESS
    assert lease.deadline is None
    assert retry_lease_expiry_reason(lease, 189.9) is None
    assert retry_lease_expiry_reason(lease, 190.0) == (
        "Provider retry activity stalled before the worker created a stream"
    )

    duplicate, state = start_or_refresh_retry_lease(
        lease,
        now=150.0,
        requested_window_ms=300000,
        requested_mode=RETRY_MODE_UNTIL_SUCCESS,
        attempt=1,
    )
    assert state == "unchanged"
    assert duplicate.activity_deadline == 190.0

    renewed, state = start_or_refresh_retry_lease(
        duplicate,
        now=150.0,
        requested_window_ms=300000,
        requested_mode=RETRY_MODE_UNTIL_SUCCESS,
        attempt=2,
    )
    assert state == "renewed"
    assert renewed.activity_deadline == 240.0


def test_retry_policy_capabilities_advertise_bounded_and_max_contracts():
    capabilities = get_retry_policy_capabilities()
    assert capabilities["default_window_ms"] == 300000
    assert capabilities["max_bounded_window_ms"] == 300000
    assert capabilities["supports_until_success"] is True
    assert capabilities["until_success_activity_timeout_ms"] == 90000


def test_retrying_stream_contract_accepts_bounded_retry_metadata():
    request = SwarmStreamAppendRequest(
        stream_id="deepseek-provider-stream",
        tab_id=17,
        task_id="chat-task-1",
        mission_id=None,
        kind="retrying",
        text="[Provider retrying]",
        attempt=1,
        retry_after_ms=15000,
        retry_window_ms=60000,
        retry_mode="until_success",
    )

    assert request.kind == "retrying"
    assert request.attempt == 1
    assert request.retry_after_ms == 15000
    assert request.retry_window_ms == 60000
    assert request.retry_mode == "until_success"


def test_stream_contract_preserves_think_only_fallback_metadata():
    request = SwarmStreamAppendRequest(
        stream_id="deepseek-provider-stream",
        task_id="chat-task-1",
        kind="done",
        text="⟶tool pwsh\ncommand=Get-ChildItem\n⟵",
        is_fallback=True,
    )

    assert request.is_fallback is True


def test_stream_contract_accepts_safe_continuation_failure_metadata():
    request = SwarmStreamAppendRequest(
        stream_id="deepseek-provider-stream",
        task_id="chat-task-1",
        kind="continuation_failed",
        text="",
        continuation_action_id="deepseek-continue-1-1",
        continuation_reason="http_status",
        continuation_status=503,
    )

    assert request.kind == "continuation_failed"
    assert request.continuation_reason == "http_status"
    assert request.continuation_status == 503


def test_provider_failure_taxonomy_preserves_known_codes_and_sanitizes_unknown_reason():
    assert _safe_continuation_failure_reason("provider_placeholder") == (
        "provider_placeholder"
    )
    assert _safe_continuation_failure_reason("electron_submit_ambiguous") == (
        "electron_submit_ambiguous"
    )
    assert _safe_continuation_failure_reason("connector_row_missing") == (
        "connector_row_missing"
    )
    assert _safe_continuation_failure_reason("provider_submit_failed") == (
        "provider_submit_failed"
    )
    assert _safe_continuation_failure_reason("provider_submit_unconfirmed") == (
        "provider_submit_unconfirmed"
    )
    assert _safe_continuation_failure_reason("electron_submit_timeout") == (
        "electron_submit_timeout"
    )
    assert _safe_continuation_failure_reason("provider_empty") == "provider_empty"
    assert _safe_continuation_failure_reason("gemini_quill_text_mismatch") == (
        "gemini_quill_text_mismatch"
    )
    assert _safe_continuation_failure_reason("electron_renderer_lost") == (
        "electron_renderer_lost"
    )
    assert _safe_continuation_failure_reason("chatgpt_model_control_unavailable") == (
        "chatgpt_model_control_unavailable"
    )
    assert _safe_continuation_failure_reason("untrusted-provider-detail") == (
        "provider_failure"
    )
    assert _provider_failure_message("http_status") == (
        "Provider continuation failed before a replacement stream was created (http_status)."
    )
    assert _provider_failure_message("electron_submit_ambiguous") == (
        "Provider task failed (electron_submit_ambiguous)."
    )
    assert _provider_failure_message("connector_row_missing") == (
        "Provider task failed (connector_row_missing)."
    )
    assert _provider_failure_message("provider_submit_unconfirmed") == (
        "Provider task failed (provider_submit_unconfirmed)."
    )
    assert _provider_failure_message("electron_submit_timeout") == (
        "Provider task failed (electron_submit_timeout)."
    )
    assert _provider_failure_message("gemini_quill_text_mismatch") == (
        "Provider task failed (gemini_quill_text_mismatch)."
    )
    assert _provider_failure_message("provider_failure") == (
        "Provider task failed (provider_failure)."
    )


@pytest.mark.parametrize("failure_reason", ["http_status", "provider_placeholder"])
def test_continuation_failure_is_terminal_and_rejects_late_provider_snapshot(
    monkeypatch, tmp_path, failure_reason
):
    monkeypatch.setattr(manager, "SWARM_STREAMS_DIR", tmp_path)
    manager._stream_last_text.clear()

    assert manager.append_stream_log(
        "continuation-terminal",
        {"kind": "snapshot", "text": "<think>incomplete"},
    )
    assert manager.append_stream_log(
        "continuation-terminal",
        {
            "kind": "continuation_failed",
            "text": "",
            "continuation_reason": failure_reason,
        },
    )
    assert manager.append_stream_log(
        "continuation-terminal",
        {"kind": "snapshot", "text": "late provider response"},
    ) is False

    rows = [
        line for line in (
            tmp_path / "continuation-terminal.ndjson"
        ).read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert len(rows) == 2
    assert '"kind": "continuation_failed"' in rows[-1]


@pytest.mark.asyncio
async def test_retrying_event_is_written_as_non_terminal_stream_event(monkeypatch):
    calls = []

    def record(stream_id, event):
        calls.append((stream_id, event))

    monkeypatch.setattr(endpoints, "append_stream_log", record)

    request = SwarmStreamAppendRequest(
        stream_id="provider-stream",
        tab_id=17,
        task_id="chat-task-1",
        kind="retrying",
        text="[Provider retrying]",
        attempt=1,
        retry_after_ms=15000,
        retry_window_ms=60000,
        retry_mode="until_success",
    )

    result = await endpoints.swarm_stream_append(request)

    assert result == {"status": "ok"}
    assert [stream_id for stream_id, _event in calls] == [
        "chat-task-1",
        "provider-stream",
    ]
    event = calls[0][1]
    assert event["kind"] == "retrying"
    assert event["task_id"] == "chat-task-1"
    assert event["attempt"] == 1
    assert event["retry_after_ms"] == 15000
    assert event["retry_window_ms"] == 60000
    assert event["retry_mode"] == "until_success"
    assert event["ts"] is not None


@pytest.mark.asyncio
async def test_continuation_failure_event_is_mirrored_to_provider_and_task_streams(monkeypatch):
    calls = []

    def record(stream_id, event):
        calls.append((stream_id, event))

    monkeypatch.setattr(endpoints, "append_stream_log", record)
    request = SwarmStreamAppendRequest(
        stream_id="provider-stream",
        tab_id=17,
        task_id="chat-task-1",
        kind="continuation_failed",
        text="",
        continuation_action_id="deepseek-continue-1-1",
        continuation_reason="http_status",
        continuation_status=503,
    )

    result = await endpoints.swarm_stream_append(request)

    assert result == {"status": "ok"}
    assert [stream_id for stream_id, _event in calls] == [
        "chat-task-1",
        "provider-stream",
    ]
    assert calls[0][1]["kind"] == "continuation_failed"
    assert calls[0][1]["continuation_action_id"] == "deepseek-continue-1-1"
    assert calls[0][1]["continuation_reason"] == "http_status"
    assert calls[0][1]["continuation_status"] == 503

def test_deepseek_concrete_failure_reasons_preserved():
    for reason in (
        "deepseek_submit_unconfirmed",
        "deepseek_send_button_stayed_disabled",
        "deepseek_send_failed_no_retry",
        "deepseek_textarea_not_found",
        "deepseek_send_button_not_found",
        "provider_generating_settle_timeout",
    ):
        assert _safe_continuation_failure_reason(reason) == reason
    assert _safe_continuation_failure_reason("unknown_random_error") == "provider_failure"


@pytest.mark.asyncio
async def test_continuation_failure_event_preserves_submit_reason(monkeypatch):
    calls = []

    def record(stream_id, event):
        calls.append((stream_id, event))

    monkeypatch.setattr(endpoints, "append_stream_log", record)
    request = SwarmStreamAppendRequest(
        stream_id="provider-stream",
        tab_id=17,
        task_id="chat-task-1",
        kind="continuation_failed",
        text="",
        continuation_reason="deepseek_send_button_stayed_disabled",
        continuation_status=502,
        submit_reason="deepseek_send_button_stayed_disabled",
    )

    result = await endpoints.swarm_stream_append(request)
    assert result == {"status": "ok"}
    assert calls[0][1]["submit_reason"] == "deepseek_send_button_stayed_disabled"
