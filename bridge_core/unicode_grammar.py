"""Schema-shaped parser for the experimental Unicode batch profile.

The production entry point remains parse_grammar_to_json; this module only
owns the Unicode wire dialect. It deliberately keeps schema validation at the
existing tool-schema boundary because the parser receives a block body, not
the selected tool definition.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .native_protocol import normalize_cdata_payload


ARRAY_OPEN = "＠"
ITEM_OPEN = "＋"
SCOPE_CLOSE = "－"
CDATA_OPEN = "「"
CDATA_CLOSE = "」"

_PATH = re.compile(
    r"^[A-Za-z0-9_]+(?:\[[0-9]+\])?(?:\.[A-Za-z0-9_]+(?:\[[0-9]+\])?)*$"
)

MAX_ARRAY_SIZE = 1000
MAX_DEPTH = 50
MAX_STRING_LENGTH = 64 * 1024 * 1024


@dataclass
class _Frame:
    path: str
    current_item: str | None = None
    item_kind: str | None = None
    assigned_paths: set[str] = field(default_factory=set)


def _grammar_error(line: int, message: str) -> Exception:
    # Import lazily so parsers.py can dispatch here without an import cycle.
    from .parsers import NativeGrammarError

    return NativeGrammarError(line, message)


def _tokens(path: str) -> list[str | int]:
    if not _PATH.fullmatch(path):
        raise ValueError(f"invalid path: {path}")
    tokens: list[str | int] = []
    for part in path.split("."):
        match = re.fullmatch(r"([A-Za-z0-9_]+)(?:\[([0-9]+)\])?", part)
        if match is None:
            raise ValueError(f"invalid path: {path}")
        tokens.append(match.group(1))
        if match.group(2) is not None:
            tokens.append(int(match.group(2)))
    return tokens


def _get(root: dict[str, Any], path: str) -> Any:
    current: Any = root
    for token in _tokens(path):
        if isinstance(token, str):
            if not isinstance(current, dict) or token not in current:
                raise KeyError(path)
            current = current[token]
        else:
            if not isinstance(current, list) or token >= len(current):
                raise KeyError(path)
            current = current[token]
    return current


def _set(root: dict[str, Any], path: str, value: Any) -> None:
    tokens = _tokens(path)
    current: Any = root
    for index, token in enumerate(tokens):
        last = index == len(tokens) - 1
        next_token = None if last else tokens[index + 1]
        if isinstance(token, str):
            if not isinstance(current, dict):
                raise ValueError(f"object path expected at {path}")
            if last:
                current[token] = value
                return
            if token not in current:
                current[token] = [] if isinstance(next_token, int) else {}
            current = current[token]
        else:
            if not isinstance(current, list) or token > MAX_ARRAY_SIZE:
                raise ValueError(f"array path expected at {path}")
            while len(current) <= token:
                current.append(None)
            if last:
                current[token] = value
                return
            if current[token] is None:
                current[token] = [] if isinstance(next_token, int) else {}
            current = current[token]


def _append(root: dict[str, Any], path: str, value: Any) -> str:
    try:
        target = _get(root, path)
    except KeyError:
        target = []
        _set(root, path, target)
    if not isinstance(target, list):
        raise ValueError(f"array expected at {path}")
    if len(target) >= MAX_ARRAY_SIZE:
        raise ValueError("array size limit exceeded")
    target.append(value)
    return f"{path}[{len(target) - 1}]"


def _decode_scalar(raw: str) -> Any:
    """Preserve the established native scalar conventions for this dialect."""

    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    if value.lower() == "null":
        return None
    if value and (value.isdigit() or (value.startswith("-") and value[1:].isdigit())):
        if not (value.startswith("0") and len(value) > 1):
            return int(value)
        return value
    try:
        return float(value)
    except ValueError:
        return value.replace(r"\"", '"')


def _qualify(path: str, frames: list[_Frame]) -> str:
    if not frames:
        return path
    frame = frames[-1]
    if frame.item_kind != "object" or frame.current_item is None:
        raise ValueError("assignment requires an active object item")
    return f"{frame.current_item}.{path}"


def _read_cdata(lines: list[str], index: int, first_tail: str) -> tuple[str, int]:
    buffer = [first_tail] if first_tail else []
    cursor = index + 1
    total_len = len(first_tail)
    while cursor < len(lines):
        current = lines[cursor]
        if current.strip() == CDATA_CLOSE:
            buffer.append("")
            return normalize_cdata_payload("\n".join(buffer)), cursor + 1
        buffer.append(current)
        total_len += len(current)
        if total_len > MAX_STRING_LENGTH:
            raise _grammar_error(cursor + 1, "CDATA payload exceeds the configured size limit")
        cursor += 1
    raise _grammar_error(
        index + 1,
        "unterminated Unicode CDATA; close it with a standalone 」 line",
    )


def parse_unicode_grammar_to_json(
    block_body: str,
    *,
    allow_batch: bool = True,
) -> str:
    """Parse one Unicode profile body into JSON."""

    if not isinstance(block_body, str):
        raise _grammar_error(1, "tool body must be text")

    result: dict[str, Any] = {}
    frames: list[_Frame] = []
    root_assigned_paths: set[str] = set()
    lines = block_body.splitlines()
    index = 0

    def reject_batch(line_no: int) -> None:
        raise _grammar_error(
            line_no,
            "Unicode batch grammar is disabled; use direct path=value assignments",
        )

    def record_assignment(path: str, line_no: int) -> None:
        assigned = (
            frames[-1].assigned_paths
            if frames and frames[-1].item_kind == "object"
            else root_assigned_paths
        )
        if path in assigned:
            raise _grammar_error(
                line_no,
                f"duplicate field assignment: {path}",
            )
        assigned.add(path)

    while index < len(lines):
        raw_line = lines[index]
        line = raw_line.strip()
        line_no = index + 1

        if not line:
            index += 1
            continue

        if line == SCOPE_CLOSE:
            if not allow_batch:
                reject_batch(line_no)
            if not frames:
                raise _grammar_error(line_no, "scope close － has no open array")
            frames.pop()
            index += 1
            continue

        if line == ITEM_OPEN or line.startswith(ITEM_OPEN):
            if not allow_batch:
                reject_batch(line_no)
            if not frames:
                raise _grammar_error(line_no, "item ＋ appears outside an array")

            frame = frames[-1]
            try:
                if line == ITEM_OPEN:
                    item_path = _append(result, frame.path, {})
                    frame.current_item = item_path
                    frame.item_kind = "object"
                    index += 1
                    continue

                if line == ITEM_OPEN + ARRAY_OPEN:
                    nested_path = _append(result, frame.path, [])
                    frame.current_item = nested_path
                    frame.item_kind = "array"
                    if len(frames) >= MAX_DEPTH:
                        raise _grammar_error(line_no, "maximum Unicode array depth exceeded")
                    frames.append(_Frame(nested_path))
                    index += 1
                    continue

                if line.startswith(ITEM_OPEN + CDATA_OPEN):
                    value, index = _read_cdata(
                        lines,
                        index,
                        line[len(ITEM_OPEN) + len(CDATA_OPEN):],
                    )
                    item_path = _append(result, frame.path, value)
                    frame.current_item = item_path
                    frame.item_kind = "scalar"
                    continue

                value = _decode_scalar(line[len(ITEM_OPEN):])
                item_path = _append(result, frame.path, value)
                frame.current_item = item_path
                frame.item_kind = "scalar"
                index += 1
                continue
            except ValueError as exc:
                raise _grammar_error(line_no, str(exc)) from exc

        if "=" not in line:
            raise _grammar_error(line_no, "expected path=value or a Unicode batch marker")

        path, raw_value = line.split("=", 1)
        path = path.strip()
        # Earlier companion artifacts rendered direct scalar arrays as
        # ``items[]`` while batch mode was disabled.  The Standard parser has
        # always accepted that unambiguous append spelling, but this Unicode
        # parser rejected it before reaching the schema boundary.  Preserve it
        # as a direct-assignment compatibility form; new guidance emits
        # explicit indexed paths instead.
        append_assignment = path.endswith("[]")
        assignment_path = path[:-2] if append_assignment else path
        # Keep the Unicode profile compatible with the established native
        # assignment contract: spaces around the first '=' are framing
        # whitespace, not part of the value. This is especially important for
        # multiline openers emitted as ``content = 「`` by the model.
        raw_value = raw_value.strip()
        if not _PATH.fullmatch(assignment_path):
            raise _grammar_error(line_no, "invalid assignment path")

        if raw_value == ARRAY_OPEN:
            if not allow_batch:
                reject_batch(line_no)
            if append_assignment:
                raise _grammar_error(
                    line_no,
                    "array append path cannot open a Unicode batch array",
                )
            try:
                qualified = _qualify(assignment_path, frames) if frames else assignment_path
                record_assignment(qualified, line_no)
                _set(result, qualified, [])
            except ValueError as exc:
                raise _grammar_error(line_no, str(exc)) from exc
            if len(frames) >= MAX_DEPTH:
                raise _grammar_error(line_no, "maximum Unicode array depth exceeded")
            frames.append(_Frame(qualified))
            index += 1
            continue

        try:
            qualified = (
                _qualify(assignment_path, frames)
                if frames
                else assignment_path
            )
        except ValueError as exc:
            raise _grammar_error(line_no, str(exc)) from exc

        if raw_value.startswith(CDATA_OPEN):
            value, index = _read_cdata(
                lines,
                index,
                raw_value[len(CDATA_OPEN):],
            )
            try:
                if append_assignment:
                    record_assignment(_append(result, qualified, value), line_no)
                else:
                    record_assignment(qualified, line_no)
                    _set(result, qualified, value)
            except ValueError as exc:
                raise _grammar_error(line_no, str(exc)) from exc
            continue

        if frames and frames[-1].item_kind != "object":
            raise _grammar_error(
                line_no,
                "assignment is only valid inside an object item",
            )

        try:
            value = _decode_scalar(raw_value)
            if append_assignment:
                record_assignment(_append(result, qualified, value), line_no)
            else:
                record_assignment(qualified, line_no)
                _set(result, qualified, value)
        except ValueError as exc:
            raise _grammar_error(line_no, str(exc)) from exc
        index += 1

    if frames:
        raise _grammar_error(len(lines) + 1, "unclosed Unicode array scope; add －")

    return json.dumps(result, ensure_ascii=False)
