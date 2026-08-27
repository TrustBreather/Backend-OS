import json
import re
from typing import Any

from .logger import log_to_file

def parse_grammar_to_json(block_body: str) -> str:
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


def repair_json(json_str: Any) -> Any:
    if not json_str:
        return json_str
    
    if isinstance(json_str, (dict, list)):
        return json_str

    if isinstance(json_str, str):
        json_str = json_str.strip()
        if json_str.startswith("```json"):
            json_str = json_str[7:]
        elif json_str.startswith("```"):
            json_str = json_str[3:]
        if json_str.endswith("```"):
            json_str = json_str[:-3]
        json_str = json_str.strip()
        
        json_str = re.sub(r'(:\s*)<!\[CDATA\[([\s\S]*?)\]\]>', lambda m: m.group(1) + json.dumps(m.group(2)), json_str)

    try:
        json.loads(json_str)
        return json_str 
    except json.JSONDecodeError:
        log_to_file(f"[Repair] Invalid JSON detected: {json_str}. Attempting repair...")
        
        json_str = re.sub(r'(:\s*)"(\s*\[[\s\S]*?\]\s*)"', r'\1\2', json_str)
        json_str = re.sub(r'(:\s*)"(\s*\{[\s\S]*?\}\s*)"', r'\1\2', json_str)
        
        def repl(match):
            p1 = match.group(1)
            p2 = match.group(2)
            if '", "' in p2 or '":' in p2 or '","' in p2:
                return match.group(0)
            
            escaped_inner = re.sub(r'(?<!\\)"', r'\\"', p2)
            escaped_inner = re.sub(r'(?<!\\)\\(?![\\"])', r'\\\\', escaped_inner)
            escaped_inner = escaped_inner.replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
            
            return f'{p1}"{escaped_inner}"'
            
        repaired = re.sub(r'(:\s*)"([\s\S]*?)"(?=\s*[,}])', repl, json_str)
        repaired = re.sub(r'([\[,]\s*)"([\s\S]*?)"(?=\s*[,\]])', repl, repaired)
        
        try:
            json.loads(repaired)
            log_to_file(f"[Repair] Success! Repaired to: {repaired}")
            return repaired
        except Exception as e2:
            log_to_file(f"[Repair] Failed to repair JSON: {repaired}. Error: {e2}")
            return json_str

def apply_prompt_shield(buffer: Any, system_msg: str) -> Any:
    if not isinstance(buffer, str):
        return buffer
    cleaned = buffer
    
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

    if system_msg and len(system_msg) > 10:
        if buffer.startswith(system_msg):
            cleaned = buffer[len(system_msg):].strip()
            log_to_file("[Shield] Stripped exact system_msg echo via startswith")
        elif buffer.lstrip().startswith(system_msg):
            cleaned = buffer.lstrip()[len(system_msg):].strip()
            log_to_file("[Shield] Stripped system_msg echo via lstrip().startswith")

    return cleaned
