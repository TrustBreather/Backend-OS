from .errors import BrowserBridgeError
from .browser_detector import is_supported_browser
from .dom_snapshot import get_dom_snapshot, scroll_browser_page

__all__ = [
    "BrowserBridgeError",
    "is_supported_browser",
    "get_dom_snapshot",
    "scroll_browser_page",
]
