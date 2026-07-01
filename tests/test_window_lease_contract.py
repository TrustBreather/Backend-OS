import pytest

from ui_computer_use.errors import UIError
from ui_computer_use_contract.ui_models import (
    ActiveWindowCU,
    Rect,
    UIClickElementRequest,
    UIFocusWindowRequest,
    UIElementCU,
    UIObserveRequest,
    UISnapshotState,
)
from ui_computer_use.validation import validate_click_request
from ui_computer_use.window_adapter import (
    create_window_lease,
    verify_window_lease,
    window_identity,
    window_matches_identity,
)


def _window(hwnd: str = "0x100", pid: int = 101, title: str = "Target") -> ActiveWindowCU:
    return ActiveWindowCU(
        title=title,
        process_name="target.exe",
        pid=pid,
        hwnd=hwnd,
        rect=Rect(x=10, y=20, width=640, height=480),
    )


def _element() -> UIElementCU:
    return UIElementCU(
        ref_id="e1",
        role="button",
        name="Submit",
        rect=Rect(x=30, y=40, width=80, height=30),
        enabled=True,
        visible=True,
        confidence=0.9,
        actions=["click"],
    )


def test_window_lease_verifies_matching_active_window():
    active = _window()
    lease = create_window_lease(active)

    assert lease.window_lease_id.startswith("winlease_")
    assert lease.target.fingerprint == window_identity(active).fingerprint
    assert window_matches_identity(lease.target, active)
    assert verify_window_lease(lease.window_lease_id, active).window_lease_id == lease.window_lease_id


def test_window_lease_fails_closed_when_active_window_changes():
    lease = create_window_lease(_window(hwnd="0x100", pid=101))
    other = _window(hwnd="0x200", pid=202, title="Other")

    with pytest.raises(UIError) as exc_info:
        verify_window_lease(lease.window_lease_id, other)

    assert exc_info.value.code == "WINDOW_NOT_ACTIVE"
    assert exc_info.value.suggested_next == "call_ui_focus_window_or_ui_observe"


def test_click_preflight_rejects_stale_window_lease(monkeypatch):
    target = _window(hwnd="0x100", pid=101)
    lease = create_window_lease(target)
    snapshot = UISnapshotState(
        snapshot_id="snap_1",
        job_id="job_1",
        created_at=1.0,
        active_window=target,
        window_lease_id=lease.window_lease_id,
        window_target=lease.target,
        window_fingerprint=lease.target.fingerprint,
        elements=[_element()],
    )
    monkeypatch.setattr(
        "ui_computer_use.window_adapter.get_active_window",
        lambda: _window(hwnd="0x200", pid=202, title="Other"),
    )

    with pytest.raises(UIError) as exc_info:
        validate_click_request(
            UIClickElementRequest(job_id="job_1", snapshot_id="snap_1", ref_id="e1"),
            snapshot,
            snapshot.elements[0],
        )

    assert exc_info.value.code == "WINDOW_NOT_ACTIVE"


def test_focus_window_response_returns_verified_lease(monkeypatch):
    from api.routers import ui as ui_router

    active = _window(hwnd="0xabc", pid=333, title="Target Editor")
    monkeypatch.setattr(ui_router, "_CU_AVAILABLE", True)
    monkeypatch.setattr(ui_router, "_cu_focus_window", lambda **_: True)
    monkeypatch.setattr(ui_router, "_cu_get_active_window", lambda: active)
    monkeypatch.setattr(ui_router, "append_ui_event", lambda *_, **__: None)

    resp = ui_router.ui_focus_window(UIFocusWindowRequest(job_id="job_1", window_title="Target"))

    assert resp.status == "OK"
    assert resp.verified_active is True
    assert resp.window_lease_id
    assert resp.window_target
    assert resp.window_target.hwnd == "0xabc"


def test_observe_with_stale_lease_fails_before_capture(monkeypatch):
    from ui_computer_use import perception

    def _raise_stale(_lease_id):
        raise UIError("WINDOW_NOT_ACTIVE", "active window changed")

    monkeypatch.setattr(perception, "verify_window_lease", _raise_stale)
    monkeypatch.setattr(
        perception,
        "_capture_screenshot",
        lambda _req: pytest.fail("observe captured screenshot before verifying window lease"),
    )

    with pytest.raises(UIError) as exc_info:
        perception.build_observation(
            UIObserveRequest(
                job_id="job_1",
                window_lease_id="winlease_missing",
                include_ocr=False,
                include_ui_tree=False,
                include_geometry=False,
                include_physics=False,
                include_screenshot_artifact=False,
                summarize=False,
            )
        )

    assert exc_info.value.code == "WINDOW_NOT_ACTIVE"


def test_observe_reports_window_identity_without_implicit_lease(monkeypatch):
    from ui_computer_use import perception

    active = _window(hwnd="0x300", pid=303)
    monkeypatch.setattr(perception, "_capture_screenshot", lambda _req: (b"fake-png", (0, 0)))
    monkeypatch.setattr(perception, "_get_active_window_cu", lambda: active)

    snap = perception.build_observation(
        UIObserveRequest(
            job_id="job_1",
            include_ocr=False,
            include_ui_tree=False,
            include_geometry=False,
            include_physics=False,
            include_screenshot_artifact=False,
            summarize=False,
        )
    )

    assert snap.window_lease_id is None
    assert snap.window_target
    assert snap.window_fingerprint == snap.window_target.fingerprint
    assert snap.window_target.hwnd == "0x300"
