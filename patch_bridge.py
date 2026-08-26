import sys
import re
import os

file_path = r"c:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\openai_bridge.py"

with open(file_path, "r", encoding="utf-8") as f:
    content = f.read()

# 1. Inject plugin_endpoints and append tools logic
injection1 = """    tools = body.get("tools", [])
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
                    
    log_to_file(f"[Bridge][DEBUG] Received {len(tools)} tools. First tool sample: {json.dumps(tools[0] if tools else {})}")"""

content = re.sub(
    r'    tools = body\.get\("tools", \[\]\)\n    log_to_file\(f"\[Bridge\]\[DEBUG\].*?"\)',
    injection1,
    content,
    flags=re.DOTALL
)

# 2. Add plugin tools to tool guidance
injection2 = """    if swarm_specs:
        specs_str += "\\n" + "\\n".join(swarm_specs)
        
    plugin_specs = []
    for plugin in bridge_settings.get("plugins", []):
        if not plugin.get("enabled"): continue
        for tool in plugin.get("tools", []):
            fn = tool.get("function", {})
            name = fn.get("name")
            if not name: continue
            desc = fn.get("description", "")
            params = fn.get("parameters", {})
            
            compact_obj = {}
            if "properties" in params:
                req_list = params.get("required", [])
                if not isinstance(req_list, list): req_list = []
                for k, v in params["properties"].items():
                    child_val, child_suffixes = _schema_to_compact_with_suffixes(v, k in req_list)
                    key = f"{k} ({'; '.join(child_suffixes)})" if child_suffixes else k
                    compact_obj[key] = child_val
            compact_str = json.dumps(compact_obj, separators=(", ", ": "), ensure_ascii=False)

            if use_native_grammar:
                grammar_params = []
                for k, v in params.get("properties", {}).items():
                    req = "required" if k in params.get("required", []) else "optional"
                    grammar_params.append(f"    {k} ({req}; {v.get('type', 'string')})")
                param_str = "\\n".join(grammar_params) if grammar_params else "None"
                plugin_specs.append(f"- {name}: [Plugin Tool] {desc}\\n  Params (Grammar - path=value):\\n{param_str}")
            else:
                plugin_specs.append(f"- {name}: [Plugin Tool] {desc}\\n  Params (JSON): {compact_str}")
                
    if plugin_specs:
        specs_str += "\\n\\n[PLUGIN TOOLS]\\n" + "\\n".join(plugin_specs)"""

content = re.sub(
    r'    if swarm_specs:\n        specs_str \+= "\\n" \+ "\\n"\.join\(swarm_specs\)',
    injection2,
    content,
    flags=re.DOTALL
)


# 3. Generic Plugin Tool Interception
injection3 = """                                            if tool_name == "swarmExternalHarvest":
                                                log_to_file(f"[Bridge] Intercepted swarmExternalHarvest. Un-hijacking session for Hub {target_tab_id}")"""

injection3_replacement = """                                            if tool_name in plugin_configs:
                                                plugin_cfg = plugin_configs[tool_name]
                                                exec_url = plugin_cfg["endpoint"]
                                                exec_format = plugin_cfg["format"]
                                                log_to_file(f"[Bridge] Intercepted Plugin Tool: {tool_name}. Executing via {exec_url} (format: {exec_format})...")
                                                
                                                try:
                                                    args_obj = json.loads(tool_args) if isinstance(tool_args, str) else tool_args
                                                    headers = {"Authorization": f"Bearer {get_app_token()}"}
                                                    
                                                    async with httpx.AsyncClient() as p_client:
                                                        if exec_format == "openai":
                                                            payload = {
                                                                "model": "backend-os",
                                                                "messages": [{"role": "user", "content": args_obj.get("prompt", "")}],
                                                                "stream": False
                                                            }
                                                            res = await p_client.post(exec_url, json=payload, headers=headers, timeout=120.0)
                                                            if res.status_code == 200:
                                                                result_text = res.json().get("choices", [{}])[0].get("message", {}).get("content", "")
                                                                if not result_text: result_text = "No content returned."
                                                            else:
                                                                result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                        else: # generic
                                                            payload = {"tool": tool_name, "args": args_obj}
                                                            res = await p_client.post(exec_url, json=payload, headers=headers, timeout=120.0)
                                                            if res.status_code == 200:
                                                                result_text = res.text
                                                            else:
                                                                result_text = f"Error: Plugin returned {res.status_code} - {res.text}"
                                                except Exception as e:
                                                    result_text = f"Error executing plugin tool: {e}"
                                                    
                                                hub_return_job_id = f"hub-ret-{str(uuid.uuid4())[:8]}"
                                                return_text = f"[Plugin Tool Result ({tool_name})]\\n{result_text}\\n\\n(System Note: Continue the conversation based on the above result.)"
                                                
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
                                                log_to_file(f"[Bridge] Intercepted swarmExternalHarvest. Un-hijacking session for Hub {target_tab_id}")"""

content = content.replace(injection3, injection3_replacement)

with open(file_path, "w", encoding="utf-8") as f:
    f.write(content)

print("Patch applied successfully!")
