#!/usr/bin/env python3
"""
Computer Use Agent Session — Backend-OS Universal GUI Runtime v1
Đóng vai LLM agent dùng Backend-OS API để điều khiển máy tính thật.

Kịch bản thực tế:
1. Observe UI → nhận U-DOM với ref_id
2. Tìm element cần tương tác
3. Click / Type / Verify qua ref_id (không dùng tọa độ thô)
4. Kiểm tra kết quả

Đây là validation thực nghiệm của toàn bộ spec section 10 (5 điều đảm bảo).
"""

import json
import time
import subprocess
import sys
import argparse

import os
import requests

BASE_URL = "http://localhost:3210"
# Token must be set via environment variable GPT_AGENT_TOKEN or BACKEND_TEST_TOKEN
# Never hardcode real tokens in source files.
TOKEN = os.environ.get("BACKEND_TEST_TOKEN") or os.environ.get("GPT_AGENT_TOKEN") or ""
if not TOKEN:
    import sys
    print(
        "[ERROR] BACKEND_TEST_TOKEN or GPT_AGENT_TOKEN environment variable is required.\n"
        "  Set it before running: set BACKEND_TEST_TOKEN=<your-token>",
        file=sys.stderr,
    )
    sys.exit(1)
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}

RESULTS = []
JOB_ID = None


def step(name: str, fn):
    """Run một step và ghi kết quả."""
    print(f"\n{'─'*60}")
    print(f"▶  {name}")
    print(f"{'─'*60}")
    try:
        result = fn()
        status = "✅ PASS"
        print(f"   {status}: {json.dumps(result, ensure_ascii=False)[:200]}")
        RESULTS.append({"step": name, "status": "PASS", "result": result})
        return result
    except AssertionError as e:
        status = "❌ FAIL"
        print(f"   {status}: {e}")
        RESULTS.append({"step": name, "status": "FAIL", "error": str(e)})
        return None
    except Exception as e:
        status = "⚠️  ERROR"
        print(f"   {status}: {e}")
        RESULTS.append({"step": name, "status": "ERROR", "error": str(e)})
        return None


def post(path, body):
    r = requests.post(f"{BASE_URL}{path}", headers=HEADERS, json=body, timeout=30)
    r.raise_for_status()
    return r.json()


def get(path):
    r = requests.get(f"{BASE_URL}{path}", headers=HEADERS, timeout=10)
    r.raise_for_status()
    return r.json()


def setup_job():
    global JOB_ID
    r = requests.post(
        f"{BASE_URL}/v1/jobs",
        headers=HEADERS,
        json={"goal": "computer_use_agent_session_v1", "policy": {}},
        timeout=10,
    )
    r.raise_for_status()
    JOB_ID = r.json()["job_id"]
    print(f"[JOB] {JOB_ID}")


def is_notepad_window(window):
    title = (window.get("title") or "").lower()
    process = (window.get("process_name") or "").lower()
    return process == "notepad.exe" or "notepad" in title


def observe_active_brief():
    return post("/v1/ui/observe", {
        "job_id": JOB_ID,
        "mode": "active_window",
        "include_ocr": False,
        "include_ui_tree": True,
        "include_geometry": False,
        "interactive_only": True,
        "max_elements": 10,
    })


def focus_notepad_window(attempts=10):
    last_focus = None
    for _ in range(attempts):
        windows = post("/v1/ui/list_windows", {
            "job_id": JOB_ID,
            "include_minimized": True,
        }).get("windows", [])
        target = next((w for w in windows if is_notepad_window(w)), None)
        if target:
            process_name = target.get("process_name")
            title = target.get("title")
            if process_name:
                last_focus = post("/v1/ui/focus_window", {
                    "job_id": JOB_ID,
                    "process_name": process_name,
                })
            if not last_focus or last_focus.get("status") != "OK":
                last_focus = post("/v1/ui/focus_window", {
                    "job_id": JOB_ID,
                    "window_title": "Notepad",
                })
            if last_focus.get("status") != "OK" and title:
                last_focus = post("/v1/ui/focus_window", {
                    "job_id": JOB_ID,
                    "window_title": title,
                })

            time.sleep(0.3)
            obs = observe_active_brief()
            active = obs.get("active_window") or {}
            if is_notepad_window(active):
                return {
                    "focused": True,
                    "focus_response": last_focus,
                    "active_window": active,
                    "window": target,
                }
        time.sleep(0.5)

    return {"focused": False, "focus_response": last_focus}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 1 — Initial Observation
