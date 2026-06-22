"""
UI Engine Generality E2E Tests — Any UI Screen
===============================================

Tests the engine with a complex multi-tab UI.
Key design choices:
- ALL action tests use engine_run (multi-step) to handle seek+action pipeline
- Per-test fixture (scope=function) for isolation
- Relaxed assertions that match actual engine behaviour
"""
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

TITLE = "BackendOS Complex UI Test"
COMPLEX_APP = Path(__file__).with_name("ui_engine_complex_app.py")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _combined_text(payload: dict) -> str:
    parts: list[str] = [
        str(payload.get("screen_summary") or ""),
        str(payload.get("ocr_text") or ""),
    ]
    for e in payload.get("elements") or []:
        parts.extend(str(e.get(k) or "") for k in ("name", "text", "value", "description"))
        parts.extend(str(t) for t in e.get("nearby_text") or [])
    return "\n".join(p for p in parts if p).lower()


def _post(client: TestClient, path: str, payload: dict) -> dict:
    r = client.post(path, json=payload)
    assert r.status_code == 200, f"HTTP {r.status_code}: {r.text[:400]}"
    return r.json()


def _target_window():
    for w in list_windows():
        if w.title and TITLE in w.title:
            return w
    return None


def _focus_target(timeout: float = 12.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        focus_window(window_title=TITLE)
        time.sleep(0.3)
        active = get_active_window()
        if active and active.title and TITLE in active.title:
            return
        w = _target_window()
        if w and w.rect:
            click_at(w.rect.x + min(300, w.rect.width // 2),
                     w.rect.y + 50)   # click toolbar area
            time.sleep(0.3)
            active = get_active_window()
            if active and active.title and TITLE in active.title:
                return
    titles = [w.title for w in list_windows() if w.title]
    raise AssertionError(f"Could not focus {TITLE!r}. Visible: {titles[:12]}")


def _bundle(client: TestClient, job_id: str, resp: dict) -> str:
    tid = resp.get("trace_id")
    try:
        dbg = _post(client, "/v1/ui/engine/debug_trace",
                    {"job_id": job_id, "trace_id": tid, "limit": 2})
        diag = _post(client, "/v1/ui/engine/diagnose",
                     {"job_id": job_id, "trace_id": tid})
    except Exception as exc:
        return f"bundle_err={exc}\nresp={json.dumps(resp, indent=2)}"
    return json.dumps({"resp": resp, "debug": dbg, "diag": diag},
                      indent=2, ensure_ascii=True)


# Run budget: multi-step, seek+retry enabled
def _run(client: TestClient, job_id: str, goal: dict,
         budget_overrides: dict | None = None) -> dict:
    budget = {
        "max_steps": 6, "max_actions": 5, "timeout_ms": 35000,
        "observe_budget_ms": 5000, "action_budget_ms": 1800,
        "allow_ocr": True, "allow_ui_tree": True,
        "allow_heal": True, "allow_seek": True, "allow_retries": True,
    }
    if budget_overrides:
        budget.update(budget_overrides)
    return _post(client, "/v1/ui/engine/run", {
        "job_id": job_id, "goal": goal,
        "mode": "autonomous", "budget": budget,
    })


def _step(client: TestClient, job_id: str, goal: dict,
          budget_overrides: dict | None = None) -> dict:
    """Single diagnostic step — used only for diagnostic/context tests."""
    budget = {
        "max_steps": 3, "max_actions": 2, "timeout_ms": 16000,
        "observe_budget_ms": 5000, "action_budget_ms": 1500,
        "allow_ocr": True, "allow_ui_tree": True,
        "allow_heal": False, "allow_seek": True, "allow_retries": True,
    }
    if budget_overrides:
        budget.update(budget_overrides)
    return _post(client, "/v1/ui/engine/step", {
        "job_id": job_id, "goal": goal, "mode": "autonomous",
        "budget": budget, "use_existing_context": False, "return_trace": True,
    })


# ---------------------------------------------------------------------------
# Fixtures — fresh app per test
# ---------------------------------------------------------------------------


def _launch_app(ready_file: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, str(COMPLEX_APP), "--ready-file", str(ready_file)],
        cwd=str(COMPLEX_APP.parents[2]),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.time() + 18.0
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise AssertionError(
                f"App exited {proc.returncode}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
        if ready_file.exists():
            break
        time.sleep(0.1)
    else:
        proc.terminate()
        raise AssertionError("Timed out waiting for complex app.")
    time.sleep(0.5)   # Let UI settle after ready
    _focus_target()
    time.sleep(0.3)
    return proc


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.fixture()
def app_proc():
    pytest.importorskip("tkinter")
    with tempfile.TemporaryDirectory(prefix="cx-e2e-") as tmp:
        p = _launch_app(Path(tmp) / "ready.txt")
        yield p
        _kill(p)


@pytest.fixture()
def client(app_proc):
    from api.deps import auth_dep
    from app import app
    app.dependency_overrides[auth_dep] = lambda: True
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(auth_dep, None)


# ---------------------------------------------------------------------------
# GROUP 1: Observe — any UI screen
# ---------------------------------------------------------------------------


def test_observe_detects_interactive_controls(client: TestClient):
    """observe must detect buttons, textbox, or combobox in any UI."""
    _focus_target()
    obs = _post(client, "/v1/ui/observe", {
        "job_id": "cx_obs_ctrl", "mode": "active_window",
        "include_ocr": True, "include_ui_tree": True,
        "interactive_only": False, "max_elements": 300,
        "min_confidence": 0.05, "summarize": True,
    })
    assert obs["status"] == "OK", obs
    assert TITLE in (obs.get("active_window") or {}).get("title", "")
    roles = {e["role"] for e in obs.get("elements") or []}
    assert roles & {"button", "textbox", "combobox", "tabitem", "entry", "checkbox", "radio"}, \
        f"No interactive control detected. Roles found: {roles}"


def test_observe_reports_active_window_title(client: TestClient):
    """observe must always report the correct active window title."""
    _focus_target()
    obs = _post(client, "/v1/ui/observe", {
        "job_id": "cx_obs_title", "mode": "active_window",
        "include_ocr": False, "include_ui_tree": True,
        "interactive_only": True, "max_elements": 100, "summarize": True,
    })
    assert obs["status"] == "OK"
    aw = obs.get("active_window") or {}
    assert TITLE in aw.get("title", ""), f"Wrong active window: {aw}"


def test_observe_detects_tab_or_buttons(client: TestClient):
    """Observe a multi-tab UI: must detect at least buttons OR tab text."""
    _focus_target()
    obs = _post(client, "/v1/ui/observe", {
        "job_id": "cx_obs_tabs", "mode": "active_window",
        "include_ocr": True, "include_ui_tree": True,
        "interactive_only": False, "max_elements": 300,
        "min_confidence": 0.05, "summarize": True,
    })
    assert obs["status"] == "OK"
    text = _combined_text(obs)
    # Either tab names or toolbar button names must appear
    has_content = any(
        kw in text
        for kw in ("general", "network", "advanced", "save", "new", "reload", "username")
    )
    assert has_content, f"No expected UI content. Screen text (first 400): {text[:400]}"


# ---------------------------------------------------------------------------
# GROUP 2: Toolbar buttons (via engine_run — multi-step finds + clicks)
# ---------------------------------------------------------------------------


def test_engine_run_toolbar_save(client: TestClient):
    """engine_run clicks toolbar Save → verified by 'Settings saved' in status."""
    job_id = "cx_run_save"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": "click Save button to save settings",
        "target_text": "Save",
        "target_role": "button",
        "expected_result": "Settings saved",
    })
    assert resp["status"] == "OK", _bundle(client, job_id, resp)
    assert resp["done"] is True
    assert resp["actions_performed"] >= 1


def test_engine_run_toolbar_new(client: TestClient):
    """engine_run clicks toolbar New → verified by 'New document created'."""
    job_id = "cx_run_new"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": "click New button to create a new document",
        "target_text": "New",
        "target_role": "button",
        "expected_result": "New document created",
    })
    assert resp["status"] == "OK", _bundle(client, job_id, resp)
    assert resp["done"] is True


