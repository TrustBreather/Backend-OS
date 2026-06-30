"""
UI Computer Use Runtime — Action executor.

Wraps low-level input primitives (mouse click, scroll, keyboard, clipboard)
into higher-level action functions used by the API handlers.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Callable, Literal, Optional

from .clipboard import CLIPBOARD

logger = logging.getLogger(__name__)

ButtonLiteral = Literal["left", "right", "middle"]
ClickTypeLiteral = Literal["single", "double"]
MotionProfile = Literal["instant", "smooth", "careful"]


# ---------------------------------------------------------------------------
# Mouse
# ---------------------------------------------------------------------------


def _ease_in_out_quad(t: float) -> float:
    t = max(0.0, min(1.0, t))
    if t < 0.5:
        return 2.0 * t * t
    return 1.0 - ((-2.0 * t + 2.0) ** 2) / 2.0


def _duration_seconds(
    duration_ms: int,
    motion_profile: MotionProfile,
    minimum_smooth_ms: int = 0,
    minimum_careful_ms: Optional[int] = None,
) -> float:
    if motion_profile == "instant":
        return 0.0
    requested = max(0, int(duration_ms or 0))
    if motion_profile == "careful":
        floor_ms = minimum_careful_ms if minimum_careful_ms is not None else max(minimum_smooth_ms, 220)
    else:
        floor_ms = minimum_smooth_ms
    return max(requested, floor_ms) / 1000.0


def _pyautogui_tween(pyautogui, motion_profile: MotionProfile) -> Optional[Callable[[float], float]]:
    if motion_profile == "instant":
        return None
    return getattr(pyautogui, "easeInOutQuad", None) or _ease_in_out_quad


def _sleep_ms(delay_ms: int) -> None:
    if delay_ms > 0:
        time.sleep(delay_ms / 1000.0)


def _move_mouse_win32(x: int, y: int, duration_s: float, motion_profile: MotionProfile) -> None:
    import win32api

    if duration_s <= 0.0 or motion_profile == "instant":
        win32api.SetCursorPos((x, y))
        return

    try:
        start_x, start_y = win32api.GetCursorPos()
    except Exception:
        start_x, start_y = x, y

    distance = math.hypot(x - start_x, y - start_y)
    steps = max(4, min(60, int(max(duration_s * 90.0, distance / 24.0))))
    sleep_s = duration_s / steps if steps else 0.0

    for index in range(1, steps + 1):
        t = index / steps
        eased = _ease_in_out_quad(t) if motion_profile in ("smooth", "careful") else t
        cur_x = round(start_x + (x - start_x) * eased)
        cur_y = round(start_y + (y - start_y) * eased)
        win32api.SetCursorPos((cur_x, cur_y))
        if index != steps and sleep_s > 0.0:
            time.sleep(sleep_s)


def move_mouse(
    x: int,
    y: int,
    duration_ms: int = 0,
    motion_profile: MotionProfile = "instant",
) -> None:
    """Move mouse cursor to (x, y) without clicking."""
    duration_s = _duration_seconds(
        duration_ms,
        motion_profile,
        minimum_smooth_ms=100 if duration_ms else 0,
        minimum_careful_ms=220 if duration_ms else 0,
    )
    try:
        import pyautogui  # type: ignore

        if duration_s > 0.0:
            tween = _pyautogui_tween(pyautogui, motion_profile)
            try:
                if tween:
                    pyautogui.moveTo(x, y, duration=duration_s, tween=tween)
                else:
                    pyautogui.moveTo(x, y, duration=duration_s)
            except TypeError:
                pyautogui.moveTo(x, y, duration=duration_s)
        else:
            pyautogui.moveTo(x, y)
        return
    except ImportError:
        pass
    except Exception as exc:
        logger.debug(f"[action_executor] move_mouse pyautogui failed: {exc}")

    try:
        _move_mouse_win32(x, y, duration_s, motion_profile)
    except Exception as exc:
        logger.debug(f"[action_executor] move_mouse failed: {exc}")


def click_at(
    x: int,
    y: int,
    button: ButtonLiteral = "left",
    click_type: ClickTypeLiteral = "single",
    move_duration_ms: int = 0,
    settle_ms: int = 0,
    motion_profile: MotionProfile = "instant",
) -> bool:
    """
    Click at absolute screen coordinates (x, y).
    Supports single / double clicks and left / right / middle buttons.
    """
    try:
        move_mouse(x, y, duration_ms=move_duration_ms, motion_profile=motion_profile)
        _sleep_ms(settle_ms)

        from ui_automation.input_sim import _click_at  # type: ignore

        if click_type == "double":
            ok = _click_at(x, y, button=button)
            time.sleep(0.08)
            ok = _click_at(x, y, button=button) and ok
        else:
            ok = _click_at(x, y, button=button)
        return bool(ok)
    except Exception as exc:
        logger.warning(f"[action_executor] click_at failed: {exc}")
        return False


def mouse_down(
    x: int,
    y: int,
    button: ButtonLiteral = "left",
    move_duration_ms: int = 0,
    settle_ms: int = 0,
    motion_profile: MotionProfile = "instant",
) -> bool:
    """Move to (x, y) and press a mouse button without releasing it."""
    move_mouse(x, y, duration_ms=move_duration_ms, motion_profile=motion_profile)
    _sleep_ms(settle_ms)

    try:
        import pyautogui  # type: ignore

        pyautogui.mouseDown(button=button)
        return True
    except ImportError:
        pass
    except Exception as exc:
        logger.warning(f"[action_executor] mouse_down failed: {exc}")
        return False

    try:
        import win32api
        import win32con

        flag = {
            "left": win32con.MOUSEEVENTF_LEFTDOWN,
            "right": win32con.MOUSEEVENTF_RIGHTDOWN,
            "middle": win32con.MOUSEEVENTF_MIDDLEDOWN,
        }[button]
        win32api.mouse_event(flag, x, y, 0, 0)
        return True
    except Exception as exc:
        logger.warning(f"[action_executor] mouse_down fallback failed: {exc}")
        return False


def mouse_up(
    x: int,
    y: int,
    button: ButtonLiteral = "left",
    move_duration_ms: int = 0,
    settle_ms: int = 0,
    motion_profile: MotionProfile = "instant",
) -> bool:
    """Move to (x, y) and release a mouse button."""
    move_mouse(x, y, duration_ms=move_duration_ms, motion_profile=motion_profile)
    _sleep_ms(settle_ms)

    try:
        import pyautogui  # type: ignore

        pyautogui.mouseUp(button=button)
        return True
    except ImportError:
        pass
    except Exception as exc:
        logger.warning(f"[action_executor] mouse_up failed: {exc}")
        return False

    try:
        import win32api
        import win32con

        flag = {
            "left": win32con.MOUSEEVENTF_LEFTUP,
            "right": win32con.MOUSEEVENTF_RIGHTUP,
            "middle": win32con.MOUSEEVENTF_MIDDLEUP,
        }[button]
        win32api.mouse_event(flag, x, y, 0, 0)
        return True
    except Exception as exc:
        logger.warning(f"[action_executor] mouse_up fallback failed: {exc}")
        return False


def drag_to(
    from_x: int,
    from_y: int,
    to_x: int,
    to_y: int,
    button: ButtonLiteral = "left",
    duration_ms: int = 250,
    move_duration_ms: int = 0,
    settle_ms: int = 0,
    motion_profile: MotionProfile = "instant",
) -> bool:
    """Drag from one absolute screen point to another."""
    drag_duration_s = _duration_seconds(
        duration_ms,
        motion_profile,
        minimum_smooth_ms=240,
        minimum_careful_ms=420,
    )
    try:
        import pyautogui  # type: ignore

        move_mouse(from_x, from_y, duration_ms=move_duration_ms, motion_profile=motion_profile)
        _sleep_ms(settle_ms)
        tween = _pyautogui_tween(pyautogui, motion_profile)
        try:
            if tween:
                pyautogui.dragTo(to_x, to_y, duration=drag_duration_s, button=button, tween=tween)
            else:
                pyautogui.dragTo(to_x, to_y, duration=drag_duration_s, button=button)
        except TypeError:
            pyautogui.dragTo(to_x, to_y, duration=drag_duration_s, button=button)
        return True
    except ImportError:
        pass
    except Exception as exc:
        logger.warning(f"[action_executor] drag_to failed: {exc}")
        return False

    if not mouse_down(
        from_x,
        from_y,
        button=button,
        move_duration_ms=move_duration_ms,
        settle_ms=settle_ms,
        motion_profile=motion_profile,
    ):
        return False
    move_mouse(
        to_x,
        to_y,
        duration_ms=int(drag_duration_s * 1000),
        motion_profile=motion_profile,
    )
    return mouse_up(to_x, to_y, button=button)


def scroll_at(
    x: Optional[int],
    y: Optional[int],
    direction: Literal["up", "down", "left", "right"] = "down",
    amount: int = 5,
    move_duration_ms: int = 0,
    settle_ms: int = 0,
    motion_profile: MotionProfile = "instant",
) -> bool:
    """Scroll mouse wheel at (x, y). amount is number of wheel 'clicks'."""
    if x is not None and y is not None:
        move_mouse(x, y, duration_ms=move_duration_ms, motion_profile=motion_profile)
        _sleep_ms(settle_ms)

    try:
        import pyautogui  # type: ignore

        if direction in ("left", "right"):
            if not hasattr(pyautogui, "hscroll"):
                raise AttributeError("pyautogui.hscroll is not available")
            delta = amount if direction == "right" else -amount
            pyautogui.hscroll(delta)
        else:
            delta = amount if direction == "up" else -amount
            pyautogui.scroll(delta)
        return True
    except ImportError:
        pass
    except Exception as exc:
        logger.debug(f"[action_executor] pyautogui scroll_at failed: {exc}")

    try:
        import win32api
        import win32con

        if direction in ("left", "right") and hasattr(win32con, "MOUSEEVENTF_HWHEEL"):
            flag = win32con.MOUSEEVENTF_HWHEEL
            delta = 120 * (amount if direction == "right" else -amount)
        else:
            flag = win32con.MOUSEEVENTF_WHEEL
            delta = 120 * (amount if direction == "up" else -amount)
        if x is not None and y is not None:
            win32api.mouse_event(flag, x, y, delta, 0)
        else:
            pos = win32api.GetCursorPos()
            win32api.mouse_event(flag, pos[0], pos[1], delta, 0)
        return True
    except Exception as exc:
        logger.warning(f"[action_executor] scroll_at failed: {exc}")
        return False


# ---------------------------------------------------------------------------
# Keyboard
# ---------------------------------------------------------------------------


def send_key(key: str) -> bool:
    """Send a single key or key combination."""
    try:
        from ui_automation.input_sim import _send_key  # type: ignore

        return bool(_send_key(key))
    except Exception as exc:
        logger.warning(f"[action_executor] send_key({key!r}) failed: {exc}")
        return False


def send_hotkey(*keys: str) -> bool:
    """Send a key combination, e.g. send_hotkey('ctrl', 'a')."""
    try:
        import pyautogui  # type: ignore

        pyautogui.hotkey(*[k.lower() for k in keys])
        return True
    except ImportError:
        # Fallback: join with '+' and use send_key
        return send_key("+".join(keys))
    except Exception as exc:
        logger.warning(f"[action_executor] send_hotkey{keys!r} failed: {exc}")
        return False


# ---------------------------------------------------------------------------
# Text input
# ---------------------------------------------------------------------------


def type_via_clipboard(
    text: str,
    sensitive: bool = False,
    restore_previous: bool = True,
) -> bool:
    """
    Type text by pasting from clipboard (reliable for Unicode / Vietnamese).
    Default strategy for ui.type_text.
    """
    return CLIPBOARD.paste_text(text, sensitive=sensitive, restore_previous=restore_previous)


def type_via_keystrokes(text: str, delay_ms: int = 20) -> bool:
    """Type text character-by-character via keyboard simulation."""
    try:
        from ui_automation.input_sim import _type_text  # type: ignore

        return bool(_type_text(text, delay_ms))
    except Exception as exc:
        logger.warning(f"[action_executor] type_via_keystrokes failed: {exc}")
        return False


def clear_field() -> None:
    """Select all + delete content in focused field."""
    send_hotkey("ctrl", "a")
    time.sleep(0.05)
    send_key("delete")
    time.sleep(0.05)
