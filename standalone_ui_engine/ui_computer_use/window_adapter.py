"""
UI Computer Use Runtime — Window adapter.

Provides platform-neutral functions for querying and focusing windows.
Uses pywin32 (already a project dependency) internally.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from typing import Dict, List, Optional

from .errors import UIError
from .models import ActiveWindowCU, Rect, WindowIdentityCU, WindowLeaseCU

logger = logging.getLogger(__name__)
_LEASE_TTL_SEC = 900.0
_WINDOW_LEASES: Dict[str, WindowLeaseCU] = {}
_LEASE_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _hwnd_to_str(hwnd: int) -> str:
    return hex(hwnd)


def _win32_process_name_for_hwnd(hwnd: int) -> Optional[str]:
    try:
        import win32gui
        import win32process
        import win32api
        import win32con

        if not win32gui.IsWindow(hwnd):
            return None
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        try:
            handle = win32api.OpenProcess(
                win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid
            )
            try:
                exe_path = win32process.GetModuleFileNameEx(handle, 0)
            finally:
                try:
                    win32api.CloseHandle(handle)
                except Exception:
                    pass
            if exe_path:
                return os.path.basename(exe_path)
        except Exception:
            pass
        try:
            import psutil  # type: ignore

            return psutil.Process(pid).name()
        except Exception:
            return None
    except Exception:
        return None


def _win32_activate_hwnd(hwnd: int) -> bool:
    try:
        import win32gui
        import win32con

        if not win32gui.IsWindow(hwnd):
            return False

        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(hwnd)
            return win32gui.GetForegroundWindow() == hwnd
        except Exception:
            pass

        try:
            win32gui.BringWindowToTop(hwnd)
        except Exception:
            pass

        # Windows can block SetForegroundWindow from a service/helper process.
        # A title-bar click is the same user-visible activation path an operator uses.
        try:
            import win32api

            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if right <= left or bottom <= top:
                return False
            x = max(left + 12, min(left + 120, right - 12))
            y = max(top + 8, min(top + 18, bottom - 8))
            win32api.SetCursorPos((x, y))
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
            time.sleep(0.03)
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, x, y, 0, 0)
            time.sleep(0.12)
            return win32gui.GetForegroundWindow() == hwnd
        except Exception:
            return False
    except Exception as exc:
        logger.debug(f"[window_adapter] activate window error: {exc}")
        return False


def _win32_get_active_window() -> Optional[ActiveWindowCU]:
    try:
        import win32gui
        import win32process
        import win32api
        import win32con

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None

        title = win32gui.GetWindowText(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)

        rect_raw = win32gui.GetWindowRect(hwnd)  # (left, top, right, bottom)
        rect = Rect(
            x=rect_raw[0],
            y=rect_raw[1],
            width=rect_raw[2] - rect_raw[0],
            height=rect_raw[3] - rect_raw[1],
        )

        process_name = _win32_process_name_for_hwnd(hwnd)

        return ActiveWindowCU(
            title=title or None,
            process_name=process_name,
            pid=pid,
            hwnd=_hwnd_to_str(hwnd),
            rect=rect,
            is_active=True,
        )
    except ImportError:
        logger.debug("[window_adapter] pywin32 not available, falling back to uia module")
        return _uia_fallback_active_window()
    except Exception as exc:
        logger.debug(f"[window_adapter] get_active_window error: {exc}")
        return None


def _uia_fallback_active_window() -> Optional[ActiveWindowCU]:
    """Fallback using the existing _get_active_window_info from ui_automation.uia."""
    try:
        from ui_automation.uia import _get_active_window_info  # type: ignore

        info = _get_active_window_info()
        if not info:
            return None
        rect_raw = info.get("rect")
        rect = None
        if rect_raw and len(rect_raw) == 4:
            rect = Rect(x=rect_raw[0], y=rect_raw[1], width=rect_raw[2], height=rect_raw[3])
        exe = info.get("exe")
        process_name = os.path.basename(exe) if exe else None
        return ActiveWindowCU(
            title=info.get("title"),
            pid=info.get("pid"),
            process_name=process_name,
            rect=rect,
            is_active=True,
        )
    except Exception:
        return None


def _win32_enum_windows(include_hidden: bool, include_minimized: bool) -> List[ActiveWindowCU]:
    try:
        import win32gui
        import win32process
        import win32con
        import os

        windows: List[ActiveWindowCU] = []

        def _cb(hwnd, _):
            try:
                if not include_hidden and not win32gui.IsWindowVisible(hwnd):
                    return True
                style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
                is_minimized = bool(style & win32con.WS_MINIMIZE)
                if not include_minimized and is_minimized:
                    return True

                title = win32gui.GetWindowText(hwnd)
                if not title:
                    return True  # skip untitled

                rect_raw = win32gui.GetWindowRect(hwnd)
                rect = Rect(
                    x=rect_raw[0],
                    y=rect_raw[1],
                    width=rect_raw[2] - rect_raw[0],
                    height=rect_raw[3] - rect_raw[1],
                )

                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                process_name = _win32_process_name_for_hwnd(hwnd)
                windows.append(
                    ActiveWindowCU(
                        title=title,
                        pid=pid,
                        hwnd=_hwnd_to_str(hwnd),
                        process_name=process_name,
                        rect=rect,
                        is_active=False,
                    )
                )
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        return windows
    except ImportError:
        return []


def _win32_focus_window(
    window_title: Optional[str] = None,
    process_name: Optional[str] = None,
    hwnd_str: Optional[str] = None,
) -> bool:
    try:
        import win32gui
        import win32con

        # Focus by hwnd first
        if hwnd_str:
            try:
                hwnd = int(hwnd_str, 16)
                return _win32_activate_hwnd(hwnd)
            except ValueError:
                pass

        # Enumerate and match by title / process_name
        found_hwnd = None

        def _cb(hwnd, _):
            nonlocal found_hwnd
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd)
            if window_title and window_title.lower() in title.lower():
                found_hwnd = hwnd
                return False  # stop enum
            if process_name:
                current_process = _win32_process_name_for_hwnd(hwnd)
                if current_process and current_process.lower() == process_name.lower():
                    found_hwnd = hwnd
                    return False
            return True

        win32gui.EnumWindows(_cb, None)
        if found_hwnd:
            return _win32_activate_hwnd(found_hwnd)
        return False
    except ImportError:
        # Fallback to existing input_sim helper
        try:
            from ui_automation.input_sim import _focus_window_by_title  # type: ignore

            if window_title:
                return _focus_window_by_title(window_title)
        except Exception:
            pass
        return False
    except Exception as exc:
        logger.debug(f"[window_adapter] focus_window error: {exc}")
        return False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_active_window() -> Optional[ActiveWindowCU]:
    """Return current foreground window info, or None on failure."""
    return _win32_get_active_window()


def list_windows(
    include_hidden: bool = False,
    include_minimized: bool = True,
) -> List[ActiveWindowCU]:
    """Enumerate all top-level windows."""
    return _win32_enum_windows(include_hidden, include_minimized)


def focus_window(
    window_title: Optional[str] = None,
    process_name: Optional[str] = None,
    hwnd: Optional[str] = None,
) -> bool:
    """Bring window to foreground. Returns True on success."""
    return _win32_focus_window(window_title, process_name, hwnd)


def same_window(
    snapshot_window: Optional[ActiveWindowCU],
    current_window: Optional[ActiveWindowCU],
) -> bool:
    """
    Fuzzy comparison: True if both windows likely refer to the same process/window.
    Returns True if either side is None (we can't be sure it changed).
    """
    if snapshot_window is None or current_window is None:
        return True

    # hwnd is the most reliable
    if snapshot_window.hwnd and current_window.hwnd:
        return snapshot_window.hwnd == current_window.hwnd

    # process name match
    if snapshot_window.process_name and current_window.process_name:
        if snapshot_window.process_name.lower() != current_window.process_name.lower():
            return False

    # Title prefix match (first 40 chars)
    if snapshot_window.title and current_window.title:
        return snapshot_window.title[:40].lower() == current_window.title[:40].lower()

    return True


def window_identity(window: ActiveWindowCU) -> WindowIdentityCU:
    payload = {
        "hwnd": (window.hwnd or "").lower(),
        "pid": window.pid,
        "process_name": (window.process_name or "").lower(),
        "title": window.title or "",
        "rect": window.rect.as_list if window.rect else None,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return WindowIdentityCU(
        title=window.title,
        process_name=window.process_name,
        pid=window.pid,
        hwnd=window.hwnd,
        rect=window.rect,
        fingerprint=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    )


def _norm(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def window_matches_identity(target: WindowIdentityCU, current: Optional[ActiveWindowCU]) -> bool:
    if current is None:
        return False

    if target.hwnd:
        return bool(current.hwnd and _norm(target.hwnd) == _norm(current.hwnd))

    if target.pid is not None:
        if current.pid != target.pid:
            return False
        if target.process_name and current.process_name:
            return _norm(target.process_name) == _norm(current.process_name)
        return True

    if target.process_name and current.process_name:
        if _norm(target.process_name) != _norm(current.process_name):
            return False
        if target.title and current.title:
            return _norm(target.title)[:80] == _norm(current.title)[:80]
        return True

    if target.fingerprint:
        return target.fingerprint == window_identity(current).fingerprint

    return False


def window_matches_request(
    window: Optional[ActiveWindowCU],
    window_title: Optional[str] = None,
    process_name: Optional[str] = None,
    hwnd: Optional[str] = None,
) -> bool:
    if window is None or not any([window_title, process_name, hwnd]):
        return False
    if hwnd and _norm(window.hwnd) != _norm(hwnd):
        return False
    if process_name and _norm(window.process_name) != _norm(process_name):
        return False
    if window_title and _norm(window_title) not in _norm(window.title):
        return False
    return True


def _prune_window_leases(now: float) -> None:
    expired = [lease_id for lease_id, lease in _WINDOW_LEASES.items() if lease.expires_at <= now]
    for lease_id in expired:
        _WINDOW_LEASES.pop(lease_id, None)


def create_window_lease(window: ActiveWindowCU, ttl_sec: float = _LEASE_TTL_SEC) -> WindowLeaseCU:
    now = time.time()
    lease = WindowLeaseCU(
        window_lease_id=f"winlease_{uuid.uuid4().hex}",
        target=window_identity(window),
        created_at=now,
        expires_at=now + max(1.0, ttl_sec),
        verified_active=True,
    )
    with _LEASE_LOCK:
        _prune_window_leases(now)
        _WINDOW_LEASES[lease.window_lease_id] = lease
    return lease


def get_window_lease(window_lease_id: Optional[str]) -> Optional[WindowLeaseCU]:
    if not window_lease_id:
        return None
    now = time.time()
    with _LEASE_LOCK:
        _prune_window_leases(now)
        lease = _WINDOW_LEASES.get(window_lease_id)
        if lease and lease.expires_at > now:
            return lease
    return None


def verify_window_lease(
    window_lease_id: Optional[str],
    current_window: Optional[ActiveWindowCU] = None,
) -> WindowLeaseCU:
    lease = get_window_lease(window_lease_id)
    if lease is None:
        raise UIError(
            "WINDOW_NOT_ACTIVE",
            "Window lease is missing or expired. Call ui.focus_window and then ui.observe before acting.",
            suggested_next="call_ui_focus_window_or_ui_observe",
        )

    current = current_window if current_window is not None else get_active_window()
    if current is None:
        raise UIError(
            "WINDOW_NOT_ACTIVE",
            "Cannot verify the active window for this window lease.",
            suggested_next="call_ui_focus_window_or_ui_observe",
        )
    if not window_matches_identity(lease.target, current):
        raise UIError(
            "WINDOW_NOT_ACTIVE",
            "Active window no longer matches the target window lease. Refocus or observe the intended window before acting.",
            suggested_next="call_ui_focus_window_or_ui_observe",
            detail={
                "window_lease_id": lease.window_lease_id,
                "target": lease.target.model_dump(),
                "current": current.model_dump(),
            },
        )
    return lease


def is_point_in_active_window(x: int, y: int, window: Optional[ActiveWindowCU]) -> bool:
    """Check if absolute screen point (x, y) falls within window rect."""
    if window is None or window.rect is None:
        return True  # cannot determine → allow
    return window.rect.contains_point(x, y)
