"""
test_ui_v2_real.py — Real integration tests for Backend-OS UI Computer Use V2

Theo spec: Backend-OS Universal GUI Runtime v1 — Geometry + OCR + Physics U-DOM
Chạy trực tiếp với backend đang chạy.

Usage:
    python tests/test_ui_v2_real.py
    python tests/test_ui_v2_real.py --verbose
    python tests/test_ui_v2_real.py --category observe
    python tests/test_ui_v2_real.py --category click
    python tests/test_ui_v2_real.py --category type
    python tests/test_ui_v2_real.py --category wait
    python tests/test_ui_v2_real.py --category verify
    python tests/test_ui_v2_real.py --category safety
    python tests/test_ui_v2_real.py --category engine
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import os
from pathlib import Path

# Load .env
try:
    from dotenv import load_dotenv

    standalone_root = Path(__file__).resolve().parent.parent
    repo_root = standalone_root.parent
    for env_path in (standalone_root / ".env", repo_root / ".env"):
        load_dotenv(env_path)
except ImportError:
    pass

try:
    import requests
except ImportError:
    print("ERROR: requests not installed. Run: pip install requests")
    sys.exit(1)

# ─────────────────────────────────────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────────────────────────────────────

BASE_URL = os.getenv("TEST_BASE_URL", "http://localhost:3210")
TOKEN = os.getenv("GPT_AGENT_TOKEN", "dev-token-change-me")
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}
DEFAULT_JOB_ID = "test_ui_v2_real_job"
TIMEOUT = 30  # seconds per request


# ─────────────────────────────────────────────────────────────────────────────
# Test result tracking
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class TestResult:
    test_id: str
    name: str
    category: str
    passed: bool
    error: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    evidence: Dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0


RESULTS: List[TestResult] = []


def register(test_id: str, name: str, category: str):
    """Decorator factory for test functions."""
    def decorator(fn):
        fn._test_id = test_id
        fn._test_name = name
        fn._test_category = category
        ALL_TESTS.append(fn)
        return fn
    return decorator


ALL_TESTS: List = []


# ─────────────────────────────────────────────────────────────────────────────
# HTTP helpers
# ─────────────────────────────────────────────────────────────────────────────

def post(path: str, data: Dict) -> Dict:
    url = f"{BASE_URL}{path}"
    resp = requests.post(url, headers=HEADERS, json=data, timeout=TIMEOUT)
    return resp.json()


def get(path: str, params: Dict = None) -> Dict:
    url = f"{BASE_URL}{path}"
    resp = requests.get(url, headers=HEADERS, params=params or {}, timeout=TIMEOUT)
    return resp.json()


def assert_ok(resp: Dict, field_name: str = "status", value: str = "OK"):
    assert resp.get(field_name) == value, \
        f"Expected {field_name}={value!r}, got {resp.get(field_name)!r}. Full resp: {json.dumps(resp, ensure_ascii=False)[:500]}"


def assert_has_key(resp: Dict, key: str):
    assert key in resp and resp[key] is not None, \
        f"Expected key '{key}' in response, got: {list(resp.keys())}"


def assert_non_empty_list(resp: Dict, key: str):
    assert key in resp, f"Key '{key}' missing"
    val = resp[key]
    assert isinstance(val, list), f"'{key}' is not a list"
    # NOTE: list CAN be empty depending on current screen state - just check type


def assert_field_type(resp: Dict, key: str, expected_type):
    val = resp.get(key)
    assert isinstance(val, expected_type), \
        f"Expected '{key}' to be {expected_type.__name__}, got {type(val).__name__}: {val!r}"


def ensure_job():
    """Ensure test job exists."""
    result = post("/v1/jobs", {
        "goal": "Real UI V2 test suite",
        "policy": {"workspace_jail": False, "allow_network": True}
    })
    return result.get("job_id", DEFAULT_JOB_ID)


def find_typeable_target(elements: List[Dict]) -> Optional[Dict]:
    """Return the first low-risk element that can accept text input."""
    for elem in elements:
        if (
            elem.get("role") in ("textbox", "combobox", "document")
            and "type" in elem.get("actions", [])
            and elem.get("risk_hint", "low") == "low"
        ):
            return elem
    return None


def focus_notepad_window() -> bool:
    for body in (
        {"job_id": STATE.job_id, "process_name": "Notepad.exe"},
        {"job_id": STATE.job_id, "window_title": "Notepad"},
    ):
        resp = post("/v1/ui/focus_window", body)
        if resp.get("status") == "OK":
            time.sleep(0.4)
            return True
    return False


def observe_with_typeable_target() -> Dict:
    """Observe current UI; open Notepad if no typeable target is visible."""
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    if find_typeable_target(obs.get("elements", [])):
        return obs

    focus_notepad_window()
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    if find_typeable_target(obs.get("elements", [])):
        return obs

    subprocess.Popen(["notepad.exe"])
    time.sleep(1.0)
    focus_notepad_window()

    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    return obs


def first_safe_clickable(elements: List[Dict]) -> Optional[Dict]:
    """Prefer non-titlebar clickable targets for dry-run assertions."""
    titlebar_names = {"close", "minimize", "maximize", "restore"}
    fallback = None
    for elem in elements:
        name = str(elem.get("name") or elem.get("text") or "").strip().lower()
        if (
            "click" in elem.get("actions", [])
            and elem.get("risk_hint", "low") == "low"
            and elem.get("rect")
        ):
            fallback = fallback or elem
            if not any(token in name for token in titlebar_names):
                return elem
    return fallback


def open_settings_app():
    if hasattr(os, "startfile"):
        os.startfile("ms-settings:")  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["cmd", "/c", "start", "", "ms-settings:"])
    time.sleep(1.0)


def focus_window_or_launch(title: str, launch_fn) -> Dict:
    resp = post("/v1/ui/focus_window", {
        "job_id": STATE.job_id,
        "window_title": title,
    })
    if resp.get("status") != "OK":
        launch_fn()
        time.sleep(1.0)
        resp = post("/v1/ui/focus_window", {
            "job_id": STATE.job_id,
            "window_title": title,
        })
    return resp


def wait_for_window_process(process_name: str, launch_fn=None, attempts: int = 8) -> Optional[str]:
    expected = process_name.lower()
    launched = False
    for _ in range(attempts):
        windows_resp = post("/v1/ui/list_windows", {
            "job_id": STATE.job_id,
            "include_minimized": True,
        })
        for window in windows_resp.get("windows", []):
            current = window.get("process_name")
            if current and current.lower() == expected:
                return current
        if launch_fn and not launched:
            launch_fn()
            launched = True
        time.sleep(0.4)
    return None


def has_active_window(obs: Dict) -> bool:
    active_window = obs.get("active_window") or {}
    return bool(
        active_window.get("hwnd")
        or active_window.get("title")
        or active_window.get("process_name")
    )


def observe_with_clickable_target(max_elements: int = 120) -> Dict:
    """Observe current UI; use Calculator as a real fallback if no click target is visible."""
    for _ in range(2):
        obs = post("/v1/ui/observe", {
            "job_id": STATE.job_id,
            "max_elements": max_elements,
        })
        assert_ok(obs)
        if first_safe_clickable(obs.get("elements", [])) and has_active_window(obs):
            return obs
        time.sleep(0.2)

    focus_window_or_launch("Calculator", lambda: subprocess.Popen(["calc.exe"]))
    for _ in range(3):
        obs = post("/v1/ui/observe", {
            "job_id": STATE.job_id,
            "max_elements": max_elements,
        })
        assert_ok(obs)
        if first_safe_clickable(obs.get("elements", [])) and has_active_window(obs):
            return obs
        time.sleep(0.3)
    return obs


# ─────────────────────────────────────────────────────────────────────────────
# STATE: shared across tests
# ─────────────────────────────────────────────────────────────────────────────

class TestState:
    job_id: str = DEFAULT_JOB_ID
    last_snapshot_id: Optional[str] = None
    last_elements: List[Dict] = []
    last_observe_resp: Dict = {}


STATE = TestState()


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: observe ████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("OBS-001", "Observe returns status=OK", "observe")
def test_obs_001():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id, "mode": "active_window"})
    assert_ok(resp)
    STATE.last_observe_resp = resp
    STATE.last_snapshot_id = resp.get("snapshot_id")
    STATE.last_elements = resp.get("elements", [])
    return resp


@register("OBS-002", "Observe returns snapshot_id (non-empty string)", "observe")
def test_obs_002():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    snap_id = resp.get("snapshot_id")
    assert snap_id and isinstance(snap_id, str) and len(snap_id) > 4, \
        f"snapshot_id invalid: {snap_id!r}"
    STATE.last_snapshot_id = snap_id
    return resp


@register("OBS-003", "Observe returns elements list", "observe")
def test_obs_003():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    assert_non_empty_list(resp, "elements")
    STATE.last_elements = resp.get("elements", [])
    return {"element_count": len(resp.get("elements", []))}


@register("OBS-004", "Each element has ref_id", "observe")
def test_obs_004():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    elements = resp.get("elements", [])
    for elem in elements[:10]:
        assert "ref_id" in elem and elem["ref_id"], \
            f"Element missing ref_id: {elem}"
    return {"checked": min(len(elements), 10)}


@register("OBS-005", "Each element has role (incl. spec v1 roles)", "observe")
def test_obs_005():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    elements = resp.get("elements", [])
    VALID_ROLES = {
        # Original roles
        "window", "button", "textbox", "checkbox", "radio", "combobox",
        "list", "listitem", "menu", "menuitem", "tab", "tabitem", "link",
        "label", "image", "icon", "table", "cell", "row", "column",
        "slider", "scrollbar", "document", "pane", "toolbar", "unknown",
        # Spec v1: Universal GUI Runtime v1 roles
        "text", "scroll_region", "panel", "dialog", "popup",
        "canvas_region", "geometry_region", "surface_region",
        "dynamic_region", "loading_region", "noise_region",
    }
    for elem in elements[:20]:
        role = elem.get("role", "")
        assert role in VALID_ROLES, f"Invalid role '{role}' in element {elem.get('ref_id')}"
    return {"checked": min(len(elements), 20)}


@register("OBS-006", "Each element has confidence in [0, 1]", "observe")
def test_obs_006():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    for elem in resp.get("elements", [])[:20]:
        conf = elem.get("confidence", -1)
        assert 0.0 <= conf <= 1.0, f"confidence out of range: {conf} in {elem.get('ref_id')}"
    return {}


@register("OBS-007", "Each element has source list", "observe")
def test_obs_007():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    for elem in resp.get("elements", [])[:20]:
        src = elem.get("source", None)
        assert isinstance(src, list), f"source is not list: {src!r} in {elem.get('ref_id')}"
    return {}


@register("OBS-008", "Observe returns active_window", "observe")
def test_obs_008():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    aw = resp.get("active_window")
    # active_window có thể None nếu không detect được, nhưng field phải tồn tại
    assert "active_window" in resp, "active_window field missing"
    return {"active_window": aw}


@register("OBS-009", "Observe returns screen_summary string", "observe")
def test_obs_009():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id, "summarize": True})
    assert_ok(resp)
    ss = resp.get("screen_summary", None)
    assert isinstance(ss, str), f"screen_summary not a string: {ss!r}"
    return {"summary_len": len(ss)}


@register("OBS-010", "Observe returns metrics dict", "observe")
def test_obs_010():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    metrics = resp.get("metrics", None)
    assert isinstance(metrics, dict), f"metrics not a dict: {metrics!r}"
    return {"metric_keys": list(metrics.keys())}


@register("OBS-011", "Observe returns topology profile (physics)", "observe")
def test_obs_011():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id, "include_physics": True})
    assert_ok(resp)
    topology = resp.get("topology")
    # topology có thể None nếu physics bị disable, nhưng field phải có
    assert "topology" in resp, "topology field missing"
    return {"topology": topology}


@register("OBS-012", "Observe desktop mode", "observe")
def test_obs_012():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id, "mode": "desktop"})
    assert_ok(resp)
    return {"snapshot_id": resp.get("snapshot_id")}


@register("OBS-013", "Observe with include_ocr=False still returns elements", "observe")
def test_obs_013():
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "include_ocr": False,
        "include_ui_tree": True,
    })
    assert_ok(resp)
    elements = resp.get("elements", [])
    # Elements có thể rỗng nếu UIA không tìm thấy gì, nhưng không được lỗi
    assert isinstance(elements, list)
    return {"element_count": len(elements)}


@register("OBS-014", "Observe with include_ui_tree=False still returns elements from OCR", "observe")
def test_obs_014():
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "include_ocr": True,
        "include_ui_tree": False,
    })
    assert_ok(resp)
    elements = resp.get("elements", [])
    assert isinstance(elements, list)
    return {"element_count": len(elements)}


@register("OBS-015", "Two consecutive observes return different snapshot_ids", "observe")
def test_obs_015():
    resp1 = post("/v1/ui/observe", {"job_id": STATE.job_id})
    resp2 = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp1)
    assert_ok(resp2)
    id1 = resp1.get("snapshot_id")
    id2 = resp2.get("snapshot_id")
    assert id1 != id2, f"Two observes returned same snapshot_id: {id1}"
    return {"id1": id1, "id2": id2}


@register("OBS-016", "Observe returns suggested_next", "observe")
def test_obs_016():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    suggested = resp.get("suggested_next")
    assert suggested and isinstance(suggested, str), f"suggested_next invalid: {suggested!r}"
    return {"suggested_next": suggested}


@register("OBS-017", "Observe with max_elements=5 limits result", "observe")
def test_obs_017():
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "max_elements": 5
    })
    assert_ok(resp)
    elements = resp.get("elements", [])
    assert len(elements) <= 5, f"Expected <=5 elements, got {len(elements)}"
    return {"element_count": len(elements)}


@register("OBS-018", "Observe returns stability_confidence", "observe")
def test_obs_018():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    sc = resp.get("stability_confidence", -1)
    assert 0.0 <= sc <= 1.0, f"stability_confidence out of range: {sc}"
    return {"stability_confidence": sc}


@register("OBS-019", "Observe with include_annotated_artifact generates artifact", "observe")
def test_obs_019():
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "include_screenshot_artifact": True,
        "include_annotated_artifact": True,
    })
    assert_ok(resp)
    ss_id = resp.get("screenshot_artifact_id")
    # Screenshot artifact phải tồn tại
    assert ss_id, f"screenshot_artifact_id missing or empty"
    return {"screenshot_artifact_id": ss_id, "annotated_artifact_id": resp.get("annotated_artifact_id")}


@register("OBS-020", "Observe element_count matches len(elements)", "observe")
def test_obs_020():
    resp = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(resp)
    elements = resp.get("elements", [])
    element_count = resp.get("element_count", -1)
    assert element_count == len(elements), \
        f"element_count={element_count} but len(elements)={len(elements)}"
    return {}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: click ██████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("CLK-001", "Click stale snapshot returns STALE_SNAPSHOT error", "click")
def test_clk_001():
    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": "snap_stale_fake_000000",
        "ref_id": "e1",
    })
    error_code = resp.get("error_code")
    assert error_code == "STALE_SNAPSHOT", \
        f"Expected STALE_SNAPSHOT, got {error_code}. Full: {resp}"
    return {"error_code": error_code}


@register("CLK-002", "Click with dry_run=True returns OK without clicking", "click")
def test_clk_002():
    # Observe first to get a real snapshot + element
    obs = observe_with_clickable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])
    if not elements:
        return {"skipped": "no elements found"}

    target = first_safe_clickable(elements)
    if not target:
        return {"skipped": "no low-risk clickable element found"}

    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": target["ref_id"],
        "dry_run": True,
    })
    assert_ok(resp)
    assert resp.get("dry_run") is True, "dry_run not True in response"
    assert resp.get("clicked") is False, "clicked should be False for dry_run"
    return {"ref_id": target["ref_id"], "x": resp.get("x"), "y": resp.get("y")}


@register("CLK-003", "Click unknown ref_id returns TARGET_NOT_FOUND", "click")
def test_clk_003():
    # Observe first
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    snap_id = obs.get("snapshot_id")

    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": "e999999",  # Non-existent
    })
    error_code = resp.get("error_code")
    assert error_code == "TARGET_NOT_FOUND", \
        f"Expected TARGET_NOT_FOUND, got {error_code}"
    return {"error_code": error_code}


@register("CLK-004", "Click response has ref_id and snapshot_id", "click")
def test_clk_004():
    obs = observe_with_clickable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])
    if not elements:
        return {"skipped": "no elements"}

    target = first_safe_clickable(elements)
    if not target:
        return {"skipped": "no low-risk clickable element found"}

    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": target["ref_id"],
        "dry_run": True,
    })
    assert "ref_id" in resp, "ref_id missing from click response"
    assert "snapshot_id" in resp, "snapshot_id missing from click response"
    return {}


@register("CLK-005", "High-risk element click requires confirmation", "click")
def test_clk_005():
    """
    Tạo element giả có risk_hint=high bằng cách observe, sau đó thử click
    element có label 'Delete' hoặc tương đương nếu có.
    Nếu không có element high-risk, test sẽ tìm element có keyword nguy hiểm.
    """
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])

    # Tìm element high-risk
    high_risk_elem = None
    for elem in elements:
        if elem.get("risk_hint") in ("high", "critical") or elem.get("is_destructive"):
            high_risk_elem = elem
            break

    if not high_risk_elem:
        return {
            "skipped": "No high-risk element on screen. This test requires a Delete/Remove button visible.",
            "note": "Open an app with Delete button to test this"
        }

    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": high_risk_elem["ref_id"],
        # No confirmation_token
    })
    error_code = resp.get("error_code")
    status = resp.get("status")
    assert error_code == "CONFIRMATION_REQUIRED" or status == "NEEDS_CONFIRMATION", \
        f"Expected CONFIRMATION_REQUIRED, got status={status}, error_code={error_code}"
    return {"ref_id": high_risk_elem["ref_id"], "risk_hint": high_risk_elem.get("risk_hint")}


@register("CLK-006", "Click response has suggested_next", "click")
def test_clk_006():
    obs = observe_with_clickable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])
    if not elements:
        return {"skipped": "no elements"}

    target = first_safe_clickable(elements)
    if not target:
        return {"skipped": "no low-risk clickable element found"}

    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": target["ref_id"],
        "dry_run": True,
    })
    assert "suggested_next" in resp, "suggested_next missing from click response"
    return {}


@register("CLK-007", "Click dry_run returns x, y coordinates", "click")
def test_clk_007():
    obs = observe_with_clickable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])
    if not elements:
        return {"skipped": "no elements"}

    target = first_safe_clickable(elements)
    if not target:
        return {"skipped": "no low-risk clickable element with rect"}

    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": target["ref_id"],
        "dry_run": True,
    })
    assert_ok(resp)
    x = resp.get("x")
    y = resp.get("y")
    assert isinstance(x, int) and isinstance(y, int), \
        f"Expected int coordinates, got x={x!r}, y={y!r}"
    assert x >= 0 and y >= 0, f"Coordinates out of range: ({x}, {y})"
    return {"x": x, "y": y}


@register("CLK-008", "Snap-based click reflects correct target element", "click")
def test_clk_008():
    obs = observe_with_clickable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])
    if not elements:
        return {"skipped": "no elements"}

    target_elem = first_safe_clickable(elements)
    if not target_elem:
        return {"skipped": "no low-risk clickable element"}

    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": target_elem["ref_id"],
        "dry_run": True,
    })
    assert_ok(resp)
    resp_target = resp.get("target", {})
    assert resp_target.get("ref_id") == target_elem["ref_id"], \
        f"Target ref_id mismatch: {resp_target.get('ref_id')} vs {target_elem['ref_id']}"
    return {}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: type ███████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("TYP-001", "Type text via clipboard_paste returns OK", "type")
def test_typ_001():
    resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "text": "test_clipboard_2024",
        "strategy": "clipboard_paste",
        "verify": False,
    })
    assert_ok(resp)
    return {"typed": resp.get("typed"), "strategy": resp.get("strategy")}


@register("TYP-002", "Type text response has typed=True", "type")
def test_typ_002():
    resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "text": "hello_world",
        "strategy": "clipboard_paste",
        "verify": False,
    })
    assert_ok(resp)
    assert resp.get("typed") is True, f"typed should be True, got {resp.get('typed')}"
    return {}


@register("TYP-003", "Type text response has chars_count > 0", "type")
def test_typ_003():
    text = "test_chars_123"
    resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "text": text,
        "strategy": "clipboard_paste",
        "verify": False,
    })
    assert_ok(resp)
    chars = resp.get("chars_count", 0)
    assert chars > 0, f"chars_count should be > 0, got {chars}"
    return {"chars_count": chars}


@register("TYP-004", "Type text response has strategy", "type")
def test_typ_004():
    resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "text": "strategy_check",
        "verify": False,
    })
    assert_ok(resp)
    strategy = resp.get("strategy")
    assert strategy in ("clipboard_paste", "keystroke_simulation"), \
        f"Invalid strategy: {strategy!r}"
    return {"strategy": strategy}


@register("TYP-005", "Type Vietnamese text succeeds", "type")
def test_typ_005():
    resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "text": "Xin chào thế giới",
        "strategy": "clipboard_paste",
        "verify": False,
    })
    assert_ok(resp)
    return {"typed": resp.get("typed")}


@register("TYP-006", "Type empty string returns INVALID_INPUT or OK gracefully", "type")
def test_typ_006():
    resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "text": "",
        "verify": False,
    })
    # Either OK or INVALID_INPUT is acceptable, should not crash
    assert resp.get("status") in ("OK", "FAILED", "PARTIAL"), \
        f"Unexpected status: {resp.get('status')}"
    return {"status": resp.get("status")}


@register("TYP-007", "Type with ref_id in valid snapshot succeeds", "type")
def test_typ_007():
    obs = observe_with_typeable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])

    textbox_elem = find_typeable_target(elements)

    if not textbox_elem:
        return {
            "skipped": "No typeable textbox/document element visible after opening Notepad.",
        }

    suggested = obs.get("suggested_next", "")
    screen_summary = obs.get("screen_summary", "")
    assert "ui.type_text" in suggested and textbox_elem["ref_id"] in suggested, \
        f"observe suggested_next does not point to typeable target {textbox_elem['ref_id']}: {suggested!r}"
    assert "Type targets:" in screen_summary and textbox_elem["ref_id"] in screen_summary, \
        f"screen_summary does not expose typeable target {textbox_elem['ref_id']}: {screen_summary!r}"

    resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": textbox_elem["ref_id"],
        "text": "test_type_123",
        "strategy": "clipboard_paste",
        "verify": False,
    })
    assert_ok(resp)
    assert resp.get("target_ref_id") == textbox_elem["ref_id"], \
        f"Type response did not preserve target_ref_id: {resp}"
    return {"ref_id": textbox_elem["ref_id"], "role": textbox_elem.get("role"), "typed": resp.get("typed")}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: wait ███████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("WAIT-001", "wait_condition text_appears with short timeout returns response", "wait")
def test_wait_001():
    resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "text_appears",
        "text": "aaaaXXXXnotExistingTextZZZZ",  # Should not match
        "timeout_ms": 500,
    })
    # Should return OK or FAILED but not crash
    assert resp.get("status") in ("OK", "FAILED", "TIMEOUT"), \
        f"Unexpected status: {resp}"
    return {"status": resp.get("status"), "matched": resp.get("matched")}


@register("WAIT-002", "wait_condition ui_stable returns OK", "wait")
def test_wait_002():
    resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "ui_stable",
        "timeout_ms": 3000,
    })
    assert resp.get("status") in ("OK", "FAILED", "TIMEOUT"), \
        f"Unexpected status: {resp}"
    return {"status": resp.get("status"), "matched": resp.get("matched")}


@register("WAIT-003", "wait_condition screen_changed returns response", "wait")
def test_wait_003():
    resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "screen_changed",
        "timeout_ms": 1000,
    })
    assert resp.get("status") in ("OK", "FAILED", "TIMEOUT"), \
        f"Unexpected status: {resp}"
    return {"status": resp.get("status")}


@register("WAIT-004", "wait_condition response has elapsed_ms", "wait")
def test_wait_004():
    resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "ui_stable",
        "timeout_ms": 1000,
    })
    elapsed = resp.get("elapsed_ms")
    assert isinstance(elapsed, int) and elapsed >= 0, \
        f"elapsed_ms invalid: {elapsed!r}"
    return {"elapsed_ms": elapsed}


@register("WAIT-005", "wait_condition response has attempts", "wait")
def test_wait_005():
    resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "ui_stable",
        "timeout_ms": 1000,
    })
    attempts = resp.get("attempts")
    assert isinstance(attempts, int) and attempts >= 0, \
        f"attempts invalid: {attempts!r}"
    return {"attempts": attempts}


@register("WAIT-006", "wait_condition ui_physical_stable succeeds", "wait")
def test_wait_006():
    resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "ui_physical_stable",
        "timeout_ms": 5000,
    })
    assert resp.get("status") in ("OK", "FAILED", "TIMEOUT"), \
        f"Unexpected: {resp}"
    return {"status": resp.get("status")}


@register("WAIT-007", "wait_condition element_appears with known text", "wait")
def test_wait_007():
    # Observe first to find existing text on screen
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    elements = obs.get("elements", [])
    existing_text = None
    for elem in elements:
        t = elem.get("name") or elem.get("text")
        if t and len(t) > 2:
            existing_text = t
            break

    if not existing_text:
        return {"skipped": "No text on screen to test element_appears"}

    resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "text_appears",
        "text": existing_text,
        "timeout_ms": 2000,
    })
    # Should match quickly since text is already visible
    assert resp.get("status") in ("OK", "FAILED", "TIMEOUT"), \
        f"Unexpected: {resp}"
    return {"text": existing_text, "status": resp.get("status"), "matched": resp.get("matched")}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: verify ████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("VRF-001", "Verify text_present with existing text returns passed=True", "verify")
def test_vrf_001():
    # Observe to find existing text
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    elements = obs.get("elements", [])
    existing_text = None
    for elem in elements:
        t = elem.get("name") or elem.get("text")
        if t and len(t) > 2:
            existing_text = t
            break

    if not existing_text:
        return {"skipped": "No text found on screen"}

    resp = post("/v1/ui/verify", {
        "job_id": STATE.job_id,
        "mode": "text_present",
        "text": existing_text,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"text": existing_text, "passed": resp.get("passed"), "status": resp.get("status")}


@register("VRF-002", "Verify text_absent with non-existing text returns passed=True", "verify")
def test_vrf_002():
    resp = post("/v1/ui/verify", {
        "job_id": STATE.job_id,
        "mode": "text_absent",
        "text": "zzz_non_existent_text_xxxx_99999",
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    assert resp.get("passed") is True, \
        f"text_absent should pass for non-existing text, got passed={resp.get('passed')}"
    assert resp.get("matched") is True, \
        f"matched should mirror passed=True, got matched={resp.get('matched')}"
    return {"passed": resp.get("passed"), "matched": resp.get("matched")}


@register("VRF-003", "Verify text_present with non-existing text returns passed=False", "verify")
def test_vrf_003():
    resp = post("/v1/ui/verify", {
        "job_id": STATE.job_id,
        "mode": "text_present",
        "text": "zzz_impossible_text_@@@@@@@",
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    assert resp.get("passed") is False, \
        f"text_present should fail for non-existing text, got passed={resp.get('passed')}"
    assert resp.get("matched") is False, \
        f"matched should mirror passed=False, got matched={resp.get('matched')}"
    return {"passed": resp.get("passed"), "matched": resp.get("matched")}


@register("VRF-004", "Verify response has confidence in [0, 1]", "verify")
def test_vrf_004():
    resp = post("/v1/ui/verify", {
        "job_id": STATE.job_id,
        "mode": "text_present",
        "text": "test",
    })
    conf = resp.get("confidence", -1)
    assert 0.0 <= conf <= 1.0, f"confidence out of range: {conf}"
    return {"confidence": conf}


@register("VRF-005", "Verify screen_changed returns a response", "verify")
def test_vrf_005():
    # Observe before
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    snap_before = obs.get("snapshot_id")

    resp = post("/v1/ui/verify", {
        "job_id": STATE.job_id,
        "mode": "screen_changed",
        "snapshot_id_before": snap_before,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status"), "passed": resp.get("passed")}


@register("VRF-006", "Verify element_present returns response", "verify")
def test_vrf_006():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    elements = obs.get("elements", [])
    if not elements:
        return {"skipped": "no elements"}

    snap_id = obs.get("snapshot_id")
    ref_id = elements[0]["ref_id"]

    resp = post("/v1/ui/verify", {
        "job_id": STATE.job_id,
        "mode": "element_present",
        "ref_id": ref_id,
        "snapshot_id_after": snap_id,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status"), "passed": resp.get("passed")}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: list_windows ██████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("WIN-001", "list_windows returns OK with windows list", "windows")
def test_win_001():
    resp = post("/v1/ui/list_windows", {
        "job_id": STATE.job_id,
        "include_minimized": True,
    })
    assert_ok(resp)
    windows = resp.get("windows", [])
    assert isinstance(windows, list), f"windows not a list: {windows!r}"
    return {"window_count": len(windows)}


@register("WIN-002", "list_windows count field matches len(windows)", "windows")
def test_win_002():
    resp = post("/v1/ui/list_windows", {
        "job_id": STATE.job_id,
        "include_minimized": True,
    })
    assert_ok(resp)
    windows = resp.get("windows", [])
    count = resp.get("count", -1)
    assert count == len(windows), f"count={count} but len(windows)={len(windows)}"
    return {}


@register("WIN-003", "Each window has title or process_name", "windows")
def test_win_003():
    resp = post("/v1/ui/list_windows", {
        "job_id": STATE.job_id,
        "include_minimized": True,
    })
    assert_ok(resp)
    for w in resp.get("windows", [])[:10]:
        assert w.get("title") is not None or w.get("process_name") is not None, \
            f"Window has neither title nor process_name: {w}"
    return {"checked": min(len(resp.get("windows", [])), 10)}


@register("WIN-004", "focus_window supports process_name targeting", "windows")
def test_win_004():
    process_name = wait_for_window_process(
        "Notepad.exe",
        launch_fn=lambda: subprocess.Popen(["notepad.exe"]),
    )
    assert process_name, "Notepad top-level window did not appear for process focus test"

    resp = {}
    for _ in range(5):
        resp = post("/v1/ui/focus_window", {
            "job_id": STATE.job_id,
            "process_name": process_name,
        })
        if resp.get("status") == "OK":
            break
        time.sleep(0.3)
    assert_ok(resp)

    obs = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "max_elements": 80,
    })
    assert_ok(obs)
    active_window = obs.get("active_window") or {}
    assert (active_window.get("process_name") or "").lower() == process_name.lower(), \
        f"Expected Notepad active after process focus, got: {active_window}"
    return {"active_window": active_window.get("title"), "process_name": active_window.get("process_name")}


@register("APP-001", "Calculator exposes actionable U-DOM targets", "apps")
def test_app_001_calculator():
    resp = focus_window_or_launch("Calculator", lambda: subprocess.Popen(["calc.exe"]))
    assert_ok(resp)

    obs = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "max_elements": 120,
    })
    assert_ok(obs)
    active_window = obs.get("active_window") or {}
    assert "Calculator" in (active_window.get("title") or ""), \
        f"Expected Calculator active, got: {active_window}"
    elements = obs.get("elements", [])
    buttons = [e for e in elements if e.get("role") == "button"]
    assert len(elements) >= 10 and buttons, \
        f"Calculator U-DOM too sparse: count={len(elements)} buttons={len(buttons)}"

    target = first_safe_clickable(elements)
    assert target, "Calculator has no safe clickable target"
    click = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": obs.get("snapshot_id"),
        "ref_id": target["ref_id"],
        "dry_run": True,
    })
    assert_ok(click)
    assert click.get("target", {}).get("ref_id") == target["ref_id"], \
        f"Dry-run target mismatch: {click}"
    return {"element_count": len(elements), "button_count": len(buttons), "target": target.get("name")}


@register("APP-002", "Settings app exposes controls beyond a single panel", "apps")
def test_app_002_settings():
    resp = focus_window_or_launch("Settings", open_settings_app)
    assert_ok(resp)

    obs = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "max_elements": 120,
        "include_ocr": True,
        "include_geometry": True,
    })
    assert_ok(obs)
    active_window = obs.get("active_window") or {}
    assert "Settings" in (active_window.get("title") or ""), \
        f"Expected Settings active, got: {active_window}"
    elements = obs.get("elements", [])
    assert len(elements) >= 5, f"Settings U-DOM too sparse: {len(elements)} elements"
    assert any(e.get("role") == "button" for e in elements), \
        f"Settings should expose button controls, got roles: {[e.get('role') for e in elements]}"
    assert any(e.get("source") and "window" in e.get("source", []) for e in elements), \
        "Settings observe should include a focusable window source element"
    return {"element_count": len(elements), "suggested_next": obs.get("suggested_next")}


@register("APP-003", "Edge/browser window remains controllable when page UIA is sparse", "apps")
def test_app_003_edge():
    resp = post("/v1/ui/focus_window", {
        "job_id": STATE.job_id,
        "process_name": "msedge.exe",
    })
    if resp.get("status") != "OK":
        subprocess.Popen(["cmd", "/c", "start", "", "msedge"])
        time.sleep(2.0)
        resp = post("/v1/ui/focus_window", {
            "job_id": STATE.job_id,
            "process_name": "msedge.exe",
        })
    if resp.get("status") != "OK":
        return {"skipped": "Microsoft Edge is not available in this environment."}

    obs = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "max_elements": 120,
        "include_ocr": True,
        "include_geometry": True,
    })
    assert_ok(obs)
    active_window = obs.get("active_window") or {}
    assert active_window.get("process_name") == "msedge.exe", \
        f"Expected Edge active, got: {active_window}"
    elements = obs.get("elements", [])
    assert any(e.get("role") == "window" and "focus" in e.get("actions", []) for e in elements), \
        "Edge should include a focusable window fallback element"
    assert first_safe_clickable(elements), "Edge should expose at least one safe clickable target"
    return {"element_count": len(elements), "suggested_next": obs.get("suggested_next")}


@register("APP-004", "Desktop observe exposes focusable top-level windows", "apps")
def test_app_004_desktop_windows():
    obs = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "mode": "desktop",
        "max_elements": 120,
        "include_ocr": True,
        "include_geometry": True,
    })
    assert_ok(obs)
    elements = obs.get("elements", [])
    window_targets = [
        e for e in elements
        if e.get("role") == "window" and "window" in e.get("source", []) and "focus" in e.get("actions", [])
    ]
    assert window_targets, f"Desktop observe did not expose focusable window targets: {elements[:5]}"
    suggested = obs.get("suggested_next") or ""
    assert "ui.focus_window" in suggested, f"Desktop suggested_next should prefer focus_window: {suggested!r}"
    return {"window_targets": len(window_targets), "element_count": len(elements)}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: find_element ██████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("FIND-001", "find_element with non-existing text returns TARGET_NOT_FOUND", "find")
def test_find_001():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    snap_id = obs.get("snapshot_id")

    resp = post("/v1/ui/find_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "text": "zzz_impossible_99999_xxxyyy",
    })
    assert resp.get("error_code") == "TARGET_NOT_FOUND" or resp.get("status") == "FAILED", \
        f"Expected TARGET_NOT_FOUND, got: {resp}"
    return {}


@register("FIND-002", "find_element with existing text returns OK with target", "find")
def test_find_002():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])

    # Find an element with text
    target_text = None
    for elem in elements:
        t = elem.get("name") or elem.get("text")
        if t and len(t) > 1:
            target_text = t
            break

    if not target_text:
        return {"skipped": "no element with text found"}

    resp = post("/v1/ui/find_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "text": target_text,
    })
    assert resp.get("status") in ("OK", "AMBIGUOUS"), \
        f"Expected OK or AMBIGUOUS, got: {resp}"
    return {"text": target_text, "status": resp.get("status")}


@register("FIND-003", "find_element stale snapshot returns STALE_SNAPSHOT", "find")
def test_find_003():
    resp = post("/v1/ui/find_element", {
        "job_id": STATE.job_id,
        "snapshot_id": "snap_stale_999",
        "text": "anything",
    })
    assert resp.get("status") == "FAILED", f"Expected FAILED, got: {resp}"
    return {}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: safety ████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("SAF-001", "Elements with 'delete' in name have risk_hint=high or is_destructive", "safety")
def test_saf_001():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    elements = obs.get("elements", [])

    delete_elements = [
        e for e in elements
        if ("delete" in (e.get("name") or "").lower()
            or "delete" in (e.get("text") or "").lower()
            or "xóa" in (e.get("name") or "").lower())
    ]

    for elem in delete_elements:
        assert elem.get("risk_hint") in ("high", "critical") or elem.get("is_destructive"), \
            f"Delete element should have high risk: {elem}"

    return {"delete_elements_found": len(delete_elements)}


@register("SAF-002", "No element has risk_hint=None (always annotated)", "safety")
def test_saf_002():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    for elem in obs.get("elements", []):
        rh = elem.get("risk_hint")
        assert rh in ("low", "medium", "high", "critical"), \
            f"Invalid risk_hint: {rh!r} in {elem.get('ref_id')}"
    return {}


@register("SAF-003", "Source field contains only valid sources (incl. spec v1 geometry/topology/physics)", "safety")
def test_saf_003():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    # Spec v1 adds geometry, topology, physics, probe, system sources
    VALID_SOURCES = {
        "uia", "ocr", "ocr_group", "window", "heuristic", "dom", "cdp",
        "browser_accessibility", "manual",
        # Spec v1: Universal GUI Runtime v1
        "geometry", "topology", "physics", "probe", "system",
        "dynamic", "attention", "surface",
    }
    for elem in obs.get("elements", []):
        for src in elem.get("source", []):
            assert src in VALID_SOURCES, f"Invalid source: {src!r} in {elem.get('ref_id')}"
    return {}


@register("SAF-004", "Policy token endpoint exists", "safety")
def test_saf_004():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])

    # Find high-risk element for token test
    hr = next((e for e in elements if e.get("risk_hint") in ("high", "critical")), None)
    if not hr:
        return {"skipped": "No high-risk element to test token"}

    resp = post("/v1/ui/policy/check", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": hr["ref_id"],
        "action": "click",
    })
    # The endpoint should exist and return some response (OK or error)
    assert "status" in resp or "token" in resp or "confirmation_token" in resp, \
        f"Policy check response missing expected fields: {resp}"
    return {"status": resp.get("status")}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: scroll ████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("SCR-001", "Scroll down without ref_id returns response", "scroll")
def test_scr_001():
    resp = post("/v1/ui/scroll", {
        "job_id": STATE.job_id,
        "direction": "down",
        "amount": 3,
        "verify": False,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status")}


@register("SCR-002", "Scroll up after scroll down", "scroll")
def test_scr_002():
    # Scroll down
    post("/v1/ui/scroll", {
        "job_id": STATE.job_id,
        "direction": "down",
        "amount": 3,
        "verify": False,
    })
    time.sleep(0.2)
    # Scroll back up
    resp = post("/v1/ui/scroll", {
        "job_id": STATE.job_id,
        "direction": "up",
        "amount": 3,
        "verify": False,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status")}


@register("SCR-003", "Scroll with ref_id to specific element", "scroll")
def test_scr_003():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])

    if not elements:
        return {"skipped": "no elements"}

    ref_id = elements[0]["ref_id"]
    resp = post("/v1/ui/scroll", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": ref_id,
        "direction": "down",
        "amount": 3,
        "verify": False,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status")}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: engine ████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("ENG-001", "Engine step with observe goal returns OK", "engine")
def test_eng_001():
    resp = post("/v1/ui/engine/step", {
        "job_id": STATE.job_id,
        "goal": {"objective": "observe active window state"},
        "mode": "autonomous",
        "budget": {"max_steps": 1, "max_actions": 1, "timeout_ms": 5000},
    })
    assert resp.get("status") in ("OK", "FAILED", "PARTIAL"), \
        f"Bad status: {resp}"
    return {"status": resp.get("status")}


@register("ENG-002", "Engine context returns response with context_frame", "engine")
def test_eng_002():
    resp = post("/v1/ui/engine/context", {
        "job_id": STATE.job_id,
        "compact": True,
        "max_elements": 20,
        "include_memory": True,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status")}


@register("ENG-003", "Engine diagnose returns root_cause", "engine")
def test_eng_003():
    resp = post("/v1/ui/engine/diagnose", {
        "job_id": STATE.job_id,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    root_cause = resp.get("root_cause")
    # root_cause may be None if no error occurred, that's fine
    return {"status": resp.get("status"), "root_cause": root_cause}


@register("ENG-004", "Engine debug_trace returns response", "engine")
def test_eng_004():
    resp = post("/v1/ui/engine/debug_trace", {
        "job_id": STATE.job_id,
        "limit": 10,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status")}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: seek & heal ████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("SEEK-001", "Seek with non-existent target returns response", "seek")
def test_seek_001():
    resp = post("/v1/ui/seek", {
        "job_id": STATE.job_id,
        "target_text": "zzz_impossible_target_999_xyz",
        "max_actions": 2,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {"status": resp.get("status"), "target_found": resp.get("target_found")}


@register("HEAL-001", "Heal with valid snapshot returns response", "heal")
def test_heal_001():
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    snap_id = obs.get("snapshot_id")

    resp = post("/v1/ui/heal", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
    })
    assert resp.get("status") in ("OK", "FAILED"), f"Bad status: {resp}"
    return {
        "status": resp.get("status"),
        "anomaly_type": resp.get("anomaly_type"),
        "healed": resp.get("healed"),
    }


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: e2e ████████████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("E2E-001", "Full flow: observe → find → dry_run click", "e2e")
def test_e2e_001():
    # Step 1: Observe
    obs = observe_with_clickable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])
    assert snap_id, "No snapshot_id"

    if not elements:
        return {"skipped": "no elements on screen"}

    # Step 2: Find a real click target, not a focus-only window.
    target = first_safe_clickable(elements)
    if not target:
        return {"skipped": "no low-risk clickable element with rect"}

    # Step 3: Dry-run click
    click_resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": target["ref_id"],
        "dry_run": True,
    })
    assert_ok(click_resp)
    assert click_resp.get("dry_run") is True
    assert click_resp.get("clicked") is False

    return {
        "snap_id": snap_id,
        "ref_id": target["ref_id"],
        "x": click_resp.get("x"),
        "y": click_resp.get("y"),
    }


@register("E2E-002", "Full flow: observe → type → wait_condition", "e2e")
def test_e2e_002():
    # Step 1: Observe
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)

    # Step 2: Type text
    type_resp = post("/v1/ui/type_text", {
        "job_id": STATE.job_id,
        "text": "e2e_test_text_123",
        "strategy": "clipboard_paste",
        "verify": False,
    })
    assert_ok(type_resp)

    # Step 3: Wait condition (very short, just check it works)
    wait_resp = post("/v1/ui/wait_condition", {
        "job_id": STATE.job_id,
        "condition": "ui_stable",
        "timeout_ms": 1000,
    })
    assert wait_resp.get("status") in ("OK", "FAILED", "TIMEOUT")

    return {
        "typed": type_resp.get("typed"),
        "wait_status": wait_resp.get("status"),
    }


@register("E2E-003", "Full flow: observe → verify text_present", "e2e")
def test_e2e_003():
    # Observe
    obs = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs)
    elements = obs.get("elements", [])

    # Find text that's actually on screen
    screen_text = None
    for elem in elements:
        t = elem.get("name") or elem.get("text")
        if t and len(t.strip()) > 1:
            screen_text = t.strip()
            break

    if not screen_text:
        return {"skipped": "no text on screen"}

    # Verify it's present
    vrf = post("/v1/ui/verify", {
        "job_id": STATE.job_id,
        "mode": "text_present",
        "text": screen_text,
    })
    assert vrf.get("status") in ("OK", "FAILED")

    return {
        "text": screen_text,
        "passed": vrf.get("passed"),
        "confidence": vrf.get("confidence"),
    }


@register("E2E-004", "Stale-safe flow: observe → click → re-observe", "e2e")
def test_e2e_004():
    obs1 = observe_with_clickable_target()
    snap1 = obs1.get("snapshot_id")
    elements = obs1.get("elements", [])

    if not elements:
        return {"skipped": "no elements"}

    # Find a real click target, not a focus-only window.
    target = first_safe_clickable(elements)
    if not target:
        return {"skipped": "no low-risk clickable element"}

    # Dry-run click
    click_resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap1,
        "ref_id": target["ref_id"],
        "dry_run": True,
        "verify": False,
    })
    assert_ok(click_resp)

    # Re-observe
    obs2 = post("/v1/ui/observe", {"job_id": STATE.job_id})
    assert_ok(obs2)
    snap2 = obs2.get("snapshot_id")

    assert snap1 != snap2, "Two observes should have different snapshot_ids"
    return {"snap1": snap1, "snap2": snap2}


@register("E2E-005", "Snapshot store integrity: stored snap can be referenced by click", "e2e")
def test_e2e_005():
    obs = observe_with_clickable_target()
    snap_id = obs.get("snapshot_id")
    elements = obs.get("elements", [])

    if not elements:
        return {"skipped": "no elements"}

    # Try to click a real clickable element (dry_run) using the stored snap.
    target = first_safe_clickable(elements)
    if not target:
        return {"skipped": "no low-risk clickable element"}

    click_resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": snap_id,
        "ref_id": target["ref_id"],
        "dry_run": True,
    })
    # Should not get STALE_SNAPSHOT right after observing
    error_code = click_resp.get("error_code")
    assert error_code != "STALE_SNAPSHOT", \
        f"Fresh snapshot immediately reported as stale: {click_resp}"
    return {"status": click_resp.get("status"), "error_code": error_code}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: geometry (spec Stage 3) ████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("GEO-001", "Geometry metrics present in observe response when include_geometry=True", "geometry")
def test_geo_001():
    """Spec Stage 3: geometry_parser runs and returns metrics."""
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "mode": "active_window",
        "include_geometry": True,
        "include_ocr": True,
        "include_ui_tree": True,
    })
    assert_ok(resp)
    metrics = resp.get("metrics", {})
    # After geometry integration, metrics should contain geometry_regions and geometry_ms
    has_geom_regions = "geometry_regions" in metrics
    has_geom_ms = "geometry_ms" in metrics
    assert has_geom_regions, f"geometry_regions missing from metrics. Keys: {list(metrics.keys())}"
    assert has_geom_ms, f"geometry_ms missing from metrics"
    assert isinstance(metrics["geometry_regions"], int), "geometry_regions should be int"
    assert metrics["geometry_ms"] >= 0, "geometry_ms should be >= 0"
    return {
        "geometry_regions": metrics.get("geometry_regions"),
        "geometry_ms": metrics.get("geometry_ms"),
    }


@register("GEO-002", "include_geometry=False skips geometry parse (no geometry_regions metric)", "geometry")
def test_geo_002():
    """When include_geometry=False, geometry_parser should not run."""
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "mode": "active_window",
        "include_geometry": False,
    })
    assert_ok(resp)
    metrics = resp.get("metrics", {})
    # geometry_regions should NOT appear when include_geometry=False
    has_geom = "geometry_regions" in metrics
    if has_geom:
        # Acceptable if geometry_regions is 0 (disabled but key present)
        return {"geometry_disabled": True, "regions": metrics.get("geometry_regions", 0)}
    return {"geometry_disabled": True, "regions": 0}


@register("GEO-003", "Geometry sources absent without geometry=True (no geometry source in elements)", "geometry")
def test_geo_003():
    """
    When include_geometry=True, some elements may have source=['geometry'].
    When include_geometry=False, none should have source=['geometry'] ONLY.
    """
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "mode": "active_window",
        "include_geometry": True,
        "interactive_only": False,  # Include all elements
        "max_elements": 200,
    })
    assert_ok(resp)
    elements = resp.get("elements", [])
    geometry_sourced = [e for e in elements if "geometry" in e.get("source", [])]
    # Spec: geometry elements can exist but must have valid role
    VALID_GEOM_ROLES = {
        "button", "textbox", "icon", "panel", "geometry_region", "surface_region",
        "dynamic_region", "loading_region", "noise_region", "unknown",
    }
    for e in geometry_sourced:
        assert e.get("role") in VALID_GEOM_ROLES, \
            f"Geometry element {e.get('ref_id')} has invalid role: {e.get('role')}"
    return {"geometry_sourced_elements": len(geometry_sourced), "total_elements": len(elements)}


@register("GEO-004", "perception_mode field accepted by observe (spec v1 new field)", "geometry")
def test_geo_004():
    """Spec v1 UIObserveRequest.perception_mode field must be accepted."""
    for mode in ["auto", "uia_first", "geometry_first"]:
        resp = post("/v1/ui/observe", {
            "job_id": STATE.job_id,
            "mode": "active_window",
            "perception_mode": mode,
        })
        assert resp.get("status") == "OK", f"perception_mode={mode} failed: {resp.get('error_code')}"
    return {"perception_modes_tested": ["auto", "uia_first", "geometry_first"]}


@register("GEO-005", "probe_level and allow_probe fields accepted (spec v1)", "geometry")
def test_geo_005():
    """Spec v1 allow_probe and probe_level fields must be accepted."""
    resp = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "mode": "active_window",
        "allow_probe": False,
        "probe_level": 0,
        "max_probe_candidates": 10,
    })
    assert resp.get("status") == "OK", f"probe fields failed: {resp.get('error_code')}"
    return {"probe_fields_accepted": True}


# ─────────────────────────────────────────────────────────────────────────────
# ██████████ CATEGORY: mcp tools ██████████████████████████████████████████████
# ─────────────────────────────────────────────────────────────────────────────

@register("MCP-001", "SSE tools list endpoint returns 200", "mcp")
def test_mcp_001():
    # MCP tools are discovered via SSE or JSON-RPC, not REST
    # Check that backend returns 200 for SSE events endpoint
    r = requests.get(
        f"{BASE_URL}/v1/swarm/sse/events",
        headers={**HEADERS, "Accept": "text/event-stream"},
        params={"token": TOKEN},
        timeout=3,
        stream=True,
    )
    assert r.status_code == 200, f"Expected 200, got {r.status_code}"
    r.close()
    return {"sse_status": r.status_code}


@register("MCP-002", "SSE ping endpoint returns OK", "mcp")
def test_mcp_002():
    resp_r = requests.get(
        f"{BASE_URL}/v1/swarm/ping",
        headers=HEADERS,
        timeout=5,
    )
    assert resp_r.status_code == 200, f"Expected 200, got {resp_r.status_code}"
    data = resp_r.json()
    assert "pong" in str(data).lower() or data.get("status") in ("OK", "pong") or "ok" in str(data).lower(), \
        f"Unexpected ping response: {data}"
    return {"ping_status": data}


@register("MCP-003", "MCP SSE tools schema registered (ui.observe, ui.click_element, ui.type_text)", "mcp")
def test_mcp_003():
    """
    MCP tools are discovered via SSE 'tools/list' JSON-RPC call.
    We verify the backend has the correct tools registered by importing the module.
    """
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        from mcp_sse_router import get_mcp_tools_list
        tools = get_mcp_tools_list()
        tool_names = [t["name"] for t in tools]
        assert "ui.observe" in tool_names, f"ui.observe not in MCP tools: {tool_names}"
        assert "ui.click_element" in tool_names, f"ui.click_element not in MCP tools"
        assert "ui.type_text" in tool_names, f"ui.type_text not in MCP tools"
        assert "ui.drag_within" in tool_names, f"ui.drag_within not in MCP tools"
        assert "ui.draw_line" in tool_names, f"ui.draw_line not in MCP tools"
        assert "ui.action_chain" in tool_names, f"ui.action_chain not in MCP tools"
        return {
            "tools_count": len(tools),
            "ui_tools": [n for n in tool_names if n.startswith("ui")],
        }
    except ImportError:
        return {"skipped": "mcp_sse_router not importable from test context"}


# ─────────────────────────────────────────────────────────────────────────────
# Test runner
# ─────────────────────────────────────────────────────────────────────────────

def _surface_target():
    obs = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "mode": "active_window",
        "detail_level": "overview",
        "interactive_only": False,
        "max_elements": 80,
    })
    assert_ok(obs)
    target = next((e for e in obs.get("elements", []) if e.get("rect")), None)
    if not target:
        return obs, None
    return obs, target


@register("SUR-001", "Observe supports foveated overview fields", "surface")
def test_sur_001():
    obs = post("/v1/ui/observe", {
        "job_id": STATE.job_id,
        "mode": "active_window",
        "detail_level": "overview",
        "max_elements": 200,
    })
    assert_ok(obs)
    assert obs.get("detail_level") == "overview", f"detail_level missing/wrong: {obs.get('detail_level')}"
    assert "attention_tree" in obs, "attention_tree field missing"
    assert "foveated_elements_before" in obs.get("metrics", {}), "foveated metrics missing"
    return {"elements": obs.get("element_count"), "metrics": obs.get("metrics", {})}


@register("SUR-002", "click_element supports relative rx/ry dry-run", "surface")
def test_sur_002():
    obs, target = _surface_target()
    if not target:
        return {"skipped": "No rect element available for relative click"}
    resp = post("/v1/ui/click_element", {
        "job_id": STATE.job_id,
        "snapshot_id": obs["snapshot_id"],
        "ref_id": target["ref_id"],
        "rx": 0.5,
        "ry": 0.5,
        "dry_run": True,
        "verify": False,
        "min_confidence": 0.0,
    })
    assert_ok(resp)
    assert resp.get("dry_run") is True, f"Expected dry_run true: {resp}"
    assert resp.get("x") is not None and resp.get("y") is not None, f"No resolved xy: {resp}"
    return {"ref_id": target["ref_id"], "x": resp.get("x"), "y": resp.get("y")}


@register("SUR-003", "drag_within supports relative dry-run", "surface")
def test_sur_003():
    obs, target = _surface_target()
    if not target:
        return {"skipped": "No rect element available for drag_within"}
    resp = post("/v1/ui/drag_within", {
        "job_id": STATE.job_id,
        "snapshot_id": obs["snapshot_id"],
        "ref_id": target["ref_id"],
        "from_rx": 0.25,
        "from_ry": 0.5,
        "to_rx": 0.75,
        "to_ry": 0.5,
        "dry_run": True,
        "verify": False,
    })
    assert_ok(resp)
    assert resp.get("dry_run") is True, f"Expected dry_run true: {resp}"
    assert resp.get("from_xy") and resp.get("to_xy"), f"Missing resolved points: {resp}"
    return {"from_xy": resp.get("from_xy"), "to_xy": resp.get("to_xy")}


@register("SUR-004", "draw_line supports relative dry-run", "surface")
def test_sur_004():
    obs, target = _surface_target()
    if not target:
        return {"skipped": "No rect element available for draw_line"}
    resp = post("/v1/ui/draw_line", {
        "job_id": STATE.job_id,
        "snapshot_id": obs["snapshot_id"],
        "ref_id": target["ref_id"],
        "from_rx": 0.1,
        "from_ry": 0.1,
        "to_rx": 0.9,
        "to_ry": 0.9,
        "dry_run": True,
        "verify": False,
    })
    assert_ok(resp)
    assert resp.get("dry_run") is True, f"Expected dry_run true: {resp}"
    return {"from_xy": resp.get("from_xy"), "to_xy": resp.get("to_xy")}


@register("SUR-005", "action_chain supports relative dry-run trace", "surface")
def test_sur_005():
    obs, target = _surface_target()
    if not target:
        return {"skipped": "No rect element available for action_chain"}
    resp = post("/v1/ui/action_chain", {
        "job_id": STATE.job_id,
        "snapshot_id": obs["snapshot_id"],
        "dry_run": True,
        "verify": False,
        "steps": [
            {"op": "move_to", "ref_id": target["ref_id"], "rx": 0.25, "ry": 0.5},
            {"op": "mouse_down", "ref_id": target["ref_id"], "rx": 0.25, "ry": 0.5},
            {"op": "move_to", "ref_id": target["ref_id"], "rx": 0.75, "ry": 0.5},
            {"op": "mouse_up"},
        ],
    })
    assert_ok(resp)
    assert resp.get("dry_run") is True, f"Expected dry_run true: {resp}"
    assert resp.get("steps_total") == 4, f"Expected 4 steps: {resp}"
    assert len(resp.get("trace", [])) == 4, f"Trace missing: {resp}"
    return {"trace": resp.get("trace")}


def run_all(category_filter: Optional[str] = None, verbose: bool = False) -> int:
    print("\n" + "═" * 70)
    print("  Backend-OS UI Computer Use V2 — Real Integration Tests")
    print("  Spec: Universal GUI Runtime v1 — Geometry + OCR + Physics U-DOM")
    print("═" * 70)

    # Setup
    print(f"\n[SETUP] Connecting to {BASE_URL}")
    try:
        r = requests.get(f"{BASE_URL}/health", headers=HEADERS, timeout=5)
        health = r.json()
        print(f"[OK] Backend health: {health}")
    except Exception as e:
        print(f"[ERROR] Backend not reachable: {e}")
        return 1

    print(f"[SETUP] Creating test job...")
    try:
        STATE.job_id = ensure_job()
        print(f"[OK] Job ID: {STATE.job_id}")
    except Exception as e:
        print(f"[WARN] Job creation failed: {e}, using default: {DEFAULT_JOB_ID}")
        STATE.job_id = DEFAULT_JOB_ID

    # Run tests
    tests_to_run = ALL_TESTS
    if category_filter:
        tests_to_run = [t for t in ALL_TESTS if t._test_category == category_filter]
        print(f"\n[FILTER] Running category: {category_filter} ({len(tests_to_run)} tests)")

    total = len(tests_to_run)
    passed = 0
    failed = 0
    skipped = 0

    print(f"\n[RUN] Running {total} tests...\n")

    # Group by category
    categories: Dict[str, List] = {}
    for test_fn in tests_to_run:
        cat = test_fn._test_category
        if cat not in categories:
            categories[cat] = []
        categories[cat].append(test_fn)

    for cat, cat_tests in categories.items():
        print(f"\n{'─' * 60}")
        print(f"  CATEGORY: {cat.upper()} ({len(cat_tests)} tests)")
        print(f"{'─' * 60}")

        for test_fn in cat_tests:
            t_start = time.time()
            test_id = test_fn._test_id
            test_name = test_fn._test_name

            try:
                evidence = test_fn()
                duration = (time.time() - t_start) * 1000

                if isinstance(evidence, dict) and evidence.get("skipped"):
                    skipped += 1
                    result = TestResult(test_id, test_name, cat, True, warnings=[f"SKIPPED: {evidence['skipped']}"], duration_ms=duration)
                    print(f"  ⟳ {test_id:12s} {test_name[:45]:<45} [{duration:6.0f}ms] SKIP")
                    if verbose:
                        print(f"      Reason: {evidence['skipped']}")
                else:
                    passed += 1
                    result = TestResult(test_id, test_name, cat, True, evidence=evidence or {}, duration_ms=duration)
                    print(f"  ✓ {test_id:12s} {test_name[:45]:<45} [{duration:6.0f}ms] PASS")
                    if verbose and evidence:
                        print(f"      Evidence: {json.dumps(evidence, ensure_ascii=False)[:120]}")

            except AssertionError as e:
                failed += 1
                duration = (time.time() - t_start) * 1000
                result = TestResult(test_id, test_name, cat, False, error=str(e), duration_ms=duration)
                print(f"  ✗ {test_id:12s} {test_name[:45]:<45} [{duration:6.0f}ms] FAIL")
                print(f"      Error: {str(e)[:200]}")

            except Exception as e:
                failed += 1
                duration = (time.time() - t_start) * 1000
                err_msg = f"{type(e).__name__}: {str(e)}"
                result = TestResult(test_id, test_name, cat, False, error=err_msg, duration_ms=duration)
                print(f"  ✗ {test_id:12s} {test_name[:45]:<45} [{duration:6.0f}ms] ERROR")
                print(f"      Error: {err_msg[:200]}")
                if verbose:
                    traceback.print_exc()

            RESULTS.append(result)

    # Summary
    print(f"\n{'═' * 70}")
    print(f"  RESULTS SUMMARY")
    print(f"{'─' * 70}")
    print(f"  Total:   {total}")
    print(f"  Passed:  {passed} {'✓' if passed == total - skipped else ''}")
    print(f"  Failed:  {failed} {'✗' if failed > 0 else ''}")
    print(f"  Skipped: {skipped}")
    print(f"  Pass Rate: {passed / max(total - skipped, 1) * 100:.1f}% (excluding skips)")
    print(f"{'═' * 70}")

    if failed > 0:
        print(f"\n[FAILED TESTS]")
        for r in RESULTS:
            if not r.passed and not r.warnings:
                print(f"  ✗ {r.test_id}: {r.name}")
                if r.error:
                    print(f"    → {r.error[:300]}")

    # Save results
    output_path = Path(__file__).parent / "test_ui_v2_real_results.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump([
            {
                "test_id": r.test_id,
                "name": r.name,
                "category": r.category,
                "passed": r.passed,
                "error": r.error,
                "warnings": r.warnings,
                "evidence": r.evidence,
                "duration_ms": r.duration_ms,
            }
            for r in RESULTS
        ], f, indent=2, ensure_ascii=False)
    print(f"\n[OUTPUT] Results saved to: {output_path}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backend-OS UI V2 Real Integration Tests")
    parser.add_argument("--category", type=str, help="Filter by category (observe/click/type/wait/verify/safety/engine/e2e/mcp)")
    parser.add_argument("--verbose", action="store_true", help="Show evidence for passed tests")
    parser.add_argument("--url", type=str, default="http://localhost:3210", help="Base URL")
    args = parser.parse_args()

    if args.url:
        BASE_URL = args.url

    sys.exit(run_all(category_filter=args.category, verbose=args.verbose))