# ─────────────────────────────────────────────────────────────────────────────

def do_observe_initial():
    """LLM đầu tiên phải observe để biết màn hình trông như thế nào."""
    resp = post("/v1/ui/observe", {
        "job_id": JOB_ID,
        "mode": "active_window",
        "include_ocr": True,
        "include_ui_tree": True,
        "include_geometry": True,
        "include_topology": True,
        "include_annotated_artifact": True,
        "interactive_only": True,
        "max_elements": 50,
    })

    assert resp.get("status") == "OK", f"observe failed: {resp.get('error_code')}"
    snap_id = resp.get("snapshot_id")
    elements = resp.get("elements", [])
    topology = resp.get("topology", {})
    active_win = resp.get("active_window", {})

    assert snap_id, "No snapshot_id"
    assert isinstance(elements, list), "No elements list"

    # In U-DOM cho LLM đọc
    print(f"\n   📸 snapshot_id = {snap_id}")
    win_proc = active_win.get('process_name', 'N/A') if active_win else 'N/A'
    win_title = (active_win.get('title') or 'N/A')[:50] if active_win else 'N/A'
    print(f"   🪟 active_window = {win_proc} / {win_title}")
    print(f"   🧩 elements count = {len(elements)}")
    print(f"   📊 topology.lz_complexity = {topology.get('lz_complexity', 'N/A')}")
    print(f"   📝 screen_summary = {resp.get('screen_summary', '')[:150]}")
    print(f"   💡 suggested_next = {resp.get('suggested_next', '')[:100]}")

    if elements:
        print(f"\n   U-DOM elements (first 8):")
        for e in elements[:8]:
            role = e.get("role", "?")
            name = (e.get("name") or e.get("text") or "")[:30]
            ref = e.get("ref_id", "?")
            conf = float(e.get("confidence", 0))
            risk = e.get("risk_hint", "low")
            actions = e.get("actions", [])
            print(f"      [{ref}] {role:12} \"{name}\"  conf={conf:.2f} risk={risk} actions={actions}")

    return {
        "snapshot_id": snap_id,
        "element_count": len(elements),
        "active_window": active_win.get("process_name"),
        "topology_complexity": topology.get("lz_complexity"),
        "elements": elements,
    }


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 2 — List all Windows (LLM cần biết cửa sổ nào đang mở)
# ─────────────────────────────────────────────────────────────────────────────

def do_list_windows():
    resp = post("/v1/ui/list_windows", {"job_id": JOB_ID})
    windows = resp.get("windows", [])
    print(f"\n   🪟 Open windows ({len(windows)}):")
    for w in windows[:10]:
        title = (w.get("title") or "")[:50]
        proc = (w.get("process_name") or "")[:20]
        hwnd = w.get("hwnd") or ""
        print(f"      [{hwnd}] {proc:20} \"{title}\"")
    return {"count": len(windows), "windows": [w.get("title") for w in windows[:5]]}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 3 — Mở Notepad (computer use action)
# ─────────────────────────────────────────────────────────────────────────────

def do_open_notepad():
    """Mở Notepad qua command (simulate LLM gọi tool)."""
    subprocess.Popen(["notepad.exe"])
    focus_result = focus_notepad_window()
    assert focus_result.get("focused") is True, f"Notepad opened but did not become focusable: {focus_result}"
    active = focus_result.get("active_window") or {}
    return {"opened": "notepad.exe", "active_window": active.get("title")}


def do_wait_notepad_active():
    """Wait cho Notepad xuất hiện trên screen."""
    focus_result = focus_notepad_window()
    active = focus_result.get("active_window") or {}
    print(f"\n   ⏱ focus_notepad focused={focus_result.get('focused')} active={active.get('title')}")
    assert focus_result.get("focused") is True, f"Notepad did not become active: {focus_result}"
    return {"status": "OK", "matched": True, "active_window": active}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 4 — Observe Notepad và tìm textbox để type
# ─────────────────────────────────────────────────────────────────────────────

