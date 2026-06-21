"""
UI Computer Use Runtime — Clipboard helper.

Provides safe clipboard read/write/paste using win32clipboard (primary)
or pyperclip (fallback). Sensitive pastes clear the clipboard immediately
after Ctrl+V to minimise exposure.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)


class ClipboardManager:
    """Thread-safe clipboard operations for Windows."""

    # ------------------------------------------------------------------
    # Read / Write / Clear
    # ------------------------------------------------------------------

    def get_text(self) -> Optional[str]:
        try:
            import win32clipboard

            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                    return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass

        # pyperclip fallback
        try:
            import pyperclip  # type: ignore

            return pyperclip.paste()
        except Exception:
            return None

    def set_text(self, text: str) -> bool:
        try:
            import win32clipboard

            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
            return True
        except Exception:
            pass

        try:
            import pyperclip  # type: ignore

            pyperclip.copy(text)
            return True
        except Exception:
            return False

    def clear(self) -> None:
        try:
            import win32clipboard

            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            try:
                import pyperclip  # type: ignore

                pyperclip.copy("")
            except Exception:
                pass

    # ------------------------------------------------------------------
    # High-level paste
    # ------------------------------------------------------------------

    def paste_text(
        self,
        text: str,
        sensitive: bool = False,
        restore_previous: bool = True,
    ) -> bool:
        """
        Place *text* in the clipboard and send Ctrl+V.

        Parameters
        ----------
        text:             The string to paste.
        sensitive:        If True, clipboard is cleared after paste and previous
                          content is NOT restored (security measure).
        restore_previous: If True and not sensitive, restores the previous
                          clipboard content after paste.
        """
        old_text: Optional[str] = None
        if restore_previous and not sensitive:
            try:
                old_text = self.get_text()
            except Exception:
                old_text = None

        if not self.set_text(text):
            logger.warning("[clipboard] set_text failed — paste aborted")
            return False

        ok = self._send_ctrl_v()

        # Brief pause to allow application to consume clipboard
        time.sleep(0.08)

        if sensitive:
            self.clear()
        elif restore_previous and old_text is not None:
            self.set_text(old_text)

        return ok

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _send_ctrl_v() -> bool:
        try:
            import pyautogui  # type: ignore

            pyautogui.hotkey("ctrl", "v")
            return True
        except ImportError:
            pass

        try:
            import win32api
            import win32con

            win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
            win32api.keybd_event(ord("V"), 0, 0, 0)
            time.sleep(0.02)
            win32api.keybd_event(ord("V"), 0, win32con.KEYEVENTF_KEYUP, 0)
            win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
            return True
        except Exception as exc:
            logger.warning(f"[clipboard] Ctrl+V failed: {exc}")
            return False


# Module-level singleton
CLIPBOARD = ClipboardManager()