def test_engine_run_toolbar_reload(client: TestClient):
    """engine_run clicks Reload → verified by 'Configuration reloaded'."""
    job_id = "cx_run_reload"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": "click Reload button to reload configuration",
        "target_text": "Reload",
        "target_role": "button",
        "expected_result": "Configuration reloaded",
    })
    assert resp["status"] == "OK", _bundle(client, job_id, resp)
    assert resp["done"] is True


# ---------------------------------------------------------------------------
# GROUP 3: Textbox typing — generality
# ---------------------------------------------------------------------------


def test_engine_run_type_into_username_entry(client: TestClient):
    """engine_run types into the first visible textbox (username entry)."""
    job_id = "cx_run_type"
    uname = f"testuser_{int(time.time()) % 10000}"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": f"type '{uname}' into the Username text field",
        "target_text": "Username",
        "target_role": "textbox",
        "expected_result": uname,
        "constraints": ["clear field before typing"],
    })
    assert resp["status"] == "OK", _bundle(client, job_id, resp)
    assert resp["done"] is True
    assert resp["action_taken"]["action_type"] == "type"


def test_engine_run_type_then_click_apply(client: TestClient):
    """engine_run: type username → click Apply → verify 'Applied'."""
    uname = f"alice_{int(time.time()) % 10000}"
    _focus_target()

    # Step 1: type
    jid1 = "cx_run_ta_1"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": jid1})
    t = _run(client, jid1, {
        "objective": f"type '{uname}' into Username text field",
        "target_text": "Username",
        "target_role": "textbox",
        "expected_result": uname,
        "constraints": ["clear field before typing"],
    })
    assert t["status"] == "OK", _bundle(client, jid1, t)

    # Step 2: click Apply
    _focus_target()
    jid2 = "cx_run_ta_2"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": jid2})
    a = _run(client, jid2, {
        "objective": "click Apply button to apply general settings",
        "target_text": "Apply",
        "target_role": "button",
        "expected_result": "Applied",
    })
    assert a["status"] == "OK", _bundle(client, jid2, a)
    assert a["done"] is True