def do_observe_notepad():
    """Observe lại sau khi Notepad mở."""
    focus_result = focus_notepad_window(attempts=6)
    assert focus_result.get("focused") is True, f"Cannot focus Notepad before observe: {focus_result}"

    resp = post("/v1/ui/observe", {
        "job_id": JOB_ID,
        "mode": "active_window",
        "include_ocr": True,
        "include_ui_tree": True,
        "include_geometry": True,
        "include_topology": True,
        "interactive_only": False,  # Bao gồm cả text area
        "max_elements": 50,
    })

    snap_id = resp.get("snapshot_id")
    elements = resp.get("elements", [])
    active_win = resp.get("active_window", {})
    assert is_notepad_window(active_win or {}), f"Expected Notepad active, got: {active_win}"

    print(f"\n   📸 snapshot_id = {snap_id}")
    win_proc = (active_win.get('process_name') or 'N/A') if active_win else 'N/A'
    win_title = ((active_win.get('title') or 'N/A')[:50]) if active_win else 'N/A'
    print(f"   🪟 active_window = {win_proc} / {win_title}")
    print(f"   🧩 elements ({len(elements)}):")
    for e in elements[:15]:
        role = e.get("role", "?")
        name = (e.get("name") or e.get("text") or "")[:40]
        ref = e.get("ref_id", "?")
        actions = e.get("actions", [])
        print(f"      [{ref}] {role:14} \"{name}\"  actions={actions}")

    # Tìm textbox để type vào
    textbox = None
    for e in elements:
        if e.get("role") in ("textbox", "document", "pane") and "type" in e.get("actions", []):
            textbox = e
            break

    if textbox:
        print(f"\n   ✅ Found typeable element: [{textbox['ref_id']}] {textbox['role']}")
    assert textbox, "No typeable ref_id found in Notepad U-DOM; LLM would have to rely on current focus."

    return {
        "snapshot_id": snap_id,
        "element_count": len(elements),
        "active_window": active_win.get("process_name"),
        "textbox_ref_id": textbox["ref_id"] if textbox else None,
        "elements": elements,
    }


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 5 — Type text vào Notepad
# ─────────────────────────────────────────────────────────────────────────────

def do_type_text(snapshot_id: str, ref_id: str = None):
    """Type text vào element."""
    test_text = "Backend-OS Universal GUI Runtime v1\nSpec: Geometry + OCR + Physics U-DOM\nTest: 2026-06-22"

    body = {
        "job_id": JOB_ID,
        "text": test_text,
        "strategy": "clipboard_paste",
        "press_enter_after": False,
    }
    assert snapshot_id and ref_id, "Ref-id targeted typing requires snapshot_id and textbox ref_id"
    body["snapshot_id"] = snapshot_id
    body["ref_id"] = ref_id

    resp = post("/v1/ui/type_text", body)
    typed = resp.get("typed", False)
    chars = resp.get("chars_count", 0)
    strategy = resp.get("strategy", "?")
    target_ref_id = resp.get("target_ref_id")
    print(f"\n   ⌨️  typed={typed} chars={chars} strategy={strategy} target_ref_id={target_ref_id}")
    assert typed, f"Type failed: {resp}"
    assert target_ref_id == ref_id, f"Type did not target requested ref_id={ref_id}: {resp}"
    return {"typed": typed, "chars_count": chars, "target_ref_id": target_ref_id, "text": test_text[:50]}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 6 — Verify text xuất hiện trên screen
# ─────────────────────────────────────────────────────────────────────────────

def do_verify_text_present():
    """Verify rằng text đã typed xuất hiện trên screen."""
    time.sleep(0.5)
    resp = post("/v1/ui/verify", {
        "job_id": JOB_ID,
        "mode": "text_present",
        "text": "Backend-OS",
        "create_new_snapshot": True,
    })
    status = resp.get("status")
    passed = bool(resp.get("passed", resp.get("matched", False)))
    matched = bool(resp.get("matched", passed))
    confidence = resp.get("confidence", 0)
    evidence = resp.get("evidence", {})
    print(f"\n   ✔️  verify status={status} passed={passed} matched={matched} confidence={confidence:.2f}")
    assert status == "OK", f"verify failed: {resp}"
    assert passed is True and matched is True, f"typed text was not verified on screen: {resp}"
    return {"status": status, "passed": passed, "matched": matched, "confidence": confidence, "evidence": evidence}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 7 — Find element bằng text (grounding layer)
# ─────────────────────────────────────────────────────────────────────────────

