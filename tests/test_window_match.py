import sys

def find_best_match(candidates, target_w, target_h, target_l, target_t):
    best_hwnd = None
    best_score = float('inf')
    
    for c in candidates:
        l, t, w, h = c["rect"]
        scale_x = w / float(target_w)
        scale_y = h / float(target_h)
        scale = (scale_x + scale_y) / 2.0
        
        scale_penalty = 0 if (0.5 <= scale <= 4.0) else 100000
        aspect_chrome = target_w / float(target_h)
        aspect_win = w / float(h)
        aspect_error = abs(aspect_chrome - aspect_win)
        
        pos_error = abs(l - target_l * scale) + abs(t - target_t * scale)
        score = aspect_error * 10000 + pos_error + scale_penalty
        
        print(f"Window {c['title']} ({w}x{h}): scale={scale:.2f}, aspect_err={aspect_error:.2f}, pos_err={pos_error:.2f}, SCORE={score:.2f}")
        
        if score < best_score:
            best_score = score
            best_hwnd = c["hwnd"]
            
    return best_hwnd

candidates = [
    {"hwnd": 1, "title": "DeepSeek - Google Chrome", "rect": (0, 0, 1920, 1080)}, # Main window
    {"hwnd": 2, "title": "DeepSeek", "rect": (150, 150, 600, 900)} # PiP window with 1.5x DPI
]
target_w, target_h = 400, 600
target_l, target_t = 100, 100

print(f"Best Match HWND: {find_best_match(candidates, target_w, target_h, target_l, target_t)}")
