"""Optional DeepSeek foreign tool-format recovery.

This module is provider-specific but dialect-agnostic at its public boundary.
It recognizes a small set of observed DeepSeek wrappers, classifies result/
control records separately from executable candidates, validates one candidate
against the declared tool schema, and returns data for the existing common
native-grammar feedback path.  It never executes a tool.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Iterable

from bridge_core.pipeline.draft_recovery import ExtractedDraft
from bridge_core.tool_schema import validate_tool_arguments


_DSML_PREFIX = "｜｜DSML｜｜"
_DSML_ENVELOPES = (
    (f"<{_DSML_PREFIX} calls>", f"</{_DSML_PREFIX} calls>", "deepseek_dsml"),
    (f"<{_DSML_PREFIX}tool_calls>", f"</{_DSML_PREFIX}/tool_calls>", "deepseek_dsml"),
)
_DSML_INVOKE_CLOSE = re.compile(rf"</{re.escape(_DSML_PREFIX)}\s*invoke>")
_DSML_PARAMETER_CLOSE = re.compile(rf"</{re.escape(_DSML_PREFIX)}\s*parameter>")
_DSML_OPEN_TAG = re.compile(
    rf"<{re.escape(_DSML_PREFIX)}\s*(?P<tag>invoke|parameter)(?P<attrs>[^>]*)>",
    re.DOTALL,
)
_DSML_ATTRIBUTE = re.compile(
    r"(?P<key>[A-Za-z_][A-Za-z0-9_-]*)\s*=\s*"
    r"(?P<quote>[\"'])(?P<value>.*?)\2",
    re.DOTALL,
)
_MAX_INPUT_CHARS = 2 * 1024 * 1024
_MAX_PARAMETER_CHARS = 16 * 1024 * 1024
_DRAFT_THRESHOLD_CHARS = 512


@dataclass(frozen=True)
class ForeignToolRecord:
    dialect: str
    tool_name: str
    arguments: dict[str, Any]
    kind: str
    parse_error: str | None = None
    draft_sources: tuple[ExtractedDraft, ...] = ()


@dataclass(frozen=True)
class ForeignToolFinding:
    """A safe, non-executable finding passed to common grammar feedback."""

    kind: str
    dialect: str
    tool_name: str
    arguments: dict[str, Any]
    diagnostic: str
    result_records: tuple[str, ...] = ()
    draft_sources: tuple[ExtractedDraft, ...] = ()

    @property
    def recoverable(self) -> bool:
        return self.kind == "complete" and bool(self.tool_name)


def _attributes(raw: str) -> dict[str, str]:
    return {
        match.group("key"): match.group("value")
        for match in _DSML_ATTRIBUTE.finditer(raw or "")
    }


def _decode_value(raw: str, *, force_string: bool = False) -> Any:
    if force_string:
        return raw
    value = raw.strip()
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    if value.lower() == "null":
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return raw


def _find_tool_schema(tools: Iterable[dict[str, Any]], tool_name: str):
    for tool in tools or ():
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        if str(function.get("name") or "").strip() == tool_name:
            parameters = function.get("parameters")
            return parameters if isinstance(parameters, dict) else {}
    return None


def _schema_type(schema: Any) -> str:
    if not isinstance(schema, dict):
        return "any"
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        return "|".join(str(item) for item in schema_type)
    if schema_type:
        return str(schema_type)
    for keyword in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(keyword)
        if isinstance(branches, list):
            return f"{keyword}[" + "|".join(
                _schema_type(branch) for branch in branches
            ) + "]"
    return "any"


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def _schema_report(
    tool_name: str,
    arguments: dict[str, Any],
    schema: Any,
) -> tuple[str, str | None]:
    if schema is None:
        return (
            f"Tool {tool_name} is not declared by the current tool schema.",
            "unknown tool",
        )

    properties = schema.get("properties") if isinstance(schema, dict) else {}
    properties = properties if isinstance(properties, dict) else {}
    required = {
        str(item)
        for item in (schema.get("required", []) if isinstance(schema, dict) else [])
        if isinstance(item, str)
    }
    declared = ", ".join(
        f"{name}:{_schema_type(prop)}{' required' if name in required else ' optional'}"
        for name, prop in properties.items()
        if isinstance(name, str)
    ) or "none"
    observed = ", ".join(
        f"{name}:{_value_type(value)}" for name, value in arguments.items()
    ) or "none"
    lines = [
        f"Schema for {tool_name}: {declared}.",
        f"Observed fields: {observed}.",
    ]

    schema_error = validate_tool_arguments(
        [{"type": "function", "function": {"name": tool_name, "parameters": schema}}],
        tool_name,
        json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
        phase="shape",
    )
    if schema_error is None:
        lines.append("Schema shape matched the declared tool contract.")
        return "\n".join(lines), None

    lines.append(f"Schema mismatch: {schema_error}.")
    return "\n".join(lines), str(schema_error)


def _draft_sources(arguments: dict[str, Any]) -> tuple[ExtractedDraft, ...]:
    return tuple(
        ExtractedDraft(field_path=field_name, value=value)
        for field_name, value in arguments.items()
        if isinstance(value, str)
        and ("\n" in value or len(value) >= _DRAFT_THRESHOLD_CHARS)
    )


def _parse_dsml_invoke(
    body: str,
    opening,
) -> ForeignToolRecord:
    attrs = _attributes(opening.group("attrs"))
    tool_name = attrs.get("name", "").strip()
    if not tool_name:
        return ForeignToolRecord("deepseek_dsml", "", {}, "unknown", parse_error="DSML invoke has no tool name")

    invoke_close = _DSML_INVOKE_CLOSE.search(body, opening.end())
    if invoke_close is None:
        return ForeignToolRecord("deepseek_dsml", tool_name, {}, "incomplete", parse_error="DSML invoke is not closed")

    invoke_body = body[opening.end() : invoke_close.start()]
    arguments: dict[str, Any] = {}
    cursor = 0
    while cursor < len(invoke_body):
        parameter = _DSML_OPEN_TAG.search(invoke_body, cursor)
        if parameter is None:
            if invoke_body[cursor:].strip():
                return ForeignToolRecord("deepseek_dsml", tool_name, arguments, "unknown", parse_error="DSML invoke contains unrecognized text")
            break
        if invoke_body[cursor : parameter.start()].strip():
            return ForeignToolRecord("deepseek_dsml", tool_name, arguments, "unknown", parse_error="DSML invoke contains unrecognized text")
        if parameter.group("tag") != "parameter":
            return ForeignToolRecord("deepseek_dsml", tool_name, arguments, "unknown", parse_error="nested DSML invoke is not supported")

        parameter_attrs = _attributes(parameter.group("attrs"))
        field_name = parameter_attrs.get("name", "").strip()
        if not field_name:
            return ForeignToolRecord("deepseek_dsml", tool_name, arguments, "unknown", parse_error="DSML parameter has no field name")
        if field_name in arguments:
            return ForeignToolRecord("deepseek_dsml", tool_name, arguments, "unknown", parse_error=f"duplicate DSML parameter {field_name}")
        close = _DSML_PARAMETER_CLOSE.search(invoke_body, parameter.end())
        if close is None:
            return ForeignToolRecord("deepseek_dsml", tool_name, arguments, "incomplete", parse_error="DSML parameter is not closed")
        raw_value = invoke_body[parameter.end() : close.start()]
        if len(raw_value) > _MAX_PARAMETER_CHARS:
            return ForeignToolRecord("deepseek_dsml", tool_name, arguments, "unknown", parse_error=f"DSML parameter {field_name} exceeds the size limit")
        arguments[field_name] = _decode_value(
            raw_value,
            force_string=parameter_attrs.get("string", "").strip().lower() == "true",
        )
        cursor = close.end()

    return ForeignToolRecord(
        "deepseek_dsml",
        tool_name,
        arguments,
        "call",
        draft_sources=_draft_sources(arguments),
    )


def _parse_dsml_envelope(body: str) -> list[ForeignToolRecord]:
    return [
        _parse_dsml_invoke(body, opening)
        for opening in _DSML_OPEN_TAG.finditer(body)
        if opening.group("tag") == "invoke"
    ]


def _collect_envelopes(text: str):
    envelopes: list[tuple[int, str, str]] = []
    incomplete = False
    for open_marker, close_marker, dialect in _DSML_ENVELOPES:
        cursor = 0
        while True:
            start = text.find(open_marker, cursor)
            if start < 0:
                break
            end = text.find(close_marker, start + len(open_marker))
            if end < 0:
                incomplete = True
                break
            envelopes.append((start, dialect, text[start + len(open_marker) : end]))
            cursor = end + len(close_marker)
    envelopes.sort(key=lambda item: item[0])
    return [(dialect, body) for _start, dialect, body in envelopes], incomplete


def _is_result_record(record: ForeignToolRecord, schema: Any) -> bool:
    if record.kind == "result":
        return True
    if schema is None and "job_id" in record.arguments:
        return True
    return False


def _generic_schema_candidates(
    text: str,
    tools: Iterable[dict[str, Any]],
) -> list[ForeignToolRecord]:
    """Find bounded schema-shaped calls when no known wrapper matched.

    This is intentionally schema-anchored: only declared tool names and
    declared top-level fields are accepted. Native markers are excluded before
    this fallback runs, so ordinary native text remains owned by the native
    parser.
    """

    if "⟶tool" in text or ":::tool" in text:
        return []

    candidates: list[ForeignToolRecord] = []
    for tool in tools or ():
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        tool_name = str(function.get("name") or "").strip()
        schema = function.get("parameters")
        if not tool_name or not isinstance(schema, dict):
            continue
        properties = schema.get("properties")
        if not isinstance(properties, dict) or not properties:
            continue

        tool_line = re.compile(
            rf"(?m)^(?P<prefix>[^\r\n]*?){re.escape(tool_name)}[ \t]*(?P<suffix>[^\r\n]*)$"
        )
        close_hint = re.compile(
            r"(?mi)^[^\r\n]*(?:call|invoke|tool)[^\r\n]*(?:end|close)[^\r\n]*$"
        )
        for match in tool_line.finditer(text):
            prefix = match.group("prefix").strip().lower()
            context_before = text[max(0, match.start() - 256) : match.start()].lower()
            boundary_hint = any(
                marker in prefix
                for marker in ("<", "call", "invoke", "begin", "tool", "name=")
            ) or any(
                marker in context_before
                for marker in ("call", "invoke", "tool", "begin", "<")
            )
            if not boundary_hint:
                continue

            close = close_hint.search(text, match.end())
            if close is None:
                # Without a bounded call close, a schema-shaped prose line is
                # not strong enough evidence to enter recovery.
                continue
            window_end = close.start() if close is not None else min(
                len(text), match.end() + 64 * 1024
            )
            window = text[match.end() : window_end]
            arguments: dict[str, Any] = {}
            last_field = None
            for line in window.splitlines():
                stripped = line.strip()
                if not stripped or "=" not in stripped:
                    continue
                field_name, raw_value = stripped.split("=", 1)
                field_name = field_name.strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.\[\]-]*", field_name):
                    if last_field and isinstance(arguments.get(last_field), str):
                        arguments[last_field] += "\n" + line
                    continue
                if field_name in arguments:
                    candidates.append(
                        ForeignToolRecord(
                            dialect="generic_schema_shape",
                            tool_name=tool_name,
                            arguments=arguments,
                            kind="unknown",
                            parse_error=f"duplicate foreign field {field_name}",
                            draft_sources=_draft_sources(arguments),
                        )
                    )
                    arguments = {}
                    break
                if len(raw_value) > _MAX_PARAMETER_CHARS:
                    continue
                arguments[field_name] = _decode_value(raw_value)
                last_field = field_name

            if not arguments:
                continue
            candidates.append(
                ForeignToolRecord(
                    dialect="generic_schema_shape",
                    tool_name=tool_name,
                    arguments=arguments,
                    kind="call",
                    draft_sources=_draft_sources(arguments),
                )
            )

    return candidates


def _generic_result_records(text: str) -> tuple[str, ...]:
    """Collect bounded result/control names without parsing their payloads."""

    names: list[str] = []
    lines = text.splitlines()
    for index, raw_line in enumerate(lines):
        match = re.search(
            r"(?:^|>)(tool_output|tool_result|function_result|function_results)\s*$",
            raw_line.strip(),
            re.IGNORECASE,
        )
        if match is None:
            continue
        nearby = lines[index + 1 : index + 4]
        if any(line.strip().startswith("job_id=") for line in nearby):
            names.append(match.group(1))
    return tuple(names)


def analyze_deepseek_foreign_tools(
    text: str,
    tools: Iterable[dict[str, Any]] | None = None,
) -> ForeignToolFinding | None:
    """Analyze supported DeepSeek foreign wrappers without executing them."""

    if not isinstance(text, str) or len(text) > _MAX_INPUT_CHARS:
        return None
    envelopes, incomplete = _collect_envelopes(text)
    if not envelopes:
        # Orphan closers and unrelated residue remain on the existing path.
        generic_candidates = _generic_schema_candidates(text, tools or ())
        generic_results = _generic_result_records(text)
        if not generic_candidates:
            return None
        generic_errors = [
            candidate.parse_error
            for candidate in generic_candidates
            if candidate.parse_error
        ]
        if generic_errors:
            return ForeignToolFinding(
                kind="incomplete",
                dialect="generic_schema_shape",
                tool_name="",
                arguments={},
                diagnostic=(
                    "Schema-shaped foreign output contained a malformed call: "
                    + str(generic_errors[0])
                    + "."
                ),
                result_records=generic_results,
            )
        if len(generic_candidates) != 1:
            return ForeignToolFinding(
                kind="multiple_executable_calls",
                dialect="generic_schema_shape",
                tool_name="",
                arguments={},
                diagnostic=(
                    f"Schema-shaped foreign output contained {len(generic_candidates)} "
                    "executable tool calls; no partial recovery was attempted."
                ),
                result_records=generic_results,
            )
        candidate = generic_candidates[0]
        schema = _find_tool_schema(tools or (), candidate.tool_name)
        report, schema_error = _schema_report(
            candidate.tool_name,
            candidate.arguments,
            schema,
        )
        result_note = (
            f"Ignored result/control records: {', '.join(generic_results)}.\n"
            if generic_results
            else ""
        )
        diagnostic = (
            "Schema-shaped foreign tool output was detected and was not executed.\n"
            f"Detected tool: {candidate.tool_name}.\n"
            f"{result_note}{report}"
        )
        if schema_error:
            diagnostic += f"\nCorrection required: {schema_error}."
        return ForeignToolFinding(
            kind="complete",
            dialect="generic_schema_shape",
            tool_name=candidate.tool_name,
            arguments=candidate.arguments,
            diagnostic=diagnostic,
            result_records=generic_results,
            draft_sources=candidate.draft_sources,
        )
    if incomplete:
        return ForeignToolFinding(
            kind="incomplete",
            dialect="deepseek_foreign",
            tool_name="",
            arguments={},
            diagnostic="DeepSeek foreign tool envelope was incomplete.",
        )
    if "⟶tool" in text or ":::tool" in text:
        return ForeignToolFinding(
            kind="mixed_native_and_foreign",
            dialect="deepseek_foreign",
            tool_name="",
            arguments={},
            diagnostic="DeepSeek foreign tool format was mixed with a native tool block; no recovery was attempted.",
        )

    records: list[ForeignToolRecord] = []
    for _dialect, body in envelopes:
        records.extend(_parse_dsml_envelope(body))

    if not records:
        return ForeignToolFinding(
            kind="incomplete",
            dialect="deepseek_foreign",
            tool_name="",
            arguments={},
            diagnostic="DeepSeek foreign tool envelope contained no complete call record.",
        )
    if any(record.parse_error for record in records):
        return ForeignToolFinding(
            kind="incomplete",
            dialect="deepseek_foreign",
            tool_name="",
            arguments={},
            diagnostic="DeepSeek foreign tool envelope contained an incomplete or malformed call record.",
        )

    schemas = {
        record.tool_name: _find_tool_schema(tools or (), record.tool_name)
        for record in records
        if record.tool_name
    }
    result_records = tuple(
        record.tool_name
        for record in records
        if _is_result_record(record, schemas.get(record.tool_name))
    )
    executable = [
        record
        for record in records
        if record.kind == "call" and not _is_result_record(record, schemas.get(record.tool_name))
    ]
    unknown = [
        record
        for record in executable
        if schemas.get(record.tool_name) is None
    ]
    dialects = {record.dialect for record in records}
    dialect = next(iter(dialects)) if len(dialects) == 1 else "deepseek_foreign"

    if unknown:
        return ForeignToolFinding(
            kind="unknown_records",
            dialect=dialect,
            tool_name="",
            arguments={},
            diagnostic="DeepSeek foreign output contained an undeclared executable tool record; no recovery was attempted.",
            result_records=result_records,
        )
    if len(executable) != 1:
        return ForeignToolFinding(
            kind="multiple_executable_calls",
            dialect=dialect,
            tool_name="",
            arguments={},
            diagnostic=(
                f"DeepSeek foreign output contained {len(executable)} executable tool calls; "
                "no partial recovery was attempted."
            ),
            result_records=result_records,
        )

    candidate = executable[0]
    schema = schemas.get(candidate.tool_name)
    report, schema_error = _schema_report(candidate.tool_name, candidate.arguments, schema)
    result_note = (
        f"Ignored result/control records: {', '.join(result_records)}.\n"
        if result_records
        else ""
    )
    diagnostic = (
        f"DeepSeek foreign tool format ({dialect}) was detected and was not executed.\n"
        f"Detected tool: {candidate.tool_name}.\n"
        f"{result_note}{report}"
    )
    if schema_error:
        diagnostic += f"\nCorrection required: {schema_error}."

    return ForeignToolFinding(
        kind="complete",
        dialect=dialect,
        tool_name=candidate.tool_name,
        arguments=candidate.arguments,
        diagnostic=diagnostic,
        result_records=result_records,
        draft_sources=candidate.draft_sources,
    )


__all__ = [
    "ForeignToolFinding",
    "ForeignToolRecord",
    "analyze_deepseek_foreign_tools",
]
