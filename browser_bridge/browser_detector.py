def is_supported_browser(process_name: str, window_title: str) -> bool:
    """
    Detects if the active window is a supported browser (Chrome or Edge).
    """
    if not process_name:
        return False
        
    p_lower = process_name.lower()
    if "chrome" in p_lower or "msedge" in p_lower:
        return True
        
    return False
