from typing import List, Dict, Any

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
    except ImportError:
        try:
            from PIL import Image
            import io
            import easyocr
            import numpy as np
            img = Image.open(io.BytesIO(img_bytes))
            reader = easyocr.Reader(["en", "vi"], gpu=False)
            results = reader.readtext(np.array(img))
            blocks = []
            for (bbox, t, conf) in results[:max_blocks]:
                xs = [p[0] for p in bbox]; ys = [p[1] for p in bbox]
                x1, y1, x2, y2 = int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))
                blocks.append({"text": str(t), "conf": float(conf), "rect": [x1, y1, x2 - x1, y2 - y1]})
            return blocks
        except Exception:
            return []
    except Exception:
        return []

def _ocr_blocks_to_text(blocks: List[Dict[str, Any]]) -> str:
    """Simple concatenation; caller can still use blocks for precise clicking."""
    return " ".join([b.get("text", "") for b in blocks if b.get("text")]).strip()
