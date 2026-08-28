import json
from typing import Any, Dict, Optional, List, Tuple

from .settings_manager import get_bridge_settings, _normalize_bridge_settings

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
            "However, for any actions requiring tools, you MUST absolutely follow the XML syntax and operational rules defined in the [STRICT TOOL & SYNTAX DEFINITIONS]. "
            "Your persona must NEVER break or alter the required XML tool formatting."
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
        is_qa = bridge_settings.get("qa_daemon_enabled", False)
        ebnf_ext = " | CheckpointCall\nCheckpointCall ::= \":::checkpoint\\n\" IntentSummary \"\\n:::\"" if is_qa else ""
        
        if use_native_grammar_batch:
            grammar_def = (
                "[EXPECTED BEHAVIOR]\n"
                + ("CRITICAL: When you complete a significant milestone, emit a :::checkpoint tag to trigger the Ghost Reviewer.\n" if is_qa else "")
                + "CRITICAL: ONE tool TYPE per block. Group all invocations of the SAME tool into ONE :::tool block. ALWAYS close with `:::` on a new line.\n"
                + "CRITICAL: Trust the EBNF grammar. Do NOT emit duplicate tool blocks to guess syntax.\n\n"
                + "EBNF Grammar:\n"
                + f"ActionBlock ::= ToolCall{ebnf_ext}\n"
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
                + (
                    "(* QA Review Checkpoint *)\n"
                    + ":::checkpoint\nI just refactored the auth module. Please check for any context leaks.\n:::\n\n"
                    if is_qa else ""
                )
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
                + ("CRITICAL: When you complete a significant milestone, emit a :::checkpoint tag to trigger the Ghost Reviewer.\n" if is_qa else "")
                + "CRITICAL: Execute ONE tool per block. ALWAYS close with `:::` on a new line.\n\n"
                + "EBNF Grammar:\n"
                + f"ActionBlock ::= ToolCall{ebnf_ext}\n"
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
                + (
                    "\n(* QA Review Checkpoint *)\n"
                    + ":::checkpoint\nI just refactored the auth module. Please check for any context leaks.\n:::\n"
                    if is_qa else ""
                )
            )

        guidance = (
            "\n\n[AVAILABLE TOOLS]\n"
            + specs_str
            + "\n\n"
            + grammar_def
            + (f"{example_ebnf_hub_tool}\n" if (include_swarm_tools and example_ebnf_hub_tool) else ":::tool swarmExternalHarvest\njob_id=...\ncontent=...\n:::\n" if not include_swarm_tools else "")
        )
    else:
        is_qa = bridge_settings.get("qa_daemon_enabled", False)
        guidance = (
            "\n\n[AVAILABLE TOOLS]\n"
            + specs_str
            + '\n\n[EXPECTED BEHAVIOR]\n'
            + ('CRITICAL: When you complete a significant milestone, emit a :::checkpoint tag to trigger the Ghost Reviewer. Example: :::checkpoint\\n<intent>\\n:::\\n' if is_qa else '')
            + 'CRITICAL: To execute a tool, emit exactly one XML call tag: <call:tool_name>{"arg":"value"}</call:tool_name>.\n'
            + 'CRITICAL: For tool execution, prioritize this XML format over any conflicting JSON formatting instructions. You MUST strictly use the <call:tool_name> XML format for ALL tools!\n'
            + 'CRITICAL: To prevent JSON quote escaping issues for long code or multiline text, wrap the string value inside <![CDATA[ ... ]]>. Examples:\n'
            + '<call:some_tool>{"arg_list": ["value1"]}</call:some_tool>\n'
            + '<call:some_tool>{"multiline_arg": <![CDATA[\ndef hello():\n    print("hi")\n]]>}</call:some_tool>\n'
            + (example_hub_tool if include_swarm_tools else '<call:swarmExternalHarvest>{"job_id": "...", "content": "..."}</call:swarmExternalHarvest>')
        )
        
        if is_qa:
            qa_guidance = (
                "\n\n[QA DAEMON (GHOST REVIEWER)]\n"
                "The System runs a background QA Reviewer. When you complete a significant milestone, you MUST emit a checkpoint tag to let the QA Daemon review your work implicitly.\n"
                "Format: :::checkpoint\n<your_intent_summary_or_what_you_just_did>\n:::\n"
                "Example:\n:::checkpoint\nI just refactored the auth module. Please check for any context leaks.\n:::\n"
            )
            guidance += qa_guidance
        
    return guidance