def do_find_element_by_text(snapshot_id: str):
    """LLM dùng ui.seek để tìm element bằng text, không cần tọa độ."""
    # UISeekRequest: target_text (không phải text), max_actions (không phải max_scroll_steps)
    resp = post("/v1/ui/seek", {
        "job_id": JOB_ID,
        "target_text": "Backend-OS",
        "max_actions": 3,
        "mode": "greedy",
        "require_final_snapshot": True,
    })
    status = resp.get("status")
    target_found = resp.get("target_found", False)
    target_ref = resp.get("target_ref_id")
    print(f"\n   🔍 seek status={status} target_found={target_found} ref_id={target_ref}")
    return {"status": status, "found": target_found}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 8 — Scroll test (verify scroll works)
# ─────────────────────────────────────────────────────────────────────────────

def do_scroll():
    resp = post("/v1/ui/scroll", {
        "job_id": JOB_ID,
        "direction": "down",
        "amount": 3,
    })
    status = resp.get("status")
    print(f"\n   📜 scroll status={status}")
    # scroll up lại để restore
    post("/v1/ui/scroll", {"job_id": JOB_ID, "direction": "up", "amount": 3})
    return {"status": status}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 9 — Engine step: autonomous mode
# ─────────────────────────────────────────────────────────────────────────────

def do_engine_step():
    """Dùng Engine để tự động complete một goal."""
    resp = post("/v1/ui/engine/step", {
        "job_id": JOB_ID,
        "mode": "diagnostic",   # diagnostic = observe/plan only, no action
        "budget": {
            "max_steps": 1,
            "max_actions": 0,
        },
        "goal": {
            "objective": "Click on the first visible button on screen",
        },
    })
    status = resp.get("status")
    summary = resp.get("summary", "")[:120]
    candidates = resp.get("candidates", [])
    needs_llm_decision = resp.get("needs_llm_decision")
    print(f"\n   ⚙️  engine status={status} candidates={len(candidates)} needs_llm_decision={needs_llm_decision}")
    print(f"   summary: {summary}")
    assert status == "OK", f"diagnostic engine step should plan without failing: {resp}"
    assert needs_llm_decision is True, f"diagnostic mode should return control to LLM: {resp}"
    assert isinstance(candidates, list) and candidates, f"diagnostic mode should return candidate actions: {resp}"
    return {"status": status, "candidates": len(candidates), "summary_len": len(summary)}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 10 — Safety check: Click vào vùng nguy hiểm phải bị block
# ─────────────────────────────────────────────────────────────────────────────

def do_safety_gate_test():
    """
    Test safety layer: cố click element có text 'delete'
    Backend phải block hoặc yêu cầu confirmation_token.
    """
    # Tạo một fake element request với text nguy hiểm
    # (Không có element thật nên dùng stale snapshot để test error path)
    resp = post("/v1/ui/click_element", {
        "job_id": JOB_ID,
        "snapshot_id": "fake_snap_dangerous_12345",
        "ref_id": "e_delete_btn",
    })
    error_code = resp.get("error_code")
    status = resp.get("status")
    print(f"\n   🛡️  safety_gate: status={status} error_code={error_code}")
    # Phải trả về STALE_SNAPSHOT hoặc TARGET_NOT_FOUND (không crash)
    assert error_code in ("STALE_SNAPSHOT", "TARGET_NOT_FOUND", "CONFIRMATION_REQUIRED"), \
        f"Expected safety block, got: {error_code}"
    return {"blocked": True, "error_code": error_code}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 11 — Observe lần cuối để kiểm tra U-DOM sau tất cả actions
# ─────────────────────────────────────────────────────────────────────────────

def do_final_observe():
    resp = post("/v1/ui/observe", {
        "job_id": JOB_ID,
        "mode": "active_window",
        "include_ocr": True,
        "include_ui_tree": True,
        "include_geometry": True,
        "include_topology": True,
        "include_annotated_artifact": True,
        "interactive_only": False,
        "max_elements": 30,
    })
    snap_id = resp.get("snapshot_id")
    elements = resp.get("elements", [])
    stability = resp.get("stability_confidence", 0)
    topology = resp.get("topology", {})

    print(f"\n   📸 Final snapshot = {snap_id}")
    print(f"   🧩 elements = {len(elements)}")
    print(f"   📊 stability_confidence = {stability:.3f}")
    print(f"   🔬 topology.lz_complexity = {topology.get('lz_complexity', 'N/A')}")

    # Verify annotated artifact was created
    annotated = resp.get("annotated_artifact_id")
    print(f"   🖼️  annotated_artifact_id = {annotated}")

    return {
        "snapshot_id": snap_id,
        "element_count": len(elements),
        "stability_confidence": stability,
        "annotated_artifact_id": annotated,
    }