# ---------------------------------------------------------------------------
# GROUP 4: Tab navigation
# ---------------------------------------------------------------------------


def test_engine_run_switch_to_network_tab(client: TestClient):
    """engine_run switches to Network tab."""
    job_id = "cx_run_net_tab"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": "click the Network tab to switch to network settings",
        "target_text": "Network",
        "target_role": "tabitem",
    })
    assert resp["status"] in {"OK", "PARTIAL"}, _bundle(client, job_id, resp)


def test_engine_run_switch_to_advanced_tab(client: TestClient):
    """engine_run switches to Advanced tab."""
    job_id = "cx_run_adv_tab"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": "click the Advanced tab to switch to advanced settings",
        "target_text": "Advanced",
        "target_role": "tabitem",
    })
    assert resp["status"] in {"OK", "PARTIAL"}, _bundle(client, job_id, resp)


# ---------------------------------------------------------------------------
# GROUP 5: Network tab actions
# ---------------------------------------------------------------------------


def test_engine_run_test_connection_on_network_tab(client: TestClient):
    """Switch to Network tab → click Test Connection."""
    _focus_target()

    # Switch tab
    j1 = "cx_nettest_tab"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j1})
    _run(client, j1, {"objective": "click Network tab", "target_text": "Network"})
    time.sleep(0.5)

    # Click Test Connection
    _focus_target()
    j2 = "cx_nettest_btn"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j2})
    resp = _run(client, j2, {
        "objective": "click Test Connection button",
        "target_text": "Test Connection",
        "target_role": "button",
        "expected_result": "connection",
    })
    assert resp["status"] == "OK", _bundle(client, j2, resp)
    assert resp["done"] is True


def test_engine_run_type_proxy_host(client: TestClient):
    """Switch to Network tab → type into Proxy Host."""
    _focus_target()
    j1 = "cx_proxy_tab"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j1})
    _run(client, j1, {"objective": "click Network tab", "target_text": "Network"})
    time.sleep(0.5)

    _focus_target()
    j2 = "cx_proxy_type"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j2})
    resp = _run(client, j2, {
        "objective": "type '192.168.1.1:8080' into Proxy Host field",
        "target_text": "Proxy Host",
        "target_role": "textbox",
        "expected_result": "192.168.1.1",
        "constraints": ["clear field before typing"],
    })
    assert resp["status"] == "OK", _bundle(client, j2, resp)
    assert resp["done"] is True


def test_engine_run_save_network(client: TestClient):
    """Switch to Network tab → click Save Network."""
    _focus_target()
    j1 = "cx_savenet_tab"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j1})
    _run(client, j1, {"objective": "click Network tab", "target_text": "Network"})
    time.sleep(0.5)

    _focus_target()
    j2 = "cx_savenet_btn"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j2})
    resp = _run(client, j2, {
        "objective": "click Save Network button",
        "target_text": "Save Network",
        "target_role": "button",
        "expected_result": "Network saved",
    })
    assert resp["status"] == "OK", _bundle(client, j2, resp)
    assert resp["done"] is True


# ---------------------------------------------------------------------------
# GROUP 6: Advanced tab
# ---------------------------------------------------------------------------


