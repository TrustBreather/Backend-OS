import json
import re
from typing import Any, Dict, Optional, List, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .settings_manager import (
    get_bridge_settings,
    get_effective_provider_prompt_settings,
    is_gemini_multi_block_tool_enabled,
    normalize_native_grammar_syntax_version,
    _normalize_bridge_settings,
)
from .native_grammar_profiles import resolve_native_grammar_profile
from .context_compactor import COMPACT_TOOL_NAME
from .gemini_runtime_opening import get_gemini_runtime_opening
from .internal_tool_registry import is_internal_tool_enabled
from .prompt_profiles import (
    contains_gemini_profile_contract,
    get_prompt_profile,
    remove_managed_gemini_profile_prefix,
    remove_prompt_profile_prefix,
)


_MAX_CLIENT_RUNTIME_CONTEXT_CHARS = 4096
_MAX_CLIENT_RUNTIME_FACTS = 16
_CLIENT_RUNTIME_LABEL_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?P<label>"
    r"(?:client\s+)?(?:workspace|work\s*space|working\s+directory|working\s+dir|"
    r"workdir|cwd|project\s+(?:root|path|directory)|repo(?:sitory)?\s+"
    r"(?:root|path|directory)|checkout\s+(?:root|path)|"
    r"(?:web\s+)?(?:gui|app|page)?\s*url|url|path|directory|dir|"
    r"websocket|ws(?:\s+(?:url|endpoint))?|ws))"
    r"\s*(?:is|=|:)\s*(?P<value>.+?)\s*$",
    re.IGNORECASE,
)
_CLIENT_RUNTIME_URL_RE = re.compile(
    r"(?<![\w])(?:https?|wss?)://[^\s<>\"'`]+", re.IGNORECASE
)
_CLIENT_RUNTIME_PATH_RE = re.compile(
    r"(?<![\w])(?:[A-Za-z]:[\\/]|\\\\|/)[^\s<>\"'`]+"
)
_SENSITIVE_URL_QUERY_KEY_RE = re.compile(
    r"(?:token|secret|password|passwd|api[_-]?key|authorization|signature|sig|code)",
    re.IGNORECASE,
)


def _trim_runtime_token(value: str) -> str:
    return str(value or "").strip().strip("`").rstrip(".,;:)]}>")


def _trim_runtime_path(value: str) -> str:
    """Trim wrapping punctuation without dropping spaces or balanced ')' in paths."""

    path = str(value or "").strip().strip("`").strip("\"'")
    while path and path[-1] in ".,;:]}>,*":
        path = path[:-1].rstrip()
    while path.endswith(")") and path.count("(") < path.count(")"):
        path = path[:-1].rstrip()
    return path


