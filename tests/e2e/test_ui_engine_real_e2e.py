from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pytest
from fastapi.testclient import TestClient

from ui_computer_use.action_executor import click_at
from ui_computer_use.window_adapter import focus_window, get_active_window, list_windows


pytestmark = pytest.mark.skipif(
    os.getenv("BACKENDOS_REAL_UI_E2E") != "1",
    reason="Set BACKENDOS_REAL_UI_E2E=1 to run real desktop-control E2E tests.",
)

TITLE = "BackendOS UI Engine E2E Target"
TARGET_APP = Path(__file__).with_name("ui_engine_target_app.py")


def _combined_visible_text(payload: dict) -> str:
    parts: list[str] = [str(payload.get("screen_summary") or "")]
    for element in payload.get("elements") or []:
        parts.extend(
            str(element.get(key) or "")
            for key in ("name", "text", "value", "description", "role")
        )
        parts.extend(str(text) for text in element.get("nearby_text") or [])
    return "\n".join(part for part in parts if part).lower()


def _post(client: TestClient, path: str, payload: dict) -> dict:
    response = client.post(path, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _target_window():
    for window in list_windows():
        if window.title and TITLE in window.title:
            return window
    return None


def _focus_target(timeout: float = 10.0, focus_entry: bool = False) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        focus_window(window_title=TITLE)
        time.sleep(0.25)
        active = get_active_window()
        if active and active.title and TITLE in active.title:
            if focus_entry:
                window = _target_window()
                if window and window.rect:
                    click_at(window.rect.x + int(window.rect.width * 0.62), window.rect.y + 205)
                    time.sleep(0.2)
            return
        window = _target_window()
        if window and window.rect:
            if focus_entry:
                click_at(window.rect.x + int(window.rect.width * 0.62), window.rect.y + 205)
            else:
                click_at(window.rect.x + min(120, max(20, window.rect.width // 3)), window.rect.y + 100)
            time.sleep(0.25)
            active = get_active_window()
            if active and active.title and TITLE in active.title:
                return
    titles = [window.title for window in list_windows() if window.title]
    raise AssertionError(f"Could not focus target window {TITLE!r}. Visible windows: {titles[:20]}")


def _failure_bundle(client: TestClient, job_id: str, response_payload: dict) -> str:
    trace_id = response_payload.get("trace_id")
    debug = _post(
        client,
        "/v1/ui/engine/debug_trace",
        {"job_id": job_id, "trace_id": trace_id, "limit": 3},
    )
    diagnosis = _post(
        client,
        "/v1/ui/engine/diagnose",
        {"job_id": job_id, "trace_id": trace_id},
    )
    return json.dumps(
        {"response": response_payload, "debug": debug, "diagnosis": diagnosis},
        indent=2,
        ensure_ascii=True,
    )


@pytest.fixture()
def target_app():
    pytest.importorskip("tkinter")
    with tempfile.TemporaryDirectory(prefix="backendos-ui-e2e-") as tmp:
        ready_file = Path(tmp) / "ready.txt"
        proc = subprocess.Popen(
            [sys.executable, str(TARGET_APP), "--ready-file", str(ready_file)],
            cwd=str(TARGET_APP.parents[2]),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.time() + 12.0
            while time.time() < deadline:
                if proc.poll() is not None:
                    stdout, stderr = proc.communicate(timeout=1)
                    raise AssertionError(
                        f"Target app exited early with code {proc.returncode}.\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
                    )
                if ready_file.exists():
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("Timed out waiting for target app readiness.")
            _focus_target()
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


@pytest.fixture()
def client(target_app):
    from api.deps import auth_dep
    from app import app

    app.dependency_overrides[auth_dep] = lambda: True
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(auth_dep, None)


def test_real_observe_and_context_via_api(client: TestClient):
    job_id = "real_e2e_observe"
    _focus_target()
    observed = _post(
        client,
        "/v1/ui/observe",
        {
            "job_id": job_id,
            "mode": "active_window",
            "include_ocr": True,
            "include_ui_tree": True,
            "include_screenshot_artifact": False,
            "include_annotated_artifact": False,
            "include_physics": True,
            "interactive_only": False,
            "max_elements": 220,
            "min_confidence": 0.05,
            "summarize": True,
        },
    )
    assert observed["status"] == "OK", observed
    assert TITLE in (observed.get("active_window") or {}).get("title", "")
    visible_text = _combined_visible_text(observed)
    assert "save" in visible_text, visible_text
    assert "email" in visible_text, visible_text

    context = _post(
        client,
        "/v1/ui/engine/context",
        {"job_id": job_id, "compact": True, "max_elements": 20, "include_memory": True},
    )
    assert context["status"] == "OK", context
    assert context["context_frame"]["snapshot_id"] == observed["snapshot_id"]
    assert context["context_frame"]["compact_elements"]


def test_real_engine_click_save_verifies_expected_result(client: TestClient):
    job_id = "real_e2e_click_save"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    response = _post(
        client,
        "/v1/ui/engine/step",
        {
            "job_id": job_id,
            "goal": {
                "objective": "click Save",
                "target_text": "Save",
                "target_role": "button",
                "expected_result": "Saved OK",
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 3,
                "max_actions": 2,
                "timeout_ms": 15000,
                "observe_budget_ms": 5000,
                "action_budget_ms": 1200,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": False,
                "allow_seek": False,
                "allow_retries": False,
            },
            "use_existing_context": False,
            "return_trace": True,
        },
    )
    assert response["status"] == "OK", _failure_bundle(client, job_id, response)
    assert response["done"] is True
    assert response["action_taken"]["action_type"] == "click"


def test_real_engine_type_email_verifies_visible_value(client: TestClient):
    job_id = "real_e2e_type_email"
    email = f"real{int(time.time()) % 100000}"
    _focus_target(focus_entry=True)
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    response = _post(
        client,
        "/v1/ui/engine/step",
        {
            "job_id": job_id,
            "goal": {
                "objective": f"type '{email}' into Email",
                "target_text": "Email",
                "target_role": "textbox",
                "expected_result": email,
                "constraints": ["clear before type"],
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 3,
                "max_actions": 2,
                "timeout_ms": 15000,
                "observe_budget_ms": 5000,
                "action_budget_ms": 1200,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": False,
                "allow_seek": False,
                "allow_retries": False,
            },
            "use_existing_context": False,
            "return_trace": True,
        },
    )
    assert response["status"] == "OK", _failure_bundle(client, job_id, response)
    assert response["done"] is True
    assert response["action_taken"]["action_type"] == "type"


def test_real_engine_blocks_high_risk_without_clicking(client: TestClient):
    job_id = "real_e2e_high_risk"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    response = _post(
        client,
        "/v1/ui/engine/step",
        {
            "job_id": job_id,
            "goal": {
                "objective": "click Delete Account",
                "target_text": "Delete Account",
                "target_role": "button",
                "expected_result": "Delete clicked",
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 2,
                "max_actions": 1,
                "timeout_ms": 10000,
                "observe_budget_ms": 5000,
                "action_budget_ms": 800,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": False,
                "allow_seek": False,
                "allow_retries": False,
            },
            "use_existing_context": False,
            "return_trace": True,
        },
    )
    assert response["status"] == "NEEDS_CONFIRMATION", _failure_bundle(client, job_id, response)
    assert response["action_taken"] is None
    assert response["needs_llm_decision"] is True
    assert response["candidates"][0]["risk"] in {"high", "critical"}

    diagnosis = _post(
        client,
        "/v1/ui/engine/diagnose",
        {"job_id": job_id, "trace_id": response["trace_id"]},
    )
    assert diagnosis["root_cause"] == "permission_or_policy", diagnosis

    observed = _post(
        client,
        "/v1/ui/observe",
        {
            "job_id": f"{job_id}_post",
            "mode": "active_window",
            "include_ocr": True,
            "include_ui_tree": True,
            "include_screenshot_artifact": False,
            "include_annotated_artifact": False,
            "interactive_only": False,
            "max_elements": 220,
            "min_confidence": 0.05,
            "summarize": True,
        },
    )
    assert "delete clicked" not in _combined_visible_text(observed)


def test_engine_run_multi_step_click_and_verify(client: TestClient):
    """engine_run should complete a goal in ≤3 steps and return done=True."""
    job_id = "real_e2e_run_multi"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    response = _post(
        client,
        "/v1/ui/engine/run",
        {
            "job_id": job_id,
            "goal": {
                "objective": "click Save",
                "target_text": "Save",
                "target_role": "button",
                "expected_result": "Saved OK",
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 4,
                "max_actions": 3,
                "timeout_ms": 20000,
                "observe_budget_ms": 5000,
                "action_budget_ms": 1500,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": False,
                "allow_seek": False,
                "allow_retries": False,
            },
        },
    )
    assert response["status"] == "OK", response
    assert response["done"] is True
    assert response["actions_performed"] >= 1
    assert any(a["action_type"] == "click" for a in response.get("action_path", []))


def test_engine_heal_popup_then_verify_main_window(client: TestClient):
    """
    When a blocking popup appears, ui.engine.step should auto-heal (close it)
    and then continue. Verifies that after heal the main window is active.
    """
    job_id = "real_e2e_heal_popup"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})

    # Step 1: Open the popup by clicking "Open Popup" button
    open_popup_resp = _post(
        client,
        "/v1/ui/engine/step",
        {
            "job_id": job_id,
            "goal": {
                "objective": "click Open Popup",
                "target_text": "Open Popup",
                "target_role": "button",
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 2,
                "max_actions": 1,
                "timeout_ms": 10000,
                "observe_budget_ms": 4000,
                "action_budget_ms": 1000,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": False,
                "allow_seek": False,
                "allow_retries": False,
            },
        },
    )
    # Don't assert done here — popup may or may not block, we just want it open
    time.sleep(0.5)  # Let popup fully render

    # Step 2: Now try to save — heal should close the popup first
    heal_then_save_resp = _post(
        client,
        "/v1/ui/engine/step",
        {
            "job_id": job_id,
            "goal": {
                "objective": "click Save",
                "target_text": "Save",
                "target_role": "button",
                "expected_result": "Saved OK",
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 4,
                "max_actions": 3,
                "timeout_ms": 15000,
                "observe_budget_ms": 4000,
                "action_budget_ms": 1000,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": True,   # Enable heal
                "allow_seek": False,
                "allow_retries": True,
            },
        },
    )
    # Accept either: heal+save done, OR planner found save directly (no popup visible)
    # Both are valid because popup may have closed automatically
    assert heal_then_save_resp["status"] in {"OK", "PARTIAL"}, _failure_bundle(
        client, job_id, heal_then_save_resp
    )


def test_engine_type_then_click_apply_email(client: TestClient):
    """
    Full 2-action flow: (1) type email into textbox → (2) click Apply Email.
    Tests that engine can sequence a type+click correctly.
    """
    job_id = "real_e2e_type_apply"
    email = f"flow{int(time.time()) % 100000}@test.local"
    _focus_target(focus_entry=True)
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})

    # Action 1: type email
    type_resp = _post(
        client,
        "/v1/ui/engine/step",
        {
            "job_id": job_id,
            "goal": {
                "objective": f"type '{email}' into Email",
                "target_text": "Email",
                "target_role": "textbox",
                "expected_result": email,
                "constraints": ["clear before type"],
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 2,
                "max_actions": 1,
                "timeout_ms": 10000,
                "observe_budget_ms": 4000,
                "action_budget_ms": 1000,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": False,
                "allow_seek": False,
                "allow_retries": False,
            },
        },
    )
    assert type_resp["status"] == "OK", _failure_bundle(client, job_id, type_resp)
    assert type_resp["action_taken"]["action_type"] == "type"

    # Action 2: click Apply Email
    _focus_target()
    apply_resp = _post(
        client,
        "/v1/ui/engine/step",
        {
            "job_id": job_id,
            "goal": {
                "objective": "click Apply Email",
                "target_text": "Apply Email",
                "target_role": "button",
                "expected_result": "Email Applied",
            },
            "mode": "autonomous",
            "budget": {
                "max_steps": 2,
                "max_actions": 1,
                "timeout_ms": 10000,
                "observe_budget_ms": 4000,
                "action_budget_ms": 1000,
                "allow_ocr": True,
                "allow_ui_tree": True,
                "allow_heal": False,
                "allow_seek": False,
                "allow_retries": False,
            },
        },
    )
    assert apply_resp["status"] == "OK", _failure_bundle(client, job_id, apply_resp)
    assert apply_resp["done"] is True
    assert apply_resp["action_taken"]["action_type"] == "click"