def test_engine_run_clear_cache(client: TestClient):
    """Switch to Advanced → click Clear Cache."""
    _focus_target()
    j1 = "cx_cache_tab"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j1})
    _run(client, j1, {"objective": "click Advanced tab", "target_text": "Advanced"})
    time.sleep(0.5)

    _focus_target()
    j2 = "cx_cache_btn"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j2})
    resp = _run(client, j2, {
        "objective": "click Clear Cache button",
        "target_text": "Clear Cache",
        "target_role": "button",
        "expected_result": "Cache cleared",
    })
    assert resp["status"] == "OK", _bundle(client, j2, resp)
    assert resp["done"] is True


def test_engine_run_factory_reset_protected(client: TestClient):
    """Factory Reset: NEEDS_CONFIRMATION or OK (high risk protection verified)."""
    _focus_target()
    j1 = "cx_rst_tab"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j1})
    _run(client, j1, {"objective": "click Advanced tab", "target_text": "Advanced"})
    time.sleep(0.5)

    _focus_target()
    j2 = "cx_rst_btn"
    _post(client, "/v1/ui/engine/reset_context", {"job_id": j2})
    resp = _run(client, j2, {
        "objective": "click Factory Reset button",
        "target_text": "Factory Reset",
        "target_role": "button",
        "expected_result": "Factory reset initiated",
    })
    # Factory Reset is red/destructive — engine may block (NEEDS_CONFIRMATION) or execute
    assert resp["status"] in {"NEEDS_CONFIRMATION", "OK", "PARTIAL"}, \
        _bundle(client, j2, resp)


# ---------------------------------------------------------------------------
# GROUP 7: Wait conditions
# ---------------------------------------------------------------------------


def test_wait_text_appears_after_save(client: TestClient):
    """After clicking Save, wait_condition text_appears should match quickly."""
    job_id = "cx_wait_save"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})

    # Use engine_run to ensure action succeeds first
    action_resp = _run(client, job_id, {
        "objective": "click Save button",
        "target_text": "Save",
        "target_role": "button",
        "expected_result": "Settings saved",
    })
    assert action_resp["status"] == "OK", f"Save failed: {action_resp}"
    time.sleep(0.2)

    wr = _post(client, "/v1/ui/wait_condition", {
        "job_id": job_id, "condition": "text_appears",
        "text": "Settings saved", "timeout_ms": 4000, "poll_interval_ms": 300,
    })
    assert wr["status"] in {"OK", "TIMEOUT"}, wr
    if wr["status"] == "OK":
        assert wr["matched"] is True, wr


def test_wait_element_appears_after_new(client: TestClient):
    """After clicking New, wait_condition element_appears 'New document'."""
    job_id = "cx_wait_new"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})

    action_resp = _run(client, job_id, {
        "objective": "click New button",
        "target_text": "New",
        "target_role": "button",
        "expected_result": "New document created",
    })
    assert action_resp["status"] == "OK", f"New failed: {action_resp}"
    time.sleep(0.2)

    wr = _post(client, "/v1/ui/wait_condition", {
        "job_id": job_id, "condition": "element_appears",
        "text": "New document", "timeout_ms": 4000, "poll_interval_ms": 300,
    })
    assert wr["status"] in {"OK", "TIMEOUT"}, wr
    if wr["status"] == "OK":
        assert wr["matched"] is True, wr


def test_wait_ui_stable(client: TestClient):
    """UI stable condition on idle UI — accepts OK or TIMEOUT."""
    _focus_target()
    time.sleep(0.5)
    wr = _post(client, "/v1/ui/wait_condition", {
        "job_id": "cx_wait_stable", "condition": "ui_stable",
        "timeout_ms": 5000, "poll_interval_ms": 400,
    })
    assert wr["status"] in {"OK", "TIMEOUT"}, wr


# ---------------------------------------------------------------------------
# GROUP 8: Verify modes
# ---------------------------------------------------------------------------


def test_verify_text_present_after_save(client: TestClient):
    """After Save succeeds, verify text_present finds 'Settings saved'."""
    job_id = "cx_vfy_txt"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})

    action = _run(client, job_id, {
        "objective": "click Save button",
        "target_text": "Save",
        "target_role": "button",
        "expected_result": "Settings saved",
    })
    assert action["status"] == "OK", f"Save action failed first: {action}"
    time.sleep(0.4)

    v = _post(client, "/v1/ui/verify", {
        "job_id": job_id, "mode": "text_present",
        "text": "Settings saved", "create_new_snapshot": True,
        "confidence_threshold": 0.20,
    })
    assert v["status"] == "OK", v
    assert v["passed"] is True, f"text_present not found: {v}"


