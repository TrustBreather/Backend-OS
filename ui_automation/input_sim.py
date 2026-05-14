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
    """Type text (Windows)."""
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

def _send_key(key: str) -> bool:
    """Send key (Enter, Esc, Tab, etc.)."""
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
            # Key combination like "Alt+F4"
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
