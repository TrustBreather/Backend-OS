import json
from bridge_core.pipeline.context import PipelineContext
from bridge_core.prompt_formatter import build_tool_guidance
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.native_tool_result_frames import format_tool_result_frames
from bridge_core.tool_calls.resolution import resolve_tool_names_for_results
from bridge_core.utils import add_line_numbers_to_content


def _message_content_to_text(content) -> str:
    """Project OpenAI text message content without interpreting other roles."""

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


class MessageNormalizer:
    @staticmethod
    def format_chat_history(ctx: PipelineContext) -> PipelineContext:
        messages = ctx.messages
        ctx.last_raw_is_tool_result = bool(
            messages and messages[-1].get("role") == "tool"
        )
        ctx.last_raw_is_native_tool_result_frame = False
        ctx.tool_result_artifact_entries = []
        # This is a turn-level signal, not part of the tool-result payload.
        # Reset it on every normalization so a later user turn cannot inherit
        # the reminder from an earlier tool-result turn.
        ctx.tool_result_grammar_reminder_enabled = False
        instruction_sections = []
        for message in messages:
            role = str(message.get("role") or "").strip().lower()
            if role not in {"system", "developer"}:
                continue
            content = _message_content_to_text(message.get("content", "")).strip()
            if content:
                instruction_sections.append(content)
        ctx.system_msg = "\n\n".join(instruction_sections)
                
        if messages and messages[-1].get("role") == "tool":
            ctx.tool_result_grammar_reminder_enabled = (
                ctx.bridge_settings.get("tool_result_grammar_reminder_enabled") is True
            )
            tool_contents_msg = []
            for msg in reversed(messages):
                if msg.get("role") == "tool":
                    tool_contents_msg.insert(0, msg)
                else:
                    break
                    
            native_profile = resolve_native_grammar_profile(
                ctx.bridge_settings.get("native_grammar_syntax_version")
            )
            use_native_result_frame = native_profile.uses_tool_result_frame and (
                native_profile.id == "unicode_frame_v1"
                or ctx.bridge_settings.get("use_native_grammar_protocol") is True
            )
            resolved_tool_names = resolve_tool_names_for_results(
                messages,
                tool_contents_msg,
                ctx.tools,
                profile=native_profile,
            )
            merged_results = {}
            native_result_records = []
            for index, msg in enumerate(tool_contents_msg):
                content = str(msg.get("content", ""))
                tool_name = resolved_tool_names[index]
                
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
                        hint_schema = build_tool_guidance(
                            [target_tool],
                            settings=ctx.bridge_settings,
                        )
                        if hint_schema:
                            hint_schema = hint_schema.replace("\n\n[AVAILABLE TOOLS]\n\n", "").replace("\n\n[END OF TOOLS]", "").strip()
                            content = f"{content}\n\n[SYSTEM HINT: Execution failed. Remember the EBNF Signature for `{tool_name}`:]\n{hint_schema}"
                            msg["content"] = content
                            
                            # The hint changed the serialized content, so the
                            # original parsed value is no longer authoritative.
                            parsed_content_valid = False

                ctx.tool_result_artifact_entries.append(
                    {
                        "index": index,
                        "tool_call_id": str(
                            msg.get("tool_call_id") or msg.get("id") or ""
                        ),
                        "tool_name": str(tool_name or ""),
                        "content": content,
                    }
                )

                if parsed_content_valid:
                    parsed = parsed_content
                else:
                    try:
                        parsed = json.loads(content)
                    except Exception:
                        parsed = content

                if isinstance(parsed, list):
                    normalized_items = parsed
                elif (
                    isinstance(parsed, dict)
                    and "items" in parsed
                    and isinstance(parsed["items"], list)
                ):
                    normalized_items = parsed["items"]
                else:
                    normalized_items = [parsed]

                if use_native_result_frame:
                    frame_payload = normalized_items
                    frame_path_base = None
                    frame_common_prefix = None
                    frame_aliases = None
                    if ctx.bridge_settings.get("use_output_compression", False):
                        from bridge_core.aecon import (
                            apply_aecon_compression,
                            prepare_unicode_frame_payload,
                        )

                        syntax_version = ctx.bridge_settings.get(
                            "native_grammar_syntax_version"
                        )
                        compress_result = ctx.bridge_settings.get(
                            "aecon_compress_result", True
                        )
                        if native_profile.id in {"standard", "beta"} and all(
                            isinstance(item, str) for item in normalized_items
                        ):
                            frame_payload, frame_path_base = prepare_unicode_frame_payload(
                                tool_name,
                                normalized_items,
                                compress_result=compress_result,
                                syntax_version=syntax_version,
                            )
                        elif native_profile.id in {"standard", "beta"}:
                            compressed_frame = apply_aecon_compression(
                                {tool_name: normalized_items},
                                compress_result=compress_result,
                                compress_error=ctx.bridge_settings.get(
                                    "aecon_compress_error", True
                                ),
                                syntax_version=syntax_version,
                            )
                            compressed_value = compressed_frame.get(
                                tool_name, frame_payload
                            )
                            if isinstance(compressed_value, dict):
                                frame_path_base = compressed_value.get("path_base")
                                frame_common_prefix = compressed_value.get(
                                    "@@common_prefix"
                                )
                                frame_aliases = compressed_value.get("@@aliases")
                                if isinstance(compressed_value.get("items"), list):
                                    frame_payload = compressed_value["items"]
                                else:
                                    frame_payload = compressed_value
                            else:
                                frame_payload = compressed_value
                        elif native_profile.aecon_result_path_base_enabled:
                            frame_payload, frame_path_base = prepare_unicode_frame_payload(
                                tool_name,
                                normalized_items,
                                compress_result=compress_result,
                                syntax_version=syntax_version,
                            )
                        else:
                            compressed_frame = apply_aecon_compression(
                                {tool_name: normalized_items},
                                compress_result=compress_result,
                                compress_error=ctx.bridge_settings.get(
                                    "aecon_compress_error", True
                                ),
                                syntax_version=syntax_version,
                            )
                            frame_payload = compressed_frame.get(tool_name, frame_payload)

                    native_result_records.append(
                        {
                            "tool_name": tool_name,
                            "tool_call_id": msg.get("tool_call_id"),
                            "status": msg.get("status")
                            or ("error" if is_error else "success"),
                            "exit_code": msg.get("exit_code"),
                            "path_base": frame_path_base,
                            "compression_common_prefix": frame_common_prefix,
                            "compression_aliases": frame_aliases,
                            "payload": frame_payload,
                        }
                    )
                    
                if tool_name not in merged_results:
                    merged_results[tool_name] = []
                    
                if isinstance(parsed, list):
                    merged_results[tool_name].extend(parsed)
                elif isinstance(parsed, dict) and "items" in parsed and isinstance(parsed["items"], list):
                    merged_results[tool_name].extend(parsed["items"])
                else:
                    merged_results[tool_name].append(parsed)
                    
            if use_native_result_frame:
                ctx.last_raw = format_tool_result_frames(
                    native_result_records,
                    open_marker=native_profile.tool_result_open_marker,
                    close_marker=native_profile.tool_result_close_marker,
                    cdata_open_marker=native_profile.cdata_open_marker,
                    cdata_close_marker=native_profile.cdata_close_marker,
                )
                if ctx.bridge_settings.get("inject_line_numbers") is True:
                    ctx.last_raw = add_line_numbers_to_content(ctx.last_raw)
                ctx.last_raw_is_native_tool_result_frame = True
            elif ctx.bridge_settings.get("use_output_compression", False):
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
                if ctx.bridge_settings.get("inject_line_numbers") is True:
                    ctx.last_raw = add_line_numbers_to_content(ctx.last_raw)
            else:
                ctx.last_raw = json.dumps(
                    merged_results,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                if ctx.bridge_settings.get("inject_line_numbers") is True:
                    ctx.last_raw = add_line_numbers_to_content(ctx.last_raw)
        else:
            last_msg = messages[-1] if messages else {}
            ctx.last_raw = last_msg.get("content", "")
            
        return ctx