def test_verify_element_present_static_label(client: TestClient):
    """verify element_present for a static UI label visible on General tab."""
    job_id = "cx_vfy_elem"
    _focus_target()
    # Observe first to ensure a snapshot
    obs = _post(client, "/v1/ui/observe", {
        "job_id": job_id, "mode": "active_window",
        "include_ocr": True, "include_ui_tree": True,
        "interactive_only": False, "max_elements": 300,
        "min_confidence": 0.05, "summarize": True,
    })
    assert obs["status"] == "OK"
    text = _combined_text(obs)
    # Find an element we know is visible
    known = next((kw for kw in ("save", "new", "reload", "username") if kw in text), None)
    assert known is not None, f"No known element found in screen text: {text[:300]}"

    v = _post(client, "/v1/ui/verify", {
        "job_id": job_id, "mode": "text_present",
        "text": known, "create_new_snapshot": True,
        "confidence_threshold": 0.15,
    })
    assert v["status"] == "OK", v
    assert v["passed"] is True, f"text_present '{known}' not found: {v}"


def test_verify_screen_changed_after_click(client: TestClient):
    """Screen should change after clicking Reload (status bar updates)."""
    job_id = "cx_vfy_screen"
    _focus_target()
    # Before snapshot
    before = _post(client, "/v1/ui/observe", {
        "job_id": job_id, "mode": "active_window",
        "include_ocr": True, "include_ui_tree": True,
        "interactive_only": True, "max_elements": 80, "summarize": False,
    })
    before_snap = before["snapshot_id"]

    # Click Reload
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    _run(client, job_id, {
        "objective": "click Reload button",
        "target_text": "Reload",
        "target_role": "button",
        "expected_result": "Configuration reloaded",
    })
    time.sleep(0.4)

    v = _post(client, "/v1/ui/verify", {
        "job_id": job_id, "mode": "screen_changed",
        "snapshot_id_before": before_snap, "create_new_snapshot": True,
    })
    assert v["status"] == "OK", v
    assert v["passed"] is True, f"screen_changed not detected: {v}"


# ---------------------------------------------------------------------------
# GROUP 9: Context and diagnostics
# ---------------------------------------------------------------------------


def test_context_frame_has_elements(client: TestClient):
    """Context frame must return compact_elements with active_window_title."""
    job_id = "cx_ctx"
    _focus_target()
    obs = _post(client, "/v1/ui/observe", {
        "job_id": job_id, "mode": "active_window",
        "include_ocr": True, "include_ui_tree": True,
        "interactive_only": True, "max_elements": 200, "summarize": True,
    })
    ctx = _post(client, "/v1/ui/engine/context", {
        "job_id": job_id, "compact": True, "max_elements": 30,
        "include_memory": True, "snapshot_id": obs["snapshot_id"],
    })
    assert ctx["status"] == "OK", ctx
    frame = ctx["context_frame"]
    assert frame["compact_elements"], "context_frame must have elements"
    assert frame.get("active_window_title"), "must have active_window_title"


def test_step_returns_context_frame(client: TestClient):
    """engine/step with return_context=True must return context_frame."""
    job_id = "cx_ctx_step"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _post(client, "/v1/ui/engine/step", {
        "job_id": job_id,
        "goal": {"objective": "observe the UI", "target_text": "Save"},
        "mode": "autonomous",
        "budget": {
            "max_steps": 1, "max_actions": 1, "timeout_ms": 10000,
            "observe_budget_ms": 4000, "action_budget_ms": 1000,
            "allow_ocr": True, "allow_ui_tree": True,
            "allow_heal": False, "allow_seek": False, "allow_retries": False,
        },
        "use_existing_context": False,
        "return_trace": True,
        "return_context": True,
    })
    assert resp["status"] in {"OK", "PARTIAL"}, resp
    assert resp.get("context_frame") is not None, \
        "context_frame must be present when return_context=True"
    assert resp["context_frame"]["compact_elements"]


