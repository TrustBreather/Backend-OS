import json
import logging
import re
import uuid
import os
import time
import asyncio
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime

import httpx
from fastapi import APIRouter, Request, HTTPException, Header, Depends
from fastapi.responses import JSONResponse, StreamingResponse

from dotenv import load_dotenv

# Enable Windows VT100 ANSI processing for console colors
if os.name == 'nt':
    os.system('')

load_dotenv()


# Initialize log lifecycle: Overwrite log file on startup if configured via .env
if os.environ.get("BRIDGE_LOG_NEW_ON_START", "false").lower() == "true":
    try:
        with open("bridge_debug.log", "w", encoding="utf-8") as f:
            f.write(f"--- New Log Lifecycle Started at {datetime.now().isoformat()} ---\n")
    except Exception:
        pass

# Config file path for bridge settings
BRIDGE_SETTINGS_FILE = "bridge_settings.json"
MAX_BACKEND_SYSTEM_PROMPT_CHARS = 50000

# Session Hijacking State: Maps Hub tab ID -> (active Worker tab ID, job_id)
hijacked_sessions: Dict[int, Tuple[int, str]] = {}


DEFAULT_BRIDGE_SETTINGS: Dict[str, Any] = {
    "inject_line_numbers": True,
    "auto_provision_on_missing": False,
    "backend_system_prompt_enabled": False,
    "backend_system_prompt_second_turn_enabled": False,
    "backend_system_prompt_explain_merge_enabled": True,
    "backend_system_prompt": "",
    "preferred_provider": "deepseek",
    "native_hub_agent_enabled": True,
}

