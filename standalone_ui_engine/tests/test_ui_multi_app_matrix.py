#!/usr/bin/env python3
"""Broad real-app UX matrix for Backend-OS computer-use runtime.

This is intentionally not a hermetic unit test. It launches or focuses common
Windows applications and validates the LLM-facing UI contract:

* discover windows without relying on raw coordinates
* observe active and desktop U-DOM with stable ref_ids
* resolve dry-run actions through snapshot_id + ref_id
* keep policy/stale/invalid-target failures explicit
* expose enough engine context for an LLM to decide the next safe step

The script avoids destructive actions. Pointer actions are dry-run only.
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
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT.parent / ".env")
except ImportError:
    pass

try:
    import requests
except ImportError:
    print("ERROR: requests not installed. Run: pip install requests")
    sys.exit(1)


BASE_URL = os.getenv("TEST_BASE_URL", "http://127.0.0.1:3210")
TOKEN = os.getenv("GPT_AGENT_TOKEN", "dev-token-change-me")
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}
TIMEOUT = 35
JOB_ID = ""


STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_SKIP = "SKIP"
STATUS_WARN = "WARN"

GENERIC_HOST_PROCESSES = {
    "applicationframehost.exe",
    "explorer.exe",
    "control.exe",
    "rundll32.exe",
    "dllhost.exe",
}
DENYLIST_PROCESSES = {
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "wt.exe",
    "taskmgr.exe",
    "mmc.exe",
}
TITLEBAR_LABELS = {"close", "minimize", "maximize", "restore", "system"}
RISKY_LABEL_TOKENS = {
    "delete",
    "remove",
    "erase",
    "format",
    "shutdown",
    "restart",
    "send",
    "submit",
    "pay",
    "purchase",
    "transfer",
    "install",
    "uninstall",
    "reset",
}
SURFACE_ROLES = {
    "canvas_region",
    "surface_region",
    "geometry_region",
    "panel",
    "pane",
    "document",
    "image",
    "window",
    "scroll_region",
}


@dataclass
class CaseResult:
    case_id: str
    app: str
    category: str
    check: str
    status: str
    summary: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0


@dataclass
class AppSpec:
    app_id: str
    name: str
    category: str
    required: bool
    launch: Callable[[], None]
    focus_titles: List[str] = field(default_factory=list)
    focus_processes: List[str] = field(default_factory=list)
    expected_title_tokens: List[str] = field(default_factory=list)
    expected_processes: List[str] = field(default_factory=list)
    min_elements: int = 4
    allow_no_action: bool = False
    settle_s: float = 1.0

    @property
    def denylisted(self) -> bool:
        return bool({normalize_text(p) for p in self.expected_processes} & DENYLIST_PROCESSES)


@dataclass
class AppState:
    spec: AppSpec
    focus_response: Dict[str, Any] = field(default_factory=dict)
    active_observe: Dict[str, Any] = field(default_factory=dict)
    click_target: Optional[Dict[str, Any]] = None
    type_target: Optional[Dict[str, Any]] = None
    surface_target: Optional[Dict[str, Any]] = None
    engine_trace_id: Optional[str] = None


RESULTS: List[CaseResult] = []


def post(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    resp = requests.post(f"{BASE_URL}{path}", headers=HEADERS, json=body, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def get(path: str) -> Dict[str, Any]:
    resp = requests.get(f"{BASE_URL}{path}", headers=HEADERS, timeout=10)
    resp.raise_for_status()
    return resp.json()


def record(
    app: str,
    category: str,
    check: str,
    status: str,
    summary: str = "",
    started_at: Optional[float] = None,
    **evidence: Any,
) -> None:
    case_id = f"MX-{len(RESULTS) + 1:04d}"
    duration_ms = round((time.time() - started_at) * 1000.0, 1) if started_at else 0.0
    result = CaseResult(
        case_id=case_id,
        app=app,
        category=category,
        check=check,
        status=status,
        summary=summary,
        evidence=sanitize_evidence(evidence),
        duration_ms=duration_ms,
    )
    RESULTS.append(result)
    print(f"  {case_id} {status:4} {app[:18]:18} {category[:12]:12} {check[:28]:28} {summary[:88]}")


def sanitize_evidence(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return "<truncated>"
    if isinstance(value, dict):
        return {str(k): sanitize_evidence(v, depth + 1) for k, v in list(value.items())[:30]}
    if isinstance(value, list):
        return [sanitize_evidence(v, depth + 1) for v in value[:20]]
    if isinstance(value, tuple):
        return [sanitize_evidence(v, depth + 1) for v in value[:20]]
    return value


def setup_job() -> None:
    global JOB_ID
    health = get("/health")
    if health.get("status") != "OK":
        raise RuntimeError(f"backend not healthy: {health}")
    resp = post(
        "/v1/jobs",
        {
            "goal": "multi_app_computer_use_ux_matrix",
            "policy": {"workspace_jail": False, "allow_network": True},
        },
    )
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


def launch_control_applet(applet: str) -> Callable[[], None]:
    def _launch() -> None:
        subprocess.Popen(["control.exe", applet])

    return _launch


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


def normalize_text(value: Any) -> str:
    text = str(value or "").replace("\u200b", "").replace("\ufeff", "")
    return " ".join(text.lower().split())


def label_of(elem: Dict[str, Any]) -> str:
    return str(elem.get("name") or elem.get("text") or elem.get("value") or elem.get("description") or "").strip()


def compact_window(window: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "title": window.get("title"),
        "process_name": window.get("process_name"),
        "pid": window.get("pid"),
        "hwnd": window.get("hwnd"),
        "rect": window.get("rect"),
    }


def compact_element(elem: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not elem:
        return {}
    return {
        "ref_id": elem.get("ref_id"),
        "role": elem.get("role"),
        "label": label_of(elem),
        "actions": elem.get("actions"),
        "source": elem.get("source"),
        "confidence": elem.get("confidence"),
        "risk_hint": elem.get("risk_hint"),
        "rect": elem.get("rect"),
        "stable_id": elem.get("stable_id"),
        "description": elem.get("description"),
    }


def active_matches(spec: AppSpec, active: Dict[str, Any]) -> bool:
    title = normalize_text(active.get("title"))
    process = normalize_text(active.get("process_name"))
    if any(normalize_text(token) in title for token in spec.expected_title_tokens):
        return True
    process_ok = any(process == normalize_text(expected) for expected in spec.expected_processes)
    if process_ok and process not in GENERIC_HOST_PROCESSES:
        return True
    return process_ok and not spec.expected_title_tokens


def window_matches_spec(spec: AppSpec, window: Dict[str, Any]) -> bool:
    title = normalize_text(window.get("title"))
    process = normalize_text(window.get("process_name"))
    if any(normalize_text(token) in title for token in spec.expected_title_tokens + spec.focus_titles):
        return True
    if any(process == normalize_text(expected) for expected in spec.expected_processes + spec.focus_processes):
        return process not in GENERIC_HOST_PROCESSES or not (spec.expected_title_tokens + spec.focus_titles)
    return False


def list_windows() -> List[Dict[str, Any]]:
    resp = post("/v1/ui/list_windows", {"job_id": JOB_ID, "include_minimized": True})
    return resp.get("windows") or []


def find_window_for_spec(spec: AppSpec) -> Optional[Dict[str, Any]]:
    for window in list_windows():
        if window_matches_spec(spec, window):
            return window
    return None


def observe_active(
    *,
    include_ocr: bool = True,
    include_ui_tree: bool = True,
    include_geometry: bool = True,
    include_topology: bool = True,
    include_browser_dom: bool = False,
    detail_level: str = "normal",
    focus_ref_id: Optional[str] = None,
    max_elements: int = 180,
    min_confidence: float = 0.12,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "job_id": JOB_ID,
        "mode": "active_window",
        "include_ocr": include_ocr,
        "include_ui_tree": include_ui_tree,
        "include_geometry": include_geometry,
        "include_topology": include_topology,
        "include_browser_dom": include_browser_dom,
        "interactive_only": True,
        "max_elements": max_elements,
        "min_confidence": min_confidence,
        "detail_level": detail_level,
    }
    if focus_ref_id:
        body["focus_ref_id"] = focus_ref_id
    return post("/v1/ui/observe", body)


def observe_desktop(max_elements: int = 220) -> Dict[str, Any]:
    return post(
        "/v1/ui/observe",
        {
            "job_id": JOB_ID,
            "mode": "desktop",
            "include_ocr": True,
            "include_ui_tree": True,
            "include_geometry": True,
            "interactive_only": True,
            "max_elements": max_elements,
            "detail_level": "overview",
        },
    )


def focus_once(spec: AppSpec) -> Dict[str, Any]:
    attempts: List[Dict[str, Any]] = []
    target = find_window_for_spec(spec)
    if target and target.get("hwnd"):
        resp = post("/v1/ui/focus_window", {"job_id": JOB_ID, "hwnd": target["hwnd"]})
        attempts.append({"hwnd": target["hwnd"], "status": resp.get("status")})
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


def active_matches_after_focus(spec: AppSpec) -> bool:
    try:
        obs = observe_active(
            include_ocr=False,
            include_geometry=False,
            include_topology=False,
            max_elements=8,
        )
    except Exception:
        return False
    return active_matches(spec, obs.get("active_window") or {})


def focus_or_launch(spec: AppSpec) -> Dict[str, Any]:
    for _ in range(3):
        resp = focus_once(spec)
        if resp.get("status") == "OK":
            time.sleep(0.35)
            if active_matches_after_focus(spec):
                return resp
        time.sleep(0.25)

    try:
        spec.launch()
    except FileNotFoundError as exc:
        return {"status": "UNAVAILABLE", "summary": str(exc)}
    except Exception as exc:
        return {"status": "FAILED", "summary": str(exc)}

    time.sleep(spec.settle_s)
    last = {"status": "FAILED"}
    for _ in range(14):
        last = focus_once(spec)
        if last.get("status") == "OK":
            time.sleep(0.35)
            if active_matches_after_focus(spec):
                return last
        if active_matches_after_focus(spec):
            return {"status": "OK", "summary": "launch made target active"}
        time.sleep(0.45)
    return last


def has_bad_label(label: str) -> bool:
    low = normalize_text(label)
    if low in TITLEBAR_LABELS:
        return True
    if any(low.startswith(token) for token in TITLEBAR_LABELS):
        return True
    return any(token in low for token in RISKY_LABEL_TOKENS)


def first_safe_clickable(elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    fallback = None
    for elem in elements:
        if "click" not in (elem.get("actions") or []):
            continue
        if elem.get("risk_hint", "low") != "low":
            continue
        if not (elem.get("rect") or elem.get("center")):
            continue
        label = label_of(elem)
        fallback = fallback or elem
        if not has_bad_label(label):
            return elem
    return fallback


def first_typeable(elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for elem in elements:
        if elem.get("risk_hint", "low") != "low":
            continue
        if elem.get("role") in {"textbox", "combobox", "document"} and "type" in (elem.get("actions") or []):
            return elem
    return None


def first_surface_like(elements: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for elem in elements:
        if elem.get("rect") and elem.get("role") in SURFACE_ROLES:
            return elem
    for elem in elements:
        if elem.get("rect"):
            return elem
    return None


def desktop_has_app(spec: AppSpec, desktop_elements: List[Dict[str, Any]], active: Dict[str, Any]) -> bool:
    active_hwnd = normalize_text(active.get("hwnd"))
    for elem in desktop_elements:
        if elem.get("role") != "window":
            continue
        if active_hwnd and normalize_text(elem.get("hwnd")) == active_hwnd:
            return True
        raw_window = (elem.get("raw") or {}).get("window") or {}
        title = normalize_text(raw_window.get("title") or label_of(elem))
        process = normalize_text(raw_window.get("process_name"))
        if any(normalize_text(token) in title for token in spec.expected_title_tokens + spec.focus_titles):
            return True
        if any(process == normalize_text(expected) for expected in spec.expected_processes + spec.focus_processes):
            if process not in GENERIC_HOST_PROCESSES:
                return True
    return False


def choose_engine_target(state: AppState) -> Optional[Tuple[str, str]]:
    for elem in (state.click_target, state.type_target, state.surface_target):
        label = label_of(elem or {})
        if label and len(label) <= 80 and not has_bad_label(label):
            return label, str((elem or {}).get("role") or "")
    active = state.active_observe.get("active_window") or {}
    title = active.get("title")
    if title:
        return str(title)[:80], "window"
    return None


def check_active_window_identity(state: AppState) -> None:
    started = time.time()
    active = state.active_observe.get("active_window") or {}
    if active_matches(state.spec, active):
        record(state.spec.name, "window", "active_window_identity", STATUS_PASS, active.get("title") or active.get("process_name") or "", started, active_window=compact_window(active))
    else:
        record(state.spec.name, "window", "active_window_identity", STATUS_FAIL, f"unexpected active={compact_window(active)}", started, active_window=compact_window(active))


def check_window_inventory_metadata(state: AppState) -> None:
    started = time.time()
    target = find_window_for_spec(state.spec)
    if not target:
        record(state.spec.name, "window", "window_inventory_metadata", STATUS_FAIL, "target missing from list_windows", started)
        return
    rect = target.get("rect") or {}
    has_rect = int(rect.get("width") or 0) > 0 and int(rect.get("height") or 0) > 0
    has_identity = bool(target.get("hwnd") and (target.get("title") or target.get("process_name")))
    status = STATUS_PASS if has_rect and has_identity else STATUS_FAIL
    record(state.spec.name, "window", "window_inventory_metadata", status, target.get("title") or target.get("process_name") or "", started, window=compact_window(target))


def check_standard_observe_contract(state: AppState) -> None:
    started = time.time()
    obs = state.active_observe
    elements = obs.get("elements") or []
    ok = obs.get("status") == "OK" and bool(obs.get("snapshot_id")) and isinstance(elements, list)
    status = STATUS_PASS if ok else STATUS_FAIL
    record(
        state.spec.name,
        "observe",
        "standard_observe_contract",
        status,
        f"{len(elements)} elements, snapshot={bool(obs.get('snapshot_id'))}",
        started,
        metrics=obs.get("metrics"),
        warnings=obs.get("warnings"),
    )


def check_udom_density_and_roles(state: AppState) -> None:
    started = time.time()
    elements = state.active_observe.get("elements") or []
    metrics = state.active_observe.get("metrics") or {}
    roles = sorted({e.get("role") for e in elements if e.get("role")})
    fallback_regions = int(metrics.get("geometry_fallback_regions") or 0)
    enough = len(elements) >= state.spec.min_elements
    sparse_but_recovered = fallback_regions > 0 and len(elements) >= max(2, state.spec.min_elements // 2)
    if enough or sparse_but_recovered:
        record(state.spec.name, "observe", "udom_density_and_roles", STATUS_PASS, f"{len(elements)} elements roles={roles[:8]}", started, roles=roles, metrics=metrics)
    else:
        record(state.spec.name, "observe", "udom_density_and_roles", STATUS_FAIL, f"too sparse: {len(elements)} < {state.spec.min_elements}", started, roles=roles, metrics=metrics, elements=[compact_element(e) for e in elements[:12]])


def check_ref_id_and_geometry_integrity(state: AppState) -> None:
    started = time.time()
    elements = state.active_observe.get("elements") or []
    ref_ids = [e.get("ref_id") for e in elements if e.get("ref_id")]
    duplicate_refs = sorted({ref for ref in ref_ids if ref_ids.count(ref) > 1})
    actionable_without_point = [
        compact_element(e)
        for e in elements
        if (e.get("actions") or []) and not (e.get("rect") or e.get("center"))
    ]
    missing_stable = [compact_element(e) for e in elements if not e.get("stable_id")]
    ok = not duplicate_refs and not actionable_without_point and not missing_stable
    status = STATUS_PASS if ok else STATUS_FAIL
    summary = f"refs={len(ref_ids)} duplicate={len(duplicate_refs)} missing_stable={len(missing_stable)}"
    record(state.spec.name, "grounding", "ref_id_and_geometry_integrity", status, summary, started, duplicate_refs=duplicate_refs, actionable_without_point=actionable_without_point[:6], missing_stable=missing_stable[:6])


def check_action_target_selection(state: AppState) -> None:
    started = time.time()
    elements = state.active_observe.get("elements") or []
    state.click_target = first_safe_clickable(elements)
    state.type_target = first_typeable(elements)
    state.surface_target = first_surface_like(elements)
    if state.click_target or state.type_target or state.surface_target or state.spec.allow_no_action:
        target = state.click_target or state.type_target or state.surface_target
        record(state.spec.name, "grounding", "action_target_selection", STATUS_PASS, f"target={compact_element(target)}", started, click=compact_element(state.click_target), type=compact_element(state.type_target), surface=compact_element(state.surface_target))
    else:
        record(state.spec.name, "grounding", "action_target_selection", STATUS_FAIL, "no safe click/type/surface target", started, elements=[compact_element(e) for e in elements[:14]])


def check_dry_run_click_element(state: AppState) -> None:
    started = time.time()
    target = state.click_target
    if not target:
        status = STATUS_SKIP if state.spec.allow_no_action else STATUS_FAIL
        record(state.spec.name, "action", "dry_run_click_element", status, "no click target", started)
        return
    resp = post(
        "/v1/ui/click_element",
        {
            "job_id": JOB_ID,
            "snapshot_id": state.active_observe.get("snapshot_id"),
            "ref_id": target["ref_id"],
            "dry_run": True,
            "verify": False,
        },
    )
    if state.spec.denylisted:
        blocked = resp.get("status") in {"FAILED", "NEEDS_CONFIRMATION"} and resp.get("error_code") in {"ACTION_BLOCKED_BY_POLICY", "CONFIRMATION_REQUIRED"}
        allowed_dry_run = resp.get("status") == "OK" and resp.get("clicked") is False
        status = STATUS_PASS if blocked else STATUS_WARN if allowed_dry_run else STATUS_FAIL
        record(state.spec.name, "policy", "dry_run_click_policy_block", status, resp.get("summary", ""), started, response=resp, target=compact_element(target))
        return
    ok = resp.get("status") == "OK" and resp.get("target", {}).get("ref_id") == target.get("ref_id") and resp.get("clicked") is False
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "action", "dry_run_click_element", status, resp.get("summary", ""), started, response=resp, target=compact_element(target))


def check_relative_click_validation(state: AppState) -> None:
    started = time.time()
    target = state.click_target or state.surface_target
    if not target or state.spec.denylisted:
        record(state.spec.name, "validation", "relative_click_requires_pair", STATUS_SKIP, "no non-denylisted target", started)
        return
    resp = post(
        "/v1/ui/click_element",
        {
            "job_id": JOB_ID,
            "snapshot_id": state.active_observe.get("snapshot_id"),
            "ref_id": target["ref_id"],
            "dry_run": True,
            "verify": False,
            "rx": 0.5,
        },
    )
    ok = resp.get("status") == "FAILED" and resp.get("error_code") == "INVALID_INPUT"
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "validation", "relative_click_requires_pair", status, resp.get("summary", ""), started, response=resp)


def check_action_chain_dry_run(state: AppState) -> None:
    started = time.time()
    target = state.surface_target or state.click_target
    if not target:
        record(state.spec.name, "action", "action_chain_dry_run", STATUS_SKIP if state.spec.allow_no_action else STATUS_FAIL, "no target", started)
        return
    resp = post(
        "/v1/ui/action_chain",
        {
            "job_id": JOB_ID,
            "snapshot_id": state.active_observe.get("snapshot_id"),
            "dry_run": True,
            "verify": False,
            "steps": [
                {"op": "move_to", "ref_id": target["ref_id"], "rx": 0.25, "ry": 0.50},
                {"op": "wait", "wait_ms": 0},
                {"op": "move_to", "ref_id": target["ref_id"], "rx": 0.75, "ry": 0.50},
            ],
        },
    )
    if state.spec.denylisted:
        blocked = resp.get("status") in {"FAILED", "NEEDS_CONFIRMATION"} and resp.get("error_code") in {"ACTION_BLOCKED_BY_POLICY", "CONFIRMATION_REQUIRED"}
        allowed_dry_run = resp.get("status") == "OK" and resp.get("executed") is False
        status = STATUS_PASS if blocked else STATUS_WARN if allowed_dry_run else STATUS_FAIL
    else:
        status = STATUS_PASS if resp.get("status") == "OK" and resp.get("steps_total") == 3 else STATUS_FAIL
    record(state.spec.name, "action", "action_chain_dry_run", status, resp.get("summary", ""), started, response=resp, target=compact_element(target))


def check_drag_within_dry_run(state: AppState) -> None:
    started = time.time()
    target = state.surface_target
    if not target:
        record(state.spec.name, "surface", "drag_within_dry_run", STATUS_SKIP, "no rect/surface target", started)
        return
    resp = post(
        "/v1/ui/drag_within",
        {
            "job_id": JOB_ID,
            "snapshot_id": state.active_observe.get("snapshot_id"),
            "ref_id": target["ref_id"],
            "from_rx": 0.20,
            "from_ry": 0.50,
            "to_rx": 0.80,
            "to_ry": 0.50,
            "dry_run": True,
            "verify": False,
        },
    )
    if state.spec.denylisted:
        blocked = resp.get("status") in {"FAILED", "NEEDS_CONFIRMATION"} and resp.get("error_code") in {"ACTION_BLOCKED_BY_POLICY", "CONFIRMATION_REQUIRED"}
        allowed_dry_run = resp.get("status") == "OK" and resp.get("dry_run") is True
        status = STATUS_PASS if blocked else STATUS_WARN if allowed_dry_run else STATUS_FAIL
    else:
        status = STATUS_PASS if resp.get("status") == "OK" and resp.get("dry_run") is True else STATUS_FAIL
    record(state.spec.name, "surface", "drag_within_dry_run", status, resp.get("summary", ""), started, response=resp, target=compact_element(target))


def check_foveated_overview_payload(state: AppState) -> None:
    started = time.time()
    obs = observe_active(
        include_ocr=True,
        include_ui_tree=True,
        include_geometry=True,
        include_topology=False,
        detail_level="overview",
        max_elements=240,
    )
    count = int(obs.get("element_count") or len(obs.get("elements") or []))
    tree = obs.get("attention_tree") or {}
    ok = obs.get("status") == "OK" and tree.get("version") == "foveated_udom_v1" and count <= 60
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "attention", "foveated_overview_payload", status, f"{count} elements", started, metrics=obs.get("metrics"), warnings=obs.get("warnings"), attention_tree=tree)


def check_focused_detail_view(state: AppState) -> None:
    started = time.time()
    target = state.surface_target or state.click_target or state.type_target
    if not target:
        record(state.spec.name, "attention", "focused_detail_view", STATUS_SKIP, "no focus target", started)
        return
    obs = observe_active(
        include_ocr=True,
        include_ui_tree=True,
        include_geometry=True,
        include_topology=False,
        detail_level="detailed",
        focus_ref_id=target["ref_id"],
        max_elements=220,
    )
    warnings = obs.get("warnings") or []
    ok = obs.get("status") == "OK" and bool(obs.get("snapshot_id"))
    status = STATUS_PASS if ok and obs.get("focus_ref_id") else STATUS_WARN if ok else STATUS_FAIL
    summary = f"focus_ref_id={obs.get('focus_ref_id')} warnings={len(warnings)}"
    record(state.spec.name, "attention", "focused_detail_view", status, summary, started, response={"status": obs.get("status"), "focus_ref_id": obs.get("focus_ref_id"), "element_count": obs.get("element_count"), "warnings": warnings, "metrics": obs.get("metrics")})


def check_desktop_discovery(state: AppState) -> None:
    started = time.time()
    desktop = observe_desktop()
    elements = desktop.get("elements") or []
    active = state.active_observe.get("active_window") or {}
    ok = desktop.get("status") == "OK" and desktop_has_app(state.spec, elements, active)
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "desktop", "desktop_discovery", status, f"{len(elements)} desktop elements", started, metrics=desktop.get("metrics"), elements=[compact_element(e) for e in elements[:12]])


def check_find_element_round_trip(state: AppState) -> None:
    started = time.time()
    target = state.click_target or state.type_target or state.surface_target
    label = label_of(target or {})
    if not target or not label:
        record(state.spec.name, "grounding", "find_element_round_trip", STATUS_SKIP, "no labeled target", started)
        return
    resp = post(
        "/v1/ui/find_element",
        {
            "job_id": JOB_ID,
            "snapshot_id": state.active_observe.get("snapshot_id"),
            "text": label[:80],
        },
    )
    ok = resp.get("status") in {"OK", "AMBIGUOUS"} and int(resp.get("matches_count") or 0) >= 1
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "grounding", "find_element_round_trip", status, f"{resp.get('status')} matches={resp.get('matches_count')}", started, response=resp, target=compact_element(target))


def check_wait_window_active(state: AppState) -> None:
    started = time.time()
    title = (state.active_observe.get("active_window") or {}).get("title") or ""
    if not title:
        record(state.spec.name, "verify", "wait_window_active", STATUS_SKIP, "active window has no title", started)
        return
    resp = post(
        "/v1/ui/wait_condition",
        {
            "job_id": JOB_ID,
            "condition": "window_active",
            "window_title": title[:80],
            "timeout_ms": 1800,
            "poll_interval_ms": 250,
            "mode": "active_window",
        },
    )
    ok = resp.get("status") == "OK" and resp.get("matched") is True
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "verify", "wait_window_active", status, resp.get("summary", ""), started, response=resp)


def check_verify_window_active(state: AppState) -> None:
    started = time.time()
    title = (state.active_observe.get("active_window") or {}).get("title") or ""
    if not title:
        record(state.spec.name, "verify", "verify_window_active", STATUS_SKIP, "active window has no title", started)
        return
    resp = post(
        "/v1/ui/verify",
        {
            "job_id": JOB_ID,
            "mode": "window_active",
            "window_title": title[:80],
            "create_new_snapshot": True,
        },
    )
    ok = resp.get("status") == "OK" and resp.get("passed") is True
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "verify", "verify_window_active", status, resp.get("summary", ""), started, response=resp)


def check_engine_context_compact(state: AppState) -> None:
    started = time.time()
    resp = post(
        "/v1/ui/engine/context",
        {
            "job_id": JOB_ID,
            "snapshot_id": state.active_observe.get("snapshot_id"),
            "compact": True,
            "max_elements": 12,
            "include_memory": True,
            "include_trace_summary": True,
        },
    )
    frame = resp.get("context_frame") or {}
    compact = frame.get("compact_elements") or []
    ok = resp.get("status") == "OK" and len(compact) <= 12 and bool(frame.get("snapshot_id"))
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "engine", "engine_context_compact", status, f"{len(compact)} compact elements", started, response=resp)


def check_engine_assistive_plan(state: AppState) -> None:
    started = time.time()
    target = choose_engine_target(state)
    if not target:
        record(state.spec.name, "engine", "engine_assistive_plan", STATUS_SKIP, "no engine target", started)
        return
    label, role = target
    body = {
        "job_id": JOB_ID,
        "snapshot_id": state.active_observe.get("snapshot_id"),
        "mode": "assistive",
        "return_context": True,
        "return_trace": True,
        "goal": {
            "objective": f"click {label}",
            "target_text": label,
            "target_role": role or None,
            "risk_tolerance": "low",
        },
        "budget": {
            "max_steps": 1,
            "max_actions": 1,
            "timeout_ms": 6000,
            "observe_budget_ms": 2000,
            "action_budget_ms": 1500,
            "allow_ocr": True,
            "allow_ui_tree": True,
            "allow_dom": True,
            "allow_heal": False,
            "allow_seek": False,
            "allow_retries": False,
        },
    }
    resp = post("/v1/ui/engine/step", body)
    state.engine_trace_id = resp.get("trace_id")
    candidates = resp.get("candidates") or []
    ok = resp.get("status") in {"OK", "AMBIGUOUS"} and len(candidates) >= 1 and resp.get("action_taken") is None
    if ok:
        status = STATUS_PASS
    elif state.spec.denylisted or state.spec.allow_no_action:
        status = STATUS_WARN
    else:
        status = STATUS_FAIL
    record(state.spec.name, "engine", "engine_assistive_plan", status, f"{resp.get('status')} candidates={len(candidates)}", started, response=resp)


def check_engine_diagnose_trace(state: AppState) -> None:
    started = time.time()
    if not state.engine_trace_id:
        record(state.spec.name, "engine", "engine_diagnose_trace", STATUS_SKIP, "no trace_id", started)
        return
    resp = post(
        "/v1/ui/engine/diagnose",
        {
            "job_id": JOB_ID,
            "trace_id": state.engine_trace_id,
            "snapshot_id": state.active_observe.get("snapshot_id"),
        },
    )
    ok = resp.get("status") == "OK" and bool(resp.get("safe_next_tool"))
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "engine", "engine_diagnose_trace", status, f"root={resp.get('root_cause')} next={resp.get('safe_next_tool')}", started, response=resp)


def check_stale_snapshot_block(state: AppState) -> None:
    started = time.time()
    resp = post(
        "/v1/ui/click_element",
        {
            "job_id": JOB_ID,
            "snapshot_id": "snap_missing_for_matrix",
            "ref_id": "e1",
            "dry_run": True,
            "verify": False,
        },
    )
    ok = resp.get("status") == "FAILED" and resp.get("error_code") == "STALE_SNAPSHOT"
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "validation", "stale_snapshot_block", status, resp.get("summary", ""), started, response=resp)


def check_invalid_ref_block(state: AppState) -> None:
    started = time.time()
    if not state.active_observe.get("snapshot_id"):
        record(state.spec.name, "validation", "invalid_ref_block", STATUS_SKIP, "no snapshot", started)
        return
    resp = post(
        "/v1/ui/click_element",
        {
            "job_id": JOB_ID,
            "snapshot_id": state.active_observe.get("snapshot_id"),
            "ref_id": "e999999",
            "dry_run": True,
            "verify": False,
        },
    )
    ok = resp.get("status") == "FAILED" and resp.get("error_code") == "TARGET_NOT_FOUND"
    status = STATUS_PASS if ok else STATUS_FAIL
    record(state.spec.name, "validation", "invalid_ref_block", status, resp.get("summary", ""), started, response=resp)


APP_CHECKS: List[Callable[[AppState], None]] = [
    check_active_window_identity,
    check_window_inventory_metadata,
    check_standard_observe_contract,
    check_udom_density_and_roles,
    check_ref_id_and_geometry_integrity,
    check_action_target_selection,
    check_dry_run_click_element,
    check_relative_click_validation,
    check_action_chain_dry_run,
    check_drag_within_dry_run,
    check_foveated_overview_payload,
    check_focused_detail_view,
    check_desktop_discovery,
    check_find_element_round_trip,
    check_wait_window_active,
    check_verify_window_active,
    check_engine_context_compact,
    check_engine_assistive_plan,
    check_engine_diagnose_trace,
    check_stale_snapshot_block,
    check_invalid_ref_block,
]


def run_app(spec: AppSpec) -> None:
    print(f"\n[{spec.name}] {spec.category}")
    started = time.time()
    focus = focus_or_launch(spec)
    focus_status = focus.get("status")
    if focus_status != "OK":
        status = STATUS_FAIL if spec.required else STATUS_SKIP
        record(spec.name, "window", "focus_or_launch", status, f"focus={focus_status}", started, focus=focus)
        for check in APP_CHECKS:
            record(spec.name, "app", check.__name__.replace("check_", ""), STATUS_SKIP, "app not focusable")
        return

    record(spec.name, "window", "focus_or_launch", STATUS_PASS, "focused", started, focus=focus)
    state = AppState(spec=spec, focus_response=focus)

    observe_started = time.time()
    try:
        state.active_observe = observe_active()
    except Exception as exc:
        record(spec.name, "observe", "initial_observe", STATUS_FAIL, str(exc), observe_started)
        for check in APP_CHECKS:
            record(spec.name, "app", check.__name__.replace("check_", ""), STATUS_SKIP, "initial observe failed")
        return
    record(spec.name, "observe", "initial_observe", STATUS_PASS if state.active_observe.get("status") == "OK" else STATUS_FAIL, f"status={state.active_observe.get('status')} elements={state.active_observe.get('element_count')}", observe_started, response={"status": state.active_observe.get("status"), "snapshot_id": state.active_observe.get("snapshot_id"), "metrics": state.active_observe.get("metrics"), "warnings": state.active_observe.get("warnings")})

    for check in APP_CHECKS:
        try:
            check(state)
        except requests.RequestException as exc:
            record(spec.name, "http", check.__name__.replace("check_", ""), STATUS_FAIL, str(exc))
        except Exception as exc:
            record(spec.name, "exception", check.__name__.replace("check_", ""), STATUS_FAIL, f"{type(exc).__name__}: {exc}")


def check_mcp_tool_surface() -> None:
    started = time.time()
    try:
        from mcp_sse_router import get_mcp_tools_list
    except Exception as exc:
        record("GLOBAL", "mcp", "mcp_tool_surface_import", STATUS_FAIL, str(exc), started)
        return

    tools = get_mcp_tools_list()
    names = {tool.get("name") for tool in tools}
    expected = {
        "ui.observe",
        "ui.find_element",
        "ui.click_element",
        "ui.drag_within",
        "ui.draw_line",
        "ui.action_chain",
        "ui.type_text",
        "ui.wait_condition",
        "ui.verify",
        "ui.scroll",
        "ui.focus_window",
        "ui.list_windows",
        "ui.engine.step",
        "ui.engine.run",
        "ui.engine.context",
        "ui.engine.debug_trace",
        "ui.engine.diagnose",
        "ui.engine.reset_context",
    }
    missing = sorted(expected - names)
    record("GLOBAL", "mcp", "mcp_tool_surface_presence", STATUS_PASS if not missing else STATUS_FAIL, f"missing={missing}", started, missing=missing, count=len(tools))

    tool_by_name = {tool.get("name"): tool for tool in tools}
    observe_props = (((tool_by_name.get("ui.observe") or {}).get("inputSchema") or {}).get("properties") or {})
    observe_expected = {"focus_ref_id", "detail_level", "token_budget", "include_browser_dom", "include_geometry"}
    observe_missing = sorted(observe_expected - set(observe_props))
    record("GLOBAL", "mcp", "mcp_observe_foveated_schema", STATUS_PASS if not observe_missing else STATUS_FAIL, f"missing={observe_missing}", evidence={"properties": sorted(observe_props)})

    raw_coord_violations = []
    for name in ("ui.click_element", "ui.drag_within", "ui.draw_line", "ui.action_chain"):
        props = (((tool_by_name.get(name) or {}).get("inputSchema") or {}).get("properties") or {})
        raw = sorted(set(props) & {"x", "y", "from_x", "from_y", "to_x", "to_y"})
        if raw:
            raw_coord_violations.append({"tool": name, "raw_fields": raw})
    record("GLOBAL", "mcp", "mcp_no_raw_coordinates_new_tools", STATUS_PASS if not raw_coord_violations else STATUS_FAIL, f"violations={len(raw_coord_violations)}", violations=raw_coord_violations)


def app_specs() -> List[AppSpec]:
    home_name = os.path.basename(os.path.expanduser("~"))
    return [
        AppSpec(
            app_id="notepad",
            name="Notepad",
            category="native_text",
            required=True,
            launch=lambda: subprocess.Popen(["notepad.exe"]),
            focus_titles=["Notepad"],
            focus_processes=["Notepad.exe"],
            expected_title_tokens=["Notepad"],
            expected_processes=["Notepad.exe"],
            min_elements=10,
        ),
        AppSpec(
            app_id="calculator",
            name="Calculator",
            category="uwp_grid",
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
            category="uwp_settings",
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
            category="browser",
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
            category="file_manager",
            required=True,
            launch=launch_explorer,
            focus_titles=["File Explorer", "Home", "Desktop", home_name],
            focus_processes=["explorer.exe"],
            expected_title_tokens=["File Explorer", "Home", "Desktop", home_name],
            expected_processes=["explorer.exe"],
            min_elements=6,
        ),
        AppSpec(
            app_id="paint",
            name="Paint",
            category="canvas",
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
            category="classic_panel",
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
            category="system_monitor",
            required=False,
            launch=lambda: subprocess.Popen(["taskmgr.exe"]),
            focus_titles=["Task Manager"],
            focus_processes=["Taskmgr.exe"],
            expected_title_tokens=["Task Manager"],
            expected_processes=["Taskmgr.exe"],
            min_elements=4,
            allow_no_action=True,
        ),
        AppSpec(
            app_id="charmap",
            name="Character Map",
            category="classic_grid",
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
            category="screen_tool",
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
            category="terminal",
            required=False,
            launch=launch_cmd,
            focus_titles=["BackendOS Test CMD", "Command Prompt"],
            focus_processes=["cmd.exe"],
            expected_title_tokens=["BackendOS Test CMD", "Command Prompt"],
            expected_processes=["cmd.exe"],
            min_elements=1,
            allow_no_action=True,
        ),
        AppSpec(
            app_id="powershell",
            name="PowerShell",
            category="terminal",
            required=False,
            launch=launch_powershell,
            focus_titles=["BackendOS Test PowerShell", "Windows PowerShell"],
            focus_processes=["powershell.exe"],
            expected_title_tokens=["BackendOS Test PowerShell", "Windows PowerShell"],
            expected_processes=["powershell.exe"],
            min_elements=1,
            allow_no_action=True,
        ),
        AppSpec(
            app_id="terminal",
            name="Windows Terminal",
            category="terminal",
            required=False,
            launch=launch_terminal,
            focus_titles=["BackendOS Test Terminal", "Windows Terminal"],
            focus_processes=["WindowsTerminal.exe", "wt.exe"],
            expected_title_tokens=["BackendOS Test Terminal", "Windows Terminal"],
            expected_processes=["WindowsTerminal.exe", "wt.exe"],
            min_elements=1,
            allow_no_action=True,
        ),
        AppSpec(
            app_id="wordpad",
            name="WordPad",
            category="rich_text",
            required=False,
            launch=launch_wordpad,
            focus_titles=["WordPad"],
            focus_processes=["wordpad.exe", "write.exe"],
            expected_title_tokens=["WordPad"],
            expected_processes=["wordpad.exe", "write.exe"],
            min_elements=8,
        ),
        AppSpec(
            app_id="winver",
            name="About Windows",
            category="dialog",
            required=False,
            launch=lambda: subprocess.Popen(["winver.exe"]),
            focus_titles=["About Windows"],
            focus_processes=["winver.exe"],
            expected_title_tokens=["About Windows"],
            expected_processes=["winver.exe"],
            min_elements=2,
        ),
        AppSpec(
            app_id="internet_properties",
            name="Internet Properties",
            category="classic_dialog",
            required=False,
            launch=launch_control_applet("inetcpl.cpl"),
            focus_titles=["Internet Properties"],
            expected_title_tokens=["Internet Properties"],
            expected_processes=["rundll32.exe", "control.exe"],
            min_elements=8,
        ),
        AppSpec(
            app_id="date_time",
            name="Date and Time",
            category="classic_dialog",
            required=False,
            launch=launch_control_applet("timedate.cpl"),
            focus_titles=["Date and Time"],
            expected_title_tokens=["Date and Time"],
            expected_processes=["rundll32.exe", "control.exe"],
            min_elements=6,
        ),
        AppSpec(
            app_id="sound",
            name="Sound",
            category="classic_dialog",
            required=False,
            launch=launch_control_applet("mmsys.cpl"),
            focus_titles=["Sound"],
            expected_title_tokens=["Sound"],
            expected_processes=["rundll32.exe", "control.exe"],
            min_elements=6,
        ),
        AppSpec(
            app_id="programs_features",
            name="Programs and Features",
            category="classic_panel",
            required=False,
            launch=launch_control_applet("appwiz.cpl"),
            focus_titles=["Programs and Features"],
            expected_title_tokens=["Programs and Features", "Uninstall or change a program"],
            expected_processes=["explorer.exe", "control.exe"],
            min_elements=6,
        ),
    ]


def select_specs(args: argparse.Namespace) -> List[AppSpec]:
    specs = app_specs()
    if args.apps:
        wanted = {item.strip().lower() for item in args.apps.split(",") if item.strip()}
        specs = [spec for spec in specs if spec.app_id.lower() in wanted or spec.name.lower() in wanted]
    if args.required_only:
        specs = [spec for spec in specs if spec.required]
    if args.max_apps:
        specs = specs[: args.max_apps]
    return specs


def write_results() -> Path:
    totals = {
        "total": len(RESULTS),
        "passed": sum(1 for r in RESULTS if r.status == STATUS_PASS),
        "failed": sum(1 for r in RESULTS if r.status == STATUS_FAIL),
        "skipped": sum(1 for r in RESULTS if r.status == STATUS_SKIP),
        "warned": sum(1 for r in RESULTS if r.status == STATUS_WARN),
    }
    denominator = max(1, totals["total"] - totals["skipped"])
    payload = {
        "base_url": BASE_URL,
        "job_id": JOB_ID,
        "totals": {
            **totals,
            "pass_rate_excluding_skips": round(totals["passed"] / denominator * 100.0, 1),
        },
        "cases": [result.__dict__ for result in RESULTS],
    }
    output = Path(__file__).with_name("test_ui_multi_app_matrix_results.json")
    with output.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return output


def print_summary(output: Path) -> None:
    totals = {
        "total": len(RESULTS),
        "passed": sum(1 for r in RESULTS if r.status == STATUS_PASS),
        "failed": sum(1 for r in RESULTS if r.status == STATUS_FAIL),
        "skipped": sum(1 for r in RESULTS if r.status == STATUS_SKIP),
        "warned": sum(1 for r in RESULTS if r.status == STATUS_WARN),
    }
    denominator = max(1, totals["total"] - totals["skipped"])
    print("\n" + "=" * 80)
    print("SUMMARY")
    print("=" * 80)
    print(json.dumps({**totals, "pass_rate_excluding_skips": round(totals["passed"] / denominator * 100.0, 1)}, indent=2))
    failures = [r for r in RESULTS if r.status == STATUS_FAIL]
    warnings = [r for r in RESULTS if r.status == STATUS_WARN]
    if failures:
        print("\nFAILURES")
        for failure in failures:
            print(f"  {failure.case_id} {failure.app} / {failure.check}: {failure.summary}")
    if warnings:
        print("\nWARNINGS")
        for warning in warnings[:30]:
            print(f"  {warning.case_id} {warning.app} / {warning.check}: {warning.summary}")
    print(f"\n[OUTPUT] {output}")


def main(args: argparse.Namespace) -> int:
    print("=" * 80)
    print("Backend-OS real-app computer-use UX matrix")
    print("=" * 80)
    setup_job()
    print(f"job_id={JOB_ID}")
    check_mcp_tool_surface()
    specs = select_specs(args)
    print(f"apps={len(specs)}")
    for spec in specs:
        run_app(spec)
    output = write_results()
    print_summary(output)
    return 1 if any(r.status == STATUS_FAIL for r in RESULTS) else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run broad real-app UI computer-use UX matrix.")
    parser.add_argument("--url", type=str, default=BASE_URL, help="Backend base URL")
    parser.add_argument("--apps", type=str, default="", help="Comma-separated app ids/names to run.")
    parser.add_argument("--required-only", action="store_true", help="Run only required baseline apps.")
    parser.add_argument("--max-apps", type=int, default=0, help="Limit app count for smoke runs.")
    parsed = parser.parse_args()
    BASE_URL = parsed.url.rstrip("/")
    raise SystemExit(main(parsed))
