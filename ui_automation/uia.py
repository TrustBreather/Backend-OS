import os
import sys
from typing import List, Dict, Optional, Any

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

from api.models import UIElement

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
                    if control_type:
                        control_type_name = str(control_type.control_type)
                    else:
                        control_type_name = "Unknown"
                    
                    text = ""
                    try:
                        text = elem.window_text() if hasattr(elem, "window_text") else ""
                    except:
                        pass
                    
                    rect = None
                    try:
                        if hasattr(elem, "rectangle"):
                            r = elem.rectangle()
                            rect = [r.left, r.top, r.width(), r.height()]
                    except:
                        pass
                    
                    control_id = None
                    try:
                        if hasattr(elem, "element_info"):
                            control_id = getattr(elem.element_info, "automation_id", None) or \
                                        getattr(elem.element_info, "name", None)
                    except:
                        pass
                    
                    if text or rect or control_id:
                        elements.append(UIElement(
                            type=control_type_name,
                            text=text[:200] if text else "",
                            rect=rect or [0, 0, 0, 0],
                            control_id=str(control_id) if control_id else None
                        ))
                    
                    try:
                        if hasattr(elem, "children"):
                            for child in elem.children():
                                walk_element(child, depth + 1, max_depth)
                    except:
                        pass
                        
                except Exception:
                    pass
            
            walk_element(top_window)
            
        except ElementNotFoundError:
            return []
        except Exception:
            return []
        
        return elements[:max_elements]
        
    except ImportError:
        return []
    except Exception:
        return []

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
        except:
            pass
        return {
            "title": title,
            "pid": pid,
            "rect": [rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]],
            "exe": exe
        }
    except ImportError:
        return None
    except Exception:
        return None