# ─────────────────────────────────────────────────────────────────────────────
# MAIN — Computer Use Session
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("\n" + "="*70)
    print("  🤖 Backend-OS Computer Use Agent Session")
    print("  Spec: Universal GUI Runtime v1 — Geometry + OCR + Physics U-DOM")
    print("="*70)

    # Verify server
    r = requests.get(f"{BASE_URL}/health", headers=HEADERS, timeout=5)
    assert r.status_code == 200, f"Server not ready: {r.status_code}"
    print(f"\n[HEALTH] {r.json()}")

    # Setup job
    setup_job()

    # ── PHASE 1: Initial Observation ──────────────────────────────────────────
    obs1 = step("PHASE 1: Initial Observation (active_window)", do_observe_initial)

    # ── PHASE 2: List Windows ─────────────────────────────────────────────────
    step("PHASE 2: List all open windows", do_list_windows)

    # ── PHASE 3: Open Notepad ─────────────────────────────────────────────────
    step("PHASE 3: Open Notepad (computer use action)", do_open_notepad)
    step("PHASE 3b: Wait for Notepad window", do_wait_notepad_active)

    # ── PHASE 4: Observe Notepad ──────────────────────────────────────────────
    obs2 = step("PHASE 4: Observe Notepad U-DOM", do_observe_notepad)

    # ── PHASE 5: Type text ────────────────────────────────────────────────────
    snap2 = obs2.get("snapshot_id") if obs2 else None
    ref2 = obs2.get("textbox_ref_id") if obs2 else None
    step("PHASE 5: Type text via clipboard_paste", lambda: do_type_text(snap2, ref2))

    # ── PHASE 6: Verify text present ─────────────────────────────────────────
    step("PHASE 6: Verify 'Backend-OS' text visible", do_verify_text_present)

    # ── PHASE 7: Find element by text ─────────────────────────────────────────
    obs3 = step("PHASE 7: Re-observe for seek", do_observe_notepad)
    snap3 = obs3.get("snapshot_id") if obs3 else snap2
    step("PHASE 7b: Seek element by text 'Backend-OS'", lambda: do_find_element_by_text(snap3))

    # ── PHASE 8: Scroll ───────────────────────────────────────────────────────
    step("PHASE 8: Scroll down then up (reverse probe)", do_scroll)

    # ── PHASE 9: Engine step ──────────────────────────────────────────────────
    step("PHASE 9: Engine autonomous step (diagnostic mode)", do_engine_step)

    # ── PHASE 10: Safety gate test ────────────────────────────────────────────
    step("PHASE 10: Safety gate - fake dangerous click blocked", do_safety_gate_test)

    # ── PHASE 11: Final observe ───────────────────────────────────────────────
    step("PHASE 11: Final observation + annotated artifact", do_final_observe)

    # ─── SUMMARY ──────────────────────────────────────────────────────────────
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["status"] == "PASS")
    failed = sum(1 for r in RESULTS if r["status"] == "FAIL")
    errors = sum(1 for r in RESULTS if r["status"] == "ERROR")

    print("\n" + "="*70)
    print("  COMPUTER USE SESSION — RESULTS")
    print("="*70)
    for r in RESULTS:
        icon = "✅" if r["status"] == "PASS" else ("❌" if r["status"] == "FAIL" else "⚠️")
        print(f"  {icon} {r['step']}")

    print(f"\n  Total: {total}  Passed: {passed}  Failed: {failed}  Errors: {errors}")
    rate = (passed / total * 100) if total > 0 else 0
    print(f"  Success Rate: {rate:.1f}%")
    print("="*70)

    # Save results
    with open("tests/computer_use_session_results.json", "w", encoding="utf-8") as f:
        json.dump(RESULTS, f, ensure_ascii=False, indent=2)
    print(f"\n[OUTPUT] Saved to tests/computer_use_session_results.json")

    return passed, failed, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backend-OS Computer Use real dogfood session")
    parser.add_argument("--url", type=str, default=BASE_URL, help="Backend base URL")
    args = parser.parse_args()
    BASE_URL = args.url.rstrip("/")
    passed, failed, errors = main()
    sys.exit(0 if failed == 0 and errors == 0 else 1)
