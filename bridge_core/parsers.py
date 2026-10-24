import json
import os
import re
from typing import Any

from .logger import log_to_file
from .native_protocol import normalize_cdata_payload
from .native_grammar_profiles import resolve_native_grammar_profile


_MARKDOWN_BULLET_PREFIX = re.compile(r"^(?:[-*•]\s+|\d+\.\s+)")


def _strip_markdown_bullet(line: str) -> str:
    """Preserve the compatibility recovery behavior of grammar Standard v1."""

    return _MARKDOWN_BULLET_PREFIX.sub("", line, count=1)


class NativeGrammarError(ValueError):
    """A deterministic native-tool grammar error with a source line."""

    def __init__(self, line_number: int, message: str):
        self.line_number = line_number
        super().__init__(f"Native grammar error on line {line_number}: {message}")


def parse_grammar_to_json(
    block_body: str,
    syntax_version: Any = None,
    allow_batch: bool = True,
) -> str:
    """Parse one native block with the selected Standard v1 or Beta v2 contract."""

    profile = resolve_native_grammar_profile(syntax_version)
    if profile.uses_unicode_batch_rules:
        from .unicode_grammar import parse_unicode_grammar_to_json

        return parse_unicode_grammar_to_json(
            block_body,
            allow_batch=allow_batch,
        )
    is_beta = profile.uses_explicit_scope_rules
    result = {}
    MAX_ARRAY_SIZE = 1000
    MAX_DEPTH = 50
    # Native tool payloads can legitimately contain source files. Keep an
    # explicit memory ceiling, but do not fail ordinary file writes at the
    # old 1 MiB boundary. Deployments may raise it through this task-specific
    # environment override without changing the grammar.
    try:
        configured_limit = int(
            os.getenv("BACKEND_OS_NATIVE_CDATA_MAX_CHARS", str(16 * 1024 * 1024))
        )
        MAX_STRING_LENGTH = min(64 * 1024 * 1024, max(1, configured_limit))
    except (TypeError, ValueError):
        MAX_STRING_LENGTH = 16 * 1024 * 1024

    def apply_path_val(path, val):
        append_mode = False
        if path.endswith('[]'):
            path = path[:-2]
            append_mode = True
            
        parts = re.findall(r'\[\d+\]|[^.\[\]]+', path)
        if not parts:
            return
            
        if len(parts) > MAX_DEPTH:
            from .logger import log_to_file
            log_to_file(f"[Parser] OOM Prevention: Max depth {MAX_DEPTH} exceeded for path.")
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
                    return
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
                    return
                while len(curr) <= idx:
                    curr.append(None)
                if curr[idx] is None:
                    curr[idx] = []
                elif not isinstance(curr[idx], list):
                    curr[idx] = [curr[idx]]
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
                    return
                while len(curr) <= idx:
                    curr.append(None)
                curr[idx] = val

    current_context = None
    context_used = False
    current_object_scope = None
    object_scope_stack = []
    array_counters = {}

    def qualify_path(p):
        if not current_object_scope: return p
        scope_base = current_object_scope.split('[')[0]
        if p.startswith(scope_base + "[") or p == scope_base: return p
        return f"{current_object_scope}.{p}"

    def flush_unused_context():
        """Close the implicit v1 scope when the next statement begins."""

        nonlocal current_context, context_used
        if current_context and not context_used:
            if current_context.get("type") != "factored_object":
                apply_path_val(qualify_path(current_context["key"]), current_context["prefix"])
            else:
                base_path = current_context["array"]
                if base_path not in array_counters:
                    array_counters[base_path] = 0
                else:
                    array_counters[base_path] += 1
                current_object_scope = f"{base_path}[{array_counters[base_path]}]"
                prop = current_context["prop"]
                path = f"{current_object_scope}.{prop}" if prop else current_object_scope
                apply_path_val(path, current_context["prefix"])
            current_context = None
            context_used = False

    def require_no_active_array(line_number):
        if is_beta and current_context is not None:
            raise NativeGrammarError(
                line_number,
                "close the active array with @@end before opening another @@/@@+ block or assigning another field",
            )

    lines = block_body.split('\n')
    i = 0
    n = len(lines)
    
    while i < n:
        raw_line_unstripped = lines[i]
        raw_line = raw_line_unstripped.strip('\r\n')
        line = raw_line.strip()

        # Standard v1 accepted accidental markdown bullets in object scopes;
        # Beta deliberately rejects them as ambiguous tool syntax.
        if not is_beta and current_object_scope and current_context is None:
            line = _strip_markdown_bullet(line)

        cdata_match = re.match(r'^([a-zA-Z0-9_.\[\]]+)\s*=?\s*<!\[CDATA\[(.*)', line)
        if cdata_match:
            if is_beta and current_context is not None:
                raise NativeGrammarError(
                    i + 1,
                    "close the active array with @@end before assigning CDATA",
                )
            path_candidate = cdata_match.group(1).strip()
            cdata_content = cdata_match.group(2)
            
            if ']]>' in cdata_content:
                # In compact one-line form the final marker is the
                # terminator, so an earlier literal ``]]>`` is preserved.
                cdata_content, _ = cdata_content.rsplit(']]>', 1)
                if len(cdata_content) > MAX_STRING_LENGTH:
                    from .logger import log_to_file
                    log_to_file(f"[Parser] OOM Prevention: CDATA exceeded length {MAX_STRING_LENGTH}.")
                    cdata_content = cdata_content[:MAX_STRING_LENGTH]
                apply_path_val(qualify_path(path_candidate), cdata_content)
                i += 1
                continue
                
            buffer = [cdata_content]
            total_len = len(cdata_content)
            cdata_closed = False
            cdata_truncated = False
            i += 1
            while i < n:
                cur_line = lines[i]
                # Multiline CDATA closes only on a standalone terminator
                # line, allowing source/data lines to contain literal ``]]>``.
                if cur_line.strip() == ']]>':
                    # Preserve the newline immediately before the terminator;
                    # this is the historical native-prompt value contract.
                    buffer.append('')
                    i += 1
                    cdata_closed = True
                    break
                else:
                    buffer.append(cur_line)
                    total_len += len(cur_line)
                i += 1
                
                if total_len > MAX_STRING_LENGTH:
                    from .logger import log_to_file
                    log_to_file(f"[Parser] OOM Prevention: CDATA string buffer exceeded length {MAX_STRING_LENGTH}.")
                    cdata_truncated = True
                    break

            if is_beta and not cdata_closed and not cdata_truncated:
                raise NativeGrammarError(
                    n + 1,
                    "unterminated CDATA; close it with a standalone ]]> line",
                )

            final_str = normalize_cdata_payload('\n'.join(buffer))
            if len(final_str) > MAX_STRING_LENGTH:
                final_str = final_str[:MAX_STRING_LENGTH]
            apply_path_val(qualify_path(path_candidate), final_str)
            continue
            
        i += 1
        if not line:
            continue

        if not allow_batch and (
            line.startswith("@@")
            or line.startswith("+=")
            or line.startswith("+ ")
        ):
            raise NativeGrammarError(
                i,
                "batch array/scope grammar is disabled; use direct key=value assignments "
                "and indexed paths instead",
            )

        if is_beta and line == "@@end":
            if current_context is not None:
                if not context_used:
                    raise NativeGrammarError(
                        i,
                        "an array block requires at least one += item before @@end",
                    )
                current_context = None
                context_used = False
                continue
            if object_scope_stack:
                current_object_scope = object_scope_stack.pop()
                continue
            raise NativeGrammarError(i, "@@end has no open @@ or @@+ scope")
        
        if line.startswith("@@+"):
            if is_beta:
                require_no_active_array(i)
            else:
                flush_unused_context()
                
            parts = raw_line.split('=', 1)
            path_candidate = line[3:].strip()
            
            if len(parts) == 2 and line[3:].split('=', 1)[0].strip():
                key_part = line[3:].split('=', 1)[0].strip()
                prefix = parts[1].lstrip()
                
                if is_beta and '.' not in key_part:
                    raise NativeGrammarError(
                        i,
                        "@@+ with = must name an object field (for example @@+ files.path = prefix)",
                    )
                if '.' in key_part:
                    array_part, prop_part = key_part.rsplit('.', 1)
                else:
                    array_part, prop_part = key_part, ""
                    
                base_path = array_part[:-2] if array_part.endswith('[]') else array_part
                base_path = qualify_path(base_path)
                
                current_context = {
                    "type": "factored_object",
                    "array": base_path,
                    "prop": prop_part,
                    "prefix": prefix
                }
                context_used = False
                continue
            else:
                if '=' in path_candidate:
                    path_candidate = path_candidate.split('=', 1)[0].strip()
                    
                base_path = path_candidate[:-2] if path_candidate.endswith('[]') else path_candidate
                base_path = qualify_path(base_path)
                
                if is_beta:
                    object_scope_stack.append(current_object_scope)
                if base_path not in array_counters:
                    array_counters[base_path] = 0
                else:
                    array_counters[base_path] += 1

                current_object_scope = f"{base_path}[{array_counters[base_path]}]"
                continue
            
        if line.startswith("@@"):
            if is_beta:
                require_no_active_array(i)
            else:
                flush_unused_context()
                
            parts = raw_line.split('=', 1)
            if len(parts) == 2:
                key_part = parts[0].strip()
                if key_part.startswith("@@"):
                    key = key_part[2:].strip()
                    if not key.endswith("[]"):
                        key += "[]"
                    prefix = parts[1].lstrip() 
                    current_context = {"key": key, "prefix": prefix}
                    context_used = False
                    continue
            if is_beta:
                raise NativeGrammarError(
                    i,
                    "@@ requires = and creates an array (for example @@ tags = prefix)",
                )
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
        line_val = ""
        if is_beta:
            stripped_raw = raw_line.lstrip()
            if stripped_raw.startswith("+= "):
                if current_context is None:
                    raise NativeGrammarError(i, "+= is valid only inside an @@ or @@+ ... = array block")
                is_factored = True
                line_val = stripped_raw[3:]
            elif stripped_raw.startswith("+") or re.match(r"^(?:[-*•]\s+|\d+\.\s+)", line):
                raise NativeGrammarError(
                    i,
                    "array items use += value; bare + and markdown bullets are not valid tool syntax",
                )
            elif current_context is not None and not is_explicit:
                raise NativeGrammarError(
                    i,
                    "close the active array with @@end before writing another line",
                )
        elif line.startswith("+ "):
            is_factored = True
            line_val = raw_line.lstrip()[2:]
        elif current_context and not is_explicit:
            is_factored = True
            line_val = raw_line.lstrip()
            if line_val.startswith(("* ", "- ", "+ ", "• ")):
                line_val = line_val[2:]
            
        if is_factored:
            if current_context:
                context_used = True
                if current_context.get("type") == "factored_object":
                    base_path = current_context["array"]
                    if base_path not in array_counters:
                        array_counters[base_path] = 0
                    else:
                        array_counters[base_path] += 1

                    prop = current_context["prop"]
                    object_path = f"{base_path}[{array_counters[base_path]}]"
                    path = f"{object_path}.{prop}"
                    if not is_beta:
                        # Preserve the Standard v1 parser's object-scope
                        # behavior after a factored object item.
                        current_object_scope = object_path
                    val = current_context["prefix"] + line_val
                    # Set a flag to bypass qualify_path below since it's already absolute
                    is_pre_qualified = True
                else:
                    path = current_context["key"]
                    val = current_context["prefix"] + line_val
                    is_pre_qualified = False
            else:
                raise NativeGrammarError(i, "+= is valid only inside an array block")
        else:
            if is_beta:
                if not is_explicit:
                    raise NativeGrammarError(
                        i,
                        "expected key=value, @@, @@+, @@end, or a CDATA assignment",
                    )
                require_no_active_array(i)
            else:
                flush_unused_context()
                if not is_explicit:
                    continue
                
            is_pre_qualified = False
        
        is_quoted = False
        if val.startswith('"') and val.endswith('"'): 
            val = val[1:-1]
            is_quoted = True
        elif val.startswith("'") and val.endswith("'"): 
            val = val[1:-1]
            is_quoted = True
            
        if is_beta:
            # Native Value is a literal single-line value.  Do not perform
            # JSON/C-style unescaping here: on Windows, a legitimate path such
            # as ``C:\\tests\\fixtures\\netsh_localized.txt`` contains the
            # literal two-character sequence ``\\n`` and must not gain a newline.
            # Keep the historical escaped-quote compatibility only.
            val = val.replace('\\"', '"')
        else:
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
                        
        final_path = path if is_pre_qualified else qualify_path(path)
        apply_path_val(final_path, val)
        
    if is_beta:
        if current_context is not None:
            raise NativeGrammarError(n + 1, "unclosed array block; add @@end")
        if object_scope_stack:
            raise NativeGrammarError(n + 1, "unclosed object block; add @@end")
    else:
        flush_unused_context()
        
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
        cleaned.startswith("[CLIENT SYSTEM & DEVELOPER INSTRUCTIONS]") or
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
