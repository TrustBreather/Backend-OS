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
        parameters = function.get("parameters") or {}
        signatures.append(json.dumps(
            {"name": name, "parameters": parameters},
            sort_keys=True,
            ensure_ascii=True,
        ))
    signatures.sort()
    return "|".join(signatures)

def add_line_numbers(content: str) -> str:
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
    message_id_regex = re.compile(r'\n*\[message_id: \d+\]$', re.IGNORECASE)
    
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

