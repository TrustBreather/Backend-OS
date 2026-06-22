from typing import List, Dict, Any
import logging
import os

logger = logging.getLogger(__name__)

# ── EasyOCR singleton (lazy-init, avoids 40s reload per call) ──────────────
_easyocr_reader = None
_easyocr_lock = None

_ocr_cache = {}
_ocr_cache_lock = None
_OCR_CACHE_TTL_SECONDS = max(0.5, float(os.getenv("BACKEND_OS_OCR_CACHE_TTL_SECONDS", "5")))
_OCR_CACHE_MAX_ENTRIES = max(4, int(os.getenv("BACKEND_OS_OCR_CACHE_MAX_ENTRIES", "32")))

def _get_ocr_cache_lock():
    global _ocr_cache_lock
    import threading
    if _ocr_cache_lock is None:
        _ocr_cache_lock = threading.Lock()
    return _ocr_cache_lock

def _get_easyocr_reader():
    global _easyocr_reader, _easyocr_lock
    import threading
    if _easyocr_lock is None:
        _easyocr_lock = threading.Lock()
    with _easyocr_lock:
        if _easyocr_reader is None:
            import warnings
            import easyocr
            logger.info("[OCR] Initializing EasyOCR reader (one-time load)...")
            # Suppress PyTorch DataLoader pin_memory warnings (no GPU = many warnings)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                _easyocr_reader = easyocr.Reader(
                    ["en", "vi"],
                    gpu=False,
                    verbose=False,     # suppress model loading logs
                )
            logger.info("[OCR] EasyOCR reader ready.")
    return _easyocr_reader


def _store_ocr_cache(key: str, blocks: List[Dict[str, Any]]) -> None:
    lock = _get_ocr_cache_lock()
    import time

    now = time.time()
    with lock:
        stale_keys = [k for k, v in _ocr_cache.items() if now - v["ts"] > _OCR_CACHE_TTL_SECONDS]
        for stale_key in stale_keys:
            del _ocr_cache[stale_key]

        while len(_ocr_cache) >= _OCR_CACHE_MAX_ENTRIES:
            oldest_key = min(_ocr_cache, key=lambda k: _ocr_cache[k]["ts"])
            del _ocr_cache[oldest_key]

        _ocr_cache[key] = {"ts": now, "blocks": blocks}


def _preprocess_for_ocr(img, max_width: int = 480):
    """Downscale images aggressively to speed up EasyOCR inference.
    
    Benchmark on 1920x1080 CPU (no GPU):
      480px (0.25x): 7.8s,  19 blocks
      720px (0.375x): 36.8s, 63 blocks  ← NOT linear, CRAFT overhead
      960px (0.5x):  40.8s, 97 blocks
    
    480px is the sweet spot: ~5x faster, enough blocks for LLM navigation.
    """
    w, h = img.size
    if w > max_width:
        scale = max_width / w
        new_h = int(h * scale)
        # Use LANCZOS for best quality at small sizes (important for text OCR)
        img = img.resize((max_width, new_h), resample=2)  # 2 = Image.LANCZOS
        return img, scale
    return img, 1.0


def _ocr_image_blocks(img_bytes: bytes, lang: str = "eng+vie", max_blocks: int = 500, backend: str = "auto") -> List[Dict[str, Any]]:
    """OCR with bounding boxes. Returns blocks: {text, conf, rect:[x,y,w,h]}.
    
    Strategy:
      1. Try pytesseract (fast, ~1-3s on 1080p)
      2. Fall back to cached EasyOCR singleton (avoid 40s reload)
    Images are downscaled before OCR for speed.
    """
    import hashlib
    import time
    
    img_hash = hashlib.md5(img_bytes).hexdigest()
    cache_key = f"{img_hash}_{lang}_{max_blocks}_{backend}"
    now = time.time()
    
    lock = _get_ocr_cache_lock()
    with lock:
        keys_to_del = [k for k, v in _ocr_cache.items() if now - v["ts"] > _OCR_CACHE_TTL_SECONDS]
        for k in keys_to_del: del _ocr_cache[k]
        
        if cache_key in _ocr_cache:
            return _ocr_cache[cache_key]['blocks']

    from PIL import Image
    import io

    img = Image.open(io.BytesIO(img_bytes))
    img_proc, scale = _preprocess_for_ocr(img)

    # ── 1. Tesseract (preferred) ───────────────────────────────────────────
    if backend in ("auto", "tesseract"):
        try:
            import pytesseract
            # PSM 11 = sparse text (faster than default), good for desktop UIs
            config = "--psm 11"
            try:
                data = pytesseract.image_to_data(img_proc, lang=lang, config=config,
                                                 output_type=pytesseract.Output.DICT)
            except Exception:
                # lang fallback to eng only if eng+vie not installed
                data = pytesseract.image_to_data(img_proc, lang="eng", config=config,
                                                 output_type=pytesseract.Output.DICT)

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
                if conf < 0:
                    continue  # skip unconfident blocks
                # Rescale coordinates back to original resolution
                x = int(data["left"][i] / scale)
                y = int(data["top"][i] / scale)
                w = int(data["width"][i] / scale)
                h = int(data["height"][i] / scale)
                blocks.append({"text": t, "conf": conf, "rect": [x, y, w, h]})
                if len(blocks) >= max_blocks:
                    break
            if blocks:
                _store_ocr_cache(cache_key, blocks)
                return blocks
            
            if backend == "tesseract":
                _store_ocr_cache(cache_key, [])
                return []
            # Empty result — try fallback only if we got 0 blocks
            logger.debug("[OCR] Tesseract returned 0 blocks, trying EasyOCR fallback")
        except Exception as e:
            logger.warning(f"[OCR] Tesseract failed: {e}, falling back to EasyOCR")
            if backend == "tesseract":
                _store_ocr_cache(cache_key, [])
                return []

    # ── 2. EasyOCR (cached singleton) ────────────────────────────────────────
    if backend in ("auto", "easyocr"):
        try:
            import warnings
            import numpy as np
            reader = _get_easyocr_reader()
            # Optimize readtext: disable paragraph grouping, limit candidates
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                results = reader.readtext(
                    np.array(img_proc),
                    detail=1,
                    paragraph=False,
                    batch_size=1,
                    workers=0,      # no multiprocessing (avoids overhead on CPU)
                    allowlist=None,
                )
            blocks = []
            for (bbox, t, conf) in results[:max_blocks]:
                if not t or not t.strip():
                    continue
                xs = [p[0] for p in bbox]; ys = [p[1] for p in bbox]
                x1 = int(min(xs) / scale); y1 = int(min(ys) / scale)
                x2 = int(max(xs) / scale); y2 = int(max(ys) / scale)
                blocks.append({"text": str(t).strip(), "conf": float(conf),
                               "rect": [x1, y1, x2 - x1, y2 - y1]})
            _store_ocr_cache(cache_key, blocks)
            return blocks
        except Exception as e2:
            logger.error(f"[OCR] EasyOCR failed: {e2}")
            _store_ocr_cache(cache_key, [])
            return []
    
    _store_ocr_cache(cache_key, [])
    return []


def _ocr_blocks_to_text(blocks: List[Dict[str, Any]]) -> str:
    """Simple concatenation; caller can still use blocks for precise clicking."""
    return " ".join([b.get("text", "") for b in blocks if b.get("text")]).strip()
