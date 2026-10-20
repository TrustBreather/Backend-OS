import json
from typing import Any, Dict, Optional, List, Tuple

from .settings_manager import (
    get_bridge_settings,
    normalize_native_grammar_syntax_version,
    _normalize_bridge_settings,
)
from .native_grammar_profiles import resolve_native_grammar_profile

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
            "However, for any actions requiring tools, you MUST absolutely follow the exact tool syntax and operational rules defined in the [STRICT TOOL & SYNTAX DEFINITIONS]. "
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
                            path_descs.append(f"    {path}[] ({req_str}; {item_t}{constraint_str}{desc_str})")
                        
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

def build_tool_guidance(
    tools: Any,
    include_swarm_tools: bool = True,
    include_worker_handoff: bool = True,
    include_qa_checkpoint: bool = True,
) -> str:
    if not isinstance(tools, list):
        tools = []

    bridge_settings = get_bridge_settings()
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
            or bridge_settings.get("native_context_compaction_enabled", True)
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
    native_checkpoint_open = native_grammar_profile.checkpoint_open_marker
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

        if bridge_settings.get("native_context_compaction_enabled", True):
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
        # QA workers omit the synthetic checkpoint tool through
        # qa_checkpoint_enabled above; no separate grammar branch is needed.
        ebnf_ext = ""
        
        common_header = "[EXPECTED BEHAVIOR]\n"
        common_header += (
            f"CRITICAL: Exact line-start markers: {native_tool_open} <name> = execute; "
            f"{native_example_open} <label> = plaintext only, no tool call; standalone {native_tool_close} closes.\n"
            "CRITICAL: Follow the active grammar/EBNF exactly: representation is syntax, not formatting; "
            "each value must use the production and delimiters declared for its type. "
            "Inside executable tool blocks, never emit bare continuation lines or text that matches no production.\n"
        )
        if native_grammar_profile.uses_unicode_frame_boundary and qa_checkpoint_enabled:
            common_header += (
                f"CRITICAL: A checkpoint starts with {native_checkpoint_open} and closes "
                f"with a standalone {native_tool_close}; it is a control block, not an "
                "ordinary client tool call.\n"
            )
        if native_grammar_profile.uses_tool_result_frame:
            common_header += (
                f"RESULT CONTEXT: {native_tool_result_open} <tool_name> ... "
                f"{native_tool_close} is a read-only BackendOS result frame. "
                f"Never emit {native_tool_result_open}; when another action is needed, "
                f"emit a new executable {native_tool_open} <tool_name> block and close "
                f"it with standalone {native_tool_close}.\n"
            )
        if native_grammar_is_unicode:
            cdata_open = native_grammar_profile.cdata_open_marker
            cdata_close = native_grammar_profile.cdata_close_marker
            common_header += (
                "CRITICAL: SINGLE-LINE VALUE RULE: if a value fits on one physical line, emit key=value. "
                f"Do not use {cdata_open}...{cdata_close} as inline quote syntax. A value starting with "
                f"{cdata_open} is multiline only: emit key={cdata_open}, put payload lines after it, and "
                f"close with a standalone {cdata_close} line.\n"
            )
        if native_grammar_is_beta:
            common_header += f"CRITICAL: CDATA RULE: for every multiline field emit key=<![CDATA[, value lines, then a standalone ]]> line before the next key= or {native_tool_close}. Each field has its own ]]>; never append ]]> to payload text or emit bare continuation lines. Backslash escapes are not general grammar syntax; literal \\\\n remains data.\n"
        elif native_grammar_is_unicode:
            cdata_open = native_grammar_profile.cdata_open_marker
            cdata_close = native_grammar_profile.cdata_close_marker
            unicode_array_shape_guidance = (
                "3. MULTI-ITEM ARRAY: when the schema value is an array or the intent contains "
                "multiple separate values, use the array production (path=＠, one ＋ item per value, "
                "one standalone － close). This is array structure, not a multiline string; never use "
                "bare lines as array items.\n"
                if use_native_grammar_batch
                else (
                    "3. MULTI-ITEM ARRAY: Batch mode is OFF, so represent multiple values with the "
                    "declared indexed path assignments (for example items[0]=first and items[1]=second). "
                    "Do not use batch markers or bare lines.\n"
                )
            )
            common_header += (
                "CRITICAL: MULTILINE VALUE RULE: for every multiline field emit "
                f"key={cdata_open}, value lines, then a standalone {cdata_close} line "
                f"before the next key= or {native_tool_close}. Each field has its own close marker; "
                f"never append {cdata_close} to payload text or emit bare continuation lines. "
                "Backslash escapes are not general grammar syntax; literal \\\\n remains data.\n"
                f"CRITICAL: {cdata_close} is reserved syntax: in a single-line value it is data, "
                f"while in a multiline value it must be a standalone close line. "
                f"There is no inline quote or escape form for {cdata_close}.\n"
                "VALUE-SHAPE DECISION — classify the logical value before emitting its field:\n"
                "1. ONELINE SCALAR: the value contains no actual newline (LF/CRLF). Emit exactly "
                "key=value on one physical line. A two-character literal \\n is still one-line data.\n"
                "2. MULTILINE SCALAR: the value contains an actual newline, source/code, a heredoc, "
                "or a long text body whose line breaks must be preserved. Emit key="
                f"{cdata_open}, then every payload line, then a standalone {cdata_close}. "
                "The first payload line must never appear before the opener. bare continuation lines "
                "are invalid; no payload line may appear bare between assignments.\n"
                + unicode_array_shape_guidance
                + "A field name such as command, script, content, or summary does not force ONELINE: "
                "choose by the actual value shape. A shell command containing a script or newline is "
                "MULTILINE and must be framed before its first code line.\n"
                "Before closing the tool block, check every non-empty body line: it is either an "
                "assignment, an allowed array marker, a multiline payload inside an open field, or the "
                f"standalone {native_tool_close} close line.\n"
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
                + "CALL SHAPES:\n"
                + ":::# example_tool\n"
                + "items=＠\n"
                + "＋alpha\n"
                + "＋beta\n"
                + "－\n"
                + ":::\n\n"
                + ":::# example_tool\n"
                + "users=＠\n"
                + "＋\n"
                + "name=Alice\n"
                + "age=30\n"
                + "＋\n"
                + "name=Bob\n"
                + "age=25\n"
                + "－\n"
                + ":::\n\n"
                + f":::# example_tool\nfield={cdata_open}\n<multiline value>\n{cdata_close}\n:::\n\n"
                + f"{native_example_open} mode_selection_examples\n"
                + "one_line=value on one physical line\n"
                + f"multiline={cdata_open}\n"
                + "line one\n"
                + "line two\n"
                + f"{cdata_close}\n"
                + (
                    "items=＠\n＋first item\n＋second item\n－\n"
                    if use_native_grammar_batch
                    else ""
                )
                + f"{native_tool_close}\n\n"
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
                + "first=<![CDATA[\n"
                + "first value\n"
                + "]]>\n"
                + "second=<![CDATA[\n"
                + "second value\n"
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
                + ":::# example_tool\n(* String Array *)\n<array_param>[]=value1\n<array_param>[]=value2\n:::\n\n"
                + "(* Object Array *)\n"
                + ":::# example_tool\n(* Object Array *)\n<obj_array>[0].field1=value1\n<obj_array>[0].field2=value2\n<obj_array>[1].field1=value3\n:::\n\n"
                + "(* Multiple CDATA fields *)\n"
                + ":::# multiline_value_template\nfirst=<![CDATA[\nfirst value\n]]>\nsecond=<![CDATA[\nsecond value\n]]>\n:::\n"
                + common_footer
            )

        if native_grammar_profile.uses_unicode_frame_boundary:
            def render_profile_boundary(text: str) -> str:
                native_open_ebnf = 'NativeOpen ::= "⟶tool " ToolName'
                if qa_checkpoint_enabled:
                    native_open_ebnf += ' | "⟶checkpoint"'
                rendered = text.replace(":::tool", native_tool_open)
                rendered = rendered.replace(":::checkpoint", native_checkpoint_open)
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

                # The frame profile gives checkpoint its own opener while it
                # remains the schema-declared control tool. Keep the emitted
                # EBNF faithful to that runtime boundary instead of leaving
                # checkpoint implicit in the legacy ToolCall production.
                rendered = rendered.replace(
                    "ActionBlock ::= ToolCall | ExampleBlock",
                    "ActionBlock ::= NativeCall | ExampleBlock",
                )
                rendered = rendered.replace(
                    'ToolCall ::= LineStart "⟶tool " ToolName NL ToolBody CloseLine',
                    "NativeCall ::= LineStart NativeOpen NL ToolBody CloseLine\n"
                    + native_open_ebnf + "\n"
                    "ToolName ::= one literal name declared in [AVAILABLE TOOLS]\n"
                    + (
                        "The ⟶checkpoint alternative is the declared checkpoint control tool; its required field is intent."
                        if qa_checkpoint_enabled
                        else ""
                    ),
                )
                rendered = rendered.replace(
                    'ToolCall ::= LineStart "⟶tool " ToolName NL Statement* CloseLine',
                    "NativeCall ::= LineStart NativeOpen NL Statement* CloseLine\n"
                    + native_open_ebnf + "\n"
                    "ToolName ::= one literal name declared in [AVAILABLE TOOLS]\n"
                    + (
                        "The ⟶checkpoint alternative is the declared checkpoint control tool; its required field is intent."
                        if qa_checkpoint_enabled
                        else ""
                    ),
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
