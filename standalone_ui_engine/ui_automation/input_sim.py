def _focus_window_by_title(title_pattern: str) -> bool:
    """Find and focus window by title pattern (Windows)."""
    try:
        import win32gui
        import win32con
        
        def enum_windows_callback(hwnd, windows):
            if win32gui.IsWindowVisible(hwnd):
                window_title = win32gui.GetWindowText(hwnd)
                if title_pattern.lower() in window_title.lower():
                    windows.append((hwnd, window_title))
            return True
        
        windows = []
        win32gui.EnumWindows(enum_windows_callback, windows)
        
        if windows:
            hwnd, _ = windows[0]  # Take first match
            # Bring to front
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            win32gui.BringWindowToTop(hwnd)
            return True
        return False
    except ImportError:
        return False
    except Exception:
        return False

def _focus_window_by_hwnd(hwnd: int) -> bool:
    """Focus window by handle (Windows)."""
    try:
        import win32gui
        import win32con
        if win32gui.IsWindow(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            win32gui.BringWindowToTop(hwnd)
            return True
        return False
    except ImportError:
        return False
    except Exception:
        return False

def _click_at(x: int, y: int, button: str = "left") -> bool:
    """Click at coordinates (Windows)."""
    try:
        import pyautogui
        if button == "left":
            pyautogui.click(x, y)
        elif button == "right":
            pyautogui.rightClick(x, y)
        elif button == "middle":
            pyautogui.middleClick(x, y)
        return True
    except ImportError:
        # Fallback: use win32api
        try:
            import win32api
            import win32con
            win32api.SetCursorPos((x, y))
            if button == "left":
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, x, y, 0, 0)
            elif button == "right":
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, x, y, 0, 0)
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, x, y, 0, 0)
            return True
        except:
            return False
    except Exception:
        return False

def _type_text(text: str, delay_ms: int = 50) -> bool:
    """Type text (Windows). Uses clipboard paste for Unicode/non-ASCII strings."""
    # Detect if text contains non-ASCII characters (e.g. Vietnamese, CJK)
    has_unicode = any(ord(c) > 127 for c in text)

    if has_unicode:
        # Clipboard-based paste: reliable for all Unicode, avoids keybd_event issues
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
            # Paste via Ctrl+V
            try:
                import pyautogui
                pyautogui.hotkey("ctrl", "v")
            except ImportError:
                import win32api, win32con
                win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
                win32api.keybd_event(ord('V'), 0, 0, 0)
                win32api.keybd_event(ord('V'), 0, win32con.KEYEVENTF_KEYUP, 0)
                win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
            return True
        except Exception:
            pass  # Fall through to pyautogui.write (best-effort)

    try:
        import pyautogui
        pyautogui.write(text, interval=delay_ms / 1000.0)
        return True
    except ImportError:
        # Fallback: use win32api
        try:
            import win32api
            import win32con
            import time
            for char in text:
                vk = win32api.VkKeyScan(char)
                if vk != -1:
                    vk_code = vk & 0xFF
                    shift_state = (vk >> 8) & 0xFF
                    
                    # Press modifier keys if needed
                    if shift_state & 1:  # SHIFT
                        win32api.keybd_event(win32con.VK_SHIFT, 0, 0, 0)
                    if shift_state & 2:  # CTRL
                        win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
                    if shift_state & 4:  # ALT
                        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
                    
                    # Press the key
                    win32api.keybd_event(vk_code, 0, 0, 0)
                    time.sleep(delay_ms / 1000.0)
                    win32api.keybd_event(vk_code, 0, win32con.KEYEVENTF_KEYUP, 0)
                    
                    # Release modifier keys
                    if shift_state & 4:  # ALT
                        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
                    if shift_state & 2:  # CTRL
                        win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
                    if shift_state & 1:  # SHIFT
                        win32api.keybd_event(win32con.VK_SHIFT, 0, win32con.KEYEVENTF_KEYUP, 0)
            return True
        except:
            return False
    except Exception:
        return False