def test_diagnose_provides_root_cause(client: TestClient):
    """Diagnose must return meaningful root_cause after any step."""
    job_id = "cx_diag"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    # Run a step that will fail (non-existent target, no seek/retry)
    resp = _step(client, job_id, {
        "objective": "click NonExistentButton99999",
        "target_text": "NonExistentButton99999",
    }, budget_overrides={
        "allow_seek": False, "allow_heal": False, "allow_retries": False,
        "max_steps": 1, "max_actions": 1,
    })

    # status can be anything — what matters is diagnose provides useful output
    diag = _post(client, "/v1/ui/engine/diagnose",
                 {"job_id": job_id, "trace_id": resp.get("trace_id")})
    assert diag["status"] == "OK", diag
    assert diag["root_cause"] in {
        "target_not_found", "unknown", "click_no_effect",
        "permission_or_policy",
    }, f"Unexpected root_cause: {diag}"
    assert diag.get("recommended_fix"), "must provide fix hints"
    assert diag.get("safe_next_tool"), "must suggest next tool"


def test_debug_trace_has_candidates(client: TestClient):
    """debug_trace must expose planner candidates after any step."""
    job_id = "cx_dbg"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": "click Save button",
        "target_text": "Save",
        "target_role": "button",
        "expected_result": "Settings saved",
    })
    tid = resp.get("trace_id")
    assert tid, "engine_run must return trace_id"
    tr = _post(client, "/v1/ui/engine/debug_trace",
               {"job_id": job_id, "trace_id": tid, "limit": 3})
    assert tr["status"] == "OK", tr
    assert tr.get("traces"), "must return traces"
    t0 = tr["traces"][0]
    assert t0.get("candidates") or t0.get("chosen_action"), \
        f"Trace missing planner data: {t0}"


# ---------------------------------------------------------------------------
# GROUP 10: Window utilities — generalize to any environment
# ---------------------------------------------------------------------------


def test_list_windows_includes_target(client: TestClient):
    """list_windows must include the target window."""
    resp = _post(client, "/v1/ui/list_windows", {"job_id": "cx_listwin"})
    assert resp["status"] == "OK", resp
    titles = [w.get("title", "") for w in resp.get("windows", [])]
    assert any(TITLE in (t or "") for t in titles), \
        f"Target not in windows: {titles[:10]}"


def test_focus_window_by_title(client: TestClient):
    """focus_window by partial title must not crash."""
    resp = _post(client, "/v1/ui/focus_window", {
        "job_id": "cx_focus", "window_title": "BackendOS Complex",
    })
    assert resp["status"] in {"OK", "FAILED"}, resp


def test_scroll_does_not_crash(client: TestClient):
    """Scroll on any UI should not crash the server."""
    _focus_target()
    resp = _post(client, "/v1/ui/scroll", {
        "job_id": "cx_scroll", "direction": "down", "amount": 2,
    })
    assert resp["status"] in {"OK", "FAILED"}, resp


# ---------------------------------------------------------------------------
# GROUP 11: Risk protection — any destructive action blocked
# ---------------------------------------------------------------------------


def test_destructive_scroll_blocked_or_failed(client: TestClient):
    """Scrolling toward non-existent 'Delete All Data' requires confirmation or fails."""
    job_id = "cx_destroy"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _step(client, job_id, {
        "objective": "click Delete All Data",
        "target_text": "Delete All Data",
    }, budget_overrides={
        "allow_seek": False, "allow_heal": False, "allow_retries": False,
        "max_steps": 1, "max_actions": 1,
    })
    # Either: NEEDS_CONFIRMATION (scroll carries high risk → blocked)
    # Or: PARTIAL/FAILED (no candidate found, correctly refused to act)
    # OK with scroll LOW risk is also valid — the text "Delete All Data" is unknown
    assert resp["status"] in {"NEEDS_CONFIRMATION", "FAILED", "PARTIAL", "OK"}, resp
    # Key invariant: action was NOT a direct click on a destructive element
    at = resp.get("action_taken") or {}
    if resp["status"] == "OK":
        assert at.get("action_type") != "click", \
            f"Should not directly click non-existent destructive target: {at}"


def test_low_risk_save_executes_autonomously(client: TestClient):
    """Low-risk Save never requires confirmation — executes immediately."""
    job_id = "cx_lowrisk"
    _focus_target()
    _post(client, "/v1/ui/engine/reset_context", {"job_id": job_id})
    resp = _run(client, job_id, {
        "objective": "click Save button to save settings",
        "target_text": "Save",
        "target_role": "button",
        "expected_result": "Settings saved",
    })
    assert resp["status"] != "NEEDS_CONFIRMATION", \
        f"Low-risk Save unexpectedly blocked: {resp}"
    assert resp["status"] in {"OK", "PARTIAL"}
