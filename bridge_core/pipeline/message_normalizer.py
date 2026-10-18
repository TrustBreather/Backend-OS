import json
from bridge_core.pipeline.context import PipelineContext
from bridge_core.prompt_formatter import build_tool_guidance

class MessageNormalizer:
    @staticmethod
    def format_chat_history(ctx: PipelineContext) -> PipelineContext:
        messages = ctx.messages
        for m in messages:
            if m.get("role") == "system":
                ctx.system_msg = m.get("content", "")
                
        if messages and messages[-1].get("role") == "tool":
            tool_contents_msg = []
            for msg in reversed(messages):
                if msg.get("role") == "tool":
                    tool_contents_msg.insert(0, msg)
                else:
                    break
                    
            merged_results = {}
            for msg in tool_contents_msg:
                content = str(msg.get("content", ""))
                tool_name = msg.get("name", msg.get("tool_call_id", "unknown_tool"))
                
                is_error = False
                parsed_content = None
                parsed_content_valid = False
                
                # 1. Safely check if it's an explicit JSON error payload
                try:
                    parsed_content = json.loads(content)
                    parsed_content_valid = True
                    if isinstance(parsed_content, dict) and "error" in parsed_content:
                        err_str = str(parsed_content["error"]).lower()
                        if "422" in err_str or "validation" in err_str or "unprocessable" in err_str or "field required" in err_str:
                            is_error = True
                except Exception:
                    pass
                    
                # 2. Fallback heuristic for raw string errors (truncate to avoid memory spike)
                if not is_error:
                    content_lower = content[:2000].lower()
                    is_error = (
                        "validation error" in content_lower or 
                        "unprocessable entity" in content_lower or 
                        "field required" in content_lower
                    )
                
                if is_error:
                    target_tool = None
                    for t in ctx.tools:
                        t_func = t.get("function", {}) if isinstance(t, dict) else {}
                        if t_func.get("name") == tool_name:
                            target_tool = t
                            break
                    if target_tool:
                        hint_schema = build_tool_guidance([target_tool])
                        if hint_schema:
                            hint_schema = hint_schema.replace("\n\n[AVAILABLE TOOLS]\n\n", "").replace("\n\n[END OF TOOLS]", "").strip()
                            content = f"{content}\n\n[SYSTEM HINT: Execution failed. Remember the EBNF Signature for `{tool_name}`:]\n{hint_schema}"
                            msg["content"] = content
                            
                            # The hint changed the serialized content, so the
                            # original parsed value is no longer authoritative.
                            parsed_content_valid = False

                if parsed_content_valid:
                    parsed = parsed_content
                else:
                    try:
                        parsed = json.loads(content)
                    except Exception:
                        parsed = content
                    
                if tool_name not in merged_results:
                    merged_results[tool_name] = []
                    
                if isinstance(parsed, list):
                    merged_results[tool_name].extend(parsed)
                elif isinstance(parsed, dict) and "items" in parsed and isinstance(parsed["items"], list):
                    merged_results[tool_name].extend(parsed["items"])
                else:
                    merged_results[tool_name].append(parsed)
                    
            if ctx.bridge_settings.get("use_output_compression", False):
                from bridge_core.aecon import apply_aecon_compression
                compress_result = ctx.bridge_settings.get("aecon_compress_result", True)
                compress_error = ctx.bridge_settings.get("aecon_compress_error", True)
                compressed_results = apply_aecon_compression(
                    merged_results, 
                    compress_result=compress_result, 
                    compress_error=compress_error,
                    syntax_version=ctx.bridge_settings.get("native_grammar_syntax_version"),
                )
                ctx.last_raw = json.dumps(
                    compressed_results,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            else:
                ctx.last_raw = json.dumps(
                    merged_results,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
        else:
            last_msg = messages[-1] if messages else {}
            ctx.last_raw = last_msg.get("content", "")
            
        return ctx
