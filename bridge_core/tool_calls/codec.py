"""Pure provider-output → canonical tool-call parsing helpers.

The live stream orchestrator owns lifecycle and ordering. This module owns the
representation-level parsing that can be reused by streaming, non-streaming,
and future structured provider-event paths without coupling those callers to
``openai_bridge`` or provider browser implementations.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Iterable

from bridge_core.parsers import parse_grammar_to_json


def normalize_native_tool_name_for_schema(tool_name: str) -> str:
    """Undo bounded Markdown escapes around native tool-name punctuation."""

    return re.sub(r"\\([_.-])", r"\1", str(tool_name or "")).strip()


def native_tool_field_names(tools: Iterable[Any] | None) -> dict[str, set[str]]:
    """Build declared schema field names used by malformed-block recovery."""

    result: dict[str, set[str]] = {}

    def walk(properties: Any, prefix: str, fields: set[str]) -> None:
        if not isinstance(properties, dict):
            return
        for raw_name, schema in properties.items():
            name = str(raw_name).strip()
            if not name or not isinstance(schema, dict):
                continue
            path = f"{prefix}.{name}" if prefix else name
            fields.add(name)
            fields.add(path)
            if schema.get("type") == "object":
                walk(schema.get("properties"), path, fields)
            elif schema.get("type") == "array":
                items = schema.get("items")
                if isinstance(items, dict) and items.get("type") == "object":
                    walk(items.get("properties"), f"{path}[0]", fields)

    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        fields: set[str] = set()
        parameters = function.get("parameters")
        if isinstance(parameters, dict):
            walk(parameters.get("properties"), "", fields)
        result[name] = fields
    return result


def extract_optional_openai_tool_calls(
    text: str,
    valid_tool_names: Iterable[str] | None = None,
):
    """Extract an already OpenAI-shaped JSON tool envelope.

    Native grammar remains the primary text protocol. This helper is only for
    provider output that is already a JSON envelope containing ``tool_calls``.
    Unknown tool names are rejected against the current request contract.
    """

    try:
        payload = json.loads(str(text or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None

    valid_names = {str(name) for name in (valid_tool_names or ()) if name}
    if not valid_names:
        return None

    candidates = [payload]
    if isinstance(payload, dict):
        message = payload.get("message")
        if isinstance(message, dict):
            candidates.append(message)
        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            first_choice = choices[0]
            if isinstance(first_choice, dict) and isinstance(first_choice.get("message"), dict):
                candidates.append(first_choice["message"])

    for candidate in candidates:
        if not isinstance(candidate, dict) or not isinstance(candidate.get("tool_calls"), list):
            continue

        calls = []
        for index, raw_call in enumerate(candidate["tool_calls"]):
            if not isinstance(raw_call, dict):
                continue
            function = raw_call.get("function")
            if not isinstance(function, dict):
                continue
            tool_name = str(function.get("name") or "").strip()
            if not tool_name or tool_name not in valid_names:
                continue

            arguments = function.get("arguments", "{}")
            if isinstance(arguments, (dict, list)):
                arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
            elif arguments is None:
                arguments = "{}"
            else:
                arguments = str(arguments)

            calls.append(
                {
                    "index": index,
                    "id": str(raw_call.get("id") or f"call_{uuid.uuid4().hex[:8]}"),
                    "type": "function",
                    "function": {"name": tool_name, "arguments": arguments},
                }
            )

        if not calls:
            continue

        content = candidate.get("content")
        if content is None:
            content = ""
        elif not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        return str(content), calls

    return None


def parse_tool_block_payload(
    body: str,
    syntax_version: Any = None,
    allow_batch: bool = True,
) -> str:
    """Decode an executable native tool block body into canonical JSON text."""

    raw = (body or "").strip()
    if raw.startswith("{") and raw.endswith("}"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return json.dumps(parsed, ensure_ascii=False)
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return parse_grammar_to_json(
        raw,
        syntax_version=syntax_version,
        allow_batch=allow_batch,
    )
