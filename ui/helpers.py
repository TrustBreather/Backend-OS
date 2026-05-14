from typing import Optional, List, Dict, Any
import logging
import time
import subprocess
import os

from api.models import UIElement

logger = logging.getLogger(__name__)

def _ocr_image_blocks(img_bytes: bytes, lang: str = "eng+vie", max_blocks: int = 500) -> List[Dict[str, Any]]:
    """OCR with bounding boxes. Returns blocks: {text, conf, rect:[x,y,w,h]}."""
    try:
        from PIL import Image
        import io
        import pytesseract
        img = Image.open(io.BytesIO(img_bytes))
        try:
            data = pytesseract.image_to_data(img, lang=lang, output_type=pytesseract.Output.DICT)
        except Exception:
            data = pytesseract.image_to_data(img, lang="eng", output_type=pytesseract.Output.DICT)
        blocks: List[Dict[str, Any]] = []
        n = len(data.get("text", []))
        for i in range(n):
            t = (data["text"][i] or "").strip()
            if not t:
                continue
            try:
                conf = float(data.get("conf", ["-1"])[i])
            except Exception:
                conf = -1.0
            x = int(data["left"][i]); y = int(data["top"][i])
            w = int(data["width"][i]); h = int(data["height"][i])
            blocks.append({"text": t, "conf": conf, "rect": [x, y, w, h]})
            if len(blocks) >= max_blocks:
                break
        return blocks
    except Exception:
        return []

def _ocr_blocks_to_text(blocks: List[Dict[str, Any]]) -> str:
    """Simple concatenation; caller can still use blocks for precise clicking."""
    return " ".join([b.get("text","") for b in blocks if b.get("text")]).strip()

def _get_ui_tree_windows(max_elements: int = 200) -> List[UIElement]:
    """Get Windows UI Automation tree from active window."""
    try:
        import pywinauto
        from pywinauto import Application
        from pywinauto.findwindows import ElementNotFoundError
        
        elements: List[UIElement] = []
        try:
            app = Application(backend="uia").connect(active_only=True)
            if not app.windows():
                return []
            top_window = app.top_window()
            
            def walk_element(elem, depth=0, max_depth=5):
                if depth > max_depth or len(elements) >= max_elements:
                    return
                try:
                    control_type = getattr(elem, "element_info", None)
                    control_type_name = str(control_type.control_type) if control_type else "Unknown"
                    text = ""
                    try:
                        text = elem.window_text() if hasattr(elem, "window_text") else ""
                    except: pass
                    rect = None
                    try:
                        if hasattr(elem, "rectangle"):
                            r = elem.rectangle()
                            rect = [r.left, r.top, r.width(), r.height()]
                    except: pass
                    control_id = None
                    try:
                        if hasattr(elem, "element_info"):
                            control_id = getattr(elem.element_info, "automation_id", None) or \
                                        getattr(elem.element_info, "name", None)
                    except: pass
                    if text or rect or control_id:
                        elements.append(UIElement(
                            type=control_type_name,
                            text=text[:200] if text else "",
                            rect=rect or [0, 0, 0, 0],
                            control_id=str(control_id) if control_id else None
                        ))
                    if hasattr(elem, "children"):
                        for child in elem.children():
                            walk_element(child, depth + 1, max_depth)
                except Exception: pass
            walk_element(top_window)
        except Exception: return []
        return elements[:max_elements]
    except Exception: return []

def _get_active_window_info() -> Optional[Dict[str, Any]]:
    """Get active window information (Windows)."""
    try:
        import win32gui
        import win32process
        import win32api
        import win32con
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        rect = win32gui.GetWindowRect(hwnd)
        exe = None
        try:
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
            exe = win32process.GetModuleFileNameEx(handle, 0)
        except: pass
        return {
            "title": title,
            "pid": pid,
            "rect": [rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]],
            "exe": exe
        }
    except Exception: return None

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
            hwnd, _ = windows[0]
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            win32gui.BringWindowToTop(hwnd)
            return True
        return False
    except Exception: return False

def _click_at(x: int, y: int, button: str = "left") -> bool:
    """Click at coordinates (Windows)."""
    try:
        import pyautogui
        if button == "left": pyautogui.click(x, y)
        elif button == "right": pyautogui.rightClick(x, y)
        elif button == "middle": pyautogui.middleClick(x, y)
        return True
    except Exception:
        try:
            import win32api, win32con
            win32api.SetCursorPos((x, y))
            if button == "left":
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, x, y, 0, 0)
            elif button == "right":
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, x, y, 0, 0)
                win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, x, y, 0, 0)
            return True
        except: return False

def _type_text(text: str, delay_ms: int = 50) -> bool:
    """Type text (Windows)."""
    try:
        import pyautogui
        pyautogui.write(text, interval=delay_ms / 1000.0)
        return True
    except Exception:
        try:
            import win32api, win32con
            for char in text:
                vk = win32api.VkKeyScan(char)
                if vk != -1:
                    vk_code = vk & 0xFF
                    shift_state = (vk >> 8) & 0xFF
                    if shift_state & 1: win32api.keybd_event(win32con.VK_SHIFT, 0, 0, 0)
                    win32api.keybd_event(vk_code, 0, 0, 0)
                    time.sleep(delay_ms / 1000.0)
                    win32api.keybd_event(vk_code, 0, win32con.KEYEVENTF_KEYUP, 0)
                    if shift_state & 1: win32api.keybd_event(win32con.VK_SHIFT, 0, win32con.KEYEVENTF_KEYUP, 0)
            return True
        except: return False

def _send_key(key: str) -> bool:
    """Send key (Enter, Esc, Tab, etc.)."""
    try:
        import pyautogui
        key_map = {"Enter": "enter", "Esc": "escape", "Tab": "tab", "Space": "space", "Backspace": "backspace", "Delete": "delete"}
        if key in key_map:
            pyautogui.press(key_map[key])
            return True
        elif "+" in key:
            keys = [k.strip().lower() for k in key.split("+")]
            pyautogui.hotkey(*keys)
            return True
        return False
    except Exception: return False
