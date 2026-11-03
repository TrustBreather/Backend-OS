"""Resolve client tool-result names against the request's declared tools."""

from __future__ import annotations

from typing import Any

from bridge_core.native_protocol import iter_native_tool_blocks


UNKNOWN_TOOL_NAME = "unknown_tool"


def _tool_definition_name(tool: Any) -> str:
    if not isinstance(tool, dict):
        return ""
    function = tool.get("function")
    if isinstance(function, dict):
        return str(function.get("name") or "").strip()
    return str(tool.get("name") or "").strip()


def _declared_tool_names(tools: list[dict[str, Any]]) -> set[str]:
    return {
        name
        for name in (_tool_definition_name(tool) for tool in tools)
        if name
    }


def _structured_call_name_map(
    messages: list[dict[str, Any]],
    declared_names: set[str],
) -> tuple[dict[str, str], set[str]]:
    call_names: dict[str, str] = {}
    structured_call_ids: set[str] = set()
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue

        for raw_call in message.get("tool_calls") or []:
            if not isinstance(raw_call, dict):
                continue
            function = raw_call.get("function")
            if not isinstance(function, dict):
                continue
            call_id = str(raw_call.get("id") or "").strip()
            tool_name = str(function.get("name") or "").strip()
            if not call_id or not tool_name:
                continue
            structured_call_ids.add(call_id)
            if declared_names and tool_name not in declared_names:
                continue
            call_names[call_id] = tool_name

        legacy_call = message.get("function_call")
        if isinstance(legacy_call, dict):
            call_id = str(
                legacy_call.get("id") or message.get("tool_call_id") or ""
            ).strip()
            tool_name = str(legacy_call.get("name") or "").strip()
            if call_id:
                structured_call_ids.add(call_id)
                if tool_name and (
                    not declared_names or tool_name in declared_names
                ):
                    call_names[call_id] = tool_name
    return call_names, structured_call_ids


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and item.get("text") is not None
        )
    return str(content or "")


def _native_names_before_tool_results(
    messages: list[dict[str, Any]],
    tool_start: int,
    declared_names: set[str],
    profile: Any,
) -> list[str]:
    """Recover names from a preceding native assistant frame by position."""

    for message in reversed(messages[:tool_start]):
        if not isinstance(message, dict):
            continue
        if message.get("role") != "assistant":
            if message.get("role") in {"system", "developer"}:
                continue
            return []
        content = _message_text(message.get("content", ""))
        if not content:
            return []
        blocks = list(
            iter_native_tool_blocks(
                content,
                valid_tool_names=declared_names or None,
                profile=profile,
            )
        )
        return [
            block.tool_name
            for block in blocks
            if not declared_names or block.tool_name in declared_names
        ]
    return []


def resolve_tool_names_for_results(
    messages: list[dict[str, Any]],
    tool_messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    profile: Any = None,
) -> list[str]:
    """Resolve one declared tool name for each contiguous tool result.

    The result message name is optional in the OpenAI tool-message contract.
    Prefer call-id linkage, then a schema-valid explicit name, then an exact
    positional match to a preceding native frame.
    """

    declared_names = _declared_tool_names(tools)
    call_names, structured_call_ids = _structured_call_name_map(
        messages, declared_names
    )
    tool_start = max(0, len(messages) - len(tool_messages))
    native_names = _native_names_before_tool_results(
        messages,
        tool_start,
        declared_names,
        profile,
    )
    positional_names = (
        native_names if len(native_names) == len(tool_messages) else []
    )
    only_declared_name = (
        next(iter(declared_names)) if len(declared_names) == 1 else ""
    )

    resolved: list[str] = []
    for index, message in enumerate(tool_messages):
        call_id = str(message.get("tool_call_id") or "").strip()
        explicit_name = str(message.get("name") or "").strip()
        candidate = call_names.get(call_id, "")
        if not candidate and (
            not declared_names or explicit_name in declared_names
        ):
            candidate = explicit_name
        if not candidate and positional_names:
            candidate = positional_names[index]
        if (
            not candidate
            and only_declared_name
            and call_id not in structured_call_ids
        ):
            candidate = only_declared_name
        resolved.append(candidate or UNKNOWN_TOOL_NAME)
    return resolved
