import io
from typing import Optional, Tuple, Any

from .uia import _get_active_window_info

def capture_screenshot(
    mode: str = "desktop",
    x: Optional[int] = None,
    y: Optional[int] = None,
    width: Optional[int] = None,
    height: Optional[int] = None
) -> Tuple[Optional[bytes], Tuple[int, int], Optional[dict]]:
    """
    Capture screenshot based on mode (desktop, window, region).
    Returns: (image_bytes, (origin_x, origin_y), active_window_info)
    """
    try:
        from PIL import ImageGrab
    except ImportError:
        return None, (0, 0), None

    origin_x, origin_y = 0, 0
    bbox = None
    active_window = _get_active_window_info()

    if mode == "desktop":
        bbox = None
    elif mode == "window":
        if active_window and active_window.get("rect"):
            rx, ry, rw, rh = active_window["rect"]
            origin_x, origin_y = int(rx), int(ry)
            bbox = (origin_x, origin_y, origin_x + int(rw), origin_y + int(rh))
        else:
            bbox = None
    else:  # region
        if x is None or y is None or width is None or height is None:
            return None, (0, 0), active_window
        origin_x, origin_y = int(x), int(y)
        bbox = (origin_x, origin_y, origin_x + int(width), origin_y + int(height))

    try:
        # ImageGrab.grab() on Windows doesn't support bbox directly perfectly in all environments, grab full screen and crop
        img = ImageGrab.grab()
        if bbox:
            img = img.crop(bbox)
        img_bytes = io.BytesIO()
        img.save(img_bytes, format="PNG")
        return img_bytes.getvalue(), (origin_x, origin_y), active_window
    except Exception:
        return None, (0, 0), active_window