def _normalize_bridge_settings(raw_settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    settings = dict(raw_settings or {})
    for key, default_value in DEFAULT_BRIDGE_SETTINGS.items():
        settings.setdefault(key, default_value)

    settings["inject_line_numbers"] = settings.get("inject_line_numbers") is not False
    settings["auto_provision_on_missing"] = settings.get("auto_provision_on_missing") is True
    settings["backend_system_prompt_enabled"] = settings.get("backend_system_prompt_enabled") is True
    settings["backend_system_prompt_second_turn_enabled"] = settings.get("backend_system_prompt_second_turn_enabled") is True
    settings["backend_system_prompt_explain_merge_enabled"] = settings.get("backend_system_prompt_explain_merge_enabled") is not False
    settings["native_hub_agent_enabled"] = settings.get("native_hub_agent_enabled") is not False

    prompt = settings.get("backend_system_prompt") or ""
    if not isinstance(prompt, str):
        prompt = str(prompt)
    settings["backend_system_prompt"] = prompt[:MAX_BACKEND_SYSTEM_PROMPT_CHARS]

    provider = str(settings.get("preferred_provider") or DEFAULT_BRIDGE_SETTINGS["preferred_provider"]).strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{1,32}", provider):
        provider = DEFAULT_BRIDGE_SETTINGS["preferred_provider"]
    settings["preferred_provider"] = provider

    return settings

def get_enabled_backend_system_prompt(settings: Optional[Dict[str, Any]] = None) -> str:
    normalized = _normalize_bridge_settings(settings if settings is not None else get_bridge_settings())
    if not normalized.get("backend_system_prompt_enabled"):
        return ""
    return normalized.get("backend_system_prompt", "").strip()

def build_initial_system_prompt(third_party_system_prompt: str, settings: Optional[Dict[str, Any]] = None, is_new_tab: bool = True, user_msg_count: int = 1) -> str:
    sections = []
    backend_prompt = get_enabled_backend_system_prompt(settings)
    settings_dict = settings or {}
    second_turn_enabled = settings_dict.get("backend_system_prompt_second_turn_enabled", False)
    explain_merge = settings_dict.get("backend_system_prompt_explain_merge_enabled", True)
    
    injected_backend_prompt = False
    if backend_prompt:
        # BUG FIX: second_turn condition must also guard `not is_new_tab`.
        # If backend restarts mid-conversation, is_new_tab=True but user_msg_count may already be 2
        # (Cline retry sends user_msg_count==2). Without this guard, the backend prompt gets
        # injected together with the 3rd-party prompt on what is logically still "turn 1".
        if (second_turn_enabled and not is_new_tab and user_msg_count == 2) or (not second_turn_enabled and is_new_tab):
            sections.append(f"[USER-DEFINED PERSONA & BEHAVIOR]\n{backend_prompt}")
            injected_backend_prompt = True

    third_party_prompt = str(third_party_system_prompt or "").strip()
    if third_party_prompt and is_new_tab:
        sections.append(f"[STRICT TOOL & SYNTAX DEFINITIONS]\n{third_party_prompt}")
        
    if injected_backend_prompt and explain_merge and third_party_prompt:
        sections.append(
            "[CRITICAL MERGE INSTRUCTIONS]\n"
            "IMPORTANT: The [USER-DEFINED PERSONA & BEHAVIOR] defines your personality, style, and mindset. "
            "However, for any actions requiring tools, you MUST absolutely follow the XML syntax and operational rules defined in the [STRICT TOOL & SYNTAX DEFINITIONS]. "
            "Your persona must NEVER break or alter the required XML tool formatting."
        )

    return "\n\n".join(sections)

def get_bridge_settings() -> Dict[str, Any]:
    if os.path.exists(BRIDGE_SETTINGS_FILE):
        try:
            with open(BRIDGE_SETTINGS_FILE, "r", encoding="utf-8") as f:
                return _normalize_bridge_settings(json.load(f))
        except Exception as e:
            log_to_file(f"[Bridge] Failed to load settings: {e}")
    # Default settings
    return _normalize_bridge_settings(DEFAULT_BRIDGE_SETTINGS)

def save_bridge_settings(data: Dict[str, Any]) -> Dict[str, Any]:
    try:
        if not isinstance(data, dict):
            return {"error": "settings payload must be a JSON object"}
        current = get_bridge_settings()
        current.update(data)
        current = _normalize_bridge_settings(current)
        with open(BRIDGE_SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=4)
        return current
    except Exception as e:
        log_to_file(f"[Bridge] Failed to save settings: {e}")
        return {"error": str(e)}

# Setup logger specific to bridge
logger = logging.getLogger("openai_bridge")
logger.setLevel(logging.INFO)

# Optimize file logging by keeping the file handler open to prevent I/O bottleneck
file_handler = logging.FileHandler("bridge_debug.log", encoding="utf-8")
file_handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"))
logger.addHandler(file_handler)

router = APIRouter()

from pydantic import BaseModel
class ProviderCookiesPayload(BaseModel):
    provider_id: str
    cookies: list
    
@router.post("/v1/bridge_settings/provider_cookies", tags=["OpenAI Bridge"])
async def save_provider_cookies(payload: ProviderCookiesPayload, request: Request):
    """Save provider cookies uploaded from the extension dashboard.
    Looks up the provider plugin's data_dir from bridge_settings to determine where to write."""
    try:
        import pathlib
        bridge_settings = get_bridge_settings()
        
        # Find the matching provider plugin
        target_plugin = None
        for plugin in bridge_settings.get("plugins", []):
            if plugin.get("type") == "provider" and plugin.get("id") == payload.provider_id:
                target_plugin = plugin
                break
        
        if not target_plugin:
            raise HTTPException(status_code=404, detail=f"Provider plugin '{payload.provider_id}' not found in loaded plugins.")
        
        # Resolve data_dir from plugin manifest
        plugin_data_dir = target_plugin.get("provider", {}).get("data_dir")
        if not plugin_data_dir:
            raise HTTPException(status_code=400, detail=f"Provider plugin '{payload.provider_id}' does not declare a 'data_dir' in its manifest.")
        
        data_dir = pathlib.Path(plugin_data_dir).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        session_file = data_dir / "session.json"
        
        # Cookie-Editor often exports an array of cookies.
        # Playwright storageState expects {"cookies": [...]}
        sanitized_cookies = []
        for cookie in payload.cookies:
            # Playwright sameSite must be "Strict", "Lax", or "None". If null/invalid, remove it or set to None.
            same_site = cookie.get("sameSite")
            if not same_site or str(same_site).capitalize() not in ["Strict", "Lax", "None"]:
                cookie.pop("sameSite", None)
            else:
                cookie["sameSite"] = str(same_site).capitalize()
            sanitized_cookies.append(cookie)
            
        session_data = {"cookies": sanitized_cookies}
        session_file.write_text(json.dumps(session_data, indent=2), encoding='utf-8')

        plugin_label = target_plugin.get("provider", {}).get("label", payload.provider_id)
        log_to_file(f"[Bridge] Saved provider cookies for {plugin_label} to {session_file}")
        return {"status": "success", "message": f"Cookies saved for {plugin_label}."}
    except HTTPException:
        raise
    except Exception as e:
        log_to_file(f"[Bridge] Error saving provider cookies: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# Tự động tìm Tab ID (Fallback nếu không tìm thấy tab 'hub')
# Giữ giống server.js
cached_tab_id = None

# Nhớ các tab đã được gửi System Prompt
initiated_tabs = set()
tab_tool_signatures: Dict[int, str] = {}
# Nhớ các tab đã được inject "2nd turn" backend system prompt (chỉ inject 1 lần/tab)
second_turn_injected_tabs: set = set()
# Nhớ các job đã hoàn thành để tránh lặp lại logic kết thúc
finished_job_ids = set()

def log_to_file(message: str):
    # Pass directly to logger which handles the file I/O safely and efficiently
    # Apply default coloring for typical log prefixes so they don't look white
    if message.startswith("[Bridge][DEBUG]"):
        message = f"\033[93m{message}\033[0m" # Light Yellow
    elif message.startswith("[Bridge]"):
        message = f"\033[92m{message}\033[0m" # Light Green
    elif message.startswith("[Repair]"):
        message = f"\033[96m{message}\033[0m" # Cyan
    
    logger.info(message)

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

from typing import Tuple

def _schema_to_compact_with_suffixes(schema: Any, is_required: Optional[bool] = None) -> Tuple[Any, List[str]]:
    if not isinstance(schema, dict):
        return "any", []
    
    t = schema.get("type", "any")
    
    if isinstance(t, list):
        t_str = "|".join(str(x) for x in t)
    else:
        t_str = str(t)
        
    suffixes = []
    if is_required is True:
        suffixes.append("required")
    elif is_required is False:
        suffixes.append("optional")
        
    for constraint in ["minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum", "pattern", "default", "format"]:
        if constraint in schema:
            suffixes.append(f"{constraint}: {schema[constraint]}")
            
    if "additionalProperties" in schema:
        if schema["additionalProperties"] is False:
            suffixes.append("no extra props")
        elif isinstance(schema["additionalProperties"], dict):
            suffixes.append(f"extra props: {_schema_to_compact_with_suffixes(schema['additionalProperties'])[0]}")
            
    description = str(schema.get("description") or "").strip()
    if description:
        suffixes.append(description)

    val = None
    if t_str == "object" and "properties" in schema:
        req_list = schema.get("required", [])
        if not isinstance(req_list, list):
            req_list = []
        val = {}
        for k, v in schema["properties"].items():
            child_val, child_suffixes = _schema_to_compact_with_suffixes(v, k in req_list)
            key = f"{k} ({'; '.join(child_suffixes)})" if child_suffixes else k
            val[key] = child_val
    elif t_str == "array" and "items" in schema:
        item_val, item_suffixes = _schema_to_compact_with_suffixes(schema["items"])
        if item_suffixes:
            if isinstance(item_val, str):
                val = [f"{item_val} ({'; '.join(item_suffixes)})"]
            elif isinstance(item_val, dict):
                item_val["__item_metadata__"] = "; ".join(item_suffixes)
                val = [item_val]
            elif isinstance(item_val, list):
                val = [item_val]
        else:
            val = [item_val]
    else:
        if "enum" in schema:
            t_str = "|".join(str(x) for x in schema["enum"])
        elif "anyOf" in schema:
            options = [_schema_to_compact_with_suffixes(opt)[0] for opt in schema["anyOf"]]
            t_str = "anyOf[" + " | ".join(str(o) for o in options) + "]"
        elif "oneOf" in schema:
            options = [_schema_to_compact_with_suffixes(opt)[0] for opt in schema["oneOf"]]
            t_str = "oneOf[" + " | ".join(str(o) for o in options) + "]"
        elif "allOf" in schema:
            options = [_schema_to_compact_with_suffixes(opt)[0] for opt in schema["allOf"]]
            t_str = "allOf[" + " & ".join(str(o) for o in options) + "]"
        val = t_str

    return val, suffixes


def convert_schema_to_grammar_prompt(tools):
    result = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        func = tool.get("function")
        if not isinstance(func, dict):
            continue
        
        name = str(func.get("name") or "").strip()
        if not name:
            continue
            
        desc = str(func.get("description") or "").strip()
        params = func.get("parameters", {})
        
        properties = params.get("properties", {})
        required_top = set(params.get("required", []))
        
        path_descs = []
        
        def process_object(obj, prefix, required_set):
            if not isinstance(obj, dict):
                return
            for key, prop in obj.items():
                if not isinstance(prop, dict):
                    continue
                
                path = f"{prefix}.{key}" if prefix else key
                is_req = key in required_set or prop.get("required") == True
                
                t = prop.get("type", "any")
                if isinstance(t, list):
                    t_str = " | ".join(str(x) for x in t)
                else:
                    t_str = str(t)
                
                for combo_key in ["anyOf", "allOf", "oneOf"]:
                    if combo_key in prop and isinstance(prop[combo_key], list):
                        types = []
                        for item in prop[combo_key]:
                            if isinstance(item, dict):
                                if "type" in item:
                                    types.append(item["type"])
                                elif "enum" in item:
                                    types.append("enum")
                        if types:
                            t_str = f"{combo_key}[{' | '.join(types)}]"
                            if "null" in types:
                                is_req = False
                            break
                
                req_str = "required" if is_req else "optional"
                
                constraints = []
                for constraint in ["enum", "minimum", "maximum", "minLength", "maxLength", "pattern", "default", "format"]:
                    if constraint in prop:
                        constraints.append(f"{constraint}: {prop[constraint]}")
                
                constraint_str = f"; {', '.join(constraints)}" if constraints else ""
                prop_desc = str(prop.get("description") or "").strip()
                desc_str = f"; {prop_desc}" if prop_desc else ""
                
                if t == "object" and "properties" in prop:
                    process_object(prop["properties"], path, set(prop.get("required", [])))
                elif t == "array" and "items" in prop:
                    items = prop["items"]
                    if isinstance(items, dict) and items.get("type") == "object" and "properties" in items:
                        process_object(items["properties"], f"{path}[0]", set(items.get("required", [])))
                        path_descs.append(f"    # Note: Use {path}[0], {path}[1], etc. to pass multiple objects")
                    else:
                        item_t = items.get("type", "any") if isinstance(items, dict) else "any"
                        path_descs.append(f"    {path}[] ({req_str}; {item_t}{constraint_str}{desc_str})")
                        
                        # Process nested combo types inside array items
                        if isinstance(items, dict):
                            for combo_key in ["anyOf", "allOf", "oneOf"]:
                                if combo_key in items and isinstance(items[combo_key], list):
                                    has_nested = False
                                    for sub_item in items[combo_key]:
                                        if isinstance(sub_item, dict) and sub_item.get("type") == "object" and "properties" in sub_item:
                                            process_object(sub_item["properties"], f"{path}[0]", set(sub_item.get("required", [])))
                                            has_nested = True
                                    if has_nested:
                                        path_descs.append(f"    # Note: Use {path}[0], {path}[1], etc. to pass multiple objects inside {combo_key}")
                else:
                    path_descs.append(f"    {path} ({req_str}; {t_str}{constraint_str}{desc_str})")
                    
                # Process nested objects inside combo types for standard parameters
                for combo_key in ["anyOf", "allOf", "oneOf"]:
                    if combo_key in prop and isinstance(prop[combo_key], list):
                        for item in prop[combo_key]:
                            if isinstance(item, dict) and item.get("type") == "object" and "properties" in item:
                                process_object(item["properties"], path, set(item.get("required", [])))
        
        process_object(properties, "", required_top)
        
        if desc:
            header = f"- {name}: {desc}"
        else:
            header = f"- {name}:"
            
        if path_descs:
            params_str = "\n".join(path_descs)
            result.append(f"{header}\n  Params (Grammar - path=value):\n{params_str}")
        else:
            result.append(f"{header}\n  Params (Grammar): None")
            
    return "\n".join(result)

def parse_grammar_to_json(block_body: str) -> str:
    import json
    import re
    result = {}
    
    MAX_ARRAY_SIZE = 1000

    def apply_path_val(path, val):
        append_mode = False
        if path.endswith('[]'):
            path = path[:-2]
            append_mode = True
            
        parts = re.findall(r'\[\d+\]|[^.\[\]]+', path)
        if not parts:
            return
            
        curr = result
        for i, p in enumerate(parts[:-1]):
            next_p = parts[i+1]
            is_next_array = next_p.startswith('[') and next_p.endswith(']')
            
            if p.startswith('[') and p.endswith(']'):
                p = int(p[1:-1])
                
            if isinstance(curr, dict):
                if p not in curr:
                    curr[p] = [] if is_next_array else {}
                curr = curr[p]
            elif isinstance(curr, list):
                try:
                    idx = int(p)
                except ValueError:
                    return
                if idx > MAX_ARRAY_SIZE:
                    raise ValueError(f"Array index {idx} exceeds max {MAX_ARRAY_SIZE}")
                while len(curr) <= idx:
                    curr.append([] if is_next_array else {})
                curr = curr[idx]
                
        last_p = parts[-1]
        if last_p.startswith('[') and last_p.endswith(']'):
            last_p = int(last_p[1:-1])
            
        if append_mode:
            if isinstance(curr, dict):
                if last_p not in curr:
                    curr[last_p] = []
                elif not isinstance(curr[last_p], list): 
                    curr[last_p] = [curr[last_p]]
                curr[last_p].append(val)
            elif isinstance(curr, list):
                try:
                    idx = int(last_p)
                except ValueError:
                    return
                if idx > MAX_ARRAY_SIZE:
                    raise ValueError(f"Array index {idx} exceeds max {MAX_ARRAY_SIZE}")
                while len(curr) <= idx:
                    curr.append(None)
                if not isinstance(curr[idx], list):
                    curr[idx] = []
                curr[idx].append(val)
        else:
            if isinstance(curr, dict):
                curr[last_p] = val
            elif isinstance(curr, list):
                try:
                    idx = int(last_p)
                except ValueError:
                    return
                if idx > MAX_ARRAY_SIZE:
                    raise ValueError(f"Array index {idx} exceeds max {MAX_ARRAY_SIZE}")
                while len(curr) <= idx:
                    curr.append(None)
                curr[idx] = val

    cdata_pattern = re.compile(r'^\s*([a-zA-Z0-9_.\[\]]+)\s*=?\s*<!\[CDATA\[(.*?)\]\]>', re.DOTALL | re.MULTILINE)
    for match in cdata_pattern.finditer(block_body):
        path = match.group(1).strip()
        val = match.group(2)
        apply_path_val(path, val)
            
    block_body = cdata_pattern.sub('', block_body)
    
    current_context = None
    context_used = False
    
    for raw_line_unstripped in block_body.split('\n'):
        raw_line = raw_line_unstripped.strip('\r\n')
        line = raw_line.strip()
        if not line: continue
        
        if line.startswith("@@"):
            if current_context and not context_used:
                apply_path_val(current_context["key"], current_context["prefix"])
                
            parts = raw_line.split('=', 1)
            if len(parts) == 2:
                key_part = parts[0].strip()
                if key_part.startswith("@@"):
                    key = key_part[2:].strip()
                    prefix = parts[1].lstrip() # preserve trailing spaces
                    current_context = {"key": key, "prefix": prefix}
                    context_used = False
            continue
            
        is_explicit = False
        if '=' in line:
            path_candidate, val_candidate = line.split('=', 1)
            path_candidate = path_candidate.strip()
            # Valid path identifier: alphanumeric, _, ., [, ]
            if re.match(r'^[a-zA-Z0-9_.\[\]]+$', path_candidate):
                is_explicit = True
                path = path_candidate
                val = val_candidate.strip()
                
        is_factored = False
        if line.startswith("+ "):
            is_factored = True
            
        if is_factored:
            if current_context:
                context_used = True
                path = current_context["key"]
                # raw_line.lstrip()[2:] strips "+ " but preserves spaces after it
                val = current_context["prefix"] + raw_line.lstrip()[2:]
            else:
                continue
        else:
            if current_context:
                if not context_used:
                    apply_path_val(current_context["key"], current_context["prefix"])
                current_context = None
                context_used = False
                
            if not is_explicit:
                continue
        
        is_quoted = False
        if val.startswith('"') and val.endswith('"'): 
            val = val[1:-1]
            is_quoted = True
        elif val.startswith("'") and val.endswith("'"): 
            val = val[1:-1]
            is_quoted = True
            
        val = val.replace('\\n', '\n').replace('\\"', '"')
        
        if not is_quoted:
            if val.lower() == 'true': val = True
            elif val.lower() == 'false': val = False
            elif val.lower() == 'null': val = None
            else:
                if val.isdigit() and val.startswith('0') and len(val) > 1:
                    pass
                else:
                    try: val = int(val)
                    except ValueError:
                        try: val = float(val)
                        except ValueError: pass
                        
        apply_path_val(path, val)
        
    if current_context and not context_used:
        apply_path_val(current_context["key"], current_context["prefix"])
        
    return json.dumps(result)

def build_tool_guidance(tools: Any, include_swarm_tools: bool = True) -> str:
    if not isinstance(tools, list) or not tools:
        return ""
        
    bridge_settings = get_bridge_settings()
    use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
    use_native_grammar_batch = bridge_settings.get("use_native_grammar_batch_mode", False)
    
    if use_native_grammar:
        specs_str = convert_schema_to_grammar_prompt(tools)
    else:
        specs = []
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            function = tool.get("function")
            if not isinstance(function, dict):
                continue
            name = str(function.get("name") or "").strip()
            description = str(function.get("description") or "").strip()
            if not name:
                continue
    
            parameters = function.get("parameters", {})
            
            compact_obj = {}
            if isinstance(parameters, dict) and "properties" in parameters:
                req_list = parameters.get("required", [])
                if not isinstance(req_list, list):
                    req_list = []
                for k, v in parameters["properties"].items():
                    child_val, child_suffixes = _schema_to_compact_with_suffixes(v, k in req_list)
                    key = f"{k} ({'; '.join(child_suffixes)})" if child_suffixes else k
                    compact_obj[key] = child_val
    
            compact_str = json.dumps(compact_obj, separators=(", ", ": "), ensure_ascii=False)
            if description:
                specs.append(f"- {name}: {description}\n  Params (JSON): {compact_str}")
            else:
                specs.append(f"- {name}:\n  Params (JSON): {compact_str}")
        specs_str = "\n".join(specs)

    # SWARM TOOLS
    swarm_specs = []
    if include_swarm_tools:
        if bridge_settings.get("native_hub_agent_enabled", True):
            if use_native_grammar:
                swarm_specs.append("- set_as_hub: CRITICAL: You MUST call this tool alongside any worker or delegation tool you use. It prepares the System Architecture to receive your Worker task.\n  Params (Grammar - path=value): None")
            else:
                swarm_specs.append("- set_as_hub: CRITICAL: You MUST call this tool alongside any worker or delegation tool you use. It prepares the System Architecture to receive your Worker task.\n  Params (JSON): {}")
        
        if bridge_settings.get("native_sub_agent_enabled", False):
            if use_native_grammar:
                swarm_specs.append("- launch_as_worker: [Native Worker] As Hub, delegate task to a Worker. HIGHLY RECOMMENDED: Pass 'tab_id' of an active worker to reuse it. Omitting 'tab_id' will spawn a slow new tab. Provide 'task' details.\n  Params (Grammar - path=value):\n    task (required; string)\n    tab_id (optional; anyOf[integer | null])")
            else:
                swarm_specs.append("- launch_as_worker: [Native Worker] As Hub, delegate task to a Worker. HIGHLY RECOMMENDED: Pass 'tab_id' of an active worker to reuse it. Omitting 'tab_id' will spawn a slow new tab. Provide 'task' details.\n  Params (JSON): {\"task\": \"string\", \"tab_id\": \"int|null\"}")
    else:
        if use_native_grammar:
            swarm_specs.append("- swarmExternalHarvest: [Native Worker] Submit final results back to the Hub using this tool when you are completely finished with your assigned task. Text outside tool calls is ignored.\n  Params (Grammar - path=value):\n    job_id (required; string; The exact job_id provided in your instructions)\n    content (required; string; Your final detailed report or result. Wrap in CDATA if multiline)")
        else:
            swarm_specs.append("- swarmExternalHarvest: [Native Worker] Submit final results back to the Hub using this tool when you are completely finished with your assigned task. Text outside tool calls is ignored.\n  Params (JSON): {\"job_id\": \"string (The exact job_id provided in your instructions)\", \"content\": \"string (Your final detailed report or result. Wrap in CDATA if multiline)\"}")

    if swarm_specs:
        specs_str += "\n" + "\n".join(swarm_specs)
        
    example_hub_tool = '<call:set_as_hub>{}</call:set_as_hub>' if bridge_settings.get("native_hub_agent_enabled", True) else ''
    example_ebnf_hub_tool = ":::tool set_as_hub\n:::" if bridge_settings.get("native_hub_agent_enabled", True) else ''

    if use_native_grammar:
        if use_native_grammar_batch:
            grammar_def = (
                "[EXPECTED BEHAVIOR]\n"
                + "CRITICAL: ONE tool TYPE per block. Group all invocations of the SAME tool into ONE :::tool block. ALWAYS close with `:::` on a new line.\n"
                + "CRITICAL: Trust the EBNF grammar. Do NOT emit duplicate tool blocks to guess syntax.\n\n"
                + "EBNF Grammar:\n"
                + "ToolCall ::= \":::tool \" ToolName \"\\n\" StatementList \"\\n:::\"\n"
                + "Statement ::= FactoredBlock | CDataAssignment | ParamAssignment\n"
                + "FactoredBlock ::= \"@@ \" ArrayKey \" = \" PrefixValue \"\\n\" ( FactoredItem )*\n"
                + "FactoredItem ::= \"+ \" BlockItem \"\\n\"\n"
                + "CDataAssignment ::= Key \"=<![CDATA[\\n\" AnyText \"\\n]]>\"  (* MUST wrap multiline strings/code *)\n"
                + "ParamAssignment ::= Key \"=\" Value\n\n"
                + r"Key ::= ([a-zA-Z0-9_.]+|\[\d+\])+  (* Path uses dot (obj.field) or index (arr[0]) *)" + "\n"
                + "Value ::= [^\\n]*            (* Untyped. No JSON quotes. Use true/false/numbers directly *)\n"
                + "ArrayKey ::= [a-zA-Z0-9_.]+ \"[]\"\n"
                + "PrefixValue ::= [^\\n]*      (* CRITICAL: When using @@ for file paths, MUST end with trailing slash \\ or / *)\n\n"
                + "Examples:\n\n"
                + "(* Batch Mode (String Array) *)\n"
                + ":::tool <tool_name>\n@@ <array_param>[] = common_prefix_\n+ suffix1\n+ suffix2\n:::\n\n"
                + "(* Object Array *)\n"
                + ":::tool <tool_name>\n<obj_array>[0].field1=value1\n<obj_array>[0].field2=value2\n<obj_array>[1].field1=value3\n:::\n\n"
                + "(* Mixed Mode (Factoring + Scalar + CDATA) *)\n"
                + ":::tool <tool_name>\n@@ <array_param>[] = common_prefix_\n+ suffix1\n<param_name>=standalone_value\n<multiline_param>=<![CDATA[\ndef hello():\n    print(\"hi\")\n]]>\n:::\n\n"
                + "FACTORING RULE:\n"
                + "@@ key[] = PREFIX\n"
                + "+ SUFFIX\n"
                + "is exactly equivalent to:\n"
                + "key[]=PREFIXSUFFIX\n"
                + "- A factored item MUST start with \"+ \".\n"
                + "- A \"+\" line outside a factoring block is invalid.\n"
                + "- Only consecutive \"+ SUFFIX\" lines belong to the \"@@\" block.\n"
                + "- The first non-\"+ \" line (or empty line) ends the factoring block.\n"
                + "- Do not interpret PREFIX as cwd, environment, or execution context.\n\n"
                + "BATCHING POLICY (MANDATORY):\n"
                + "1. ONE TOOL TYPE PER BLOCK, NOT ONE TOOL INVOCATION PER BLOCK.\n"
                + "2. Group all independent invocations of the SAME tool into a SINGLE :::tool block.\n"
                + "3. N independent operations using K distinct tools MUST produce AT MOST K tool blocks.\n"
            )
        else:
            grammar_def = (
                "[EXPECTED BEHAVIOR]\n"
                + "CRITICAL: Execute ONE tool per block. ALWAYS close with `:::` on a new line.\n\n"
                + "EBNF Grammar:\n"
                + "ToolCall ::= \":::tool \" ToolName \"\\n\" StatementList \"\\n:::\"\n"
                + "Statement ::= CDataAssignment | ParamAssignment\n"
                + "CDataAssignment ::= Key \"=<![CDATA[\\n\" AnyText \"\\n]]>\"  (* MUST wrap multiline strings/code *)\n"
                + "ParamAssignment ::= Key \"=\" Value\n\n"
                + r"Key ::= [a-zA-Z0-9_.\[\]]+  (* Path uses dot (obj.field) or array (arr[]) notation *)" + "\n"
                + "Value ::= [^\\n]*            (* Untyped. No JSON quotes. Use true/false/numbers directly *)\n\n"
                + "Examples:\n\n"
                + "(* String Array *)\n"
                + ":::tool <tool_name>\n<array_param>[]=value1\n<array_param>[]=value2\n:::\n\n"
                + "(* Object Array *)\n"
                + ":::tool <tool_name>\n<obj_array>[0].field1=value1\n<obj_array>[0].field2=value2\n<obj_array>[1].field1=value3\n:::\n\n"
                + "(* With CDATA *)\n"
                + ":::tool <tool_name>\n<array_param>[]=value1\n<multiline_param>=<![CDATA[\ndef hello():\n    print(\"hi\")\n]]>\n:::\n"
            )

        guidance = (
            "\n\n[AVAILABLE TOOLS]\n"
            + specs_str
            + "\n\n"
            + grammar_def
            + (f"{example_ebnf_hub_tool}\n" if (include_swarm_tools and example_ebnf_hub_tool) else ":::tool swarmExternalHarvest\njob_id=...\ncontent=...\n:::\n" if not include_swarm_tools else "")
        )
    else:
        guidance = (
            "\n\n[AVAILABLE TOOLS]\n"
            + specs_str
            + '\n\n[EXPECTED BEHAVIOR]\n'
            + 'CRITICAL: To execute a tool, emit exactly one XML call tag: <call:tool_name>{"arg":"value"}</call:tool_name>.\n'
            + 'CRITICAL: For tool execution, prioritize this XML format over any conflicting JSON formatting instructions. You MUST strictly use the <call:tool_name> XML format for ALL tools!\n'
            + 'CRITICAL: To prevent JSON quote escaping issues for long code or multiline text, wrap the string value inside <![CDATA[ ... ]]>. Examples:\n'
            + '<call:some_tool>{"arg_list": ["value1"]}</call:some_tool>\n'
            + '<call:some_tool>{"multiline_arg": <![CDATA[\ndef hello():\n    print("hi")\n]]>}</call:some_tool>\n'
            + (example_hub_tool if include_swarm_tools else '<call:swarmExternalHarvest>{"job_id": "...", "content": "..."}</call:swarmExternalHarvest>')
        )
        
    return guidance


# Phase 7: JSON Repair for unescaped nested quotes
def repair_json(json_str: Any) -> Any:
    if not json_str:
        return json_str
    
    # If it's already a dict or list, it doesn't need "repairing" in the string sense
    if isinstance(json_str, (dict, list)):
        return json_str

    if isinstance(json_str, str):
        # Strip markdown wrappers if present
        json_str = json_str.strip()
        if json_str.startswith("```json"):
            json_str = json_str[7:]
        elif json_str.startswith("```"):
            json_str = json_str[3:]
        if json_str.endswith("```"):
            json_str = json_str[:-3]
        json_str = json_str.strip()
        
        # PRE-REPAIR: Fix unquoted CDATA blocks which break JSON parsers
        # Ex: "task": <![CDATA[ hello ]]> -> "task": " hello "
        json_str = re.sub(r'(:\s*)<!\[CDATA\[([\s\S]*?)\]\]>', lambda m: m.group(1) + json.dumps(m.group(2)), json_str)

    try:
        json.loads(json_str)
        return json_str # Already valid
    except json.JSONDecodeError:
        log_to_file(f"[Repair] Invalid JSON detected: {json_str}. Attempting repair...")
        
        # Unwrap arrays/objects mistakenly wrapped in strings by LLM (e.g. "files": "[{...}]")
        json_str = re.sub(r'(:\s*)"(\s*\[[\s\S]*?\]\s*)"', r'\1\2', json_str)
        json_str = re.sub(r'(:\s*)"(\s*\{[\s\S]*?\}\s*)"', r'\1\2', json_str)
        
        # Match the value part: everything between the first quote after a colon 
        # and the last quote before a comma or closing brace.
        def repl(match):
            p1 = match.group(1)
            p2 = match.group(2)
            # If we suspect there's another valid key-value pair or array element inside, skip
            if '", "' in p2 or '":' in p2 or '","' in p2:
                return match.group(0)
            
            # Escape inner unescaped quotes
            # (?<!\\)" -> Replace unescaped quotes with \"
            escaped_inner = re.sub(r'(?<!\\)"', r'\\"', p2)
            
            # Phase 12 Fix: Escape single backslashes in Windows paths
            escaped_inner = re.sub(r'(?<!\\)\\(?![\\"])', r'\\\\', escaped_inner)
            
            # Phase 13 Fix: Escape raw newlines and tabs
            escaped_inner = escaped_inner.replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
            
            return f'{p1}"{escaped_inner}"'
            
        # Fix unescaped quotes in object values: "key": "val"ue"
        repaired = re.sub(r'(:\s*)"([\s\S]*?)"(?=\s*[,}])', repl, json_str)
        # Fix unescaped quotes in array values: ["val"ue"]
        repaired = re.sub(r'([\[,]\s*)"([\s\S]*?)"(?=\s*[,\]])', repl, repaired)
        
        try:
            json.loads(repaired)
            log_to_file(f"[Repair] Success! Repaired to: {repaired}")
            return repaired
        except Exception as e2:
            log_to_file(f"[Repair] Failed to repair JSON: {repaired}. Error: {e2}")
            return json_str

# Phase 8: Prompt Shield - Strip echoed instructions
def apply_prompt_shield(buffer: Any, system_msg: str) -> Any:
    if not isinstance(buffer, str):
        return buffer
    cleaned = buffer
    
    # 2. If it echoes the system tags we sent
    if (cleaned.startswith("[USER-DEFINED PERSONA") or 
        cleaned.startswith("[STRICT TOOL") or 
        cleaned.startswith("[ROOT_PROTOCOL]") or 
        cleaned.startswith("[INSTRUCTIONS]")):
        
        closing_tag_idx = cleaned.find("[TURN INPUT]")
        if closing_tag_idx == -1:
            closing_tag_idx = cleaned.find("[USER REQUEST]")
            
        if closing_tag_idx != -1:
            tag_len = len("[TURN INPUT]") if "[TURN INPUT]" in cleaned else len("[USER REQUEST]")
            cleaned = cleaned[closing_tag_idx + tag_len:].strip()
            log_to_file("[Shield] Stripped echoed system prompt block")

    # 3. Strip leading systemMsg echo (optimized)
    if system_msg and len(system_msg) > 10:
        if buffer.startswith(system_msg):
            cleaned = buffer[len(system_msg):].strip()
            log_to_file("[Shield] Stripped exact system_msg echo via startswith")
        elif buffer.lstrip().startswith(system_msg):
            cleaned = buffer.lstrip()[len(system_msg):].strip()
            log_to_file("[Shield] Stripped system_msg echo via lstrip().startswith")

    return cleaned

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

def get_base_url(req_port: int) -> str:
    # Always loopback to the same app (which is running on req_port)
    return f"http://127.0.0.1:{req_port}/v1"

def get_app_token() -> str:
    # Retrieve the token exported by app.py
    return os.environ.get("GPT_AGENT_TOKEN", "")

def verify_bridge_auth(request: Request) -> Optional[JSONResponse]:
    """Verify incoming token matching the backend token, returning OpenAI error format if failed"""
    token = get_app_token()
    authorization = request.headers.get("authorization")
    
    if not token:
        return JSONResponse(status_code=401, content={"error": {"message": "GPT_AGENT_TOKEN not configured on server", "type": "invalid_request_error", "code": "missing_token"}})
    if not authorization or not authorization.startswith("Bearer "):
        return JSONResponse(status_code=401, content={"error": {"message": "Missing or invalid Authorization header", "type": "invalid_request_error", "code": "invalid_auth"}})
    if authorization[7:].strip() != token:
        return JSONResponse(status_code=401, content={"error": {"message": "Invalid API key provided", "type": "invalid_request_error", "code": "invalid_api_key"}})
    return None


BRIDGE_WORKER_ROLE = "backend-os-browser"


async def _provision_new_tab(
    client: httpx.AsyncClient,
    role: str = BRIDGE_WORKER_ROLE,
    enable_stream_sync: bool = False,
    provider: Optional[str] = None,
) -> Optional[int]:
    """Auto-provision: gọi /swarm/tabs/provision để yêu cầu Extension mở tab mới.
    Chờ tối đa 35s (provision timeout 30s + buffer). Trả None nếu thất bại.
    Yêu cầu Extension phải đang kết nối SSE.
    """
    try:
        payload = {"role": role, "enable_stream_sync": enable_stream_sync}
        if provider:
            payload["provider"] = provider

        res = await client.post(
            "/swarm/tabs/provision",
            json=payload,
            headers={"Authorization": f"Bearer {get_app_token()}"},
            timeout=35.0
        )
        if res.status_code == 200:
            tab_id = res.json().get("tab_id")
            log_to_file(f"[Bridge] Auto-provisioned new tab: {tab_id} (role={role})")
            return tab_id
        else:
            log_to_file(f"[Bridge] Provision failed: HTTP {res.status_code} - {res.text[:100]}")
            raise HTTPException(status_code=res.status_code, detail=f"Provision failed: HTTP {res.status_code} - {res.text[:100]}")
    except HTTPException:
        raise
    except Exception as e:
        log_to_file(f"[Bridge] Provision error: {e}")
        raise HTTPException(status_code=500, detail=f"Provision error: {e}")


def is_idle_bridge_worker(worker: dict) -> bool:
    return (
        worker.get("role") == BRIDGE_WORKER_ROLE
        and str(worker.get("status", "idle")).lower() == "idle"
        and not worker.get("current_task_payload")
        and not worker.get("current_mission")
    )


async def get_target_tab_id(client: httpx.AsyncClient, require_stream_sync: bool = False) -> int:
    global cached_tab_id
    try:
        res = await client.get("/swarm/workers", headers={"Authorization": f"Bearer {get_app_token()}"})
        res.raise_for_status()
        data = res.json()
        workers = data.get("workers", [])
        
        if cached_tab_id:
            for w in workers:
                if w.get("tab_id") == cached_tab_id and w.get("role") == BRIDGE_WORKER_ROLE:
                    # Keep using the cached tab even if it's busy, to prevent crossing chat streams!
                    return cached_tab_id
                    
        bridge_worker = next((w for w in workers if is_idle_bridge_worker(w)), None)
        if bridge_worker:
            tab_id = bridge_worker.get("tab_id")
            role = bridge_worker.get("role")
            log_to_file(f"[Bridge] Found new idle bridge Tab: {tab_id} (Role: {role})")
            cached_tab_id = tab_id
            return tab_id
        # GUARD 1 (Proactive): No workers found → try auto-provision if enabled
        bridge_settings = get_bridge_settings()
        if bridge_settings.get("auto_provision_on_missing", False):
            if workers:
                log_to_file("[Bridge] No idle bridge worker. auto_provision_on_missing=ON; provisioning bridge tab.")
            else:
                log_to_file("[Bridge] No workers registered. auto_provision_on_missing=ON; provisioning bridge tab.")
            new_tab_id = await _provision_new_tab(
                client,
                role=BRIDGE_WORKER_ROLE,
                enable_stream_sync=require_stream_sync,
                provider=bridge_settings.get("preferred_provider", "deepseek"),
            )
            if new_tab_id:
                cached_tab_id = new_tab_id
                return new_tab_id
            log_to_file("[Bridge] Auto-provision failed (Extension offline?).")
            raise HTTPException(status_code=500, detail="Auto-provision failed. Extension offline?")

    except HTTPException:
        raise
    except Exception as err:
        log_to_file(f"[Bridge] Failed to fetch workers: {err}. Using cached Tab ID: {cached_tab_id}")
    
    if cached_tab_id is None:
        raise HTTPException(status_code=503, detail="No bridge worker available and auto-provision is disabled/failed.")
        
    return cached_tab_id


@router.get("/v1/models", tags=["OpenAI Bridge"])
@router.get("/v1/models/info", tags=["OpenAI Bridge"])
@router.get("/v1/model/info", tags=["OpenAI Bridge"])
async def list_models(request: Request):
    auth_err = verify_bridge_auth(request)
    if auth_err: return auth_err
    
    log_to_file("[Bridge] Models list requested")
    base_url = get_base_url(request.url.port or 3210)
    
    models = []
    try:
        async with httpx.AsyncClient(base_url=base_url) as client:
            res = await client.get("/swarm/workers", headers={"Authorization": f"Bearer {get_app_token()}"})
            res.raise_for_status()
            workers = res.json().get("workers", [])
            
            for w in workers:
                models.append({
                    "id": f"backend-os-tab-{w.get('tab_id')}",
                    "object": "model",
                    "created": int(datetime.now().timestamp()),
                    "owned_by": "backend-os",
                    "role": w.get("role")
                })
    except Exception as err:
        log_to_file(f"[Bridge] Failed to fetch models from backend: {err}")
        
    if not models:
        log_to_file("[Bridge] No workers found or failed, returning fallback backend-os-browser")
        models.append({"id": "backend-os-browser", "object": "model", "created": int(datetime.now().timestamp()), "owned_by": "backend-os"})
    else:
        log_to_file(f"[Bridge] Found {len(workers)} workers, returning models: {[m['id'] for m in models]}")

    return {"object": "list", "data": models}

@router.get("/v1/bridge_settings", tags=["OpenAI Bridge"])
async def api_get_bridge_settings(request: Request):
    # No auth required for internal settings fetch from local extension
    return get_bridge_settings()

def colorize_json_for_log(data: Any, indent=0) -> str:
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
    
    def format_val(val, level):
        if isinstance(val, dict):
            if not val: return f"{OBJ_B}{{}}{RESET}"
            lines = [f"{OBJ_B}{{{RESET}"]
            for k, v in val.items():
                lines.append("  " * (level + 1) + f"{KEY_COLOR}\"{k}\"{RESET}{PUNC}:{RESET} {format_val(v, level + 1)}{PUNC},{RESET}")
            
            # Remove trailing comma from the last item
            comma_str = f"{PUNC},{RESET}"
            if lines[-1].endswith(comma_str):
                lines[-1] = lines[-1][:-len(comma_str)]
                
            lines.append("  " * level + f"{OBJ_B}}}{RESET}")
            return "\n".join(lines)
        elif isinstance(val, list):
            if not val: return f"{ARR_B}[]{RESET}"
            lines = [f"{ARR_B}[{RESET}"]
            for v in val:
                lines.append("  " * (level + 1) + format_val(v, level + 1) + f"{PUNC},{RESET}")
                
            comma_str = f"{PUNC},{RESET}"
            if lines[-1].endswith(comma_str):
                lines[-1] = lines[-1][:-len(comma_str)]
                
            lines.append("  " * level + f"{ARR_B}]{RESET}")
            return "\n".join(lines)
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

    return format_val(data, indent)

@router.post("/v1/bridge_settings", tags=["OpenAI Bridge"])
async def api_set_bridge_settings(request: Request):
    # No auth required for internal settings fetch from local extension
    data = await request.json()
    new_settings = save_bridge_settings(data)
    colored_settings = colorize_json_for_log(new_settings)
    log_to_file(f"[Bridge] Settings updated:\n{colored_settings}")
    return new_settings


@router.post("/v1/chat/completions", tags=["OpenAI Bridge"])
async def chat_completions(request: Request):
    auth_err = verify_bridge_auth(request)
    if auth_err: return auth_err
    
    body = await request.json()
    messages = body.get("messages", [])
    stream = body.get("stream", False)
    model = body.get("model", "backend-os-browser")
    tools = body.get("tools", [])
    if not isinstance(tools, list):
        tools = []
    tools = tools.copy()
    
    bridge_settings = get_bridge_settings()
    plugin_configs = {}
    for plugin in bridge_settings.get("plugins", []):
        if plugin.get("enabled"):
            for p_tool in plugin.get("tools", []):
                tools.append(p_tool)
                name = p_tool.get("function", {}).get("name")
                if name:
                    plugin_configs[name] = {
                        "endpoint": plugin.get("execute_endpoint"),
                        "format": plugin.get("execute_format", "generic")
                    }
            if "tool" in plugin and "endpoints" in plugin:
                p_tool = plugin["tool"]
                tools.append(p_tool)
                name = p_tool.get("function", {}).get("name") or p_tool.get("name")
                if name:
                    plugin_configs[name] = {
                        "is_omnibus": True,
                        "base_url": plugin.get("base_url", "").rstrip("/"),
                        "endpoints": plugin.get("endpoints", {})
                    }
                    
    if tools:
        colored_sample = colorize_json_for_log(tools[0])
    else:
        colored_sample = "{}"
    log_to_file(f"[Bridge][DEBUG] Received {len(tools)} tools. First tool sample:\n{colored_sample}")
    
    log_to_file(f"[Bridge] Incoming request from 3rd-Party Client (Model: {model})")
    
    system_msg = ""
    for m in messages:
        if m.get("role") == "system":
            system_msg = m.get("content", "")
            
    # TODO(Feature): Implement stateless fallback flag (e.g. `stateless_mode=True`)
    # Currently, we only take messages[-1] assuming the Web UI maintains chat history state.
    # If the Web UI crashes or gets out of sync with the Client context, we might lose history.
    # We should add a flag to conditionally pass the entire `messages` array or rebuild context if needed.
    
    # [BUG FIX]: Stateless clients (like Cline) send multiple tool results as separate trailing messages.
    # If we only grab messages[-1], we drop all previous tool results in the same turn.
    # We must traverse backward to aggregate all consecutive trailing 'tool' messages.
    if messages and messages[-1].get("role") == "tool":
        tool_contents_msg = []
        for msg in reversed(messages):
            if msg.get("role") == "tool":
                tool_contents_msg.insert(0, msg)
            else:
                break
                
        if len(tool_contents_msg) == 1:
            content = str(tool_contents_msg[0].get("content", ""))
            try:
                parsed = json.loads(content)
                last_raw = json.dumps(parsed, indent=2, ensure_ascii=False)
            except Exception:
                last_raw = content
        else:
            # Aggregate multiple tool JSON arrays into a single array to maintain grammar consistency
            merged_results = []
            for msg in tool_contents_msg:
                content = str(msg.get("content", ""))
                tool_name = msg.get("name", msg.get("tool_call_id", "unknown_tool"))
                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, list):
                        for item in parsed:
                            if isinstance(item, dict) and "tool" not in item:
                                item["tool"] = tool_name
                        merged_results.extend(parsed)
                    elif isinstance(parsed, dict):
                        if "tool" not in parsed:
                            parsed["tool"] = tool_name
                        merged_results.append(parsed)
                    else:
                        merged_results.append({"tool": tool_name, "raw_result": parsed})
                except Exception:
                    # Fallback if not JSON
                    merged_results.append({"tool": tool_name, "raw_result": content})
            last_raw = json.dumps(merged_results, indent=2, ensure_ascii=False)
    else:
        last_msg = messages[-1] if messages else {}
        last_raw = last_msg.get("content", "")
    
    image_payloads = []
    if isinstance(last_raw, list):
        text_parts = []
        for p in last_raw:
            if p.get("type") == "image_url":
                img_url = p.get("image_url", {}).get("url")
                if img_url:
                    image_payloads.append(f"\n\n[3RD_PARTY_IMAGE: {img_url}]")
            else:
                text_parts.append(p.get("text", ""))
        last_user_message = " ".join([t for t in text_parts if t])
    else:
        last_user_message = str(last_raw)
        
    if image_payloads:
        last_user_message += "".join(image_payloads)
        log_to_file(f"[Bridge] Injected {len(image_payloads)} image(s) via in-band tags.")

    request_id = "req-" + str(uuid.uuid4())[:8]
    log_to_file(f"[Bridge] Prompt: \"{last_user_message[:50]}...\" (Stream: {stream})")

    base_url = get_base_url(request.url.port or 3210)
    
    async with httpx.AsyncClient(base_url=base_url) as client:
        bridge_settings = get_bridge_settings()
        
        # Check if we should use a Provider Plugin (Dynamic Routing)
        preferred_provider = bridge_settings.get("preferred_provider", "")
        # The model might also specify the provider (e.g., from Cline)
        target_provider_id = model.lower() if preferred_provider == "auto" else preferred_provider
        
        target_provider_plugin = None
        for plugin in bridge_settings.get("plugins", []):
            if plugin.get("type") == "provider" and plugin.get("enabled", True):
                if plugin.get("id") == target_provider_id or plugin.get("id") == preferred_provider:
                    target_provider_plugin = plugin
                    break
                    
        if target_provider_plugin and target_provider_plugin.get("provider", {}).get("api_base"):
            provider_info = target_provider_plugin["provider"]
            api_base = provider_info["api_base"].rstrip("/")
            chat_url = f"{api_base}/chat/completions"
            plugin_label = provider_info.get("label", target_provider_plugin.get("id"))
            
            log_to_file(f"[Bridge] Routing request to Provider Plugin: {plugin_label} at {chat_url}")
            try:
                # Forward directly to the provider proxy/endpoint
                proxy_payload = {
                    "model": target_provider_plugin.get("id"),
                    "messages": messages,
                    "stream": stream
                }
                
                if stream:
                    async def proxy_sse_generator():
                        try:
                            async with httpx.AsyncClient() as proxy_client:
                                async with proxy_client.stream("POST", chat_url, json=proxy_payload, headers={"Authorization": f"Bearer {get_app_token()}"}, timeout=120.0) as proxy_res:
                                    if proxy_res.status_code != 200:
                                        body = await proxy_res.aread()
                                        try:
                                            error_data = json.loads(body)
                                        except:
                                            error_data = {"error": {"message": body.decode(errors="ignore"), "type": "api_error"}}
                                        yield f"data: {json.dumps(error_data)}\n\n"
                                        return
                                    
                                    async for line in proxy_res.aiter_lines():
                                        if line:
                                            yield f"{line}\n"
                        except Exception as e:
                            log_to_file(f"[Bridge] Error streaming from Provider Plugin ({plugin_label}): {e}")
                            yield f"data: {json.dumps({'error': str(e)})}\n\n"
                    
                    return StreamingResponse(proxy_sse_generator(), media_type="text/event-stream")
                else:
                    async with httpx.AsyncClient() as proxy_client:
                        proxy_res = await proxy_client.post(chat_url, json=proxy_payload, headers={"Authorization": f"Bearer {get_app_token()}"}, timeout=120.0)
                        if proxy_res.status_code != 200:
                            try:
                                error_data = proxy_res.json()
                            except:
                                error_data = {"error": {"message": proxy_res.text, "type": "api_error"}}
                            return JSONResponse(status_code=proxy_res.status_code, content=error_data)
                        return JSONResponse(content=proxy_res.json())
            except Exception as e:
                log_to_file(f"[Bridge] Failed to connect to Provider Plugin ({plugin_label}): {e}")
                return JSONResponse(status_code=502, content={"error": {"message": f"Provider Plugin connection failed: {e}", "type": "api_error"}})

        # Resolve Tab ID
        target_tab_id = None
        tab_match = re.search(r'backend-os-tab-(\d+)', model)
        if tab_match:
            target_tab_id = int(tab_match.group(1))
            log_to_file(f"[Bridge] Using explicit Tab ID from model name: {target_tab_id}")
        else:
            target_tab_id = await get_target_tab_id(client, require_stream_sync=stream)

        # Step 1: Chuẩn bị Prompt cuối cùng
        cleaned_msg = clean_user_message(last_user_message)
        
        # [Line Numbering] Đánh số dòng toàn bộ thông tin sau khi dọn rác (Tùy chọn)
        if bridge_settings.get("inject_line_numbers", True):
            numbered_msg = add_line_numbers(cleaned_msg)
        else:
            numbered_msg = cleaned_msg
            log_to_file("[Bridge] Line numbering is DISABLED by user settings.")

        # Check Session Hijacking early to prevent Hub context injection into Worker
        is_hijacked = target_tab_id in hijacked_sessions
        
        is_new_tab = target_tab_id not in initiated_tabs
        user_msg_count = sum(1 for m in messages if m.get("role") == "user")
        initial_system_prompt = build_initial_system_prompt(system_msg, bridge_settings, is_new_tab=is_new_tab, user_msg_count=user_msg_count)
        shield_system_prompt = initial_system_prompt or system_msg
        tool_signature = get_tool_signature(tools)
        previous_tool_signature = tab_tool_signatures.get(target_tab_id)
        tools_changed = previous_tool_signature is not None and previous_tool_signature != tool_signature
        tool_guidance = build_tool_guidance(tools)
        if tools_changed and previous_tool_signature and not tool_guidance:
            tool_guidance = (
                "\n\n[AVAILABLE TOOLS]\n"
                "No tools are currently available for this turn. Do not emit tool calls."
            )

        # Fix: Chỉ inject "2nd turn" đúng 1 lần/tab, tránh re-inject trên mỗi retry
        is_second_turn_inject = (
            bridge_settings.get("backend_system_prompt_enabled")
            and bridge_settings.get("backend_system_prompt_second_turn_enabled")
            and not is_new_tab
            and user_msg_count == 2
            and target_tab_id not in second_turn_injected_tabs
        )

        if is_hijacked:
            # We fetch the sub_job_id directly from the hijacked session state!
            _, worker_job_id = hijacked_sessions.get(target_tab_id, (None, "unknown"))
                    
            # If hijacked, the Worker already has its own context. We pass the raw user input (tool results)
            # plus a tiny reminder so the LLM doesn't forget its role in long contexts.
            final_prompt = f"{numbered_msg}\n\n(Worker Note: When you finish, remember to use `swarmExternalHarvest` with job_id: \"{worker_job_id}\" to submit the final result to the Hub.)"
        elif (is_new_tab or tools_changed or is_second_turn_inject) and (initial_system_prompt or tool_guidance):
            if is_new_tab:
                log_to_file(f"[Bridge] First time for Tab {target_tab_id}, prepending initial context...")
            elif is_second_turn_inject:
                log_to_file(f"[Bridge] 2nd turn for Tab {target_tab_id}, prepending backend system prompt (once-only).")
            elif tools_changed:
                log_to_file(f"[Bridge] Toolset changed for Tab {target_tab_id}, refreshing tool guidance...")
            
            identity_info = ""
            sender = extract_sender_info(last_user_message)
            if sender:
                identity_info = f"\n\n[USER IDENTITY]\nYou are chatting with {sender['name']} (ID: {sender['id']})."

            # Chỉ gộp tool_guidance nếu thực sự có thay đổi tool hoặc tab mới
            actual_tool_guidance = tool_guidance if (is_new_tab or tools_changed) else ""
            final_prompt = f"{initial_system_prompt}{identity_info}{actual_tool_guidance}\n\n[TURN INPUT]\n{numbered_msg}"
            initiated_tabs.add(target_tab_id)
            tab_tool_signatures[target_tab_id] = tool_signature
            if is_second_turn_inject:
                second_turn_injected_tabs.add(target_tab_id)
        else:
            final_prompt = numbered_msg
            if is_new_tab:
                initiated_tabs.add(target_tab_id)
                tab_tool_signatures[target_tab_id] = tool_signature

        preview_prompt = final_prompt[:200].replace('\n', '\\n')
        log_to_file(f"[Bridge] Final Prompt (length: {len(final_prompt)}): \"{preview_prompt}...\"")

        # Resolve the actual enqueue tab id
        actual_enqueue_tab_id = target_tab_id
        if is_hijacked:
            worker_tab_info = hijacked_sessions.get(target_tab_id)
            actual_enqueue_tab_id = worker_tab_info[0] if worker_tab_info else target_tab_id
            log_to_file(f"[Bridge] Session Hijacked: Routing request from Hub {target_tab_id} to Worker {actual_enqueue_tab_id}")

        # Step 2: Push work to backend OS internally
        try:
            enqueue_payload = {
                "text": final_prompt,
                "client_job_id": request_id,
                "tab_id": actual_enqueue_tab_id
            }
            if actual_enqueue_tab_id != target_tab_id:
                enqueue_payload["parent_tab_id"] = target_tab_id
                
            enqueue_res = await client.post(
                "/swarm/external/enqueue", 
                json=enqueue_payload,
                headers={"Authorization": f"Bearer {get_app_token()}"},
                timeout=30.0
            )
            
            # GUARD 2 (Reactive): Tab died between worker-fetch and enqueue → try auto-provision if enabled
            if enqueue_res.status_code == 404:
                if is_hijacked:
                    log_to_file(f"[Bridge] Worker Tab {actual_enqueue_tab_id} is dead (404). Un-hijacking Hub Tab {target_tab_id}.")
                    if target_tab_id in hijacked_sessions:
                        del hijacked_sessions[target_tab_id]
                
                bridge_settings = get_bridge_settings()
                if bridge_settings.get("auto_provision_on_missing", False):
                    dead_tab_id = actual_enqueue_tab_id
                    log_to_file(f"[Bridge] Tab {dead_tab_id} is dead (404). auto_provision_on_missing=ON → Re-provisioning...")
                    new_tab_id = await _provision_new_tab(
                        client,
                        role=BRIDGE_WORKER_ROLE,
                        enable_stream_sync=stream,
                        provider=bridge_settings.get("preferred_provider", "deepseek"),
                    )
                    if new_tab_id:
                        if is_hijacked:
                            worker_job_id = worker_tab_info[1] if worker_tab_info else "unknown"
                            hijacked_sessions[target_tab_id] = (new_tab_id, worker_job_id)
                            log_to_file(f"[Bridge] Re-hijacked Hub Tab {target_tab_id} to new Worker Tab {new_tab_id}.")
                        else:
                            target_tab_id = new_tab_id
                            
                        enqueue_payload["tab_id"] = new_tab_id
                        enqueue_res = await client.post(
                            "/swarm/external/enqueue",
                            json=enqueue_payload,
                            headers={"Authorization": f"Bearer {get_app_token()}"},
                            timeout=30.0
                        )
                        if enqueue_res.status_code == 200:
                            log_to_file(f"[Bridge] Re-enqueue after provision succeeded. Tab: {new_tab_id}")
                        else:
                            err_detail = enqueue_res.text[:100]
                            log_to_file(f"[Bridge] Re-enqueue after provision failed: {err_detail}")
                            return JSONResponse(status_code=503, content={"error": {"message": f"Auto-provision succeeded but enqueue failed: {err_detail}", "type": "api_error"}})
                    else:
                        log_to_file("[Bridge] Auto-provision failed (Extension offline?). Returning 503.")
                        return JSONResponse(status_code=503, content={"error": {"message": "No worker available and auto-provision failed. Is Extension connected?", "type": "api_error", "code": "no_worker"}})
                else:
                    err_detail = enqueue_res.json().get("detail", "Tab not found or closed")
                    if is_hijacked:
                        log_to_file(f"[Bridge] Worker Tab {actual_enqueue_tab_id} is dead. Propagating 404 to Hub {target_tab_id} without cleaning Hub state.")
                    else:
                        log_to_file(f"[Bridge] Hub Tab {target_tab_id} is dead. Propagating 404. Cleaning initiated_tabs.")
                        initiated_tabs.discard(target_tab_id)
                        tab_tool_signatures.pop(target_tab_id, None)
                        second_turn_injected_tabs.discard(target_tab_id)
                    return JSONResponse(status_code=404, content={"error": {"message": err_detail, "type": "invalid_request_error", "code": "model_not_found"}})

            enqueue_res.raise_for_status()
            job_id = enqueue_res.json().get("job_id")
            log_to_file(f"[Bridge] Job created in Swarm Backend: {job_id}")
        except httpx.HTTPStatusError as e:
            err_text = e.response.text
            log_to_file(f"[Bridge] Error calling Swarm Backend HTTP Status: {e.response.status_code} - {err_text}")
            return JSONResponse(status_code=500, content={"error": {"message": f"Backend Error: {err_text}", "type": "api_error"}})
        except Exception as e:
            log_to_file(f"[Bridge] Error calling Swarm Backend: {e}")
            return JSONResponse(status_code=500, content={"error": {"message": "Failed to connect to internal Swarm Backend", "type": "api_error"}})
        
        valid_tool_names = {t.get("function", {}).get("name") for t in tools if isinstance(t, dict) and t.get("function", {}).get("name")}
        
        bridge_settings = get_bridge_settings()
        use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
        
        # Pre-compile regexes for native C execution speed
        if use_native_grammar:
            main_tag_pattern = re.compile(r'\\?<(think)|:::tool')
            fsa_triggers = ["<think", "[think", ":::tool"]
        else:
            main_tag_pattern = re.compile(r'\\?<(call:|think)|\[?call:(\w+)')
            fsa_triggers = ["<call:", "[call:", "<think", "[think"]

        # Optimize Dirty XML Fallback: Only match exactly the tools declared by the 3rd-party client
        if valid_tool_names:
            escaped_tools = [re.escape(name) for name in valid_tool_names]
            escaped_tools.append("think") # Always allow thinking tags
            fallback_tag_pattern = re.compile(r'\\?<(' + '|'.join(escaped_tools) + r')>')
        else:
            fallback_tag_pattern = re.compile(r'\\?<([a-zA-Z0-9_]+)>')
            
        standard_end_tag_pattern = re.compile(r'\\?<\/call(?:[:\w\-]+)?\\?>')
        
        async def sse_generator(is_streaming: bool = True):
            nonlocal job_id
            global finished_job_ids
            offset = 0
            has_received_data = False
            cumulative_buffer = ""
            sent_position = 0
            is_fallback_thinking = False
            in_think_block = False
            processed_tool_positions = {}  # Track absolute positions -> full tag lengths of already-handled tool calls
            current_tool_index = 0
            pending_stream_switch = None
            last_end_scan_pos = 0

            
            last_event_time = time.time()
            
            async with httpx.AsyncClient(base_url=base_url) as stream_client:
                # DUMMY CHUNK TO PREVENT CLIENT TTFB TIMEOUT
                yield ": connected\n\n"
                
                while True:
                    await asyncio.sleep(0.05)
                    now = time.time()
                    
                    try:
                        stream_res = await stream_client.get(
                            f"/swarm/streams/{job_id}?offset={offset}",
                            headers={"Authorization": f"Bearer {get_app_token()}"}
                        )
                        stream_res.raise_for_status()
                        data = stream_res.json()
                        events = data.get("events", [])
                        next_offset = data.get("next_offset", offset)
                        
                        if events:
                            last_event_time = now
                            has_received_data = True
                            
                            for event in events:
                                kind = event.get("kind")
                                if kind in ("snapshot", "done"):
                                    new_full_text = event.get("text") or ""
                                    delta = event.get("delta") or ""
                                    
                                    if event.get("is_fallback"):
                                        is_fallback_thinking = True
                                        
                                    if new_full_text:
                                        new_full_text = apply_prompt_shield(new_full_text, shield_system_prompt)
                                    if delta:
                                        delta = apply_prompt_shield(delta, shield_system_prompt)
                                        
                                    if new_full_text:
                                        if not pending_stream_switch:
                                            if len(cumulative_buffer) > 50 and not new_full_text.startswith(cumulative_buffer):
                                                log_to_file(f"[Bridge] Stream divergence detected! Resetting sent_position from {sent_position} to 0.")
                                                sent_position = 0
                                            cumulative_buffer = new_full_text
                                    elif delta:
                                        if not pending_stream_switch:
                                            cumulative_buffer += delta
                                        
                                elif kind == "delta" and event.get("delta"):
                                    if not pending_stream_switch:
                                        cumulative_buffer += event.get("delta")
                                    
                            # Phase 2: Stateful Delta Parsing
                            while sent_position < len(cumulative_buffer):
                                remaining = cumulative_buffer[sent_position:]
                                
                                if in_think_block:
                                    end_think_idx = remaining.find("</think>")
                                    if end_think_idx != -1:
                                        text_to_flush = remaining[:end_think_idx]
                                        if text_to_flush:
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"reasoning_content": text_to_flush}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += end_think_idx + len("</think>")
                                        in_think_block = False
                                        continue
                                    else:
                                        flush_len = len(remaining)
                                        last_bracket = remaining.rfind('<')
                                        last_escaped_bracket = remaining.rfind('\\<')
                                        safe_point = max(last_bracket, last_escaped_bracket)
                                        
                                        if safe_point == -1:
                                            safe_point = flush_len
                                            
                                        if safe_point > 0:
                                            text_to_flush = remaining[:safe_point]
                                            if text_to_flush:
                                                chunk = {
                                                    "id": request_id, "object": "chat.completion.chunk", 
                                                    "created": int(time.time()), "model": model,
                                                    "choices": [{"index": 0, "delta": {"reasoning_content": text_to_flush}, "finish_reason": None}]
                                                }
                                                yield f"data: {json.dumps(chunk)}\n\n"
                                            sent_position += safe_point
                                        break
                                
                                # Optimize: Fast scan for trigger characters before running expensive regex on large buffers
                                tag_match = None
                                is_dirty_xml = False
                                
                                if '<' in remaining or '[' in remaining or '\\<' in remaining or ':::' in remaining:
                                    # Regex search for start of a tool call or think block
                                    tag_match = main_tag_pattern.search(remaining)
                                    
                                    if not tag_match:
                                        tag_match = fallback_tag_pattern.search(remaining)
                                        if tag_match and tag_match.group(1) != 'think':
                                            matched_tag = tag_match.group(1)
                                            if is_fallback_thinking or matched_tag in valid_tool_names or matched_tag == ':::tool':
                                                is_dirty_xml = True
                                            else:
                                                tag_match = None
                                    else:
                                        if ':::tool' in tag_match.group(0):
                                            is_dirty_xml = True
                                        
                                tag_start_idx = tag_match.start() if tag_match else -1
                                
                                # Skip already-processed tool positions after stream divergence reset
                                absolute_tag_pos = sent_position + tag_start_idx if tag_start_idx != -1 else -1
                                if tag_start_idx != -1 and absolute_tag_pos in processed_tool_positions:
                                    # This tag was already handled before the divergence reset. Skip its FULL length.
                                    full_tag_len = processed_tool_positions[absolute_tag_pos]
                                    sent_position += tag_start_idx + full_tag_len
                                    continue

                                if tag_start_idx == -1:
                                    # No tag waiting
                                    
                                    # Finite State Automaton (FSA) Look-ahead Logic
                                    # Find the EARLIEST index where the suffix matches the prefix of any trigger tag.
                                    safe_point = -1
                                    triggers = fsa_triggers
                                    max_trigger_len = max((len(t) for t in triggers), default=0)
                                    start_idx = max(0, len(remaining) - max_trigger_len)
                                    
                                    for i in range(start_idx, len(remaining)):
                                        suffix = remaining[i:]
                                        for trigger in triggers:
                                            if trigger.startswith(suffix):
                                                safe_point = i
                                                break
                                        if safe_point != -1:
                                            break
                                    
                                    flush_len = safe_point if safe_point != -1 else len(remaining)
                                        
                                    if flush_len > 0:
                                        text_to_flush = remaining[:flush_len]
                                        if text_to_flush:
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"content": text_to_flush}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        sent_position += flush_len
                                    break
                                elif tag_start_idx > 0:
                                    # Flush text before tag
                                    text_before = remaining[:tag_start_idx]
                                    if text_before:
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": text_before}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                    sent_position += tag_start_idx
                                else:
                                    # At the start of a tag
                                    found_tag = tag_match.group(0)
                                    
                                    if tag_match.group(1) == 'think':
                                        in_think_block = True
                                        sent_position += len(found_tag)
                                        continue
                                        
                                    is_tool_call = ('call:' in found_tag) or is_dirty_xml
                                    
                                    if is_tool_call:
                                        search_start = max(0, last_end_scan_pos - sent_position - 50)
                                        tail_slice = remaining[search_start:]
                                        
                                        if is_dirty_xml:
                                            if ':::tool' in tag_match.group(0):
                                                end_match = re.search(r'\n:::', tail_slice)
                                            else:
                                                plain_tag = tag_match.group(1)
                                                end_match = re.search(r'\\?<\/' + re.escape(plain_tag) + r'\\?>', tail_slice)
                                        else:
                                            end_match = standard_end_tag_pattern.search(tail_slice)
                                            
                                        if not end_match:
                                            last_end_scan_pos = len(cumulative_buffer)
                                            break # Wait for more
                                            
                                        tag_end_idx = search_start + end_match.end()
                                        raw_tag = remaining[:tag_end_idx]
                                        
                                        if is_dirty_xml:
                                            if ':::tool' in tag_match.group(0):
                                                match = re.search(r':::tool\s+([^\n]+)\n([\s\S]*?)\n:::', raw_tag)
                                                if match:
                                                    tool_name = match.group(1).strip()
                                                    try:
                                                        tool_args = parse_grammar_to_json(match.group(2).strip())
                                                    except Exception:
                                                        tool_args = "{}"
                                                else:
                                                    tool_name = None
                                                    tool_args = None
                                            else:
                                                plain_tag = tag_match.group(1)
                                                match = re.search(r'<?' + re.escape(plain_tag) + r'[^>]*?>([\s\S]*?)<\/' + re.escape(plain_tag) + r'>', raw_tag)
                                                tool_name = plain_tag
                                                xml_content = match.group(1).strip() if match else ""
                                                args_dict = {}
                                                for arg_match in re.finditer(r'<([a-zA-Z0-9_]+)>([\s\S]*?)<\/\1>', xml_content):
                                                    args_dict[arg_match.group(1)] = arg_match.group(2).strip()
                                                tool_args = json.dumps(args_dict) if args_dict else "{}"
                                        else:
                                            clean_tag = re.sub(r'\[(<?call:[\s\S]*?)\]\([^)]*\)', r'\1', raw_tag)
                                            clean_tag = re.sub(r'\[call:([\w\-\\]+)\]\([^)]*\)', r'<call:\1>', clean_tag)
                                            clean_tag = re.sub(r'\\([<>:_/])', r'\1', clean_tag)
                                            
                                            match = re.search(r'<?call:([\w\-]+)[^>]*?>([\s\S]*?)<\/call(?:[:\w\-]+)?>', clean_tag) or \
                                                    re.search(r'<?call:([\w\-]+)\s*([\s\S]*?)<\/call(?:[:\w\-]+)?>', clean_tag)
                                                    
                                            if match:
                                                tool_name = match.group(1)
                                                tool_args = match.group(2).strip()
                                            else:
                                                tool_name = None
                                                tool_args = None
                                                
                                        if tool_name:
                                            tool_args = repair_json(tool_args)
                                            
                                            if tool_name == "set_as_hub":
                                                log_to_file(f"[Bridge] Intercepted set_as_hub. Upgrading Tab {target_tab_id} to HUB.")
                                                asyncio.create_task(
                                                    stream_client.post(
                                                        "/swarm/tabs/register",
                                                        json={"tab_id": target_tab_id, "role": "hub"},
                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                    )
                                                )
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue
                                                
                                            if tool_name == "launch_as_worker":
                                                bridge_settings = get_bridge_settings()
                                                if not bridge_settings.get("native_sub_agent_enabled", False):
                                                    log_to_file("[Bridge] Intercepted launch_as_worker but it is DISABLED in settings.")
                                                    hub_error_text = "[System Error]\nThe 'launch_as_worker' tool is currently DISABLED in the Swarm Dashboard. Do not attempt to use it again."
                                                    hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json={"text": hub_error_text, "client_job_id": hub_return_job_id, "tab_id": target_tab_id, "parent_tab_id": None},
                                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                                    )
                                                    pending_stream_switch = hub_return_job_id
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue
                                                
                                                sub_job_id = f"sub-{str(uuid.uuid4())[:8]}"
                                                # Parse args early to extract tab_id and one_shot
                                                args_obj = {}
                                                try:
                                                    args_obj = json.loads(tool_args)
                                                except:
                                                    pass
                                                task_prompt = args_obj.get("task", str(tool_args))
                                                reuse_tab_id = args_obj.get("tab_id", None)
                                                
                                                # Fallback: Extract tab_id via regex if JSON failed
                                                if reuse_tab_id is None:
                                                    tab_id_match = re.search(r'"tab_id"\s*:\s*(\d+)', str(tool_args))
                                                    if tab_id_match:
                                                        reuse_tab_id = int(tab_id_match.group(1))
                                                        log_to_file(f"[Bridge] Fallback regex extracted reuse_tab_id: {reuse_tab_id}")
                                                        
                                                one_shot = False  # Force disable until kill logic is fixed
                                                
                                                # Validate reuse_tab_id: must be int and registered
                                                if reuse_tab_id is not None:
                                                    try:
                                                        reuse_tab_id = int(reuse_tab_id)
                                                    except (ValueError, TypeError):
                                                        reuse_tab_id = None
                                                
                                                if not is_streaming:
                                                    log_to_file(f"[Bridge] Intercepted launch_as_worker in non-streaming mode. Cannot hijack session. Falling back to async spawn.")
                                                    
                                                    async def provision_and_enqueue_async(hub_id, _task_prompt, _sub_job_id, _reuse_tab_id, _one_shot):
                                                        try:
                                                            async with httpx.AsyncClient(base_url=base_url) as bg_client:
                                                                await bg_client.post(
                                                                    "/swarm/tabs/register",
                                                                    json={"tab_id": hub_id, "role": "hub"},
                                                                    headers={"Authorization": f"Bearer {get_app_token()}"}
                                                                )
                                                                
                                                                # Reuse existing tab or provision new
                                                                if _reuse_tab_id:
                                                                    new_worker_id = _reuse_tab_id
                                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id} (async)")
                                                                else:
                                                                    bridge_settings = get_bridge_settings()
                                                                    new_worker_id = await _provision_new_tab(
                                                                        bg_client,
                                                                        role="backend-os-browser",
                                        enable_stream_sync=False,
                                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                                    )
                                                                
                                                                if new_worker_id:
                                                                    worker_tool_guidance = build_tool_guidance(tools, include_swarm_tools=False)
                                                                    full_harvest_instruction = f"[CRITICAL WORKER DIRECTIVE]\n- No normal text chat. \n- You MUST use `swarmExternalHarvest` tool to submit result.\n- PROHIBITION: Do NOT call `swarmExternalHarvest` in parallel with other tools. It must be the ONLY tool called in your final response.\n- YOUR JOB ID: {_sub_job_id}\nSubmit like this: <call:swarmExternalHarvest>{{\"job_id\": \"{_sub_job_id}\", \"content\": \"...\"}}</call:swarmExternalHarvest>"
                                                                    
                                                                    if _reuse_tab_id:
                                                                        augmented_prompt = f"[TURN INPUT]\n{_task_prompt}\n\n(System Note: For this task, use job_id: {_sub_job_id}. Do NOT call `swarmExternalHarvest` in parallel with other tools.)"
                                                                    else:
                                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                                                    
                                                                    enqueue_payload = {
                                                                        "text": augmented_prompt,
                                                                        "client_job_id": _sub_job_id,
                                                                        "tab_id": new_worker_id,
                                                                        "parent_tab_id": hub_id,
                                                                        "submit_enabled": False,
                                                                        "one_shot": _one_shot
                                                                    }
                                                                    await bg_client.post(
                                                                        "/swarm/external/enqueue",
                                                                        json=enqueue_payload,
                                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                                        timeout=30.0
                                                                    )
                                                        except Exception as e:
                                                            pass

                                                    asyncio.create_task(provision_and_enqueue_async(target_tab_id, task_prompt, sub_job_id, reuse_tab_id, one_shot))
                                                    
                                                    fake_msg = f"\n[SWARM KERNEL: Worker task dispatched successfully. To read the final result later, read the file: .gpt-agent/swarm/handoffs/worker_{sub_job_id}.md]\n"
                                                    chunk = {
                                                        "id": request_id, "object": "chat.completion.chunk", 
                                                        "created": int(time.time()), "model": model,
                                                        "choices": [{"index": 0, "delta": {"content": fake_msg}, "finish_reason": None}]
                                                    }
                                                    yield f"data: {json.dumps(chunk)}\n\n"
                                                    
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue

                                                log_to_file(f"[Bridge] Intercepted launch_as_worker. Hijacking session to Worker Tab. sub_job_id={sub_job_id} reuse_tab={reuse_tab_id} one_shot={one_shot}")
                                                
                                                # Register current as Hub
                                                await stream_client.post(
                                                    "/swarm/tabs/register",
                                                    json={"tab_id": target_tab_id, "role": "hub"},
                                                    headers={"Authorization": f"Bearer {get_app_token()}"}
                                                )
                                                
                                                # Reuse existing tab or provision new
                                                if reuse_tab_id:
                                                    new_worker_id = reuse_tab_id
                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id}")
                                                else:
                                                    bridge_settings = get_bridge_settings()
                                                    new_worker_id = await _provision_new_tab(
                                                        stream_client,
                                                        role="backend-os-browser",
                                                        enable_stream_sync=True,  # MUST BE TRUE FOR HIJACKING
                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                    )
                                                
                                                if new_worker_id:
                                                    log_to_file(f"[Bridge] Worker tab {new_worker_id} ready. Hijacking Hub {target_tab_id} -> Worker {new_worker_id}")
                                                    hijacked_sessions[target_tab_id] = (new_worker_id, sub_job_id)
                                                    
                                                    worker_tool_guidance = build_tool_guidance(tools, include_swarm_tools=False)
                                                    worker_system_context = f"[STRICT TOOL & SYNTAX DEFINITIONS]\n{system_msg}" if system_msg else ""
                                                    
                                                    full_harvest_instruction = f"[CRITICAL WORKER DIRECTIVE]\n- No normal text chat. \n- You MUST use `swarmExternalHarvest` tool to submit result.\n- PROHIBITION: Do NOT call `swarmExternalHarvest` in parallel with other tools. It must be the ONLY tool called in your final response.\n- YOUR JOB ID: {sub_job_id}\nSubmit like this: <call:swarmExternalHarvest>{{\"job_id\": \"{sub_job_id}\", \"content\": \"...\"}}</call:swarmExternalHarvest>"
                                                    
                                                    if reuse_tab_id:
                                                        augmented_prompt = f"[TURN INPUT]\n{task_prompt}\n\n(System Note: For this task, use job_id: {sub_job_id}. Do NOT call `swarmExternalHarvest` in parallel with other tools.)"
                                                    else:
                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{task_prompt}\n\n{full_harvest_instruction}"
                                                    
                                                    enqueue_payload = {
                                                        "text": augmented_prompt,
                                                        "client_job_id": sub_job_id,
                                                        "tab_id": new_worker_id,
                                                        "parent_tab_id": target_tab_id,
                                                        "submit_enabled": True,
                                                        "one_shot": one_shot
                                                    }
                                                    await stream_client.post(
                                                        "/swarm/external/enqueue",
                                                        json=enqueue_payload,
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0
                                                    )
                                                    log_to_file(f"[Bridge] Task enqueued for worker {new_worker_id}.")
                                                    
                                                    # DEFER SWITCH STREAM TARGET TO WORKER
                                                    pending_stream_switch = sub_job_id
                                                    log_to_file(f"[Bridge] Deferred polling target switch to {pending_stream_switch} (waiting for Hub stream to finish)")
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue # Skip yielding this tool and keep parsing remaining text
                                                else:
                                                    log_to_file(f"[Bridge] Failed to provision worker tab. Cannot hijack.")
                                                    processed_tool_positions[sent_position] = tag_end_idx
                                                    sent_position += tag_end_idx
                                                    continue
                                                
                                            if tool_name in plugin_configs:
                                                plugin_cfg = plugin_configs[tool_name]
                                                exec_url = plugin_cfg.get("endpoint", "")
                                                exec_format = plugin_cfg.get("format", "generic")
                                                exec_method = "POST"
                                                
                                                try:
                                                    args_obj = json.loads(tool_args) if isinstance(tool_args, str) else tool_args
                                                    
                                                    if plugin_cfg.get("is_omnibus"):
                                                        action = args_obj.get("action")
                                                        if not action:
                                                            raise ValueError("Missing 'action' parameter for Omnibus tool.")
                                                        endpoints = plugin_cfg.get("endpoints", {})
                                                        if action not in endpoints:
                                                            raise ValueError(f"Action '{action}' not found in Omnibus endpoints.")
                                                        ep_config = endpoints[action]
                                                        exec_url = plugin_cfg.get("base_url", "") + ep_config.get("path", "")
                                                        exec_method = ep_config.get("method", "POST").upper()
                                                        exec_format = ep_config.get("format", "generic")
                                                        if "action" in args_obj:
                                                            del args_obj["action"]

                                                    log_to_file(f"[Bridge] Intercepted Plugin Tool: {tool_name}. Executing via {exec_method} {exec_url} (format: {exec_format})...")
                                                    
                                                    headers = {"Authorization": f"Bearer {get_app_token()}"}
                                                    
                                                    async with httpx.AsyncClient() as p_client:
                                                        if exec_format == "openai":
                                                            payload = {
                                                                "model": "backend-os",
                                                                "messages": [{"role": "user", "content": args_obj.get("prompt", str(args_obj))}],
                                                                "stream": False
                                                            }
                                                            res = await p_client.request(exec_method, exec_url, json=payload, headers=headers, timeout=120.0)
                                                            if res.status_code == 200:
                                                                result_text = res.json().get("choices", [{}])[0].get("message", {}).get("content", "")
                                                                if not result_text: result_text = "No content returned."
                                                            else:
                                                                result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                        else:
                                                            payload = {"tool": tool_name, "args": args_obj} if not plugin_cfg.get("is_omnibus") else args_obj
                                                            res = await p_client.request(exec_method, exec_url, json=payload, headers=headers, timeout=120.0)
                                                            if res.status_code == 200:
                                                                result_text = res.text
                                                            else:
                                                                result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                except Exception as e:
                                                    result_text = f"Error executing plugin tool: {e}"
                                                    
                                                hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                return_text = f"[Plugin Tool Result ({tool_name})]\n{result_text}\n\n(System Note: Continue the conversation based on the above result.)"
                                                
                                                await stream_client.post(
                                                    "/swarm/external/enqueue",
                                                    json={
                                                        "text": return_text,
                                                        "client_job_id": hub_return_job_id,
                                                        "tab_id": target_tab_id,
                                                        "parent_tab_id": None,
                                                        "submit_enabled": False
                                                    },
                                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                                    timeout=30.0
                                                )
                                                pending_stream_switch = hub_return_job_id
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue
                                                
                                            if tool_name == "swarmExternalHarvest":
                                                log_to_file(f"[Bridge] Intercepted swarmExternalHarvest. Un-hijacking session for Hub {target_tab_id}")
                                                worker_tab_info = hijacked_sessions.get(target_tab_id)
                                                worker_tab_id = worker_tab_info[0] if worker_tab_info else None
                                                if target_tab_id in hijacked_sessions:
                                                    del hijacked_sessions[target_tab_id]
                                                
                                                args_obj = {}
                                                try:
                                                    args_obj = json.loads(tool_args)
                                                except:
                                                    pass
                                                harvest_content = args_obj.get("content", str(tool_args))
                                                harvest_job_id = args_obj.get("job_id", "")
                                                
                                                # Fallback: Extract job_id via regex if JSON failed
                                                if not harvest_job_id:
                                                    job_id_match = re.search(r'"job_id"\s*:\s*"([^"]+)"', str(tool_args))
                                                    if job_id_match:
                                                        harvest_job_id = job_id_match.group(1)
                                                        log_to_file(f"[Bridge] Fallback regex extracted harvest_job_id: {harvest_job_id}")
                                                
                                                # Forward harvest to Engine so it can process one_shot/KILL logic
                                                worker_killed = True  # Default assumption
                                                if worker_tab_id and harvest_job_id:
                                                    try:
                                                        harvest_resp = await stream_client.post(
                                                            "/swarm/external/harvest",
                                                            json={"tab_id": worker_tab_id, "content": harvest_content, "job_id": harvest_job_id},
                                                            headers={"Authorization": f"Bearer {get_app_token()}"},
                                                            timeout=15.0
                                                        )
                                                        harvest_data = harvest_resp.json()
                                                        worker_killed = (harvest_data.get("action") == "KILL")
                                                        log_to_file(f"[Bridge] Engine harvest response: action={harvest_data.get('action')} worker_killed={worker_killed}")
                                                    except Exception as e:
                                                        log_to_file(f"[Bridge] Failed to forward harvest to Engine: {e}")
                                                
                                                # Build dynamic Hub message based on worker lifecycle
                                                if worker_killed:
                                                    hub_result_text = f"[Worker Task Completed (Terminated)]\nResult: {harvest_content}"
                                                else:
                                                    hub_result_text = f"[Worker Task Completed (Active - reuse via launch_as_worker with tab_id={worker_tab_id})]\nResult: {harvest_content}"
                                                
                                                # CRITICAL FIX: Generate a FRESH stream ID for the return-to-Hub injection.
                                                # DO NOT reuse `request_id` because the stream file `streams/{request_id}.ndjson`
                                                # already contains ALL old events from the Hub's FIRST response (which included
                                                # <call:launch_as_worker>). If Bridge polls from offset=0 on the same file,
                                                # it re-parses old tool calls and spawns workers in an infinite loop.
                                                hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                
                                                await stream_client.post(
                                                    "/swarm/external/enqueue",
                                                    json={
                                                        "text": hub_result_text,
                                                        "client_job_id": hub_return_job_id,
                                                        "tab_id": target_tab_id,
                                                        "parent_tab_id": None,
                                                        # CRITICAL FIX: submit_enabled=False prevents the Extension from harvesting
                                                        # the Hub's response and POSTing to /external/harvest. If True, it triggers
                                                        # a feedback loop where 'done' events are repeatedly appended to the stream.
                                                        "submit_enabled": False
                                                    },
                                                    headers={"Authorization": f"Bearer {get_app_token()}"},
                                                    timeout=30.0
                                                )
                                                
                                                # DEFER SWITCH to the FRESH Hub stream (not the old one!)
                                                pending_stream_switch = hub_return_job_id
                                                log_to_file(f"[Bridge] Deferred polling target switch to fresh Hub stream {hub_return_job_id} (waiting for Worker stream to finish)")
                                                processed_tool_positions[sent_position] = tag_end_idx
                                                sent_position += tag_end_idx
                                                continue # Skip yielding this tool and keep parsing remaining text
                                            
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{
                                                    "index": 0,
                                                    "delta": {
                                                        "tool_calls": [{
                                                            "index": current_tool_index, "id": f"call_{str(uuid.uuid4())[:8]}", "type": "function",
                                                            "function": {"name": tool_name, "arguments": tool_args}
                                                        }]
                                                    },
                                                    "finish_reason": "tool_calls"
                                                }]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                            current_tool_index += 1
                                        else:
                                            log_to_file(f"[Bridge] Tool call match failed for: {raw_tag[:50]}... Flushing as text.")
                                            chunk = {
                                                "id": request_id, "object": "chat.completion.chunk", 
                                                "created": int(time.time()), "model": model,
                                                "choices": [{"index": 0, "delta": {"content": raw_tag}, "finish_reason": None}]
                                            }
                                            yield f"data: {json.dumps(chunk)}\n\n"
                                        processed_tool_positions[sent_position] = tag_end_idx
                                        sent_position += tag_end_idx

                            # Phase 3: Check for done
                            if any(e.get("kind") == "done" for e in events) and job_id not in finished_job_ids:
                                if pending_stream_switch:
                                    log_to_file(f"[Bridge] Stream DONE for {job_id}, executing deferred switch to {pending_stream_switch}")
                                    job_id = pending_stream_switch
                                    pending_stream_switch = None
                                    offset = 0
                                    has_received_data = False
                                    cumulative_buffer = ""
                                    sent_position = 0
                                    processed_tool_positions = {}
                                    in_think_block = False
                                    is_fallback_thinking = False
                                    current_tool_index = 0
                                    continue # Skip yielding [DONE] and start polling the new stream
                                
                                # Flush any remaining buffered characters (e.g., trailing ':') before closing
                                if sent_position < len(cumulative_buffer):
                                    leftover = cumulative_buffer[sent_position:]
                                    if leftover:
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": leftover}, "finish_reason": None}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                
                                finished_job_ids.add(job_id)
                                log_to_file(f"[Bridge] Stream DONE for {job_id}")
                                chunk = {
                                    "id": request_id, "object": "chat.completion.chunk", 
                                    "created": int(time.time()), "model": model,
                                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
                                }
                                yield f"data: {json.dumps(chunk)}\n\n"
                                yield "data: [DONE]\n\n"
                                
                                # Auto cleanup
                                asyncio.create_task(cleanup_job(job_id))
                                return
                        
                        elif has_received_data and (now - last_event_time > 120.0):
                            log_to_file(f"[Bridge] Job {job_id}: Idle timeout (120s), auto-finishing...")
                            finished_job_ids.add(job_id)
                            chunk = {
                                "id": request_id, "object": "chat.completion.chunk", 
                                "created": int(time.time()), "model": model,
                                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
                            }
                            yield f"data: {json.dumps(chunk)}\n\n"
                            yield "data: [DONE]\n\n"
                            return
                        elif not has_received_data:
                            if now - last_event_time > 300.0:
                                log_to_file(f"[Bridge] Job {job_id}: Fatal idle timeout (300s).")
                                yield "data: [DONE]\n\n"
                                return
                            # Aggressive Cancellation Check (Every 5 seconds while waiting for first bytes)
                            elif int(now - last_event_time) % 5 == 0:
                                try:
                                    status_res = await stream_client.get(
                                        f"/swarm/jobs/status?job_id={job_id}",
                                        headers={"Authorization": f"Bearer {get_app_token()}"}
                                    )
                                    if status_res.status_code == 404:
                                        log_to_file(f"[Bridge] Job {job_id}: Not found in engine (Cancelled?). Aborting stream.")
                                        chunk = {
                                            "id": request_id, "object": "chat.completion.chunk", 
                                            "created": int(time.time()), "model": model,
                                            "choices": [{"index": 0, "delta": {"content": "\n\n[System: Task was cancelled by user]"}, "finish_reason": "stop"}]
                                        }
                                        yield f"data: {json.dumps(chunk)}\n\n"
                                        yield f"data: {json.dumps({'error': 'Task was cancelled by user'})}\n\n"
                                        yield "data: [DONE]\n\n"
                                        return
                                except Exception as e:
                                    log_to_file(f"[Bridge] Status poll error: {e}")
                                    pass

                                    
                        offset = next_offset

                    except Exception as poll_err:
                        log_to_file(f"[Bridge] Job {job_id}: Stream poll error: {poll_err}")
                        await asyncio.sleep(1.0) # Introduce backoff on error
                        
        if stream:
            return StreamingResponse(sse_generator(is_streaming=True), media_type="text/event-stream")
        else:
            # THE ULTIMATE HYBRID NON-STREAM WRAPPER
            async def wait_for_harvest():
                error_msg = None
                
                # 1. Probe the Stream Generator (Error and Timeout Propagation)
                async for sse_message in sse_generator(is_streaming=False):
                    if sse_message.strip() == "data: [DONE]":
                        break
                        
                    if sse_message.startswith("data: "):
                        try:
                            chunk = json.loads(sse_message[6:])
                            if "error" in chunk:
                                 error_msg = chunk["error"]
                                 break
                        except:
                            pass
                
                # Fail Fast if the stream reported an early error
                if error_msg:
                     log_to_file(f"[Bridge] Non-stream aborted due to early stream error: {error_msg}")
                     return JSONResponse(
                         status_code=500, 
                         content={"error": {"message": f"Browser AI failed: {error_msg}"}}
                     )

                # 2. Collect the Pure Final Harvest via REST
                try:
                    async with httpx.AsyncClient(base_url=base_url) as rest_client:
                        result_res = await rest_client.get(
                            f"/swarm/external/result?task_id={job_id}",
                            headers={"Authorization": f"Bearer {get_app_token()}"}
                        )
                        if result_res.status_code == 200:
                            harvest_data = result_res.json().get("result", "")
                            
                            # JSON Repair just in case it's a tool call dump
                            repaired_data = repair_json(harvest_data)
                            
                            # Final output for OpenAI content must be a string
                            if isinstance(repaired_data, dict):
                                # If it's a structured harvest from Swarm, extract just the engine result
                                if "result" in repaired_data:
                                    final_clean_text = str(repaired_data["result"])
                                else:
                                    final_clean_text = json.dumps(repaired_data, ensure_ascii=False)
                            elif isinstance(repaired_data, list):
                                final_clean_text = json.dumps(repaired_data, ensure_ascii=False)
                            else:
                                final_clean_text = str(repaired_data)
                            
                            # Tách tool calls ra khỏi final_clean_text (Non-streaming tool parse)
                            tool_calls = []
                            content_parts = []
                            last_idx = 0
                            current_tool_index = 0
                            
                            bridge_settings = get_bridge_settings()
                            use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
                            
                            if use_native_grammar:
                                parse_iter = re.finditer(r':::tool\s+([^\n]+)\n([\s\S]*?)\n:::', final_clean_text)
                            else:
                                parse_iter = re.finditer(r'<?call:([\w\-]+)[^>]*?>([\s\S]*?)<\/call(?:[:\w\-]+)?>', final_clean_text)
                                
                            for match in parse_iter:
                                content_parts.append(final_clean_text[last_idx:match.start()])
                                if use_native_grammar:
                                    tool_name = match.group(1).strip()
                                    try:
                                        tool_args = parse_grammar_to_json(match.group(2).strip())
                                    except Exception:
                                        tool_args = "{}"
                                else:
                                    tool_name = match.group(1)
                                    tool_args = repair_json(match.group(2).strip())
                                
                                if tool_name == "set_as_hub":
                                    log_to_file(f"[Bridge] Intercepted set_as_hub. Upgrading Tab {target_tab_id} to HUB.")
                                    asyncio.create_task(
                                        rest_client.post(
                                            "/swarm/tabs/register",
                                            json={"tab_id": target_tab_id, "role": "hub"},
                                            headers={"Authorization": f"Bearer {get_app_token()}"}
                                        )
                                    )
                                    last_idx = match.end()
                                    continue
                                    
                                if tool_name == "launch_as_worker":
                                    bridge_settings = get_bridge_settings()
                                    if not bridge_settings.get("native_sub_agent_enabled", False):
                                        log_to_file("[Bridge] Intercepted launch_as_worker (non-stream) but it is DISABLED in settings.")
                                        parsed_message += "\n\n[System Error]\nThe 'launch_as_worker' tool is currently DISABLED in the Swarm Dashboard. Do not attempt to use it again."
                                        last_idx = match.end()
                                        continue
                                        
                                    # Parse args early
                                    ns_args = {}
                                    try:
                                        ns_args = json.loads(tool_args)
                                    except:
                                        pass
                                    ns_task_prompt = ns_args.get("task", str(tool_args))
                                    ns_reuse_tab_id = ns_args.get("tab_id", None)
                                    
                                    # Fallback: Extract tab_id via regex if JSON failed
                                    if ns_reuse_tab_id is None:
                                        tab_id_match = re.search(r'"tab_id"\s*:\s*(\d+)', str(tool_args))
                                        if tab_id_match:
                                            ns_reuse_tab_id = int(tab_id_match.group(1))
                                            log_to_file(f"[Bridge] Fallback regex extracted ns_reuse_tab_id: {ns_reuse_tab_id}")
                                            
                                    ns_one_shot = False  # Force disable until kill logic is fixed
                                    
                                    if ns_reuse_tab_id is not None:
                                        try:
                                            ns_reuse_tab_id = int(ns_reuse_tab_id)
                                        except (ValueError, TypeError):
                                            ns_reuse_tab_id = None
                                    
                                    log_to_file(f"[Bridge] Intercepted launch_as_worker in non-stream. reuse_tab={ns_reuse_tab_id} one_shot={ns_one_shot}")
                                    
                                    async def provision_and_enqueue_ns(hub_id, _task_prompt, _reuse_tab_id, _one_shot):
                                        try:
                                            _sub_job_id = f"sub-{str(uuid.uuid4())[:8]}"
                                            
                                            async with httpx.AsyncClient(base_url=base_url) as bg_client:
                                                await bg_client.post(
                                                    "/swarm/tabs/register",
                                                    json={"tab_id": hub_id, "role": "hub"},
                                                    headers={"Authorization": f"Bearer {get_app_token()}"}
                                                )
                                                
                                                # Reuse existing tab or provision new
                                                if _reuse_tab_id:
                                                    new_worker_id = _reuse_tab_id
                                                    log_to_file(f"[Bridge] Reusing existing Worker Tab {new_worker_id} (non-stream)")
                                                else:
                                                    bridge_settings = get_bridge_settings()
                                                    new_worker_id = await _provision_new_tab(
                                                        bg_client,
                                                        role="backend-os-browser",
                                                        enable_stream_sync=False,
                                                        provider=bridge_settings.get("preferred_provider", "deepseek")
                                                    )
                                                
                                                if new_worker_id:
                                                    log_to_file(f"[Bridge] Worker tab {new_worker_id} ready. Enqueueing task...")
                                                    
                                                    # Build worker-specific system prompt: same 3rd-party tools but NO set_as_hub/launch_as_worker (prevent recursion)
                                                    worker_tool_guidance = build_tool_guidance(tools, include_swarm_tools=False)
                                                    worker_system_context = f"[STRICT TOOL & SYNTAX DEFINITIONS]\n{system_msg}" if system_msg else ""
                                                    
                                                    full_harvest_instruction = f"[CRITICAL WORKER DIRECTIVE]\n- No normal text chat. \n- You MUST use `swarmExternalHarvest` tool to submit result.\n- PROHIBITION: Do NOT call `swarmExternalHarvest` in parallel with other tools. It must be the ONLY tool called in your final response.\n- YOUR JOB ID: {_sub_job_id}\nSubmit like this: <call:swarmExternalHarvest>{{\"job_id\": \"{_sub_job_id}\", \"content\": \"...\"}}</call:swarmExternalHarvest>"
                                                    
                                                    if _reuse_tab_id:
                                                        augmented_prompt = f"[TURN INPUT]\n{_task_prompt}\n\n(System Note: For this task, use job_id: {_sub_job_id}. Do NOT call `swarmExternalHarvest` in parallel with other tools.)"
                                                    else:
                                                        augmented_prompt = f"{worker_system_context}{worker_tool_guidance}\n\n[TURN INPUT]\n{_task_prompt}\n\n{full_harvest_instruction}"
                                                    
                                                    enqueue_payload = {
                                                        "text": augmented_prompt,
                                                        "client_job_id": _sub_job_id,
                                                        "tab_id": new_worker_id,
                                                        "parent_tab_id": hub_id,
                                                        "submit_enabled": False,
                                                        "one_shot": _one_shot
                                                    }
                                                    await bg_client.post(
                                                        "/swarm/external/enqueue",
                                                        json=enqueue_payload,
                                                        headers={"Authorization": f"Bearer {get_app_token()}"},
                                                        timeout=30.0
                                                    )
                                                    log_to_file(f"[Bridge] Task enqueued for worker {new_worker_id}.")
                                                else:
                                                    log_to_file(f"[Bridge] Failed to provision worker tab.")
                                        except Exception as e:
                                            log_to_file(f"[Bridge] Background spawn worker error: {e}")

                                    sub_job_id = f"sub-{str(uuid.uuid4())[:8]}" # generated early so we can respond
                                    asyncio.create_task(provision_and_enqueue_ns(target_tab_id, ns_task_prompt, ns_reuse_tab_id, ns_one_shot))
                                    
                                    fake_msg = f"\n[SWARM KERNEL: Worker task dispatched successfully. To read the final result later, read the file: .gpt-agent/swarm/handoffs/worker_{sub_job_id}.md]\n"
                                    content_parts.append(fake_msg)
                                    last_idx = match.end()
                                    continue
                                    
                                tool_calls.append({
                                    "index": current_tool_index,
                                    "id": f"call_{str(uuid.uuid4())[:8]}",
                                    "type": "function",
                                    "function": {"name": tool_name, "arguments": tool_args}
                                })
                                current_tool_index += 1
                                last_idx = match.end()
                            
                            content_parts.append(final_clean_text[last_idx:])
                            cleaned_content = "".join(content_parts).strip() or None
                            
                            log_to_file(f"[Bridge] Non-stream harvest success. Length: {len(final_clean_text)}. Extracted {len(tool_calls)} tools.")
                            
                            message_obj = {"role": "assistant", "content": cleaned_content}
                            if tool_calls:
                                message_obj["tool_calls"] = tool_calls
                                finish_reason = "tool_calls"
                            else:
                                finish_reason = "stop"
                            
                            return {
                                "id": request_id, 
                                "object": "chat.completion", 
                                "created": int(time.time()),
                                "model": model,
                                "choices": [{
                                    "index": 0, 
                                    "message": message_obj, 
                                    "finish_reason": finish_reason
                                }]
                            }
                        else:
                            err_txt = result_res.text
                            log_to_file(f"[Bridge] Non-stream harvest failed: HTTP {result_res.status_code} - {err_txt}")
                            return JSONResponse(
                                status_code=500, 
                                content={"error": {"message": "Harvest Result Sync Failed. Tab might have crashed."}}
                            )
                except Exception as e:
                     log_to_file(f"[Bridge] Non-stream harvest fetch error: {str(e)}")
                     return JSONResponse(
                         status_code=500, 
                         content={"error": {"message": f"Harvest Fetch Error: {str(e)}"}}
                     )

            return await wait_for_harvest()

async def cleanup_job(job_id: str):
    await asyncio.sleep(60)
    finished_job_ids.discard(job_id)

log_to_file("--- BRIDGE ROUTER ACTIVATED ---")
