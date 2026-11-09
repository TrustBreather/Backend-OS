import json
import re
from typing import Any


_EXPLICIT_LINE_NUMBER_PREFIX = re.compile(r"^\s*\d+\s+\|\s")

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

def _is_explicitly_line_numbered_content(content: str) -> bool:
    """Return whether content already uses the ``N |`` line format."""
    lines = content.splitlines(keepends=True)
    return bool(lines) and all(_EXPLICIT_LINE_NUMBER_PREFIX.match(line) for line in lines)


def _add_content_line_numbers(content: str) -> str:
    """Number content after newline delimiters without replacing delimiters.

    The first content line remains byte-for-byte unchanged. Markers are
    inserted only after literal ``\\n`` tokens; actual LF/CRLF/CR content is
    left untouched. Blank literal lines remain unchanged while the counter
    advances across them.
    """
    parts = re.split(r"(\\n)", content)
    if len(parts) <= 1:
        return content

    output = [parts[0]]
    line_number = 1
    for index in range(1, len(parts), 2):
        delimiter = parts[index]
        following = parts[index + 1]
        output.append(delimiter)
        has_next_line = bool(following) or index + 2 < len(parts)
        if following:
            output.append(str(line_number))
        if has_next_line:
            line_number += 1
        output.append(following)
    return "".join(output)


def add_line_numbers_to_content(value: Any) -> Any:
    """Number content after literal ``\\n`` boundaries only.

    This intentionally does not inspect tool names, JSON field names, or a
    particular result envelope. It walks the decoded value and applies the
    same rule to every string leaf containing a literal ``\\n`` token. Actual
    newline characters remain unchanged.
    """
    if isinstance(value, dict):
        return {key: add_line_numbers_to_content(child) for key, child in value.items()}

    if isinstance(value, list):
        return [add_line_numbers_to_content(child) for child in value]

    if isinstance(value, str) and r"\n" in value:
        if not value or _is_explicitly_line_numbered_content(value):
            return value
        numbered = _add_content_line_numbers(value)
        return numbered

    return value

def clean_user_message(text: str) -> str:
    """Preserve a turn's content exactly before line-reference annotation."""
    if not text:
        return ""
    return text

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
