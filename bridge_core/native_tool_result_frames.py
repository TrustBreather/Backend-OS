"""Read-only Unicode Frame rendering for tool results.

Executable native blocks use the profile's tool_open_marker. Results delivered
back to the model deliberately use a separate marker so a result can reinforce
the active grammar without entering the tool executor.
"""

from __future__ import annotations

import json
import re
from typing import Any


_TOOL_NAME = re.compile(r"[^A-Za-z0-9_-]+")
_DEFAULT_RESULT_OPEN = "⟶tool_result"
_DEFAULT_RESULT_CLOSE = "⟵"
_UNICODE_CDATA_OPEN = "「"
_UNICODE_CDATA_CLOSE = "」"


def _safe_tool_name(value: Any) -> str:
    candidate = str(value or "").strip()
    candidate = _TOOL_NAME.sub("_", candidate).strip("_")
    return candidate or "unknown_tool"


def _safe_single_line(value: Any) -> str:
    text = str(value if value is not None else "")
    return text.replace("\r", "\\r").replace("\n", "\\n")


def _compact_call_id(value: Any) -> str:
    text = _safe_single_line(value)
    return text[5:] if text.startswith("call_") and len(text) > 5 else text


def _has_standalone_cdata_close(value: str) -> bool:
    return any(line.strip() == _UNICODE_CDATA_CLOSE for line in value.splitlines())


def _render_text_field(field: str, value: str) -> list[str]:
    """Render a text field using the active Unicode single/multiline rules."""

    if (
        "\n" not in value
        and "\r" not in value
        and not value.startswith(_UNICODE_CDATA_OPEN)
        and value.strip() != _UNICODE_CDATA_CLOSE
    ):
        return [f"{field}={value}"]

    # The Unicode profile has no escape syntax for a standalone close marker.
    # Keep the payload lossless and unambiguous by falling back to JSON text
    # when that reserved delimiter appears as a complete payload line.
    if _has_standalone_cdata_close(value):
        encoded = json.dumps(value, ensure_ascii=False)
        return [f"{field}_json={encoded}"]

    return [
        f"{field}={_UNICODE_CDATA_OPEN}",
        value,
        _UNICODE_CDATA_CLOSE,
    ]


def _render_json_field(field: str, value: Any) -> list[str]:
    encoded = json.dumps(value, ensure_ascii=False, indent=2)
    return _render_text_field(field, encoded)


def _append_payload(lines: list[str], payload: Any) -> None:
    if isinstance(payload, str):
        lines.extend(_render_text_field("result", payload))
        return

    if isinstance(payload, list) and all(isinstance(item, str) for item in payload):
        # The common tool envelope is a one-element list containing stdout.
        # Render that case as readable text while retaining the distinction
        # for multi-result tool messages.
        if len(payload) == 1:
            lines.extend(_render_text_field("result", payload[0]))
            return

        if not any(_has_standalone_cdata_close(item) for item in payload):
            lines.append("result_type=array")
            for index, item in enumerate(payload):
                lines.extend(_render_text_field(f"result[{index}]", item))
            return

    lines.append("result_type=json")
    lines.extend(_render_json_field("result_json", payload))


def format_tool_result_frame(
    *,
    tool_name: Any,
    tool_call_id: Any = None,
    payload: Any,
    status: str = "success",
    exit_code: Any = None,
    path_base: Any = None,
    open_marker: str = _DEFAULT_RESULT_OPEN,
    close_marker: str = _DEFAULT_RESULT_CLOSE,
) -> str:
    """Render one non-executable result frame for the active Unicode profile."""

    if not open_marker or not close_marker:
        raise ValueError("Unicode tool-result frame markers must not be empty")

    lines = [f"{open_marker} {_safe_tool_name(tool_name)}"]
    if tool_call_id not in (None, ""):
        lines.append(f"id={_compact_call_id(tool_call_id)}")
    if str(status or "").strip().lower() not in {"", "success"}:
        lines.append(f"status={_safe_single_line(status)}")
    if exit_code not in (None, ""):
        lines.append(f"exit_code={_safe_single_line(exit_code)}")
    if path_base not in (None, ""):
        safe_path_base = _safe_single_line(path_base)
        if not safe_path_base.endswith(("\\", "/")):
            raise ValueError("path_base must end with a path separator")
        lines.append(f"path_base={safe_path_base}")
    _append_payload(lines, payload)
    lines.append(close_marker)
    return "\n".join(lines)


def format_tool_result_frames(
    records: list[dict[str, Any]],
    *,
    open_marker: str = _DEFAULT_RESULT_OPEN,
    close_marker: str = _DEFAULT_RESULT_CLOSE,
) -> str:
    """Render result records in source order with compact call-id grouping.

    Consecutive records for the same call are coalesced into one frame, while
    every payload remains in order. Different calls or metadata remain
    separate so correlation and status semantics are not lost.
    """

    compact_records: list[dict[str, Any]] = []
    for record in records:
        current = dict(record)
        call_id = current.get("tool_call_id")
        if compact_records:
            previous = compact_records[-1]
            same_call = (
                call_id not in (None, "")
                and call_id == previous.get("tool_call_id")
                and current.get("tool_name") == previous.get("tool_name")
                and current.get("status", "success")
                == previous.get("status", "success")
                and current.get("exit_code") == previous.get("exit_code")
                and current.get("path_base") == previous.get("path_base")
            )
            if same_call:
                previous_payload = previous.get("payload")
                current_payload = current.get("payload")
                if (
                    previous.get("path_base") not in (None, "")
                    and isinstance(previous_payload, str)
                    and isinstance(current_payload, str)
                ):
                    previous["payload"] = previous_payload + "\n" + current_payload
                elif isinstance(previous_payload, list) and isinstance(
                    current_payload, list
                ):
                    previous["payload"] = previous_payload + current_payload
                else:
                    previous["payload"] = [previous_payload, current_payload]
                continue
        compact_records.append(current)

    return "\n\n".join(
        format_tool_result_frame(
            tool_name=record.get("tool_name"),
            tool_call_id=record.get("tool_call_id"),
            payload=record.get("payload"),
            status=record.get("status", "success"),
            exit_code=record.get("exit_code"),
            path_base=record.get("path_base"),
            open_marker=open_marker,
            close_marker=close_marker,
        )
        for record in compact_records
    )
