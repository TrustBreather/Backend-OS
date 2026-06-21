"""
UI Computer Use Runtime — Action executor.

Wraps low-level input primitives (mouse click, scroll, keyboard, clipboard)
into higher-level action functions used by the API handlers.
"""
from __future__ import annotations

import logging
import time
from typing import Literal, Optional

from .clipboard import CLIPBOARD

logger = logging.getLogger(__name__)

ButtonLiteral = Literal["left", "right", "middle"]
ClickTypeLiteral = Literal["single", "double"]


# ---------------------------------------------------------------------------
# Mouse
# ---------------------------------------------------------------------------


def move_mouse(x: int, y: int) -> None:
    """Move mouse cursor to (x, y) without clicking."""
    try:
        import pyautogui  # type: ignore

        pyautogui.moveTo(x, y)
    except ImportError:
        try:
            import win32api

            win32api.SetCursorPos((x, y))
        except Exception as exc:
            logger.debug(f"[action_executor] move_mouse failed: {exc}")


def click_at(
    x: int,
    y: int,
    button: ButtonLiteral = "left",
    click_type: ClickTypeLiteral = "single",
) -> bool:
    """
    Click at absolute screen coordinates (x, y).
    Supports single / double clicks and left / right / middle buttons.
    """
    try:
        from ui_automation.input_sim import _click_at  # type: ignore

        if click_type == "double":
            ok = _click_at(x, y, button=button)
            time.sleep(0.05)
            ok = _click_at(x, y, button=button) and ok
        else:
            ok = _click_at(x, y, button=button)
        return bool(ok)
    except Exception as exc:
        logger.warning(f"[action_executor] click_at failed: {exc}")
        return False


def scroll_at(
    x: Optional[int],
    y: Optional[int],
    direction: Literal["up", "down", "left", "right"] = "down",
    amount: int = 5,
) -> bool:
    """Scroll mouse wheel at (x, y). amount is number of wheel 'clicks'."""
    if x is not None and y is not None:
        move_mouse(x, y)

    try:
        import pyautogui  # type: ignore

        delta = amount if direction == "up" else -amount
        pyautogui.scroll(delta)
        return True
    except ImportError:
        pass

    try:
        import win32api
        import win32con

        delta = 120 * (amount if direction == "up" else -amount)
        if x is not None and y is not None:
            win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, x, y, delta, 0)
        else:
            pos = win32api.GetCursorPos()
            win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, pos[0], pos[1], delta, 0)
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