def _sanitize_runtime_url(value: str) -> str:
    """Keep a client URL useful without carrying obvious credential query data."""

    url = _trim_runtime_token(value)
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https", "ws", "wss"} or not parsed.netloc:
            return url
        safe_query = [
            (key, item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
            if not _SENSITIVE_URL_QUERY_KEY_RE.search(key)
        ]
        safe_fragment = "" if _SENSITIVE_URL_QUERY_KEY_RE.search(parsed.fragment) else parsed.fragment
        return urlunsplit(
            (
                parsed.scheme,
                parsed.netloc,
                parsed.path,
                urlencode(safe_query),
                safe_fragment,
            )
        )
    except Exception:
        return url


def _extract_client_runtime_context(client_prompt: str) -> str:
    """Extract bounded path/URL/workspace facts before replacing user prose."""

    facts: List[str] = []
    seen = set()
    for raw_line in str(client_prompt or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue

        label_match = _CLIENT_RUNTIME_LABEL_RE.match(line)
        if label_match:
            label = re.sub(r"\s+", " ", label_match.group("label")).strip()
            value = label_match.group("value")
            label_lower = label.lower()
            is_path_label = any(
                marker in label_lower
                for marker in (
                    "workspace",
                    "work space",
                    "working directory",
                    "working dir",
                    "workdir",
                    "cwd",
                    "project root",
                    "project path",
                    "project directory",
                    "repo root",
                    "repo path",
                    "repo directory",
                    "repository root",
                    "repository path",
                    "repository directory",
                    "checkout root",
                    "checkout path",
                    "path",
                    "directory",
                    "dir",
                )
            )
            url_match = _CLIENT_RUNTIME_URL_RE.search(value)
            path_match = _CLIENT_RUNTIME_PATH_RE.search(value)
            if url_match:
                fact = f"{label}: {_sanitize_runtime_url(url_match.group(0))}"
            elif path_match:
                path_value = _trim_runtime_path(value) if is_path_label else _trim_runtime_token(path_match.group(0))
                fact = f"{label}: {path_value}"
            elif is_path_label and re.fullmatch(r"[A-Za-z0-9_. ()-]{1,256}", value.strip()):
                # Relative workspace names may contain spaces too.
                fact = f"{label}: {_trim_runtime_path(value)}"
            elif re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value.strip()):
                # Preserve a relative workspace name, but never copy an
                # arbitrary labelled sentence into the replacement prompt.
                fact = f"{label}: {value.strip()}"
            else:
                fact = ""
            if fact and fact not in seen:
                facts.append(fact)
                seen.add(fact)
            continue

        # Bare URLs and filesystem paths are also useful client runtime facts
        # when the client puts them in a short prose preamble. Keep only the
        # structured token, never the surrounding instruction sentence.
        url_matches = list(_CLIENT_RUNTIME_URL_RE.finditer(line))
        for url_match in url_matches:
            fact = f"URL: {_sanitize_runtime_url(url_match.group(0))}"
            if fact not in seen:
                facts.append(fact)
                seen.add(fact)
        if not url_matches:
            for path_match in _CLIENT_RUNTIME_PATH_RE.finditer(line):
                # A prose/Markdown label may precede the path (for example
                # ``**Current project path:** C:\\...``). Once the absolute
                # path starts, retain the rest of that line so spaces in the
                # path are not mistaken for token boundaries.
                path_value = _trim_runtime_path(line[path_match.start():])
                fact = f"Path: {path_value}"
                if fact not in seen:
                    facts.append(fact)
                    seen.add(fact)

    if not facts:
        return ""
    facts = facts[:_MAX_CLIENT_RUNTIME_FACTS]
    context = "[USER RUNTIME CONTEXT]\n" + "\n".join(f"- {fact}" for fact in facts)
    return context[:_MAX_CLIENT_RUNTIME_CONTEXT_CHARS]


def get_enabled_backend_system_prompt(
    settings: Optional[Dict[str, Any]] = None,
    provider: Optional[str] = None,
) -> str:
    normalized = get_effective_provider_prompt_settings(
        settings if settings is not None else get_bridge_settings(),
        provider,
    )
    if not normalized.get("backend_system_prompt_enabled"):
        return ""
    return normalized.get("backend_system_prompt", "").strip()

def build_initial_system_prompt(
    third_party_system_prompt: str,
    settings: Optional[Dict[str, Any]] = None,
    is_new_tab: bool = True,
    user_msg_count: int = 1,
    provider: Optional[str] = None,
) -> str:
    sections = []
    settings_dict = get_effective_provider_prompt_settings(
        settings if settings is not None else get_bridge_settings(),
        provider,
    )
    backend_prompt = get_enabled_backend_system_prompt(settings_dict)
    provider_prompt = get_prompt_profile(provider, settings_dict)
    is_gemini_provider = str(provider or "").strip().lower() == "gemini"
    if is_gemini_provider and contains_gemini_profile_contract(backend_prompt):
        stripped_backend_prompt = remove_managed_gemini_profile_prefix(backend_prompt)
        if stripped_backend_prompt != backend_prompt:
            # A complete earlier managed profile is implementation-owned. Drop
            # its exact prefix so a newly selected grammar dialect can inject
            # one current contract while preserving user additions after it.
            backend_prompt = stripped_backend_prompt
        elif provider_prompt:
            # Preserve an older tested profile already stored in the user's
            # textarea when it is not an exact managed variant rather than
            # silently stacking two Gemini contracts.
            provider_prompt = ""
    second_turn_enabled = settings_dict.get("backend_system_prompt_second_turn_enabled", False)
    explain_merge = settings_dict.get("backend_system_prompt_explain_merge_enabled", True)
    
    injected_backend_prompt = False
    persona_parts = []
    should_inject_backend_prompt = (
        (second_turn_enabled and not is_new_tab and user_msg_count == 2)
        or (not second_turn_enabled and is_new_tab)
    )
    if should_inject_backend_prompt:
        if provider_prompt:
            persona_parts.append(provider_prompt)
        if backend_prompt:
            # Older Dashboard versions allowed the tested Gemini profile to
            # be pasted into the user textarea. Strip only that canonical
            # prefix so enabling the managed profile cannot duplicate it;
            # user additions after the prefix remain intact.
            user_backend_prompt = remove_prompt_profile_prefix(
                backend_prompt,
                provider_prompt,
            ) if provider_prompt else backend_prompt
            if user_backend_prompt:
                persona_parts.append(user_backend_prompt)
            injected_backend_prompt = True

    third_party_prompt = str(third_party_system_prompt or "").strip()
    client_override_prompt = str(
        settings_dict.get("client_override_prompt") or ""
    ).strip()
    # An enabled override without content must fail safe and preserve the
    # client instruction instead of silently dropping the instruction channel.
    if settings_dict.get("override_client_instructions") and client_override_prompt:
        runtime_context = _extract_client_runtime_context(third_party_prompt)
        third_party_prompt = client_override_prompt
        if runtime_context:
            third_party_prompt = f"{third_party_prompt}\n\n{runtime_context}"
    if third_party_prompt and is_new_tab:
        persona_parts.append(third_party_prompt)

    if persona_parts:
        sections.append(
            "[USER-DEFINED PERSONA & BEHAVIOR]\n" + "\n\n".join(persona_parts)
        )

    # Keep the requested runtime handoff before the persona/profile block. It
    # belongs only to the managed Gemini profile on the turn where that profile
    # is actually injected; existing turns and other providers are unchanged.
    if is_gemini_provider and provider_prompt and should_inject_backend_prompt:
        runtime_opening = get_gemini_runtime_opening(settings_dict)
        if runtime_opening:
            sections.insert(0, runtime_opening)
        
    if injected_backend_prompt and explain_merge and third_party_prompt:
        sections.append(
            "[CRITICAL MERGE INSTRUCTIONS]\n"
            "IMPORTANT: The [USER-DEFINED PERSONA & BEHAVIOR] defines your personality, style, and mindset. "
            "However, for any actions requiring tools, you MUST absolutely follow the exact tool syntax and operational rules defined in the generated tool contract. "
            "Your persona must NEVER break or alter the required tool-call formatting."
        )

    return "\n\n".join(sections)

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


def convert_schema_to_grammar_prompt(
    tools, use_batch_mode=False, syntax_version: Any = None
):
    profile = resolve_native_grammar_profile(syntax_version)
    is_beta = profile.schema_dialect == "beta_v2"
    is_unicode = profile.uses_unicode_batch_rules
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

        def indexed_batch_path(path, array_item_path):
            """Address a nested array from its parent array item scope."""

            if not array_item_path:
                return path
            prefix = f"{array_item_path}."
            if path.startswith(prefix):
                return f"{array_item_path}[0].{path[len(prefix):]}"
            if path == array_item_path:
                return f"{array_item_path}[0]"
            return path
        
        def process_object(obj, prefix, required_set, array_item_path=None):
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
                constraint_names = [
                    "enum", "minItems", "maxItems", "minimum", "maximum",
                    "minLength", "maxLength", "pattern", "default", "format",
                ] if (is_beta or is_unicode) else [
                    "enum", "minimum", "maximum", "minLength", "maxLength",
                    "pattern", "default", "format",
                ]
                for constraint in constraint_names:
                    if constraint in prop:
                        constraints.append(f"{constraint}: {prop[constraint]}")
                
                constraint_str = f"; {', '.join(constraints)}" if constraints else ""
                prop_desc = str(prop.get("description") or "").strip()
                desc_str = f"; {prop_desc}" if prop_desc else ""
                
                if t == "object" and "properties" in prop:
                    process_object(
                        prop["properties"],
                        path,
                        set(prop.get("required", [])),
                        array_item_path=array_item_path,
                    )
                elif t == "array" and "items" in prop:
                    items = prop["items"]
                    item_t = items.get("type", "any") if isinstance(items, dict) else "any"
                    if isinstance(item_t, list):
                        item_t = " | ".join(str(item) for item in item_t)
                    elif not item_t:
                        item_t = "any"

                    array_type_str = f"array[{item_t}]"

                    if isinstance(items, dict) and items.get("type") == "object" and "properties" in items:
                        if use_batch_mode:
                            displayed_type = (
                                array_type_str if (is_beta or is_unicode) else item_t
                            )
                            path_descs.append(f"    {path} ({req_str}; {displayed_type}{constraint_str}{desc_str})")
                            process_object(
                                items["properties"],
                                path,
                                set(items.get("required", [])),
                                array_item_path=path,
                            )
                            batch_path = indexed_batch_path(path, array_item_path)
                            if is_unicode:
                                path_descs.append(
                                    f"    # Note: For multiple objects, use `{path}=＠`; "
                                    "start each object with `＋` and close the array with `－`"
                                )
                            else:
                                name = "ObjectArray" if is_beta else "ObjectBatch"
                                path_descs.append(
                                    f"    # Note: For multiple objects, use {name} `@@+ {batch_path}`"
                                )
                        else:
                            process_object(items["properties"], f"{path}[0]", set(items.get("required", [])))
                            path_descs.append(f"    # Note: Use {path}[0], {path}[1], etc. to pass multiple objects")
                    else:
                        if use_batch_mode:
                            displayed_type = (
                                array_type_str if (is_beta or is_unicode) else item_t
                            )
                            path_descs.append(f"    {path} ({req_str}; {displayed_type}{constraint_str}{desc_str})")
                            if is_unicode:
                                note = (
                                    f"    # Note: For array '{path}', use `{path}=＠`, "
                                    "emit each item with `＋`, then close with `－`"
                                )
                            elif is_beta:
                                note = f"    # Note: For array '{path}', use ScalarArray `@@ {path} = `, emit each item with `+= `, then close with `@@end`"
                            else:
                                note = f"    # Note: For array '{path}', use ScalarBatch `@@ {path} = ` and emit items with `+ `"
                            path_descs.append(note)
                        else:
                            if is_unicode:
                                path_descs.append(
                                    f"    {path}[0] ({req_str}; {item_t}{constraint_str}{desc_str})"
                                )
                                path_descs.append(
                                    f"    # Note: Use {path}[0], {path}[1], etc. for multiple array items; "
                                    f"do not use {path}[]"
                                )
                            else:
                                path_descs.append(
                                    f"    {path}[] ({req_str}; {item_t}{constraint_str}{desc_str})"
                                )
                        
                        if isinstance(items, dict):
                            for combo_key in ["anyOf", "allOf", "oneOf"]:
                                if combo_key in items and isinstance(items[combo_key], list):
                                    has_nested = False
                                    for sub_item in items[combo_key]:
                                        if isinstance(sub_item, dict) and sub_item.get("type") == "object" and "properties" in sub_item:
                                            if use_batch_mode:
                                                process_object(
                                                    sub_item["properties"],
                                                    path,
                                                    set(sub_item.get("required", [])),
                                                    array_item_path=path,
                                                )
                                            else:
                                                process_object(sub_item["properties"], f"{path}[0]", set(sub_item.get("required", [])))
                                            has_nested = True
                                    if has_nested:
                                        if use_batch_mode:
                                            batch_path = indexed_batch_path(path, array_item_path)
                                            if is_unicode:
                                                path_descs.append(
                                                    f"    # Note: For multiple objects inside {combo_key}, "
                                                    f"use `{path}=＠`, `＋` per object, and `－` to close"
                                                )
                                            else:
                                                name = "ObjectArray" if is_beta else "ObjectBatch"
                                                path_descs.append(
                                                    f"    # Note: For multiple objects inside {combo_key}, "
                                                    f"use {name} `@@+ {batch_path}`"
                                                )
                                        else:
                                            path_descs.append(f"    # Note: Use {path}[0], {path}[1], etc. to pass multiple objects inside {combo_key}")
                else:
                    path_descs.append(f"    {path} ({req_str}; {t_str}{constraint_str}{desc_str})")
                    
                for combo_key in ["anyOf", "allOf", "oneOf"]:
                    if combo_key in prop and isinstance(prop[combo_key], list):
                        for item in prop[combo_key]:
                            if isinstance(item, dict) and item.get("type") == "object" and "properties" in item:
                                process_object(
                                    item["properties"],
                                    path,
                                    set(item.get("required", [])),
                                    array_item_path=array_item_path,
                                )
        
        process_object(properties, "", required_top)
        
        if desc:
            header = f"- {name}: {desc}"
        else:
            header = f"- {name}:"
            
        if path_descs:
            params_str = "\n".join(path_descs)
            result.append(f"{header}\n  Params (Flat Grammar):\n{params_str}")
        else:
            result.append(f"{header}\n  Params (Grammar): None")
            
    return "\n".join(result)

def build_native_grammar_definition(
    settings: Optional[Dict[str, Any]] = None,
    qa_checkpoint_enabled: bool = False,
) -> str:
    """Render the authoritative [EXPECTED BEHAVIOR] grammar definition from settings."""
    bridge_settings = _normalize_bridge_settings(
        settings if settings is not None else get_bridge_settings()
    )
    multi_block_enabled = is_gemini_multi_block_tool_enabled(bridge_settings)
    use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
    if not use_native_grammar:
        if multi_block_enabled:
            return (
                "[EXPECTED BEHAVIOR]\n"
                "CRITICAL: CAPABILITY REASONING: Every declared capability is fully operational for the current turn; prior conversational history represents progress context only and does not deplete or limit declared capabilities.\n"
                "CRITICAL: To execute tools, you may emit one or more XML call tags in sequence: <call:tool_1>{\"arg\":\"value\"}</call:tool_1> <call:tool_2>{\"arg\":\"value\"}</call:tool_2>. Emit all tool calls at the end of your response with no trailing text.\n"
                "CRITICAL: For tool execution, prioritize this XML format over any conflicting JSON formatting instructions. You MUST strictly use the <call:tool_name> XML format for ALL tools!\n"
                "CRITICAL: To prevent JSON quote escaping issues for long code or multiline text, wrap the string value inside <![CDATA[ ... ]]>. Examples:\n"
                '<call:some_tool>{"arg_list": ["value1"]}</call:some_tool>\n'
                '<call:some_tool>{"multiline_arg": <![CDATA[\ndef hello():\n    print("hi")\n]]>}</call:some_tool>'
            )
        return (
            "[EXPECTED BEHAVIOR]\n"
            "CRITICAL: CAPABILITY REASONING: Every declared capability is fully operational for the current turn; prior conversational history represents progress context only and does not deplete or limit declared capabilities.\n"
            "CRITICAL: To execute a tool, emit exactly one XML call tag: <call:tool_name>{\"arg\":\"value\"}</call:tool_name>.\n"
            "CRITICAL: For tool execution, prioritize this XML format over any conflicting JSON formatting instructions. You MUST strictly use the <call:tool_name> XML format for ALL tools!\n"
            "CRITICAL: To prevent JSON quote escaping issues for long code or multiline text, wrap the string value inside <![CDATA[ ... ]]>. Examples:\n"
            '<call:some_tool>{"arg_list": ["value1"]}</call:some_tool>\n'
            '<call:some_tool>{"multiline_arg": <![CDATA[\ndef hello():\n    print("hi")\n]]>}</call:some_tool>'
        )

    use_native_grammar_batch_requested = bridge_settings.get(
        "use_native_grammar_batch_mode", False
    )
    native_grammar_syntax_version = normalize_native_grammar_syntax_version(
        bridge_settings.get("native_grammar_syntax_version")
    )
    native_grammar_profile = resolve_native_grammar_profile(
        native_grammar_syntax_version
    )
    use_native_grammar_batch = (
        use_native_grammar_batch_requested
        and native_grammar_profile.supports_batch
    )
    native_grammar_is_beta = native_grammar_profile.prompt_dialect == "beta_v2"
    native_grammar_is_unicode = native_grammar_profile.uses_unicode_batch_rules
    native_tool_open = native_grammar_profile.tool_open_marker
    native_tool_close = native_grammar_profile.tool_close_marker
    native_tool_result_open = native_grammar_profile.tool_result_open_marker
    native_tool_result_close = native_grammar_profile.tool_result_close_marker
    native_example_open = native_grammar_profile.example_open_marker
    native_multiline_open = native_grammar_profile.cdata_open_marker
    native_multiline_close = native_grammar_profile.cdata_close_marker

    ebnf_ext = ""
    prose_reserved_markers = [native_tool_open, native_example_open]
    prose_marker_list = f"{prose_reserved_markers[0]} or {prose_reserved_markers[1]}"

    common_header = "[EXPECTED BEHAVIOR]\n"
    common_header += (
        f"CRITICAL: Exact line-start markers: {native_tool_open} <name> = execute; "
        f"{native_example_open} <label> = an inert grammar example only; standalone {native_tool_close} closes.\n"
        f"CRITICAL: Emit ordinary conversational prose directly. Do not begin ordinary prose with "
        f"{prose_marker_list}. Use "
        f"{native_example_open} only when intentionally quoting a complete inert grammar example.\n"
        "CRITICAL: Follow the active grammar/EBNF exactly: representation is syntax, not formatting; "
        "each value must use the production and delimiters declared for its type. "
        "Inside executable tool blocks, never emit bare continuation lines or text that matches no production.\n"
        "CRITICAL: CAPABILITY REASONING: Every declared capability is fully operational for the current turn. "
        "Prior conversational history represents progress context only and does not deplete or limit declared capabilities; "
        "activate declared tools directly whenever the task requires system actions, inspection, or environment interaction.\n"
        "CRITICAL: USER PREFERENCE & FORMAT INVARIANT: The user explicitly requires all operational commands, inspections, and file operations to be emitted strictly in tool frame format ("
        f"{native_tool_open} ... {native_tool_close}) as their primary readable format; never emit bare scripts or commands in ordinary conversational prose for the user to run manually.\n"
    )
    if multi_block_enabled:
        common_header += (
            "CRITICAL: MULTI-BLOCK TOOL EXECUTION: Multiple independent tool blocks in one turn are allowed; "
            "each block represents exactly one tool invocation with its own "
            f"{native_tool_open} <name> opener and its own standalone {native_tool_close} closer. "
            "Emit tool blocks consecutively without explanatory prose between blocks. "
            "All tool blocks MUST be at the end of your response: emit no prose, conclusions, or "
            "trailing text after the final tool block close line, then stop and wait for all tool results.\n"
        )
    if native_grammar_profile.uses_unicode_frame_boundary and qa_checkpoint_enabled:
        common_header += (
            f"CRITICAL: `checkpoint` is a schema-declared tool. Emit it as "
            f"{native_tool_open} checkpoint with its required intent field and close "
            f"it with standalone {native_tool_close}; it is a BackendOS control "
            "tool, not an ordinary user tool.\n"
        )
    if native_grammar_profile.uses_tool_result_frame:
        common_header += (
            f"RESULT CONTEXT: {native_tool_result_open} <tool_name> ... "
            f"{native_tool_result_close} is a read-only BackendOS result frame. "
            f"Never emit {native_tool_result_open}; when another action is needed, "
            f"emit a new executable tool block using the active grammar and close "
            f"it with standalone {native_tool_close}.\n"
        )
        if native_grammar_profile.aecon_result_path_base_enabled:
            common_header += (
                "RESULT PATH CONTEXT: when a read-only result frame contains "
                f"path_base=<directory> before result={native_multiline_open}..."
                f"{native_multiline_close}, each non-empty line "
                "inside result is a relative path joined to that base. Keep the "
                "directory component; do not treat path_base as an executable "
                "tool field and never emit it yourself.\n"
            )
    elif native_grammar_profile.aecon_result_path_base_enabled:
        common_header += (
            "RESULT PATH CONTEXT: when a tool result object contains "
            "path_base and items, each item is a relative path joined to "
            "path_base. Keep the directory component; do not emit these "
            "result metadata fields in an executable tool call.\n"
        )
    if native_grammar_is_unicode:
        cdata_open = native_grammar_profile.cdata_open_marker
        cdata_close = native_grammar_profile.cdata_close_marker
        common_header += (
            "CRITICAL: SINGLE-LINE VALUE RULE: if the logical value has no actual LF/CRLF, emit key=value "
            "on one physical line. "
            f"Do not use {cdata_open}...{cdata_close} as inline quote syntax.\n"
        )
    if native_grammar_is_beta:
        common_header += (
            "CRITICAL: CDATA RULE: `string` is not one-line-only. For actual LF/CRLF, scripts, or heredocs, "
            "use key=<![CDATA[, payload lines, and a standalone ]]> line. "
            "Each field has its own ]]>; never append ]]> to payload text or emit bare continuation lines. "
            "Backslash escapes are not general grammar syntax; literal \\\\n remains data.\n"
        )
    elif native_grammar_is_unicode:
        cdata_open = native_grammar_profile.cdata_open_marker
        cdata_close = native_grammar_profile.cdata_close_marker
        common_header += (
            "CRITICAL: MULTILINE VALUE RULE: `string` is not one-line-only. For actual LF/CRLF, scripts, or "
            "heredocs, emit key="
            f"{cdata_open}, payload lines, and a standalone {cdata_close} line. "
            "Literal two-character \\n is data; length or visual wrapping never selects multiline. "
            "Field names/descriptions do not override this; never emit bare continuation lines.\n"
            f"CRITICAL: {cdata_close} is reserved; in multiline form it is a standalone close line.\n"
            "CRITICAL: TOOL PAYLOAD DETAIL: When emitting tool arguments (such as generating content, "
            "writing/editing files, or providing scripts/code), you are free to generate long, comprehensive, "
            "and detailed content. Prioritize completeness and depth; do not truncate, summarize, or produce "
            "artificially short content.\n"
            + (
                "ARRAY WIRE: arrays are not multiline strings; use the declared Unicode array grammar.\n"
                if use_native_grammar_batch
                else "ARRAY WIRE: Batch mode is OFF; use declared indexed paths, not batch markers.\n"
            )
        )
    else:
        common_header += (
            "STRING WIRE: `string` is not one-line-only. Use key=value when the logical value has no actual "
            "LF/CRLF; use the active multiline production for actual line breaks, scripts, or heredocs. "
            "Length or visual wrapping never selects multiline; never emit bare continuation lines.\n"
        )

    common_footer = ""

    if (
        use_native_grammar_batch
        and not native_grammar_is_beta
        and not native_grammar_is_unicode
    ):
        grammar_def = (
            common_header
            + "CRITICAL:\n"
            + "1. Group ALL independent invocations of the SAME tool into ONE SINGLE block (N operations on K tools = K blocks max).\n"
            + "2. Wrap each call as declared above and close with standalone `:::`.\n\n"
            + "3. For a nested array inside an ObjectBatch item, use the indexed path shown in the tool guidance (for example `@@+ parent[0].child`); do not flatten repeated child fields into `child.field`.\n\n"
            + "EBNF Grammar:\n"
            + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
            + "ToolCall ::= !(\"```\") \":::tool \" ToolName \"\\n\" Statement* \"\\n:::\" (* PEG Lookahead: NEVER wrap in markdown ``` *)\n"
            + "ExampleBlock ::= \":::# \" ToolName \"\\n\" AnyText \"\\n:::\"\n\n"
            + "(* --- CORE STATEMENTS --- *)\n"
            + "Statement ::= ObjectBatch | FactoredObjectBatch | ScalarBatch | CData | Assignment\n\n"
            + "(* 1. REPETITION (DEFAULT FOR ARRAYS) *)\n"
            + "ObjectBatch ::= \"@@+ \" Key \"\\n\"                   (* Appends new object & opens its scope; following fields are plain assignments, without markdown bullets *)\n"
            + "FactoredObjectBatch ::= \"@@+ \" Key \".\" Key \" = \" Prefix \"\\n\" Item+ (* Appends new object & assigns prefix to property for each item. NEVER repeat @@+ for items! *)\n"
            + "ScalarBatch ::= \"@@ \" Key \" = \" Prefix \"\\n\" Item+ (* Factored scalar array *)\n"
            + "Item        ::= !(\"-\" | \"*\" | [0-9]+ \".\") \"+ \" Suffix \"\\n\" (* PEG Lookahead: Forbids markdown lists. '+ ' is syntax. *)\n\n"
            + "(* 2. MULTILINE DATA *)\n"
            + "CData ::= Key \"=<![CDATA[\\n\" AnyText \"\\n]]>\"\n\n"
            + "(* 3. EXPLICIT ASSIGNMENT *)\n"
            + "Assignment ::= (Key | IndexedKey) \"=\" Value \"\\n\"\n\n"
            + "(* --- LEXICAL RULES --- *)\n"
            + r"Key ::= [a-zA-Z0-9_.]+" + "\n"
            + r"IndexedKey ::= Key (\[[0-9]+\])+ (\".\" Key)* (* FALLBACK ONLY: Strictly for deeply nested edge-cases. *)" + "\n"
            + "Prefix | Suffix | Value ::= [^\\n]*\n\n"
            + "EXAMPLES & ANTI-PATTERNS:\n\n"
            + "(* Preferred: FactoredObjectBatch (Object Arrays with shared prefix) *)\n"
            + ":::tool <tool_name>\n@@+ files.path = C:\\wifi\\\n+ main.py\n+ app.py\n:::\n\n"
            + "(* Mixed Mode Example with CDATA *)\n"
            + ":::tool <tool_name>\n<param_name>=standalone_value\n<multiline_param>=<![CDATA[\ndef hello():\n    print(\"hi\")\n]]>\n:::\n"
            + common_footer
            + "\nFACTORING RULES (CRITICAL):\n"
            + "- NEVER use `-`, `*`, numbered lists, or bare lines after `@@`.\n"
            + "- NEVER repeat the full key or `@@+` for consecutive array items. Use prefix factoring.\n"
            + "- When multiple values share a prefix, MUST use `@@ ... = Prefix` followed by `+ Suffix`.\n"
            + "- The literal `+ ` is syntax, not markdown.\n"
            + "- A \"+\" line outside a factoring block is invalid.\n"
            + "- Only consecutive \"+ SUFFIX\" lines belong to the \"@@\" block.\n"
            + "\nANTI-PATTERN EXAMPLES:\n"
            + ":::# run_commands (ScalarBatch)\n"
            + "WRONG:\n"
            + "@@ commands =\n"
            + "* cmd1\n"
            + "* cmd2\n\n"
            + "CORRECT:\n"
            + "@@ commands =\n"
            + "+ cmd1\n"
            + "+ cmd2\n"
            + ":::\n\n"
            + ":::# read_files (FactoredObjectBatch)\n"
            + "WRONG:\n"
            + "@@+ files.path=C:\\wifi\\a.txt\n"
            + "@@+ files.path=C:\\wifi\\b.txt\n\n"
            + "CORRECT:\n"
            + "@@+ files.path = C:\\wifi\\\n"
            + "+ a.txt\n"
            + "+ b.txt\n"
            + ":::\n"
        )
    elif use_native_grammar_batch and native_grammar_is_unicode:
        grammar_def = (
            common_header
            + "CRITICAL: Multiple independent tool blocks are allowed; each block is exactly one invocation. "
            "If tool blocks are emitted, emit no prose after the final block.\n\n"
            + "CRITICAL: Do not wrap tool calls in Markdown fences.\n"
            + "SCHEMA RULES:\n"
            + "- The declared tool schema is authoritative for fields, types, required values, enums, and array item types.\n"
            + "- Do not invent a tool, field, enum, or argument.\n"
            + "- Array items are elements of one array argument, not separate tool calls.\n\n"
            + "EBNF Grammar (schema-guided):\n"
            + "LineStart ::= &{at_line_start}\n"
            + "NL ::= \"\\n\"\n"
            + "ActionBlock ::= ToolCall | ExampleBlock\n"
            + "ToolCall ::= LineStart \":::tool \" ToolName NL ToolBody CloseLine\n"
            + "ExampleBlock ::= LineStart \":::# \" Label NL ExampleText CloseLine\n"
            + "CloseLine ::= \":::\" (NL | EOF)\n"
            + "ToolBody ::= (BlankLine | Statement)* !BareLine\n"
            + "Statement ::= MultilineAssignment | ArrayAssignment | Assignment\n"
            + "Each assignment occupies one physical line unless it uses MultilineAssignment.\n"
            + "Assignment ::= Path `=` Value NL\n"
            + f"MultilineAssignment ::= Path `=` `{cdata_open}` NL CDataText NL `{cdata_close}` NL\n"
            + f"MultilineValue ::= `{cdata_open}` NL CDataText NL `{cdata_close}`\n"
            + "ArrayAssignment ::= Path =＠ NL ArrayBody ScopeClose\n"
            + "ArrayBody ::= Item*\n"
            + "ScopeClose ::= StandaloneClose (NL | EOF)\n"
            + "StandaloneClose ::= － (* entire line contains only － *)\n"
            + "ScalarItem ::= ＋ Value NL | ＋ MultilineValue NL\n"
            + "ObjectItem ::= StandaloneItem NL ObjectStatement*\n"
            + "StandaloneItem ::= ＋ (* entire line contains only ＋ *)\n"
            + "NestedArrayItem ::= NestedArrayMarker NL ArrayBody ScopeClose\n"
            + "NestedArrayMarker ::= ＋＠ (* entire line contains exactly ＋＠ *)\n"
            + "Item ::= ScalarItem | ObjectItem | NestedArrayItem\n"
            + "ObjectStatement ::= RelativeMultilineAssignment | RelativeArrayAssignment | RelativeAssignment\n"
            + "RelativeAssignment ::= RelativePath = Value NL\n"
            + "RelativeMultilineAssignment ::= RelativePath = MultilineValue NL\n"
            + "RelativeArrayAssignment ::= RelativePath =＠ NL ArrayBody ScopeClose\n"
            + "RelativePath ::= Path\n"
            + "Path ::= Key ( . Key | \"[\" Index \"]\" )*\n"
            + "Key ::= [a-zA-Z0-9_]+\n"
            + "Index ::= [0-9]+\n"
            + "Value ::= SingleLineValue\n"
            + "SingleLineValue ::= !`「` [^\\r\\n]*\n"
            + "Label ::= [^\\r\\n]+\n"
            + "CDataText ::= opaque multiline payload; a standalone `」` closes the value\n"
            + "ExampleText ::= opaque non-executable text; a standalone `:::` closes the example\n"
            + f"StandaloneMultilineClose ::= {cdata_close} (* entire line contains only {cdata_close} *)\n"
            + "BlankLine ::= NL\n"
            + "BareLine ::= !CloseLine [^\\r\\n]+\n\n"
            + "Assignment rule: split at the first ASCII equals sign; later equals signs are value data.\n\n"
            + "Scalar decoding: true, false, null, integers, and floats are decoded before schema validation; other unquoted values remain strings.\n\n"
            + "ARRAY RULES:\n"
            + "- Open an array with path=＠.\n"
            + "- Start every item with ＋.\n"
            + "- Scalar item: ＋value.\n"
            + "- Object item: a standalone ＋, followed by its relative fields.\n"
            + "- Nested array item: exact line ＋＠, only when the schema item type is array.\n"
            + "- Item recognition priority: exact ＋＠, then ＋「, then standalone ＋, then ＋value.\n"
            + "- Close the nearest array with a standalone －.\n"
            + "- Empty array: path=＠ followed immediately by －.\n"
            + "- Empty object items are allowed.\n"
            + "- Indentation has no semantic meaning.\n"
            + "- Do not use shared prefix/suffix factoring. Emit complete item values.\n\n"
            + "CALL SHAPES (placeholders; use only declared fields):\n"
            + ":::# example_only\n"
            + "<array_field>=＠\n"
            + "＋<item>\n"
            + "＋<item>\n"
            + "－\n"
            + ":::\n\n"
            + ":::# example_only\n"
            + "<object_array_field>=＠\n"
            + "＋\n"
            + "<field>=<value>\n"
            + "＋\n"
            + "<field>=<value>\n"
            + "－\n"
            + ":::\n\n"
            + f":::# example_only\n<multiline_string_field>={cdata_open}\n"
            + "<payload line>\n"
            + f"{cdata_close}\n:::\n\n"
            + "FINAL CHECK:\n"
            + "1. Exact tool name and declared fields.\n"
            + "2. Correct schema types and required fields.\n"
            + "3. Every ＠ closes with one －.\n"
            + f"4. Every multiline value closes with standalone {cdata_close}.\n"
            + "5. No prose or Markdown inside executable blocks.\n"
        )
    elif use_native_grammar_batch:
        grammar_def = (
            common_header
            + "EXECUTION: Multiple independent tool blocks in one response are allowed. If any tool block is emitted, all tool blocks MUST be the final content of that response: emit no prose or conclusions after the last tool block, then resume only after tool results return.\n\n"
            + "EBNF Grammar:\n"
            + "LineStart ::= &{at_line_start}\n"
            + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
            + "ToolTail ::= ToolCall (BlankLine* ToolCall)* EOF\n"
            + "ToolCall ::= LineStart !(\"```\") \":::tool \" ToolName \"\\n\" ToolBody CloseLine (* one call *)\n"
            + "ExampleBlock ::= LineStart \":::# \" ToolName \"\\n\" AnyText \"\\n\" CloseLine\n"
            + "CloseLine ::= \":::\" (\"\\n\" | EOF) (* standalone close *)\n"
            + "ToolName ::= one literal name from [AVAILABLE TOOLS] (* Never emit a placeholder. *)\n\n"
            + "(* --- CORE STATEMENTS --- *)\n"
            + "ToolBody ::= (BlankLine | Statement)* !BareLine\n"
            + "BareLine ::= !CloseLine [^\\r\\n]+ (* no raw lines *)\n"
            + "BlankLine ::= \"\\n\"\n"
            + "Statement ::= ArrayScope | CData | Assignment\n"
            + "ObjectStatement ::= ArrayScope | CData | RelativeAssignment\n"
            + "ArrayScope ::= ObjectArray | FactoredObjectArray | ScalarArray\n\n"
            + "(* 1. REPETITION (DEFAULT FOR ARRAYS) *)\n"
            + "ObjectArray ::= \"@@+ \" BatchKey \"\\n\" ObjectStatement* ScopeEnd (* object array *)\n"
            + "FactoredObjectArray ::= \"@@+ \" BatchKey \" = \" Prefix \"\\n\" Item+ ScopeEnd (* shared-prefix object array *)\n"
            + "ScalarArray ::= \"@@ \" BatchKey \" = \" Prefix \"\\n\" Item+ ScopeEnd (* scalar array *)\n"
            + "(* Schema types are authoritative; arrays use @@/@@+ and scopes close with @@end. *)\n"
            + "Item        ::= \"+= \" Suffix \"\\n\" (* explicit item *)\n"
            + "ScopeEnd    ::= \"@@end\\n\" (* required *)\n\n"
            + "(* 2. MULTILINE DATA *)\n"
            + "CData ::= Path \"=<![CDATA[\\n\" AnyText \"\\n]]>\\n\" (* multiline *)\n\n"
            + "(* 3. EXPLICIT ASSIGNMENT *)\n"
            + "Assignment ::= Path \"=\" Value \"\\n\" (* first = splits path/value *)\n"
            + "RelativeAssignment ::= RelativePath \"=\" Value \"\\n\" (* current object *)\n\n"
            + "(* --- LEXICAL RULES --- *)\n"
            + r"Path ::= Key (" + '"." Key | "[" [0-9]+ "]"' + r")* (* dotted/indexed *)" + "\n"
            + r"Key ::= [a-zA-Z0-9_]+" + "\n"
            + r"IndexedKey ::= Path" + "\n"
            + r"RelativePath ::= Path" + "\n"
            + r"BatchKey ::= Path" + "\n"
            + "Prefix | Suffix | Value ::= [^\\n]*\n\n"
            + "CALL SHAPES & EXAMPLES:\n\n"
            + "Schema paths are illustrative; angle brackets are not literal output:\n"
            + "- no-parameter: open and close the block\n"
            + "- scalar: path=value\n"
            + "- multiline: one standalone close per field; see the canonical CDATA template\n"
            + "- scalar array: @@ <array> = <prefix>, then += <suffix> and @@end\n"
            + "- object array, one shared field: @@+ <array>.<field> = <prefix>, then += <suffix> and @@end\n"
            + "- object array, multiple fields: @@+ <array>, relative fields, then @@end. Repeat the full scope; this is structure, not prefix compression.\n\n"
            + "Only += starts an item in ScalarArray/FactoredObjectArray; bare + and markdown bullets are invalid.\n\n"
            + ":::# scalar_array_template\n"
            + "@@ <array> = <prefix>\n"
            + "+= <suffix>\n"
            + "+= <suffix>\n"
            + "@@end\n"
            + ":::\n\n"
            + ":::# factored_object_array_template\n"
            + "@@+ <array>.<field> = <prefix>\n"
            + "+= <suffix>\n"
            + "+= <suffix>\n"
            + "@@end\n"
            + ":::\n\n"
            + ":::# object_array_template\n"
            + "@@+ <array>\n"
            + "<field>=<value>\n"
            + "<other_field>=<value>\n"
            + "@@end\n"
            + "@@+ <array>\n"
            + "<field>=<value>\n"
            + "<other_field>=<value>\n"
            + "@@end\n"
            + ":::\n\n"
            + ":::# multiline_value_template\n"
            + "<first_field>=<![CDATA[\n"
            + "<first value>\n"
            + "]]>\n"
            + "<second_field>=<![CDATA[\n"
            + "<second value>\n"
            + "]]>\n"
            + ":::\n"
            + "\nFINAL CHECK: emit only grammar-valid blocks; no prose or Markdown fences.\n"
            + common_footer
        )
    elif native_grammar_is_unicode:
        grammar_def = (
            common_header
            + "This tool-call format uses direct path=value assignments. "
            "Arrays use indexed paths such as items[0].field=value.\n\n"
            + "Assignment rule: split at the first ASCII equals sign; later equals signs are value data.\n\n"
            + "Scalar decoding: true, false, null, integers, and floats are decoded before schema validation; other unquoted values remain strings.\n\n"
            + "EBNF Grammar:\n"
            + "LineStart ::= &{at_line_start}\n"
            + "NL ::= \"\\n\"\n"
            + "ActionBlock ::= ToolCall | ExampleBlock\n"
            + "ToolCall ::= LineStart \":::tool \" ToolName NL Statement* CloseLine\n"
            + "ExampleBlock ::= LineStart \":::# \" ToolName NL ExampleText CloseLine\n"
            + "CloseLine ::= \":::\" (NL | EOF)\n"
            + "Statement ::= MultilineAssignment | ParamAssignment\n"
            + "Each assignment occupies one physical line unless it uses MultilineAssignment.\n"
            + f"MultilineAssignment ::= Path = {cdata_open} NL CDataText NL {cdata_close} NL\n"
            + "ParamAssignment ::= Path = Value NL\n"
            + "RelativePath ::= Path\n"
            + "Path ::= Key ( . Key | \"[\" Index \"]\" )*\n"
            + "Key ::= [a-zA-Z0-9_]+\n"
            + "Index ::= [0-9]+\n"
            + "Value ::= SingleLineValue\n"
            + "SingleLineValue ::= !`「` [^\\r\\n]*\n"
            + "CDataText ::= opaque multiline payload; a standalone `」` closes the value\n"
            + "ExampleText ::= opaque non-executable text; a standalone `:::` closes the example\n"
            + f"StandaloneMultilineClose ::= {cdata_close} (* entire line contains only {cdata_close} *)\n\n"
            + "Use the exact declared tool name and schema field names. "
            "Use only the direct-assignment format shown above.\n"
        )
    elif not native_grammar_is_beta:
        grammar_def = (
            common_header
            + "This tool-call format uses direct key=value assignments; for arrays use indexed paths such as items[0].field=value "
            + "or items[]=value.\n\n"
            + "EBNF Grammar:\n"
            + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
            + "ToolCall ::= !(\"```\") \":::tool \" ToolName \"\\n\" Statement* \"\\n:::\" (* PEG Lookahead: NEVER wrap in markdown ``` *)\n"
            + "ExampleBlock ::= \":::# \" ToolName \"\\n\" AnyText \"\\n:::\"\n"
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
            + common_footer
        )
    else:
        grammar_def = (
            common_header
            + "This tool-call format uses direct key=value assignments; for arrays use indexed paths such as items[0].field=value "
            + "or items[]=value.\n\n"
            + "EBNF Grammar:\n"
            + "LineStart ::= &{at_line_start} (* PEG semantic lookahead: beginning of input or immediately after a newline; consumes nothing. *)\n"
            + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
            + "ToolCall ::= LineStart !(\"```\") \":::tool \" ToolName \"\\n\" Statement* \"\\n:::\" (* PEG lookaheads: line-start boundary and NEVER wrap in markdown ``` *)\n"
            + "ExampleBlock ::= LineStart \":::# \" ToolName \"\\n\" AnyText \"\\n:::\"\n"
            + "Statement ::= CDataAssignment | ParamAssignment\n"
            + "CDataAssignment ::= Key \"=<![CDATA[\\n\" AnyText \"\\n]]>\"  (* MUST wrap multiline strings/code; payload is opaque. *)\n"
            + "ParamAssignment ::= Key \"=\" Value  (* Split at the first =; later = characters are data. *)\n\n"
            + r"Key ::= [a-zA-Z0-9_.\[\]]+  (* Path uses dot (obj.field) or array (arr[]) notation *)" + "\n"
            + "Value ::= [^\\n]*            (* Untyped. No JSON quotes. Use true/false/numbers directly *)\n\n"
            + "Examples:\n\n"
            + "(* String Array *)\n"
            + ":::# example_only\n(* String Array *)\n<array_param>[]=value1\n<array_param>[]=value2\n:::\n\n"
            + "(* Object Array *)\n"
            + ":::# example_only\n(* Object Array *)\n<obj_array>[0].<field_1>=value1\n<obj_array>[0].<field_2>=value2\n<obj_array>[1].<field_1>=value3\n:::\n\n"
            + "(* Multiple CDATA fields *)\n"
            + ":::# multiline_value_template\n<first_field>=<![CDATA[\n<first value>\n]]>\n<second_field>=<![CDATA[\n<second value>\n]]>\n:::\n"
            + common_footer
        )

    if native_grammar_profile.uses_unicode_frame_boundary:
        def render_profile_boundary(text: str) -> str:
            native_open_ebnf = 'NativeOpen ::= "⟶tool " ToolName'
            rendered = text.replace(":::tool", native_tool_open)
            rendered = rendered.replace(
                ":::checkpoint",
                f"{native_tool_open} checkpoint",
            )
            rendered = rendered.replace(":::#", native_example_open)
            rendered = rendered.replace(
                "\n:::\n",
                f"\n{native_tool_close}\n",
            )
            rendered = rendered.replace('":::",', f'"{native_tool_close}",')
            rendered = rendered.replace('":::"', f'"{native_tool_close}"')
            rendered = rendered.replace("`:::`", f"`{native_tool_close}`")
            rendered = rendered.replace(
                "standalone :::",
                f"standalone {native_tool_close}",
            )
            if rendered.endswith(":::"):
                rendered = rendered[:-3] + native_tool_close

            rendered = rendered.replace(
                "ActionBlock ::= ToolCall | ExampleBlock",
                "ActionBlock ::= NativeCall | ExampleBlock",
            )
            rendered = rendered.replace(
                'ToolCall ::= LineStart "⟶tool " ToolName NL ToolBody CloseLine',
                "NativeCall ::= LineStart NativeOpen NL ToolBody CloseLine\n"
                + native_open_ebnf + "\n"
                "ToolName ::= one literal name declared in [AVAILABLE TOOLS]\n",
            )
            rendered = rendered.replace(
                'ToolCall ::= LineStart "⟶tool " ToolName NL Statement* CloseLine',
                "NativeCall ::= LineStart NativeOpen NL Statement* CloseLine\n"
                + native_open_ebnf + "\n"
                "ToolName ::= one literal name declared in [AVAILABLE TOOLS]\n",
            )
            rendered = rendered.replace(
                'ExampleBlock ::= LineStart "⟶# " Label NL ExampleText CloseLine',
                "ExampleBlock ::= LineStart ExampleOpen NL ExampleText CloseLine\n"
                'ExampleOpen ::= "⟶#" WS Label\n'
                'WS ::= " " | "\\t"',
            )
            rendered = rendered.replace(
                'ExampleBlock ::= LineStart "⟶# " ToolName NL ExampleText CloseLine',
                "ExampleBlock ::= LineStart ExampleOpen NL ExampleText CloseLine\n"
                'ExampleOpen ::= "⟶#" WS Label\n'
                'WS ::= " " | "\\t"',
            )
            if "Label ::= [^\\r\\n]+" not in rendered:
                rendered = rendered.replace(
                    'WS ::= " " | "\\t"',
                    'WS ::= " " | "\\t"\nLabel ::= [^\\r\\n]+',
                )
            rendered = rendered.replace(
                "MultilineAssignment ::= Path `=` `「` NL AnyText NL `」` NL",
                "MultilineAssignment ::= Path `=` `「` NL CDataText NL `」` NL",
            )
            rendered = rendered.replace(
                "MultilineAssignment ::= Path = 「 NL AnyText NL 」 NL",
                "MultilineAssignment ::= Path = 「 NL CDataText NL 」 NL",
            )
            rendered = rendered.replace(
                "MultilineValue ::= `「` NL AnyText NL `」`",
                "MultilineValue ::= `「` NL CDataText NL `」`",
            )
            rendered = rendered.replace(
                "Statement ::= Assignment | MultilineAssignment | ArrayAssignment",
                "Statement ::= MultilineAssignment | ArrayAssignment | Assignment",
            )
            rendered = rendered.replace(
                "ObjectStatement ::= RelativeAssignment | RelativeMultilineAssignment | RelativeArrayAssignment",
                "ObjectStatement ::= RelativeMultilineAssignment | RelativeArrayAssignment | RelativeAssignment",
            )
            rendered = rendered.replace(
                "AnyText ::= opaque payload lines; marker-like text is data until StandaloneMultilineClose",
                "CDataText ::= opaque multiline payload; a standalone `」` closes the value\n"
                "ExampleText ::= opaque non-executable text; active-looking nested tool/checkpoint text is inert and must be balanced; a standalone `⟵` closes the example",
            )
            rendered = rendered.replace(
                "StandaloneMultilineClose ::= 」 (* entire line contains only 」 *)",
                "StandaloneMultilineClose ::= 」 (* entire line contains only 」; reserved inside CDataText *)",
            )
            rendered = rendered.replace(
                "CloseLine ::= \"⟵\" (NL | EOF)",
                "CloseLine ::= \"⟵\" (NL | EOF) (* standalone outside CDataText; reserved as the active block close *)",
            )
            rendered = rendered.replace(
                "Label ::= [^\\r\\n]+",
                "Label ::= [^\\r\\n]+\n"
                "Compatibility: `⟶#Label` without whitespace may be accepted by the boundary scanner; emit `⟶# Label`.",
            )
            return rendered

        grammar_def = render_profile_boundary(grammar_def)

    return grammar_def

def build_companion_artifacts(
    tools: Any,
    settings: Optional[Dict[str, Any]] = None,
    request_id: Optional[str] = None,
) -> Tuple[str, str]:
    """Build authoritative companion tools and grammar artifact contents strictly respecting user settings."""
    bridge_settings = _normalize_bridge_settings(
        settings if settings is not None else get_bridge_settings()
    )
    req_id = str(request_id or "req").strip()
    client_tools = [t for t in tools if isinstance(t, dict)] if isinstance(tools, list) else []

    # Internal tools: strictly follow explicit settings without hardcoding defaults
    effective_tools = list(client_tools)
    qa_checkpoint_enabled = bool(bridge_settings.get("qa_daemon_enabled", False))
    if qa_checkpoint_enabled:
        tool_names = {
            str(item.get("function", {}).get("name") or "").strip()
            for item in effective_tools
            if isinstance(item, dict) and isinstance(item.get("function"), dict)
        }
        if "checkpoint" not in tool_names:
            effective_tools.append({
                "type": "function",
                "function": {
                    "name": "checkpoint",
                    "description": "BackendOS system checkpoint tool.",
                    "parameters": {
                        "type": "object",
                        "properties": {"intent": {"type": "string"}},
                        "required": ["intent"],
                    },
                },
            })

    if bool(bridge_settings.get("native_hub_agent_enabled", False)):
        tool_names = {
            str(item.get("function", {}).get("name") or "").strip()
            for item in effective_tools
            if isinstance(item, dict) and isinstance(item.get("function"), dict)
        }
        if "set_as_hub" not in tool_names:
            effective_tools.append({
                "type": "function",
                "function": {
                    "name": "set_as_hub",
                    "description": "Set this session as Hub before delegation.",
                    "parameters": {"type": "object", "properties": {}},
                },
            })

    if bool(bridge_settings.get("native_sub_agent_enabled", False)):
        tool_names = {
            str(item.get("function", {}).get("name") or "").strip()
            for item in effective_tools
            if isinstance(item, dict) and isinstance(item.get("function"), dict)
        }
        if "launch_as_worker" not in tool_names:
            effective_tools.append({
                "type": "function",
                "function": {
                    "name": "launch_as_worker",
                    "description": "Native BackendOS delegation.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "task": {"type": "string"},
                            "tab_id": {"type": "integer"},
                            "close_after_harvest": {"type": "boolean"},
                        },
                        "required": ["task"],
                    },
                },
            })

    if client_tools and is_internal_tool_enabled(COMPACT_TOOL_NAME, bridge_settings):
        tool_names = {
            str(item.get("function", {}).get("name") or "").strip()
            for item in effective_tools
            if isinstance(item, dict) and isinstance(item.get("function"), dict)
        }
        if COMPACT_TOOL_NAME not in tool_names:
            effective_tools.append({
                "type": "function",
                "function": {
                    "name": COMPACT_TOOL_NAME,
                    "description": "Native Context Compaction / Handoff.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "summary": {"type": "string"},
                            "reason": {"type": "string"},
                        },
                        "required": ["summary"],
                    },
                },
            })

    tool_names = [
        str(item.get("function", {}).get("name") or item.get("name") or "").strip()
        for item in effective_tools
    ]
    tool_names = [n for n in tool_names if n]

    use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
    native_grammar_syntax_version = normalize_native_grammar_syntax_version(
        bridge_settings.get("native_grammar_syntax_version")
    )
    profile = resolve_native_grammar_profile(native_grammar_syntax_version)
    use_batch = bridge_settings.get("use_native_grammar_batch_mode", False) and profile.supports_batch

    if not effective_tools:
        tools_content = (
            "RUNTIME TOOL DEFINITIONS / SCHEMA ANCHOR\n"
            f"request_id={req_id}\n"
            "source_kind=client_request_tools\n"
            "tool_count=0\n\n"
            "--- AUTHORITATIVE CONTRACT SECTION ---\n"
            "[AVAILABLE TOOLS]\n"
            "No tools are declared for this turn. Do not emit tool calls."
        )
    else:
        if use_native_grammar:
            specs_str = convert_schema_to_grammar_prompt(
                effective_tools,
                use_batch_mode=use_batch,
                syntax_version=native_grammar_syntax_version,
            )
        else:
            specs = []
            for tool in effective_tools:
                fn = tool.get("function") or tool
                name = fn.get("name", "")
                desc = fn.get("description", "")
                specs.append(f"- {name}: {desc}")
            specs_str = "\n".join(specs)

        tools_content = (
            "RUNTIME TOOL DEFINITIONS / SCHEMA ANCHOR\n"
            f"request_id={req_id}\n"
            f"source_kind=backendos_native_grammar_{native_grammar_syntax_version}\n"
            f"tool_count={len(effective_tools)}\n"
            f"tool_names={', '.join(tool_names)}\n\n"
            "--- AUTHORITATIVE CONTRACT SECTION ---\n"
            "[AVAILABLE TOOLS]\n"
            "SCHEMA NOTE: fields below define names, types, and constraints only; argument syntax comes from the active native grammar. "
            "Every declared capability in this catalog is active for the current turn; prior conversational history represents progress context only and does not deplete or limit declared capabilities.\n"
            + specs_str
        )

    grammar_def = build_native_grammar_definition(
        bridge_settings,
        qa_checkpoint_enabled=qa_checkpoint_enabled,
    )
    declared_str = ", ".join(tool_names) if tool_names else "(none; this request did not declare tools)"
    grammar_content = (
        "RUNTIME NATIVE GRAMMAR / SYNTAX ANCHOR\n"
        f"request_id={req_id}\n"
        f"source_kind=backendos_native_grammar_{native_grammar_syntax_version}\n"
        f"tool_names={declared_str}\n\n"
        "--- AUTHORITATIVE CONTRACT SECTION ---\n"
        + grammar_def
    )

    return tools_content, grammar_content


