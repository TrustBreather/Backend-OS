import logging
import json
import os
from typing import Any, Mapping
from datetime import datetime

# Initialize log lifecycle: Overwrite log file on startup if configured via .env
if os.environ.get("BRIDGE_LOG_NEW_ON_START", "false").lower() == "true":
    try:
        with open("bridge_debug.log", "w", encoding="utf-8") as f:
            f.write(f"--- New Log Lifecycle Started at {datetime.now().isoformat()} ---\n")
    except Exception:
        pass

import re

class StripColorsFormatter(logging.Formatter):
    def format(self, record):
        message = super().format(record)
        ansi_escape = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
        return ansi_escape.sub('', message)

logger = logging.getLogger("openai_bridge")
logger.setLevel(logging.INFO)
file_handler = logging.FileHandler("bridge_debug.log", encoding="utf-8")
file_handler.setFormatter(StripColorsFormatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"))
logger.addHandler(file_handler)

def log_to_file(message: str):
    if message.startswith("[Bridge][DEBUG]"):
        message = f"\033[93m{message}\033[0m" 
    elif message.startswith("[Bridge]"):
        message = f"\033[92m{message}\033[0m"
    elif message.startswith("[Repair]"):
        message = f"\033[96m{message}\033[0m"
    
    logger.info(message)

def colorize_json_for_log(data: Any) -> str:
    if not isinstance(data, (dict, list)):
        return json.dumps(data)
    
    RESET = "\033[0m"
    KEY_COLOR = "\033[36m"   # Cyan
    STR_COLOR = "\033[32m"   # Green
    NUM_COLOR = "\033[33m"   # Yellow
    BOOL_COLOR = "\033[35m"  # Magenta
    
    PUNC = "\033[90m"        # Dark Gray for commas and colons
    OBJ_B = "\033[95m"       # Light Magenta for {}
    ARR_B = "\033[94m"       # Light Blue for []
    
    def format_val(val):
        if isinstance(val, dict):
            if not val: return f"{OBJ_B}{{}}{RESET}"
            items = [f"{KEY_COLOR}\"{k}\"{RESET}{PUNC}:{RESET} {format_val(v)}" for k, v in val.items()]
            return f"{OBJ_B}{{{RESET}" + f"{PUNC}, {RESET}".join(items) + f"{OBJ_B}}}{RESET}"
        elif isinstance(val, list):
            if not val: return f"{ARR_B}[]{RESET}"
            items = [format_val(v) for v in val]
            return f"{ARR_B}[{RESET}" + f"{PUNC}, {RESET}".join(items) + f"{ARR_B}]{RESET}"
        elif isinstance(val, str):
            return f"{STR_COLOR}\"{val}\"{RESET}"
        elif isinstance(val, bool):
            return f"{BOOL_COLOR}{str(val).lower()}{RESET}"
        elif isinstance(val, (int, float)):
            return f"{NUM_COLOR}{val}{RESET}"
        elif val is None:
            return f"{BOOL_COLOR}null{RESET}"
        else:
            return str(val)

    return format_val(data)


def log_prompt_trace(event: Mapping[str, Any]) -> None:
    """Write one structured, already-sanitized prompt trace event.

    Prompt content and tool schemas must be reduced to metadata before this
    boundary. Keeping serialization here makes the trace format consistent
    and avoids applying the normal interactive ANSI color path to JSON logs.
    A malformed diagnostic event is visible but never allowed to affect the
    request that produced it.
    """

    try:
        if not isinstance(event, Mapping):
            raise TypeError("prompt trace event must be a mapping")
        payload = json.dumps(
            dict(event),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        logger.info("[Bridge][PROMPT_TRACE] %s", payload)
    except Exception as exc:
        logger.warning(
            "[Bridge][PROMPT_TRACE_ERROR] %s: prompt trace serialization failed",
            type(exc).__name__,
        )