def _normalize_key(key: str) -> str:
    """Normalize key strings to pyautogui-compatible format.
    
    Supported input formats:
      - ^s, ^c, ^v, ^z, ^a     (caret-notation Ctrl shortcuts)
      - {VK_ESCAPE}, {ESC}      (brace VK notation)
      - Ctrl+S, Alt+F4          (human-readable combos)
      - enter, esc, tab         (direct pyautogui names)
    """
    k = key.strip()
    # Exact alias table (case-insensitive lookup)
    aliases = {
        # Caret-notation Ctrl shortcuts
        "^a": "ctrl+a", "^c": "ctrl+c", "^v": "ctrl+v", "^x": "ctrl+x",
        "^z": "ctrl+z", "^y": "ctrl+y", "^s": "ctrl+s", "^f": "ctrl+f",
        "^w": "ctrl+w", "^t": "ctrl+t", "^n": "ctrl+n", "^r": "ctrl+r",
        # VK brace notation
        "{vk_escape}": "esc", "{esc}": "esc",
        "{vk_return}": "enter", "{enter}": "enter", "{return}": "enter",
        "{vk_tab}": "tab", "{tab}": "tab",
        "{vk_space}": "space", "{space}": "space",
        "{vk_back}": "backspace", "{backspace}": "backspace",
        "{vk_delete}": "delete", "{del}": "delete", "{delete}": "delete",
        "{vk_left}": "left", "{vk_right}": "right",
        "{vk_up}": "up", "{vk_down}": "down",
        "{vk_home}": "home", "{vk_end}": "end",
        "{vk_prior}": "pageup", "{vk_next}": "pagedown",
        # Plain name aliases
        "escape": "esc",
        "return": "enter",
    }
    normalized = aliases.get(k.lower(), k)
    return normalized


def _send_key(key: str) -> bool:
    """Send key (Enter, Esc, Tab, Ctrl+S, ^s, {VK_ESCAPE}, etc.)."""
    key = _normalize_key(key)
    try:
        import pyautogui
        key_map = {
            "Enter": "enter",
            "Esc": "escape",
            "Tab": "tab",
            "Space": "space",
            "Backspace": "backspace",
            "Delete": "delete",
            "Alt+F4": ["alt", "f4"],
        }
        if key in key_map:
            mapped = key_map[key]
            if isinstance(mapped, list):
                # Key combination - use hotkey
                pyautogui.hotkey(*[k.lower() for k in mapped])
            else:
                # Single key - use press
                pyautogui.press(mapped)
            return True
        elif "+" in key:
            # Key combination like "Ctrl+S" or "ctrl+s"
            keys = [k.strip().lower() for k in key.split("+")]
            pyautogui.hotkey(*keys)
            return True
        else:
            pyautogui.press(key.lower())
            return True
    except ImportError:
        # Fallback: use win32api
        try:
            import win32api
            import win32con
            vk_map = {
                "enter": win32con.VK_RETURN,
                "esc": win32con.VK_ESCAPE,
                "escape": win32con.VK_ESCAPE,
                "tab": win32con.VK_TAB,
                "space": win32con.VK_SPACE,
                "backspace": win32con.VK_BACK,
                "delete": win32con.VK_DELETE,
                # Keep original capitalised versions for backward compat
                "Enter": win32con.VK_RETURN,
                "Esc": win32con.VK_ESCAPE,
                "Tab": win32con.VK_TAB,
                "Space": win32con.VK_SPACE,
                "Backspace": win32con.VK_BACK,
                "Delete": win32con.VK_DELETE,
            }
            if key in vk_map:
                win32api.keybd_event(vk_map[key], 0, 0, 0)
                win32api.keybd_event(vk_map[key], 0, win32con.KEYEVENTF_KEYUP, 0)
                return True
            return False
        except:
            return False
    except Exception:
        return False
