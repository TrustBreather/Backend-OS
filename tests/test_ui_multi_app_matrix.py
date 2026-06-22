#!/usr/bin/env python3
"""Real multi-app UX matrix for Backend-OS computer-use control.

This is an exploratory desktop test, not a hermetic unit test. It launches or
focuses common Windows apps, observes U-DOM quality, and records many small
cases so regressions show up as a control/grounding problem instead of one
large opaque failure.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).parent.parent / ".env")
except ImportError:
    pass

try:
    import requests
except ImportError:
    print("ERROR: requests not installed. Run: pip install requests")
    sys.exit(1)


BASE_URL = os.getenv("TEST_BASE_URL", "http://localhost:3210")
TOKEN = os.getenv("GPT_AGENT_TOKEN", "dev-token-change-me")
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}
TIMEOUT = 30
JOB_ID = ""


@dataclass
class CaseResult:
    case_id: str
    app: str
    check: str
    status: str
    summary: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0


@dataclass
class AppSpec:
    app_id: str
    name: str
    required: bool
    launch: Callable[[], None]
    focus_titles: List[str] = field(default_factory=list)
    focus_processes: List[str] = field(default_factory=list)
    expected_title_tokens: List[str] = field(default_factory=list)
    expected_processes: List[str] = field(default_factory=list)
    min_elements: int = 3
    allow_no_click: bool = False
    settle_s: float = 1.0


RESULTS: List[CaseResult] = []


def post(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    resp = requests.post(f"{BASE_URL}{path}", headers=HEADERS, json=body, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def get(path: str) -> Dict[str, Any]:
    resp = requests.get(f"{BASE_URL}{path}", headers=HEADERS, timeout=10)
    resp.raise_for_status()
    return resp.json()


def record(app: str, check: str, status: str, summary: str = "", **evidence: Any) -> None:
    case_id = f"MX-{len(RESULTS) + 1:03d}"
    RESULTS.append(
        CaseResult(
            case_id=case_id,
            app=app,
            check=check,
            status=status,
            summary=summary,
            evidence=evidence,
        )
    )
    marker = {"PASS": "PASS", "FAIL": "FAIL", "SKIP": "SKIP", "WARN": "WARN"}[status]
    print(f"  {case_id} {marker:4} {app:16} {check:24} {summary[:90]}")


def setup_job() -> None:
    global JOB_ID
    health = get("/health")
    assert health.get("status") == "OK", f"backend not healthy: {health}"
    resp = post("/v1/jobs", {
        "goal": "multi_app_desktop_ux_matrix",
        "policy": {"workspace_jail": False, "allow_network": True},
    })
    JOB_ID = resp.get("job_id") or "test_ui_multi_app_matrix_job"


def shell_start(*args: str) -> None:
    subprocess.Popen(["cmd", "/c", "start", "", *args])


def launch_settings() -> None:
    if hasattr(os, "startfile"):
        os.startfile("ms-settings:")  # type: ignore[attr-defined]
    else:
        shell_start("ms-settings:")


def launch_edge() -> None:
    shell_start("msedge", "about:blank")


def launch_explorer() -> None:
    shell_start(os.path.expandvars("%USERPROFILE%"))


def launch_control_panel() -> None:
    subprocess.Popen(["control.exe"])


def launch_cmd() -> None:
    shell_start("cmd.exe", "/k", "title BackendOS Test CMD")


def launch_powershell() -> None:
    shell_start(
        "powershell.exe",
        "-NoExit",
        "-Command",
        "$host.UI.RawUI.WindowTitle='BackendOS Test PowerShell'",
    )


def launch_terminal() -> None:
    shell_start("wt.exe", "--title", "BackendOS Test Terminal")


def launch_wordpad() -> None:
    subprocess.Popen(["write.exe"])


def focus_once(spec: AppSpec) -> Dict[str, Any]:
    attempts: List[Dict[str, Any]] = []
    target_window = find_window_for_spec(spec)
    if target_window and target_window.get("hwnd"):
        resp = post("/v1/ui/focus_window", {"job_id": JOB_ID, "hwnd": target_window["hwnd"]})
        attempts.append({"hwnd": target_window["hwnd"], "status": resp.get("status")})
        if resp.get("status") == "OK":
            return resp
    for title in spec.focus_titles:
        resp = post("/v1/ui/focus_window", {"job_id": JOB_ID, "window_title": title})
        attempts.append({"window_title": title, "status": resp.get("status")})
        if resp.get("status") == "OK":
            return resp
    for process in spec.focus_processes:
        resp = post("/v1/ui/focus_window", {"job_id": JOB_ID, "process_name": process})
        attempts.append({"process_name": process, "status": resp.get("status")})
        if resp.get("status") == "OK":
            return resp
    return {"status": "FAILED", "attempts": attempts}


def window_matches_spec(spec: AppSpec, window: Dict[str, Any]) -> bool:
    return active_matches(spec, window)


def find_window_for_spec(spec: AppSpec) -> Optional[Dict[str, Any]]:
    windows = post("/v1/ui/list_windows", {
        "job_id": JOB_ID,
        "include_minimized": True,
    }).get("windows", [])
    return next((window for window in windows if window_matches_spec(spec, window)), None)


def active_matches_after_focus(spec: AppSpec) -> bool:
    try:
        obs = observe_active(max_elements=10)
    except Exception:
        return False
    return active_matches(spec, obs.get("active_window") or {})


def focus_or_launch(spec: AppSpec) -> Dict[str, Any]:
    for _ in range(3):
        resp = focus_once(spec)
        if resp.get("status") == "OK":
            time.sleep(0.3)
            return resp
        time.sleep(0.3)

    try:
        spec.launch()
    except FileNotFoundError as exc:
        return {"status": "UNAVAILABLE", "summary": str(exc)}
    except Exception as exc:
        return {"status": "FAILED", "summary": str(exc)}

    time.sleep(spec.settle_s)
    resp = {"status": "FAILED"}
    for _ in range(12):
        resp = focus_once(spec)
        if resp.get("status") == "OK":
            time.sleep(0.3)
            return resp
        if active_matches_after_focus(spec):
            return {"status": "OK", "summary": "launch made target active"}
        time.sleep(0.5)
    return resp


def observe_active(max_elements: int = 140) -> Dict[str, Any]:
    return post("/v1/ui/observe", {
        "job_id": JOB_ID,
        "mode": "active_window",
        "include_ocr": True,
        "include_ui_tree": True,
        "include_geometry": True,
        "include_topology": True,
        "interactive_only": True,
        "max_elements": max_elements,
    })


def observe_desktop(max_elements: int = 180) -> Dict[str, Any]:
    return post("/v1/ui/observe", {
        "job_id": JOB_ID,
        "mode": "desktop",
        "include_ocr": True,
        "include_ui_tree": True,
        "include_geometry": True,
        "interactive_only": True,
        "max_elements": max_elements,
    })


def label_of(elem: Dict[str, Any]) -> str:
    return str(elem.get("name") or elem.get("text") or elem.get("value") or "").strip()


def normalize_text(value: Any) -> str:
    text = str(value or "").replace("\u200b", "").replace("\ufeff", "")
    return " ".join(text.lower().split())


def first_safe_clickable(elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    titlebar_names = {"close", "minimize", "maximize", "restore"}
    fallback = None
    for elem in elements:
        name = label_of(elem).lower()
        if "click" not in elem.get("actions", []):
            continue
        if elem.get("risk_hint", "low") != "low" or not elem.get("rect"):
            continue
        fallback = fallback or elem
        if not any(token in name for token in titlebar_names):
            return elem
    return fallback


def first_typeable(elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for elem in elements:
        if elem.get("role") in {"textbox", "combobox", "document"} and "type" in elem.get("actions", []):
            if elem.get("risk_hint", "low") == "low":
                return elem
    return None


def active_matches(spec: AppSpec, active: Dict[str, Any]) -> bool:
    title = normalize_text(active.get("title"))
    process = normalize_text(active.get("process_name"))
    title_ok = any(normalize_text(token) in title for token in spec.expected_title_tokens)
    if title_ok:
        return True

    process_ok = any(process == normalize_text(expected) for expected in spec.expected_processes)
    generic_processes = {"applicationframehost.exe", "explorer.exe"}
    if process_ok and process not in generic_processes:
        return True
    return process_ok and not spec.expected_title_tokens


def desktop_has_app(
    spec: AppSpec,
    desktop_elements: List[Dict[str, Any]],
    active: Dict[str, Any],
) -> bool:
    active_hwnd = normalize_text(active.get("hwnd"))
    for elem in desktop_elements:
        if elem.get("role") != "window":
            continue
        if active_hwnd and normalize_text(elem.get("hwnd")) == active_hwnd:
            return True
        raw_window = (elem.get("raw") or {}).get("window") or {}
        title = normalize_text(raw_window.get("title") or label_of(elem))
        process = normalize_text(raw_window.get("process_name"))
        title_ok = any(normalize_text(token) in title for token in spec.expected_title_tokens)
        if title_ok:
            return True
        process_ok = any(process == normalize_text(expected) for expected in spec.expected_processes)
        if process_ok and process not in {"applicationframehost.exe", "explorer.exe"}:
            return True
    return False


def run_app(spec: AppSpec) -> None:
    print(f"\n[{spec.name}]")
    start = time.time()
    focus = focus_or_launch(spec)
    focus_status = focus.get("status")
    if focus_status != "OK":
        status = "FAIL" if spec.required else "SKIP"
        record(spec.name, "focus_or_launch", status, f"focus={focus_status}", focus=focus)
        for check in (
            "active_window_match",
            "observe_udom_density",
            "focusable_window_target",
            "safe_action_target",
            "dry_run_click",
            "suggested_next_guidance",
            "desktop_discovery",
        ):
            record(spec.name, check, "SKIP", "app not focusable")
        return

    record(spec.name, "focus_or_launch", "PASS", "focused", focus=focus)

    obs = observe_active()
    active = obs.get("active_window") or {}
    elements = obs.get("elements") or []
    active_ok = active_matches(spec, active)
    if active_ok:
        record(spec.name, "active_window_match", "PASS", active.get("title") or active.get("process_name") or "")
    else:
        record(spec.name, "active_window_match", "FAIL", f"unexpected active={active}", active_window=active)

    if obs.get("status") == "OK" and obs.get("snapshot_id") and len(elements) >= spec.min_elements:
        record(spec.name, "observe_udom_density", "PASS", f"{len(elements)} elements", metrics=obs.get("metrics"))
    else:
        record(spec.name, "observe_udom_density", "FAIL", f"{len(elements)} elements", observe=obs)

    window_targets = [
        e for e in elements
        if e.get("role") == "window" and "focus" in e.get("actions", []) and "window" in e.get("source", [])
    ]
    if window_targets:
        record(spec.name, "focusable_window_target", "PASS", label_of(window_targets[0]))
    else:
        record(spec.name, "focusable_window_target", "FAIL", "missing focusable window source", elements=elements[:8])

    click_target = first_safe_clickable(elements)
    type_target = first_typeable(elements)
    if click_target or type_target or spec.allow_no_click:
        target = click_target or type_target or {}
        record(
            spec.name,
            "safe_action_target",
            "PASS",
            f"{target.get('ref_id', 'n/a')} {target.get('role', 'none')}",
            target=target,
        )
    else:
        record(spec.name, "safe_action_target", "FAIL", "no safe click/type target", elements=elements[:12])

    if click_target:
        click = post("/v1/ui/click_element", {
            "job_id": JOB_ID,
            "snapshot_id": obs.get("snapshot_id"),
            "ref_id": click_target["ref_id"],
            "dry_run": True,
        })
        if click.get("status") == "OK" and click.get("target", {}).get("ref_id") == click_target["ref_id"]:
            record(spec.name, "dry_run_click", "PASS", click_target["ref_id"], click=click)
        else:
            record(spec.name, "dry_run_click", "FAIL", f"bad click response={click}", target=click_target)
    elif spec.allow_no_click:
        record(spec.name, "dry_run_click", "SKIP", "no click expected")
    else:
        record(spec.name, "dry_run_click", "FAIL", "no clickable target")

    suggested = obs.get("suggested_next") or ""
    if suggested and "raw x" not in suggested.lower() and "raw y" not in suggested.lower():
        record(spec.name, "suggested_next_guidance", "PASS", suggested[:100])
    else:
        record(spec.name, "suggested_next_guidance", "FAIL", suggested)

    desktop = observe_desktop()
    desktop_elements = desktop.get("elements") or []
    if desktop.get("status") == "OK" and desktop_has_app(spec, desktop_elements, active):
        record(spec.name, "desktop_discovery", "PASS", f"{len(desktop_elements)} desktop elements")
    else:
        record(
            spec.name,
            "desktop_discovery",
            "FAIL",
            "app missing from desktop window targets",
            desktop_elements=desktop_elements[:12],
        )

    elapsed = int((time.time() - start) * 1000)
    print(f"  app_time_ms={elapsed}")


def app_specs() -> List[AppSpec]:
    return [
        AppSpec(
            app_id="notepad",
            name="Notepad",
            required=True,
            launch=lambda: subprocess.Popen(["notepad.exe"]),
            focus_titles=["Notepad"],
            focus_processes=["Notepad.exe"],
            expected_title_tokens=["Notepad"],
            expected_processes=["Notepad.exe"],
            min_elements=12,
        ),
        AppSpec(
            app_id="calculator",
            name="Calculator",
            required=True,
            launch=lambda: subprocess.Popen(["calc.exe"]),
            focus_titles=["Calculator"],
            expected_title_tokens=["Calculator"],
            expected_processes=["ApplicationFrameHost.exe", "CalculatorApp.exe"],
            min_elements=10,
        ),
        AppSpec(
            app_id="settings",
            name="Settings",
            required=True,
            launch=launch_settings,
            focus_titles=["Settings"],
            expected_title_tokens=["Settings"],
            expected_processes=["ApplicationFrameHost.exe", "SystemSettings.exe"],
            min_elements=5,
        ),
        AppSpec(
            app_id="edge",
            name="Microsoft Edge",
            required=True,
            launch=launch_edge,
            focus_titles=["Microsoft Edge", "New tab"],
            focus_processes=["msedge.exe"],
            expected_title_tokens=["Microsoft Edge", "New tab"],
            expected_processes=["msedge.exe"],
            min_elements=5,
        ),
        AppSpec(
            app_id="explorer",
            name="File Explorer",
            required=True,
            launch=launch_explorer,
            focus_titles=["File Explorer", "Home", "Desktop", os.path.basename(os.path.expanduser("~"))],
            focus_processes=["explorer.exe"],
            expected_title_tokens=["File Explorer", "Home", "Desktop", os.path.basename(os.path.expanduser("~"))],
            expected_processes=["explorer.exe"],
            min_elements=8,
        ),
        AppSpec(
            app_id="paint",
            name="Paint",
            required=False,
            launch=lambda: subprocess.Popen(["mspaint.exe"]),
            focus_titles=["Paint"],
            focus_processes=["mspaint.exe"],
            expected_title_tokens=["Paint"],
            expected_processes=["mspaint.exe"],
            min_elements=8,
        ),
        AppSpec(
            app_id="control_panel",
            name="Control Panel",
            required=False,
            launch=launch_control_panel,
            focus_titles=["Control Panel"],
            expected_title_tokens=["Control Panel"],
            expected_processes=["explorer.exe"],
            min_elements=8,
        ),
        AppSpec(
            app_id="task_manager",
            name="Task Manager",
            required=False,
            launch=lambda: subprocess.Popen(["taskmgr.exe"]),
            focus_titles=["Task Manager"],
            focus_processes=["Taskmgr.exe"],
            expected_title_tokens=["Task Manager"],
            expected_processes=["Taskmgr.exe"],
            min_elements=5,
        ),
        AppSpec(
            app_id="charmap",
            name="Character Map",
            required=False,
            launch=lambda: subprocess.Popen(["charmap.exe"]),
            focus_titles=["Character Map"],
            focus_processes=["charmap.exe"],
            expected_title_tokens=["Character Map"],
            expected_processes=["charmap.exe"],
            min_elements=8,
        ),
        AppSpec(
            app_id="snipping_tool",
            name="Snipping Tool",
            required=False,
            launch=lambda: subprocess.Popen(["SnippingTool.exe"]),
            focus_titles=["Snipping Tool"],
            expected_title_tokens=["Snipping Tool"],
            expected_processes=["SnippingTool.exe", "ScreenSketch.exe"],
            min_elements=5,
        ),
        AppSpec(
            app_id="cmd",
            name="Command Prompt",
            required=False,
            launch=launch_cmd,
            focus_titles=["BackendOS Test CMD", "Command Prompt"],
            focus_processes=["cmd.exe"],
            expected_title_tokens=["BackendOS Test CMD", "Command Prompt"],
            expected_processes=["cmd.exe"],
            min_elements=3,
            allow_no_click=True,
        ),
        AppSpec(
            app_id="powershell",
            name="PowerShell",
            required=False,
            launch=launch_powershell,
            focus_titles=["BackendOS Test PowerShell", "Windows PowerShell"],
            focus_processes=["powershell.exe"],
            expected_title_tokens=["BackendOS Test PowerShell", "Windows PowerShell"],
            expected_processes=["powershell.exe"],
            min_elements=3,
            allow_no_click=True,
        ),
        AppSpec(
            app_id="wordpad",
            name="WordPad",
            required=False,
            launch=launch_wordpad,
            focus_titles=["WordPad"],
            focus_processes=["wordpad.exe", "write.exe"],
            expected_title_tokens=["WordPad"],
            expected_processes=["wordpad.exe", "write.exe"],
            min_elements=8,
        ),
        AppSpec(
            app_id="terminal",
            name="Windows Terminal",
            required=False,
            launch=launch_terminal,
            focus_titles=["BackendOS Test Terminal", "Windows Terminal"],
            focus_processes=["WindowsTerminal.exe", "wt.exe"],
            expected_title_tokens=["BackendOS Test Terminal", "Windows Terminal"],
            expected_processes=["WindowsTerminal.exe", "wt.exe"],
            min_elements=3,
            allow_no_click=True,
        ),
    ]


def main() -> int:
    print("=" * 72)
    print("Backend-OS multi-app computer-use UX matrix")
    print("=" * 72)
    setup_job()
    print(f"job_id={JOB_ID}")
    for spec in app_specs():
        run_app(spec)

    totals = {
        "total": len(RESULTS),
        "passed": sum(1 for r in RESULTS if r.status == "PASS"),
        "failed": sum(1 for r in RESULTS if r.status == "FAIL"),
        "skipped": sum(1 for r in RESULTS if r.status == "SKIP"),
        "warned": sum(1 for r in RESULTS if r.status == "WARN"),
    }
    pass_rate = totals["passed"] / max(1, totals["total"] - totals["skipped"]) * 100
    print("\n" + "=" * 72)
    print("SUMMARY")
    print("=" * 72)
    print(json.dumps({**totals, "pass_rate_excluding_skips": round(pass_rate, 1)}, indent=2))

    failures = [r for r in RESULTS if r.status == "FAIL"]
    if failures:
        print("\nFAILURES")
        for failure in failures:
            print(f"  {failure.case_id} {failure.app} / {failure.check}: {failure.summary}")

    output = Path(__file__).with_name("test_ui_multi_app_matrix_results.json")
    with output.open("w", encoding="utf-8") as handle:
        json.dump([r.__dict__ for r in RESULTS], handle, ensure_ascii=False, indent=2)
    print(f"\n[OUTPUT] {output}")
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run real multi-app UI control matrix.")
    parser.add_argument("--url", type=str, default=BASE_URL, help="Backend base URL")
    args = parser.parse_args()
    BASE_URL = args.url.rstrip("/")
    raise SystemExit(main())