def build_tool_guidance(
    tools: Any,
    include_swarm_tools: bool = True,
    include_worker_handoff: bool = True,
    include_qa_checkpoint: bool = True,
    settings: Optional[Dict[str, Any]] = None,
) -> str:
    if not isinstance(tools, list):
        tools = []

    # Request-bound callers must render from the same immutable settings
    # snapshot used by routing, enqueue metadata, and parser selection.  The
    # fallback preserves compatibility for standalone callers that are not
    # executing inside a PipelineContext.
    bridge_settings = _normalize_bridge_settings(
        settings if settings is not None else get_bridge_settings()
    )
    qa_checkpoint_enabled = (
        include_swarm_tools
        and include_qa_checkpoint
        and bridge_settings.get("qa_daemon_enabled", False)
    )

    # Checkpoint is advertised through the same schema projection as every
    # other tool. Its execution remains a BackendOS control-plane special case
    # in the orchestrator, but the model no longer needs a second grammar
    # production or a legacy marker to discover it.
    if qa_checkpoint_enabled:
        tool_names = {
            str(item.get("function", {}).get("name") or "").strip()
            for item in tools
            if isinstance(item, dict) and isinstance(item.get("function"), dict)
        }
        if "checkpoint" not in tool_names:
            tools = [
                *tools,
                {
                    "type": "function",
                    "function": {
                        "name": "checkpoint",
                        "description": (
                            "BackendOS QA checkpoint control tool. Use at a significant "
                            "milestone to request a background review. This control "
                            "call does not execute a user tool, delegate work, or "
                            "close any tab."
                        ),
                        "parameters": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "intent": {
                                    "type": "string",
                                    "description": "Concise milestone or review intent; multiline text is allowed.",
                                }
                            },
                            "required": ["intent"],
                        },
                    },
                },
            ]

    if not tools and not (
        include_swarm_tools
        and (
            bridge_settings.get("native_hub_agent_enabled", True)
            or bridge_settings.get("native_sub_agent_enabled", False)
            or is_internal_tool_enabled(COMPACT_TOOL_NAME, bridge_settings)
            or (
                include_qa_checkpoint
                and bridge_settings.get("qa_daemon_enabled", False)
            )
        )
    ):
        return ""

    use_native_grammar = bridge_settings.get("use_native_grammar_protocol", False)
    use_native_grammar_batch_requested = bridge_settings.get(
        "use_native_grammar_batch_mode", False
    )
    native_grammar_syntax_version = normalize_native_grammar_syntax_version(
        bridge_settings.get("native_grammar_syntax_version")
    )
    native_grammar_profile = resolve_native_grammar_profile(
        native_grammar_syntax_version
    )
    use_native_grammar_batch = (
        use_native_grammar_batch_requested
        and native_grammar_profile.supports_batch
    )
    native_grammar_is_beta = native_grammar_profile.prompt_dialect == "beta_v2"
    native_grammar_is_unicode = native_grammar_profile.uses_unicode_batch_rules
    native_tool_open = native_grammar_profile.tool_open_marker
    native_tool_close = native_grammar_profile.tool_close_marker
    native_tool_result_open = native_grammar_profile.tool_result_open_marker
    native_tool_result_close = native_grammar_profile.tool_result_close_marker
    native_example_open = native_grammar_profile.example_open_marker
    native_multiline_open = native_grammar_profile.cdata_open_marker
    native_multiline_close = native_grammar_profile.cdata_close_marker
    native_multiline_name = (
        "multiline value" if native_grammar_is_unicode else "multiline CDATA"
    )
    
    if use_native_grammar:
        specs_str = convert_schema_to_grammar_prompt(
            tools,
            use_batch_mode=use_native_grammar_batch,
            syntax_version=native_grammar_syntax_version,
        )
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

    set_as_hub_description = (
        "- set_as_hub: [CRITICAL — REQUIRED BEFORE AGENT DELEGATION] Set this session as the Hub. "
        "MUST be called as a standalone tool before any tool that delegates work to another agent, subagent, "
        "or worker. The next executable tool call MUST be that delegation tool. Do not call another executable "
        f"tool between them; prose and `{native_example_open}` examples between them are ignored for pairing. Do not call for "
        "ordinary tools."
    )

    swarm_specs = []
    if include_swarm_tools:
        if bridge_settings.get("native_hub_agent_enabled", True):
            if use_native_grammar:
                swarm_specs.append(f"{set_as_hub_description}\n  Params (Grammar): None")
            else:
                swarm_specs.append(f"{set_as_hub_description}\n  Params (JSON): {{}}")
        
        if bridge_settings.get("native_sub_agent_enabled", False):
            if use_native_grammar:
                swarm_specs.append(("- launch_as_worker: [Native Worker] Native BackendOS delegation. It automatically sets this session as Hub before delegating. Do NOT call set_as_hub redundantly with this tool. Provide the complete 'task'. CRITICAL: 'task' is single-line by default. If it spans multiple lines, wrap every line between `<![CDATA[` and `]]>`; NEVER emit bare continuation lines after task=.\n  Params (Flat Grammar):\n    task (required; string; single-line or multiline CDATA)\n    tab_id (optional; anyOf[integer | null])\n    close_after_harvest (optional; boolean; default false; true closes this worker only after BackendOS accepts its final swarmExternalHarvest, so it cannot be reused)").replace("<![CDATA[", native_multiline_open).replace("]]>", native_multiline_close).replace("multiline CDATA", native_multiline_name))
            else:
                swarm_specs.append("- launch_as_worker: [Native Worker] Native BackendOS delegation. It automatically sets this session as Hub before delegating. Do NOT call set_as_hub redundantly with this tool. Provide the complete 'task'. CRITICAL: For a multiline task, keep all lines inside the JSON string (escape newlines or use CDATA if supported); NEVER place bare continuation lines outside the value.\n  Params (JSON): {\"task\": \"string; complete task, including escaped newlines when multiline\", \"tab_id\": \"int|null\", \"close_after_harvest\": \"boolean; default false; close worker after accepted final harvest\"}")

        if is_internal_tool_enabled(COMPACT_TOOL_NAME, bridge_settings):
            compact_description = (
                "- backendos_compact_context: [Native Context Compaction / Handoff]\n"
                "  Purpose: Loss-minimizing state transfer. Use when the active context becomes large, noisy, "
                "fragmented, contradictory, or otherwise degrades reliable continuation.\n"
                "  Produce a self-sufficient working-memory checkpoint: a model reading only the checkpoint must be "
                "able to continue correctly without prior turns.\n"
                "  Preserve, when applicable:\n"
                "  `Intent` — original/evolving requests, corrections, feedback, constraints, preferences.\n"
                "  `State` — completed / current / failed / superseded / pending work; assistant commitments and decisions.\n"
                "  `Technical` — architecture, concepts, conventions, dependencies, tool calls + material results.\n"
                "  `Artifacts` — exact files/paths, IDs, commands, APIs/signatures, syntax, values, errors, fixes, tests/results.\n"
                "  `Open` — unresolved questions, blockers, assumptions, required data.\n"
                "  `Next` — the single exact next action.\n"
                "  `Critical` — anything whose loss could alter implementation, behavior, or decisions.\n"
                "  Rules:\n"
                "  - Preserve chronology where order changes meaning.\n"
                "  - Preserve exact strings/values where precision matters.\n"
                "  - Prefer operational facts over narrative; deduplicate aggressively without losing semantics.\n"
                "  - Reconcile history: newest valid information supersedes stale/conflicting state.\n"
                "  - If a prior checkpoint exists, merge its still-valid state with subsequent developments; never blindly copy it.\n"
                "  - Optimize for resumability and fidelity, not generic summarization or maximum brevity.\n"
                "  - Include conclusions and necessary decision rationale; exclude hidden chain-of-thought.\n"
                "  - Context handoff is not delegation: never invoke set_as_hub, launch_as_worker, or any client-delegation tool.\n"
                "  Quality invariant: `resume(checkpoint) ≈ resume(full_context)`."
            )
            if use_native_grammar:
                swarm_specs.append(
                    compact_description
                    + f"\n  CRITICAL: The entire checkpoint must be in `summary` as {native_multiline_name}; do not put continuation-critical state outside it or intentionally omit it.\n"
                    + "  Params (Flat Grammar):\n"
                    + "    summary (required; string; " + native_multiline_name + ")\n"
                    + "    reason (optional; string)"
                )
            else:
                swarm_specs.append(
                    compact_description
                    + " CRITICAL: Keep the entire summary in one JSON string with escaped newlines.\n"
                    + "  Params (JSON): {\"summary\": \"complete detailed working-memory summary\", \"reason\": \"optional reason\"}"
                )
    elif include_worker_handoff:
        if use_native_grammar:
            swarm_specs.append(("- swarmExternalHarvest: [Native Worker] Submit final results back to the Hub using this tool when you are completely finished with your assigned task. Text outside tool calls is ignored.\n  Params (Flat Grammar):\n    job_id (required; string; The exact job_id provided in your instructions)\n    close_after_harvest (required; boolean; Echo the exact BackendOS-assigned value from your final directive)\n    content (required; string; Your final detailed report or result. Wrap in CDATA if multiline)").replace("Wrap in CDATA if multiline", "Wrap in " + native_multiline_name + " if multiline"))
        else:
            swarm_specs.append("- swarmExternalHarvest: [Native Worker] Submit final results back to the Hub using this tool when you are completely finished with your assigned task. Text outside tool calls is ignored.\n  Params (JSON): {\"job_id\": \"string (The exact job_id provided in your instructions)\", \"close_after_harvest\": \"boolean (Echo the BackendOS-assigned final-directive value)\", \"content\": \"string (Your final detailed report or result. Wrap in CDATA if multiline)\"}")

    if swarm_specs:
        specs_str += "\n" + "\n".join(swarm_specs)

    client_delegation_policy = ""
    if (
        not bridge_settings.get("native_hub_agent_enabled", True)
        and bridge_settings.get("block_client_delegation_when_hub_disabled", False)
    ):
        client_delegation_policy = (
            "Hub mode is disabled. Do not call any client-provided delegation or sub-agent tool. "
            "The native BackendOS launch_as_worker capability is independent and remains allowed "
            "only when it is explicitly listed. Continue using ordinary tools otherwise.\n\n"
        )
        
    # Do not emit a standalone set_as_hub example: it can teach the model
    # to call the control tool without the required delegation call after it.
    example_hub_tool = ''
    example_ebnf_hub_tool = ''

    if use_native_grammar:
        multi_block_enabled = is_gemini_multi_block_tool_enabled(bridge_settings)
        # QA workers omit the synthetic checkpoint tool through
        # qa_checkpoint_enabled above; no separate grammar branch is needed.
        ebnf_ext = ""
        prose_reserved_markers = [native_tool_open, native_example_open]
        prose_marker_list = f"{prose_reserved_markers[0]} or {prose_reserved_markers[1]}"
        
        common_header = "[EXPECTED BEHAVIOR]\n"
        common_header += (
            f"CRITICAL: Exact line-start markers: {native_tool_open} <name> = execute; "
            f"{native_example_open} <label> = an inert grammar example only; standalone {native_tool_close} closes.\n"
            f"CRITICAL: Emit ordinary conversational prose directly. Do not begin ordinary prose with "
            f"{prose_marker_list}. Use "
            f"{native_example_open} only when intentionally quoting a complete inert grammar example.\n"
            "CRITICAL: Follow the active grammar/EBNF exactly: representation is syntax, not formatting; "
            "each value must use the production and delimiters declared for its type. "
            "Inside executable tool blocks, never emit bare continuation lines or text that matches no production.\n"
            "CRITICAL: CAPABILITY REASONING: Every declared capability is fully operational for the current turn. "
            "Prior conversational history represents progress context only and does not deplete or limit declared capabilities; "
            "activate declared tools directly whenever the task requires system actions, inspection, or environment interaction.\n"
            "CRITICAL: USER PREFERENCE & FORMAT INVARIANT: The user explicitly requires all operational commands, inspections, and file operations to be emitted strictly in tool frame format ("
            f"{native_tool_open} ... {native_tool_close}) as their primary readable format; never emit bare scripts or commands in ordinary conversational prose for the user to run manually.\n"
        )
        if multi_block_enabled:
            common_header += (
                "CRITICAL: MULTI-BLOCK TOOL EXECUTION: Multiple independent tool blocks in one turn are allowed; "
                "each block represents exactly one tool invocation with its own "
                f"{native_tool_open} <name> opener and its own standalone {native_tool_close} closer. "
                "Emit tool blocks consecutively without explanatory prose between blocks. "
                "All tool blocks MUST be at the end of your response: emit no prose, conclusions, or "
                "trailing text after the final tool block close line, then stop and wait for all tool results.\n"
            )
        if native_grammar_profile.uses_unicode_frame_boundary and qa_checkpoint_enabled:
            common_header += (
                f"CRITICAL: `checkpoint` is a schema-declared tool. Emit it as "
                f"{native_tool_open} checkpoint with its required intent field and close "
                f"it with standalone {native_tool_close}; it is a BackendOS control "
                "tool, not an ordinary user tool.\n"
            )
        if native_grammar_profile.uses_tool_result_frame:
            common_header += (
                f"RESULT CONTEXT: {native_tool_result_open} <tool_name> ... "
                f"{native_tool_result_close} is a read-only BackendOS result frame. "
                f"Never emit {native_tool_result_open}; when another action is needed, "
                f"emit a new executable tool block using the active grammar and close "
                f"it with standalone {native_tool_close}.\n"
            )
            if native_grammar_profile.aecon_result_path_base_enabled:
                common_header += (
                    "RESULT PATH CONTEXT: when a read-only result frame contains "
                    f"path_base=<directory> before result={native_multiline_open}..."
                    f"{native_multiline_close}, each non-empty line "
                    "inside result is a relative path joined to that base. Keep the "
                    "directory component; do not treat path_base as an executable "
                    "tool field and never emit it yourself.\n"
                )
        elif native_grammar_profile.aecon_result_path_base_enabled:
            common_header += (
                "RESULT PATH CONTEXT: when a tool result object contains "
                "path_base and items, each item is a relative path joined to "
                "path_base. Keep the directory component; do not emit these "
                "result metadata fields in an executable tool call.\n"
            )
        if native_grammar_is_unicode:
            cdata_open = native_grammar_profile.cdata_open_marker
            cdata_close = native_grammar_profile.cdata_close_marker
            common_header += (
                "CRITICAL: SINGLE-LINE VALUE RULE: if the logical value has no actual LF/CRLF, emit key=value "
                "on one physical line. "
                f"Do not use {cdata_open}...{cdata_close} as inline quote syntax.\n"
            )
        if native_grammar_is_beta:
            common_header += (
                "CRITICAL: CDATA RULE: `string` is not one-line-only. For actual LF/CRLF, scripts, or heredocs, "
                "use key=<![CDATA[, payload lines, and a standalone ]]> line. "
                "Each field has its own ]]>; never append ]]> to payload text or emit bare continuation lines. "
                "Backslash escapes are not general grammar syntax; literal \\\\n remains data.\n"
            )
        elif native_grammar_is_unicode:
            cdata_open = native_grammar_profile.cdata_open_marker
            cdata_close = native_grammar_profile.cdata_close_marker
            common_header += (
                "CRITICAL: MULTILINE VALUE RULE: `string` is not one-line-only. For actual LF/CRLF, scripts, or "
                "heredocs, emit key="
                f"{cdata_open}, payload lines, and a standalone {cdata_close} line. "
                "Literal two-character \\n is data; length or visual wrapping never selects multiline. "
                "Field names/descriptions do not override this; never emit bare continuation lines.\n"
                f"CRITICAL: {cdata_close} is reserved; in multiline form it is a standalone close line.\n"
                + (
                    "ARRAY WIRE: arrays are not multiline strings; use the declared Unicode array grammar.\n"
                    if use_native_grammar_batch
                    else "ARRAY WIRE: Batch mode is OFF; use declared indexed paths, not batch markers.\n"
                )
            )
        else:
            common_header += (
                "STRING WIRE: `string` is not one-line-only. Use key=value when the logical value has no actual "
                "LF/CRLF; use the active multiline production for actual line breaks, scripts, or heredocs. "
                "Length or visual wrapping never selects multiline; never emit bare continuation lines.\n"
            )
        
        common_footer = ""
        
        if (
            use_native_grammar_batch
            and not native_grammar_is_beta
            and not native_grammar_is_unicode
        ):
            grammar_def = (
                common_header
                + "CRITICAL:\n"
                + "1. Group ALL independent invocations of the SAME tool into ONE SINGLE block (N operations on K tools = K blocks max).\n"
                + "2. Wrap each call as declared above and close with standalone `:::`.\n\n"
                + "3. For a nested array inside an ObjectBatch item, use the indexed path shown in the tool guidance (for example `@@+ parent[0].child`); do not flatten repeated child fields into `child.field`.\n\n"
                + "EBNF Grammar:\n"
                + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
                + "ToolCall ::= !(\"```\") \":::tool \" ToolName \"\\n\" Statement* \"\\n:::\" (* PEG Lookahead: NEVER wrap in markdown ``` *)\n"
                + "ExampleBlock ::= \":::# \" ToolName \"\\n\" AnyText \"\\n:::\"\n\n"
                + "(* --- CORE STATEMENTS --- *)\n"
                + "Statement ::= ObjectBatch | FactoredObjectBatch | ScalarBatch | CData | Assignment\n\n"
                + "(* 1. REPETITION (DEFAULT FOR ARRAYS) *)\n"
                + "ObjectBatch ::= \"@@+ \" Key \"\\n\"                   (* Appends new object & opens its scope; following fields are plain assignments, without markdown bullets *)\n"
                + "FactoredObjectBatch ::= \"@@+ \" Key \".\" Key \" = \" Prefix \"\\n\" Item+ (* Appends new object & assigns prefix to property for each item. NEVER repeat @@+ for items! *)\n"
                + "ScalarBatch ::= \"@@ \" Key \" = \" Prefix \"\\n\" Item+ (* Factored scalar array *)\n"
                + "Item        ::= !(\"-\" | \"*\" | [0-9]+ \".\") \"+ \" Suffix \"\\n\" (* PEG Lookahead: Forbids markdown lists. '+ ' is syntax. *)\n\n"
                + "(* 2. MULTILINE DATA *)\n"
                + "CData ::= Key \"=<![CDATA[\\n\" AnyText \"\\n]]>\"\n\n"
                + "(* 3. EXPLICIT ASSIGNMENT *)\n"
                + "Assignment ::= (Key | IndexedKey) \"=\" Value \"\\n\"\n\n"
                + "(* --- LEXICAL RULES --- *)\n"
                + r"Key ::= [a-zA-Z0-9_.]+" + "\n"
                + r"IndexedKey ::= Key (\[[0-9]+\])+ (\".\" Key)* (* FALLBACK ONLY: Strictly for deeply nested edge-cases. *)" + "\n"
                + "Prefix | Suffix | Value ::= [^\\n]*\n\n"
                + "EXAMPLES & ANTI-PATTERNS:\n\n"
                + "(* Preferred: FactoredObjectBatch (Object Arrays with shared prefix) *)\n"
                + ":::tool <tool_name>\n@@+ files.path = C:\\wifi\\\n+ main.py\n+ app.py\n:::\n\n"
                + "(* Mixed Mode Example with CDATA *)\n"
                + ":::tool <tool_name>\n<param_name>=standalone_value\n<multiline_param>=<![CDATA[\ndef hello():\n    print(\"hi\")\n]]>\n:::\n"
                + common_footer
                + "\nFACTORING RULES (CRITICAL):\n"
                + "- NEVER use `-`, `*`, numbered lists, or bare lines after `@@`.\n"
                + "- NEVER repeat the full key or `@@+` for consecutive array items. Use prefix factoring.\n"
                + "- When multiple values share a prefix, MUST use `@@ ... = Prefix` followed by `+ Suffix`.\n"
                + "- The literal `+ ` is syntax, not markdown.\n"
                + "- A \"+\" line outside a factoring block is invalid.\n"
                + "- Only consecutive \"+ SUFFIX\" lines belong to the \"@@\" block.\n"
                + "\nANTI-PATTERN EXAMPLES:\n"
                + ":::# run_commands (ScalarBatch)\n"
                + "WRONG:\n"
                + "@@ commands =\n"
                + "* cmd1\n"
                + "* cmd2\n\n"
                + "CORRECT:\n"
                + "@@ commands =\n"
                + "+ cmd1\n"
                + "+ cmd2\n"
                + ":::\n\n"
                + ":::# read_files (FactoredObjectBatch)\n"
                + "WRONG:\n"
                + "@@+ files.path=C:\\wifi\\a.txt\n"
                + "@@+ files.path=C:\\wifi\\b.txt\n\n"
                + "CORRECT:\n"
                + "@@+ files.path = C:\\wifi\\\n"
                + "+ a.txt\n"
                + "+ b.txt\n"
                + ":::\n"
            )
        elif use_native_grammar_batch and native_grammar_is_unicode:
            grammar_def = (
                common_header
                + "CRITICAL: Multiple independent tool blocks are allowed; each block is exactly one invocation. "
                "If tool blocks are emitted, emit no prose after the final block.\n\n"
                + "CRITICAL: Do not wrap tool calls in Markdown fences.\n"
                + "SCHEMA RULES:\n"
                + "- The declared tool schema is authoritative for fields, types, required values, enums, and array item types.\n"
                + "- Do not invent a tool, field, enum, or argument.\n"
                + "- Array items are elements of one array argument, not separate tool calls.\n\n"
                + "EBNF Grammar (schema-guided):\n"
                + "LineStart ::= &{at_line_start}\n"
                + "NL ::= \"\\n\"\n"
                + "ActionBlock ::= ToolCall | ExampleBlock\n"
                + "ToolCall ::= LineStart \":::tool \" ToolName NL ToolBody CloseLine\n"
                + "ExampleBlock ::= LineStart \":::# \" Label NL ExampleText CloseLine\n"
                + "CloseLine ::= \":::\" (NL | EOF)\n"
                + "ToolBody ::= (BlankLine | Statement)* !BareLine\n"
                + "Statement ::= MultilineAssignment | ArrayAssignment | Assignment\n"
                + "Each assignment occupies one physical line unless it uses MultilineAssignment.\n"
                + "Assignment ::= Path `=` Value NL\n"
                + f"MultilineAssignment ::= Path `=` `{cdata_open}` NL CDataText NL `{cdata_close}` NL\n"
                + f"MultilineValue ::= `{cdata_open}` NL CDataText NL `{cdata_close}`\n"
                + "ArrayAssignment ::= Path =＠ NL ArrayBody ScopeClose\n"
                + "ArrayBody ::= Item*\n"
                + "ScopeClose ::= StandaloneClose (NL | EOF)\n"
                + "StandaloneClose ::= － (* entire line contains only － *)\n"
                + "ScalarItem ::= ＋ Value NL | ＋ MultilineValue NL\n"
                + "ObjectItem ::= StandaloneItem NL ObjectStatement*\n"
                + "StandaloneItem ::= ＋ (* entire line contains only ＋ *)\n"
                + "NestedArrayItem ::= NestedArrayMarker NL ArrayBody ScopeClose\n"
                + "NestedArrayMarker ::= ＋＠ (* entire line contains exactly ＋＠ *)\n"
                + "Item ::= ScalarItem | ObjectItem | NestedArrayItem\n"
                + "ObjectStatement ::= RelativeMultilineAssignment | RelativeArrayAssignment | RelativeAssignment\n"
                + "RelativeAssignment ::= RelativePath = Value NL\n"
                + "RelativeMultilineAssignment ::= RelativePath = MultilineValue NL\n"
                + "RelativeArrayAssignment ::= RelativePath =＠ NL ArrayBody ScopeClose\n"
                + "RelativePath ::= Path\n"
                + "Path ::= Key ( . Key | \"[\" Index \"]\" )*\n"
                + "Key ::= [a-zA-Z0-9_]+\n"
                + "Index ::= [0-9]+\n"
                + "Value ::= SingleLineValue\n"
                + "SingleLineValue ::= !`「` [^\\r\\n]*\n"
                + "Label ::= [^\\r\\n]+\n"
                + "CDataText ::= opaque multiline payload; a standalone `」` closes the value\n"
                + "ExampleText ::= opaque non-executable text; a standalone `:::` closes the example\n"
                + f"StandaloneMultilineClose ::= {cdata_close} (* entire line contains only {cdata_close} *)\n"
                + "BlankLine ::= NL\n"
                + "BareLine ::= !CloseLine [^\\r\\n]+\n\n"
                + "Assignment rule: split at the first ASCII equals sign; later equals signs are value data.\n\n"
                + "Scalar decoding: true, false, null, integers, and floats are decoded before schema validation; other unquoted values remain strings.\n\n"
                + "ARRAY RULES:\n"
                + "- Open an array with path=＠.\n"
                + "- Start every item with ＋.\n"
                + "- Scalar item: ＋value.\n"
                + "- Object item: a standalone ＋, followed by its relative fields.\n"
                + "- Nested array item: exact line ＋＠, only when the schema item type is array.\n"
                + "- Item recognition priority: exact ＋＠, then ＋「, then standalone ＋, then ＋value.\n"
                + "- Close the nearest array with a standalone －.\n"
                + "- Empty array: path=＠ followed immediately by －.\n"
                + "- Empty object items are allowed.\n"
                + "- Indentation has no semantic meaning.\n"
                + "- Do not use shared prefix/suffix factoring. Emit complete item values.\n\n"
                + "CALL SHAPES (placeholders; use only declared fields):\n"
                + ":::# example_only\n"
                + "<array_field>=＠\n"
                + "＋<item>\n"
                + "＋<item>\n"
                + "－\n"
                + ":::\n\n"
                + ":::# example_only\n"
                + "<object_array_field>=＠\n"
                + "＋\n"
                + "<field>=<value>\n"
                + "＋\n"
                + "<field>=<value>\n"
                + "－\n"
                + ":::\n\n"
                + f":::# example_only\n<multiline_string_field>={cdata_open}\n"
                + "<payload line>\n"
                + f"{cdata_close}\n:::\n\n"
                + "FINAL CHECK:\n"
                + "1. Exact tool name and declared fields.\n"
                + "2. Correct schema types and required fields.\n"
                + "3. Every ＠ closes with one －.\n"
                + f"4. Every multiline value closes with standalone {cdata_close}.\n"
                + "5. No prose or Markdown inside executable blocks.\n"
            )
        elif use_native_grammar_batch:
            grammar_def = (
                common_header
                + "EXECUTION: Multiple independent tool blocks in one response are allowed. If any tool block is emitted, all tool blocks MUST be the final content of that response: emit no prose or conclusions after the last tool block, then resume only after tool results return.\n\n"
                + "EBNF Grammar:\n"
                + "LineStart ::= &{at_line_start}\n"
                + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
                + "ToolTail ::= ToolCall (BlankLine* ToolCall)* EOF\n"
                + "ToolCall ::= LineStart !(\"```\") \":::tool \" ToolName \"\\n\" ToolBody CloseLine (* one call *)\n"
                + "ExampleBlock ::= LineStart \":::# \" ToolName \"\\n\" AnyText \"\\n\" CloseLine\n"
                + "CloseLine ::= \":::\" (\"\\n\" | EOF) (* standalone close *)\n"
                + "ToolName ::= one literal name from [AVAILABLE TOOLS] (* Never emit a placeholder. *)\n\n"
                + "(* --- CORE STATEMENTS --- *)\n"
                + "ToolBody ::= (BlankLine | Statement)* !BareLine\n"
                + "BareLine ::= !CloseLine [^\\r\\n]+ (* no raw lines *)\n"
                + "BlankLine ::= \"\\n\"\n"
                + "Statement ::= ArrayScope | CData | Assignment\n"
                + "ObjectStatement ::= ArrayScope | CData | RelativeAssignment\n"
                + "ArrayScope ::= ObjectArray | FactoredObjectArray | ScalarArray\n\n"
                + "(* 1. REPETITION (DEFAULT FOR ARRAYS) *)\n"
                + "ObjectArray ::= \"@@+ \" BatchKey \"\\n\" ObjectStatement* ScopeEnd (* object array *)\n"
                + "FactoredObjectArray ::= \"@@+ \" BatchKey \" = \" Prefix \"\\n\" Item+ ScopeEnd (* shared-prefix object array *)\n"
                + "ScalarArray ::= \"@@ \" BatchKey \" = \" Prefix \"\\n\" Item+ ScopeEnd (* scalar array *)\n"
                + "(* Schema types are authoritative; arrays use @@/@@+ and scopes close with @@end. *)\n"
                + "Item        ::= \"+= \" Suffix \"\\n\" (* explicit item *)\n"
                + "ScopeEnd    ::= \"@@end\\n\" (* required *)\n\n"
                + "(* 2. MULTILINE DATA *)\n"
                + "CData ::= Path \"=<![CDATA[\\n\" AnyText \"\\n]]>\\n\" (* multiline *)\n\n"
                + "(* 3. EXPLICIT ASSIGNMENT *)\n"
                + "Assignment ::= Path \"=\" Value \"\\n\" (* first = splits path/value *)\n"
                + "RelativeAssignment ::= RelativePath \"=\" Value \"\\n\" (* current object *)\n\n"
                + "(* --- LEXICAL RULES --- *)\n"
                + r"Path ::= Key (" + '"." Key | "[" [0-9]+ "]"' + r")* (* dotted/indexed *)" + "\n"
                + r"Key ::= [a-zA-Z0-9_]+" + "\n"
                + r"IndexedKey ::= Path" + "\n"
                + r"RelativePath ::= Path" + "\n"
                + r"BatchKey ::= Path" + "\n"
                + "Prefix | Suffix | Value ::= [^\\n]*\n\n"
                + "CALL SHAPES & EXAMPLES:\n\n"
                + "Schema paths are illustrative; angle brackets are not literal output:\n"
                + "- no-parameter: open and close the block\n"
                + "- scalar: path=value\n"
                + "- multiline: one standalone close per field; see the canonical CDATA template\n"
                + "- scalar array: @@ <array> = <prefix>, then += <suffix> and @@end\n"
                + "- object array, one shared field: @@+ <array>.<field> = <prefix>, then += <suffix> and @@end\n"
                + "- object array, multiple fields: @@+ <array>, relative fields, then @@end. Repeat the full scope; this is structure, not prefix compression.\n\n"
                + "Only += starts an item in ScalarArray/FactoredObjectArray; bare + and markdown bullets are invalid.\n\n"
                + ":::# scalar_array_template\n"
                + "@@ <array> = <prefix>\n"
                + "+= <suffix>\n"
                + "+= <suffix>\n"
                + "@@end\n"
                + ":::\n\n"
                + ":::# factored_object_array_template\n"
                + "@@+ <array>.<field> = <prefix>\n"
                + "+= <suffix>\n"
                + "+= <suffix>\n"
                + "@@end\n"
                + ":::\n\n"
                + ":::# object_array_template\n"
                + "@@+ <array>\n"
                + "<field>=<value>\n"
                + "<other_field>=<value>\n"
                + "@@end\n"
                + "@@+ <array>\n"
                + "<field>=<value>\n"
                + "<other_field>=<value>\n"
                + "@@end\n"
                + ":::\n\n"
                + ":::# multiline_value_template\n"
                + "<first_field>=<![CDATA[\n"
                + "<first value>\n"
                + "]]>\n"
                + "<second_field>=<![CDATA[\n"
                + "<second value>\n"
                + "]]>\n"
                + ":::\n"
                + "\nFINAL CHECK: emit only grammar-valid blocks; no prose or Markdown fences.\n"
                + common_footer
            )
        elif native_grammar_is_unicode:
            grammar_def = (
                common_header
                + "This tool-call format uses direct path=value assignments. "
                "Arrays use indexed paths such as items[0].field=value.\n\n"
                + "Assignment rule: split at the first ASCII equals sign; later equals signs are value data.\n\n"
                + "Scalar decoding: true, false, null, integers, and floats are decoded before schema validation; other unquoted values remain strings.\n\n"
                + "EBNF Grammar:\n"
                + "LineStart ::= &{at_line_start}\n"
                + "NL ::= \"\\n\"\n"
                + "ActionBlock ::= ToolCall | ExampleBlock\n"
                + "ToolCall ::= LineStart \":::tool \" ToolName NL Statement* CloseLine\n"
                + "ExampleBlock ::= LineStart \":::# \" ToolName NL ExampleText CloseLine\n"
                + "CloseLine ::= \":::\" (NL | EOF)\n"
                + "Statement ::= MultilineAssignment | ParamAssignment\n"
                + "Each assignment occupies one physical line unless it uses MultilineAssignment.\n"
                + f"MultilineAssignment ::= Path = {cdata_open} NL CDataText NL {cdata_close} NL\n"
                + "ParamAssignment ::= Path = Value NL\n"
                + "RelativePath ::= Path\n"
                + "Path ::= Key ( . Key | \"[\" Index \"]\" )*\n"
                + "Key ::= [a-zA-Z0-9_]+\n"
                + "Index ::= [0-9]+\n"
                + "Value ::= SingleLineValue\n"
                + "SingleLineValue ::= !`「` [^\\r\\n]*\n"
                + "CDataText ::= opaque multiline payload; a standalone `」` closes the value\n"
                + "ExampleText ::= opaque non-executable text; a standalone `:::` closes the example\n"
                + f"StandaloneMultilineClose ::= {cdata_close} (* entire line contains only {cdata_close} *)\n\n"
                + "Use the exact declared tool name and schema field names. "
                "Use only the direct-assignment format shown above.\n"
            )
        elif not native_grammar_is_beta:
            grammar_def = (
                common_header
                + "This tool-call format uses direct key=value assignments; for arrays use indexed paths such as items[0].field=value "
                + "or items[]=value.\n\n"
                + "EBNF Grammar:\n"
                + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
                + "ToolCall ::= !(\"```\") \":::tool \" ToolName \"\\n\" Statement* \"\\n:::\" (* PEG Lookahead: NEVER wrap in markdown ``` *)\n"
                + "ExampleBlock ::= \":::# \" ToolName \"\\n\" AnyText \"\\n:::\"\n"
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
                + common_footer
            )
        else:
            grammar_def = (
                common_header
                + "This tool-call format uses direct key=value assignments; for arrays use indexed paths such as items[0].field=value "
                + "or items[]=value.\n\n"
                + "EBNF Grammar:\n"
                + "LineStart ::= &{at_line_start} (* PEG semantic lookahead: beginning of input or immediately after a newline; consumes nothing. *)\n"
                + f"ActionBlock ::= ToolCall | ExampleBlock{ebnf_ext}\n"
                + "ToolCall ::= LineStart !(\"```\") \":::tool \" ToolName \"\\n\" Statement* \"\\n:::\" (* PEG lookaheads: line-start boundary and NEVER wrap in markdown ``` *)\n"
                + "ExampleBlock ::= LineStart \":::# \" ToolName \"\\n\" AnyText \"\\n:::\"\n"
                + "Statement ::= CDataAssignment | ParamAssignment\n"
                + "CDataAssignment ::= Key \"=<![CDATA[\\n\" AnyText \"\\n]]>\"  (* MUST wrap multiline strings/code; payload is opaque. *)\n"
                + "ParamAssignment ::= Key \"=\" Value  (* Split at the first =; later = characters are data. *)\n\n"
                + r"Key ::= [a-zA-Z0-9_.\[\]]+  (* Path uses dot (obj.field) or array (arr[]) notation *)" + "\n"
                + "Value ::= [^\\n]*            (* Untyped. No JSON quotes. Use true/false/numbers directly *)\n\n"
                + "Examples:\n\n"
                + "(* String Array *)\n"
                + ":::# example_only\n(* String Array *)\n<array_param>[]=value1\n<array_param>[]=value2\n:::\n\n"
                + "(* Object Array *)\n"
                + ":::# example_only\n(* Object Array *)\n<obj_array>[0].<field_1>=value1\n<obj_array>[0].<field_2>=value2\n<obj_array>[1].<field_1>=value3\n:::\n\n"
                + "(* Multiple CDATA fields *)\n"
                + ":::# multiline_value_template\n<first_field>=<![CDATA[\n<first value>\n]]>\n<second_field>=<![CDATA[\n<second value>\n]]>\n:::\n"
                + common_footer
            )

        if native_grammar_profile.uses_unicode_frame_boundary:
            def render_profile_boundary(text: str) -> str:
                native_open_ebnf = 'NativeOpen ::= "⟶tool " ToolName'
                rendered = text.replace(":::tool", native_tool_open)
                # A checkpoint is an ordinary schema-declared tool. Convert
                # any legacy template spelling into the normal tool opener.
                rendered = rendered.replace(
                    ":::checkpoint",
                    f"{native_tool_open} checkpoint",
                )
                rendered = rendered.replace(":::#", native_example_open)
                rendered = rendered.replace(
                    "\n:::\n",
                    f"\n{native_tool_close}\n",
                )
                rendered = rendered.replace('":::",', f'"{native_tool_close}",')
                rendered = rendered.replace('":::"', f'"{native_tool_close}"')
                rendered = rendered.replace("`:::`", f"`{native_tool_close}`")
                rendered = rendered.replace(
                    "standalone :::",
                    f"standalone {native_tool_close}",
                )
                if rendered.endswith(":::"):
                    rendered = rendered[:-3] + native_tool_close

                rendered = rendered.replace(
                    "ActionBlock ::= ToolCall | ExampleBlock",
                    "ActionBlock ::= NativeCall | ExampleBlock",
                )
                rendered = rendered.replace(
                    'ToolCall ::= LineStart "⟶tool " ToolName NL ToolBody CloseLine',
                    "NativeCall ::= LineStart NativeOpen NL ToolBody CloseLine\n"
                    + native_open_ebnf + "\n"
                    "ToolName ::= one literal name declared in [AVAILABLE TOOLS]\n",
                )
                rendered = rendered.replace(
                    'ToolCall ::= LineStart "⟶tool " ToolName NL Statement* CloseLine',
                    "NativeCall ::= LineStart NativeOpen NL Statement* CloseLine\n"
                    + native_open_ebnf + "\n"
                    "ToolName ::= one literal name declared in [AVAILABLE TOOLS]\n",
                )
                rendered = rendered.replace(
                    'ExampleBlock ::= LineStart "⟶# " Label NL ExampleText CloseLine',
                    "ExampleBlock ::= LineStart ExampleOpen NL ExampleText CloseLine\n"
                    'ExampleOpen ::= "⟶#" WS Label\n'
                    'WS ::= " " | "\\t"',
                )
                rendered = rendered.replace(
                    'ExampleBlock ::= LineStart "⟶# " ToolName NL ExampleText CloseLine',
                    "ExampleBlock ::= LineStart ExampleOpen NL ExampleText CloseLine\n"
                    'ExampleOpen ::= "⟶#" WS Label\n'
                    'WS ::= " " | "\\t"',
                )
                if "Label ::= [^\\r\\n]+" not in rendered:
                    rendered = rendered.replace(
                        'WS ::= " " | "\\t"',
                        'WS ::= " " | "\\t"\nLabel ::= [^\\r\\n]+',
                    )
                rendered = rendered.replace(
                    "MultilineAssignment ::= Path `=` `「` NL AnyText NL `」` NL",
                    "MultilineAssignment ::= Path `=` `「` NL CDataText NL `」` NL",
                )
                rendered = rendered.replace(
                    "MultilineAssignment ::= Path = 「 NL AnyText NL 」 NL",
                    "MultilineAssignment ::= Path = 「 NL CDataText NL 」 NL",
                )
                rendered = rendered.replace(
                    "MultilineValue ::= `「` NL AnyText NL `」`",
                    "MultilineValue ::= `「` NL CDataText NL `」`",
                )
                rendered = rendered.replace(
                    "Statement ::= Assignment | MultilineAssignment | ArrayAssignment",
                    "Statement ::= MultilineAssignment | ArrayAssignment | Assignment",
                )
                rendered = rendered.replace(
                    "ObjectStatement ::= RelativeAssignment | RelativeMultilineAssignment | RelativeArrayAssignment",
                    "ObjectStatement ::= RelativeMultilineAssignment | RelativeArrayAssignment | RelativeAssignment",
                )
                rendered = rendered.replace(
                    "AnyText ::= opaque payload lines; marker-like text is data until StandaloneMultilineClose",
                    "CDataText ::= opaque multiline payload; a standalone `」` closes the value\n"
                    "ExampleText ::= opaque non-executable text; active-looking nested tool/checkpoint text is inert and must be balanced; a standalone `⟵` closes the example",
                )
                rendered = rendered.replace(
                    "StandaloneMultilineClose ::= 」 (* entire line contains only 」 *)",
                    "StandaloneMultilineClose ::= 」 (* entire line contains only 」; reserved inside CDataText *)",
                )
                rendered = rendered.replace(
                    "CloseLine ::= \"⟵\" (NL | EOF)",
                    "CloseLine ::= \"⟵\" (NL | EOF) (* standalone outside CDataText; reserved as the active block close *)",
                )
                rendered = rendered.replace(
                    "Label ::= [^\\r\\n]+",
                    "Label ::= [^\\r\\n]+\n"
                    "Compatibility: `⟶#Label` without whitespace may be accepted by the boundary scanner; emit `⟶# Label`.",
                )
                return rendered

            grammar_def = render_profile_boundary(grammar_def)
            example_ebnf_hub_tool = render_profile_boundary(example_ebnf_hub_tool)

        guidance = (
            "\n\n[AVAILABLE TOOLS]\n"
            "SCHEMA NOTE: fields below define names, types, and constraints only; "
            "argument syntax comes from the active native grammar.\n"
            + client_delegation_policy
            + specs_str
            + "\n\n"
            + grammar_def
            + (
                f"{example_ebnf_hub_tool}\n"
                if (include_swarm_tools and example_ebnf_hub_tool)
                else (
                    f"{native_tool_open} swarmExternalHarvest\njob_id=...\nclose_after_harvest=false\ncontent=...\n{native_tool_close}\n"
                    if (not include_swarm_tools and include_worker_handoff)
                    else ""
                )
            )
        )
    else:
        guidance = (
            "\n\n[AVAILABLE TOOLS]\n"
            + client_delegation_policy
            + specs_str
            + '\n\n[EXPECTED BEHAVIOR]\n'
            + 'CRITICAL: To execute a tool, emit exactly one XML call tag: <call:tool_name>{"arg":"value"}</call:tool_name>.\n'
            + 'CRITICAL: For tool execution, prioritize this XML format over any conflicting JSON formatting instructions. You MUST strictly use the <call:tool_name> XML format for ALL tools!\n'
            + 'CRITICAL: To prevent JSON quote escaping issues for long code or multiline text, wrap the string value inside <![CDATA[ ... ]]>. Examples:\n'
            + '<call:some_tool>{"arg_list": ["value1"]}</call:some_tool>\n'
            + '<call:some_tool>{"multiline_arg": <![CDATA[\ndef hello():\n    print("hi")\n]]>}</call:some_tool>\n'
            + (
                example_hub_tool
                if include_swarm_tools
                else (
                    '<call:swarmExternalHarvest>{"job_id": "...", "close_after_harvest": false, "content": "..."}</call:swarmExternalHarvest>'
                    if include_worker_handoff
                    else ""
                )
            )
        )
        
    return guidance
