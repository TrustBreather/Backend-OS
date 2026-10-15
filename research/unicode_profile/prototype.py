"""Isolated research parser for the proposed Unicode grammar.

This module is deliberately outside bridge_core production code. It is a
research oracle for the corpus and boundary-risk checks in benchmark.py.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


ARRAY_OPEN = "＠"
ITEM_OPEN = "＋"
SCOPE_CLOSE = "－"
UNICODE_CDATA_OPEN = "「"
UNICODE_CDATA_CLOSE = "」"
ASCII_CDATA_OPEN = "<![CDATA["
ASCII_CDATA_CLOSE = "]]>"

_PATH = re.compile(
    r"^[A-Za-z0-9_]+(?:\[[0-9]+\])?(?:\.[A-Za-z0-9_]+(?:\[[0-9]+\])?)*$"
)


class UnicodeGrammarError(ValueError):
    def __init__(self, line: int, message: str):
        self.line = line
        super().__init__(f"research grammar error on line {line}: {message}")


@dataclass
class _Frame:
    path: str
    current_item: str | None = None


def _tokens(path: str) -> list[str | int]:
    if not _PATH.fullmatch(path):
        raise ValueError(f"invalid path: {path}")
    output: list[str | int] = []
    for part in path.split("."):
        match = re.fullmatch(r"([A-Za-z0-9_]+)(?:\[([0-9]+)\])?", part)
        if match is None:
            raise ValueError(f"invalid path: {path}")
        output.append(match.group(1))
        if match.group(2) is not None:
            output.append(int(match.group(2)))
    return output


def _get(root: dict[str, Any], path: str) -> Any:
    value: Any = root
    for token in _tokens(path):
        if isinstance(token, str):
            if not isinstance(value, dict) or token not in value:
                raise KeyError(path)
            value = value[token]
        else:
            if not isinstance(value, list) or token >= len(value):
                raise KeyError(path)
            value = value[token]
    return value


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
            if not isinstance(current, list) or token > 1000:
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
    if len(target) >= 1000:
        raise ValueError("array size limit exceeded")
    target.append(value)
    return f"{path}[{len(target) - 1}]"


def _value(raw: str) -> Any:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    if value.lower() == "null":
        return None
    try:
        if value and (value.isdigit() or (value.startswith("-") and value[1:].isdigit())):
            return int(value)
        return float(value)
    except ValueError:
        return value.replace(r"\"", '"')


def _qualify(path: str, frames: list[_Frame]) -> str:
    if not frames:
        return path
    item = frames[-1].current_item
    if item is None:
        raise ValueError("assignment requires an active object item")
    return path if path.startswith(item + ".") else f"{item}.{path}"


def _read_cdata(
    lines: list[str],
    index: int,
    first_tail: str,
    close_marker: str,
) -> tuple[str, int]:
    buffer = [first_tail] if first_tail else []
    cursor = index + 1
    while cursor < len(lines):
        if lines[cursor].strip() == close_marker:
            return "\n".join(buffer), cursor + 1
        buffer.append(lines[cursor])
        cursor += 1
    raise UnicodeGrammarError(index + 1, "unterminated CDATA")


def parse_body(
    body: str,
    *,
    cdata_open: str = UNICODE_CDATA_OPEN,
    cdata_close: str = UNICODE_CDATA_CLOSE,
    allow_batch: bool = True,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    frames: list[_Frame] = []
    lines = body.splitlines()
    index = 0

    while index < len(lines):
        raw = lines[index]
        line = raw.strip()
        line_no = index + 1
        if not line:
            index += 1
            continue

        if line == SCOPE_CLOSE:
            if not allow_batch:
                raise UnicodeGrammarError(line_no, "batch grammar is disabled")
            if not frames:
                raise UnicodeGrammarError(line_no, "scope close without an open scope")
            frames.pop()
            index += 1
            continue

        if line == ITEM_OPEN or line.startswith(ITEM_OPEN):
            if not allow_batch:
                raise UnicodeGrammarError(line_no, "batch grammar is disabled")
            if not frames:
                raise UnicodeGrammarError(line_no, "item outside an array scope")
            frame = frames[-1]
            if line == ITEM_OPEN:
                frame.current_item = _append(result, frame.path, {})
            elif line == ITEM_OPEN + ARRAY_OPEN:
                nested = _append(result, frame.path, [])
                frame.current_item = nested
                if len(frames) >= 50:
                    raise UnicodeGrammarError(line_no, "maximum scope depth exceeded")
                frames.append(_Frame(nested))
            elif line.startswith(ITEM_OPEN + cdata_open):
                value, index = _read_cdata(
                    lines,
                    index,
                    line[len(ITEM_OPEN) + len(cdata_open):],
                    cdata_close,
                )
                frame.current_item = None
                _append(result, frame.path, value)
                continue
            else:
                frame.current_item = None
                _append(result, frame.path, _value(line[len(ITEM_OPEN):]))
            index += 1
            continue

        if "=" not in line:
            raise UnicodeGrammarError(line_no, "expected path=value or a batch marker")

        path, raw_value = line.split("=", 1)
        path = path.strip()
        if not _PATH.fullmatch(path):
            raise UnicodeGrammarError(line_no, "invalid assignment path")

        if raw_value == ARRAY_OPEN:
            if not allow_batch:
                raise UnicodeGrammarError(line_no, "batch grammar is disabled")
            qualified = _qualify(path, frames) if frames else path
            _set(result, qualified, [])
            if len(frames) >= 50:
                raise UnicodeGrammarError(line_no, "maximum scope depth exceeded")
            frames.append(_Frame(qualified))
            index += 1
            continue

        qualified = _qualify(path, frames) if frames else path
        if raw_value.startswith(cdata_open):
            value, index = _read_cdata(
                lines,
                index,
                raw_value[len(cdata_open):],
                cdata_close,
            )
            _set(result, qualified, value)
            continue

        if frames and frames[-1].current_item is None:
            raise UnicodeGrammarError(
                line_no,
                "assignment requires an object item or a closed array",
            )
        _set(result, qualified, _value(raw_value))
        index += 1

    if frames:
        raise UnicodeGrammarError(len(lines) + 1, "unclosed array scope")
    return result


def find_tool_body(
    text: str,
    *,
    cdata_open: str = UNICODE_CDATA_OPEN,
    cdata_close: str = UNICODE_CDATA_CLOSE,
) -> str:
    opener = re.search(r"^:::tool[ \t]+[^\r\n]+\r?\n", text, re.MULTILINE)
    if opener is None:
        raise UnicodeGrammarError(1, "tool opener not found")
    lines = text[opener.end():].splitlines()
    in_cdata = False
    body: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r")
        if in_cdata:
            body.append(line)
            if line.strip() == cdata_close:
                in_cdata = False
            continue
        if line.strip() == ":::":
            return "\n".join(body)
        body.append(line)
        if cdata_open in line:
            tail = line.split(cdata_open, 1)[1]
            if not tail.rstrip().endswith(cdata_close):
                in_cdata = True
    raise UnicodeGrammarError(len(lines) + 1, "tool block close not found")


def parse_tool(
    text: str,
    *,
    cdata_open: str = UNICODE_CDATA_OPEN,
    cdata_close: str = UNICODE_CDATA_CLOSE,
) -> dict[str, Any]:
    return parse_body(
        find_tool_body(
            text,
            cdata_open=cdata_open,
            cdata_close=cdata_close,
        ),
        cdata_open=cdata_open,
        cdata_close=cdata_close,
    )
