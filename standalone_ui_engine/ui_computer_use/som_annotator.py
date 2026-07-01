import io
from typing import List, Optional
try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    pass

from .models import UIElementCU

def create_som_annotation(image_data: bytes, elements: List[UIElementCU]) -> Optional[bytes]:
    """
    Draw bounding boxes and ref_ids on the screenshot.
    Returns annotated image bytes (PNG) or None if PIL is not available.
    """
    try:
        image = Image.open(io.BytesIO(image_data)).convert("RGB")
        draw = ImageDraw.Draw(image)
        
        try:
            # Try to load a generic default font
            font = ImageFont.load_default()
        except Exception:
            font = None
            
        for el in elements:
            if not el.rect:
                continue
                
            x1, y1 = el.rect.x, el.rect.y
            x2, y2 = el.rect.x + el.rect.width, el.rect.y + el.rect.height
            
            # Draw rectangle (red)
            draw.rectangle([x1, y1, x2, y2], outline="red", width=2)
            
            # Draw label background and text
            label = el.ref_id
            if font:
                # Get text size
                bbox = draw.textbbox((0, 0), label, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                draw.rectangle([x1, y1, x1 + tw + 4, y1 + th + 4], fill="red")
                draw.text((x1 + 2, y1 + 2), label, fill="white", font=font)
                
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to create SoM annotation: {e}")
        return None
