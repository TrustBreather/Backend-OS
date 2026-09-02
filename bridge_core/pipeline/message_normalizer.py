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
                    
            if len(tool_contents_msg) == 1:
                content = str(tool_contents_msg[0].get("content", ""))
                try:
                    parsed = json.loads(content)
                    ctx.last_raw = json.dumps(parsed, indent=2, ensure_ascii=False)
                except Exception:
                    ctx.last_raw = content
            else:
                merged_results = {}
                for msg in tool_contents_msg:
                    content = str(msg.get("content", ""))
                    tool_name = msg.get("name", msg.get("tool_call_id", "unknown_tool"))
                    
                    content_lower = content.lower()
                    is_error = (
                        "422" in content or 
                        "unprocessable entity" in content_lower or 
                        "validation error" in content_lower or 
                        "field required" in content_lower or 
                        "missing" in content_lower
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
                                
                    try:
                        parsed = json.loads(content)
                    except Exception:
                        parsed = content
                        
                    if tool_name not in merged_results:
                        merged_results[tool_name] = []
                        
                    if isinstance(parsed, list):
                        merged_results[tool_name].extend(parsed)
                    else:
                        merged_results[tool_name].append(parsed)
                    
                if ctx.bridge_settings.get("use_output_compression", False):
                    from bridge_core.aecon import apply_aecon_compression
                    compress_result = ctx.bridge_settings.get("aecon_compress_result", True)
                    compress_error = ctx.bridge_settings.get("aecon_compress_error", True)
                    compressed_results = apply_aecon_compression(
                        merged_results, 
                        compress_result=compress_result, 
                        compress_error=compress_error
                    )
                    ctx.last_raw = json.dumps(compressed_results, indent=2, ensure_ascii=False)
                else:
                    ctx.last_raw = json.dumps(merged_results, indent=2, ensure_ascii=False)
        else:
            last_msg = messages[-1] if messages else {}
            ctx.last_raw = last_msg.get("content", "")
            
        return ctx
