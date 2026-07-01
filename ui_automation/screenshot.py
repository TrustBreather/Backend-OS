import io
from typing import Optional, Tuple, Any

from .uia import _get_active_window_info


def _encode_png(img: Any) -> bytes:
    img_bytes = io.BytesIO()
    img.save(img_bytes, format="PNG")
    return img_bytes.getvalue()


def _clamp_bbox_to_image(
    bbox: Tuple[int, int, int, int],
    image_size: Tuple[int, int],
) -> Optional[Tuple[int, int, int, int]]:
    left, top, right, bottom = bbox
    width, height = image_size
    left = max(0, min(int(left), width))
    right = max(0, min(int(right), width))
    top = max(0, min(int(top), height))
    bottom = max(0, min(int(bottom), height))
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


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
            if int(rw) <= 0 or int(rh) <= 0:
                bbox = None
            else:
                origin_x, origin_y = int(rx), int(ry)
                bbox = (origin_x, origin_y, origin_x + int(rw), origin_y + int(rh))
        else:
            bbox = None
    else:  # region
        if x is None or y is None or width is None or height is None:
            return None, (0, 0), active_window
        if int(width) <= 0 or int(height) <= 0:
            return None, (0, 0), active_window
        origin_x, origin_y = int(x), int(y)
        bbox = (origin_x, origin_y, origin_x + int(width), origin_y + int(height))

    try:
        # ImageGrab.grab() on Windows is more reliable as a full-screen grab.
        img = ImageGrab.grab()
        if bbox:
            crop_bbox = _clamp_bbox_to_image(bbox, img.size)
            if crop_bbox is None:
                if mode == "window":
                    return _encode_png(img), (0, 0), active_window
                return None, (0, 0), active_window
            try:
                img = img.crop(crop_bbox)
                origin_x, origin_y = crop_bbox[0], crop_bbox[1]
            except Exception:
                if mode == "window":
                    img = ImageGrab.grab()
                    origin_x, origin_y = 0, 0
                else:
                    return None, (0, 0), active_window
        return _encode_png(img), (origin_x, origin_y), active_window
    except Exception:
        return None, (0, 0), active_window
