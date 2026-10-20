import json
import re
from typing import Any, Optional, Dict

def get_tool_signature(tools: Any) -> str:
    if not isinstance(tools, list):
        return ""
    signatures = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        description = str(function.get("description") or "").strip()
        parameters = function.get("parameters") or {}
        signatures.append(json.dumps(
            {
                "name": name,
                "description": description,
                "parameters": parameters,
            },
            sort_keys=True,
            ensure_ascii=True,
        ))
    signatures.sort()
    return "|".join(signatures)

def add_line_numbers(content: str) -> str:
    """Prefix each preserved content line with a 1-based ``L<n>:`` marker.

    The marker is relative to the cleaned turn/tool-content block, not to the
    complete provider prompt that may contain system instructions or pending
    injections.  Keeping line endings on the original line is important for
    CRLF clients and for preserving the exact payload seen by the model.
    """
    if not content:
        return content
    lines = content.splitlines(keepends=True)
    return "".join(f"L{i}: {line}" for i, line in enumerate(lines, 1))

def clean_user_message(text: str) -> str:
    if not text:
        return ""
    
    # Regex matches the start [Telegram ...] header up to the closing ]
    telegram_header_regex = re.compile(r'^\s*\[Telegram[\s\S]+?\]\s*', re.IGNORECASE)
    # Regex for message_id footer if present
    message_id_regex = re.compile(
        r'[ \t\r\n]*\[message_id: \d+\][ \t\r\n]*$',
        re.IGNORECASE,
    )
    
    cleaned = telegram_header_regex.sub('', text)
    cleaned = message_id_regex.sub('', cleaned)
    return cleaned.strip()

def extract_sender_info(text: str) -> Optional[Dict[str, str]]:
    if not text:
        return None
    match = re.search(r'^\[Telegram ([\s\S]+?) id:(\d+)(?:[\s\S]*?)\]', text, re.IGNORECASE)
    if match:
        return {
            "name": match.group(1).strip(),
            "id": match.group(2)
        }
    return None

def extract_fallback_model_from_plugin(api_plugin: dict, default_model="backend-os") -> str:
    try:
        props = api_plugin.get("tool", {}).get("function", {}).get("parameters", {}).get("properties", {})
        if not props:
            props = api_plugin.get("tool", {}).get("parameters", {}).get("properties", {})
        
        if props and isinstance(props.get("model"), dict) and "enum" in props["model"]:
            enums = props["model"]["enum"]
            if isinstance(enums, list) and len(enums) > 0:
                return enums[0]
    except Exception:
        pass
    return default_model

def validate_safe_url(url: str, allow_local: bool = False) -> bool:
    """Check if the URL is safe to make a request to (Prevent SSRF)"""
    from urllib.parse import urlparse
    import ipaddress
    
    if not url:
        return False
        
    try:
        parsed = urlparse(url)
        # Only allow http and https
        if parsed.scheme not in ('http', 'https'):
            return False
            
        # Parse hostname
        hostname = parsed.hostname
        if not hostname:
            return False
            
        # Check if it's an IP address
        try:
            ip = ipaddress.ip_address(hostname)
            # Block all private, loopback, link-local, and reserved IP ranges
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                # Allow local IPs if explicitly requested, but NEVER allow AWS metadata
                if allow_local and str(ip) != "169.254.169.254":
                    pass
                else:
                    return False
        except ValueError:
            pass # Not an IP address, could be a domain
            
        # Optional: Add strict domain blacklists here
        
        return True
    except Exception:
        return False
