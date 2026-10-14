"""Boundary helpers for the text-based native tool protocol."""

from dataclasses import dataclass
import re
from typing import Iterator, Optional, Tuple


_NATIVE_TOOL_OPEN = re.compile(
    r"^:::tool[ \t]+([^\r\n]+)\r?\n", re.MULTILINE
)
_NATIVE_DIRECT_TOOL_OPEN = re.compile(
    r"^:::([A-Za-z_][A-Za-z0-9_-]*)[ \t]*\r?\n", re.MULTILINE
)
_NATIVE_DIRECT_TOOL_PARTIAL_OPEN = re.compile(
    r"(?:^|\r?\n):::(?P<name>[A-Za-z_][A-Za-z0-9_-]*)[ \t]*$"
)
_NATIVE_CHECKPOINT_OPEN = re.compile(
    r"^:::checkpoint[ \t]*\r?\n", re.MULTILINE
)
# Canonical examples use ``:::# <label>``.  Accept a no-space label as a
# non-executable compatibility form so one malformed example cannot stall the
# streaming scanner before a later valid ``:::tool`` block.
_NATIVE_EXAMPLE_OPEN = re.compile(
    r"^:::#(?:(?:[ \t]+[^\r\n]*)|(?:[A-Za-z_][A-Za-z0-9_-]*))?\r?\n",
    re.MULTILINE,
)
_NATIVE_TOOL_PARTIAL_OPEN = re.compile(
    r"(?:^|\r?\n):::tool(?:[ \t]+[^\r\n]*)?$"
)
_NATIVE_CHECKPOINT_PARTIAL_OPEN = re.compile(
    r"(?:^|\r?\n):::checkpoint[ \t]*$"
)
_NATIVE_EXAMPLE_PARTIAL_OPEN = re.compile(
    r"(?:^|\r?\n):::#(?:(?:[ \t]+[^\r\n]*)|(?:[A-Za-z_][A-Za-z0-9_-]*))?$"
)
_NATIVE_CDATA_CLOSE = "]]" + ">"
_NATIVE_FIELD_ASSIGNMENT = re.compile(
    r"^\s*([a-zA-Z0-9_.\[\]]+)\s*="
)


def normalize_cdata_payload(value: str) -> str:
    """Remove only the framing line endings of a multiline CDATA value.

    The newline immediately after ``<![CDATA[`` and the newline immediately
    before a standalone ``]]>`` line are syntax framing, not payload. Remove
    at most one line ending at each boundary and preserve all other whitespace
    and line endings exactly.
    """

    if value.startswith("\r\n"):
        value = value[2:]
    elif value.startswith("\n"):
        value = value[1:]

    if value.endswith("\r\n"):
        value = value[:-2]
    elif value.endswith("\n"):
        value = value[:-1]
    return value


def normalize_attached_cdata_closes(
    block_body: str, declared_fields=None
) -> tuple[str, int]:
    """Repair only unambiguous attached CDATA terminators for recovery.

    Canonical native grammar still requires a standalone ``]]>`` line. This
    compatibility pass is used only after strict boundary detection fails. A
    terminator attached to a payload line is split only when the current field
    is declared by the request's tool schema and the following line is another
    declared assignment or the native block close marker. Ambiguous source data
    is left untouched.
    """
    fields = {str(field).strip() for field in (declared_fields or ()) if str(field).strip()}
    if not fields or "\n" not in block_body or "]]" not in block_body:
        return block_body, 0

    lines = block_body.splitlines(keepends=True)
    output = []
    in_cdata = False
    current_field = None
    repairs = 0

    def line_parts(raw_line: str):
        if raw_line.endswith("\r\n"):
            return raw_line[:-2], "\r\n"
        if raw_line.endswith("\n"):
            return raw_line[:-1], "\n"
        return raw_line, ""

    for index, raw_line in enumerate(lines):
        line, newline = line_parts(raw_line)

        if not in_cdata:
            assignment = _NATIVE_FIELD_ASSIGNMENT.match(line)
            cdata_start = line.find("<![CDATA[")
            if assignment and cdata_start >= 0:
                current_field = assignment.group(1)
                inline_tail = line[cdata_start + len("<![CDATA[") :]
                in_cdata = not inline_tail.rstrip().endswith(_NATIVE_CDATA_CLOSE)
            output.append(raw_line)
            continue

        if line.strip() == _NATIVE_CDATA_CLOSE:
            output.append(raw_line)
            in_cdata = False
            current_field = None
            continue

        marker_start = line.rfind(_NATIVE_CDATA_CLOSE)
        if marker_start >= 0 and current_field in fields and not line[marker_start + 3 :].strip():
            next_line = lines[index + 1] if index + 1 < len(lines) else ""
            next_content, _ = line_parts(next_line)
            next_is_close = next_content.strip() == ":::"
            next_assignment = _NATIVE_FIELD_ASSIGNMENT.match(next_content)
            next_is_declared = bool(next_assignment and next_assignment.group(1) in fields)
            if next_is_close or next_is_declared:
                # Preserve payload whitespace immediately before the attached
                # terminator; only the framing marker is being relocated.
                output.append(line[:marker_start] + newline)
                output.append(_NATIVE_CDATA_CLOSE + newline)
                in_cdata = False
                current_field = None
                repairs += 1
                continue

        output.append(raw_line)

    return "".join(output), repairs


def has_unclosed_native_cdata(text: str) -> bool:
    """Return whether native text ends while a multiline CDATA field is open."""

    if not isinstance(text, str):
        return False

    in_cdata = False
    for raw_line in text.splitlines():
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if in_cdata:
            if line.strip() == _NATIVE_CDATA_CLOSE:
                in_cdata = False
            continue

        cdata_start = line.find("<![CDATA[")
        if cdata_start == -1:
            continue
        cdata_tail = line[cdata_start + len("<![CDATA[") :]
        in_cdata = not cdata_tail.rstrip().endswith(_NATIVE_CDATA_CLOSE)

    return in_cdata


@dataclass(frozen=True)
class NativeToolBlock:
    """A complete native tool block, including its source span."""

    start: int
    end: int
    tool_name: str
    body: str


def _find_close_line(text: str, start: int) -> Optional[Tuple[int, int]]:
    """Find a standalone ``:::`` line outside CDATA."""

    cursor = start
    in_cdata = False

    while cursor <= len(text):
        line_end = text.find("\n", cursor)
        raw_line = text[cursor:] if line_end == -1 else text[cursor:line_end]
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line

        if not in_cdata and line == ":::":
            return cursor, cursor + len(raw_line)

        if in_cdata:
            # Multiline CDATA closes only on its standalone terminator line.
            # Literal ``]]>`` in source/data must not end the native block.
            if line.strip() == _NATIVE_CDATA_CLOSE:
                in_cdata = False
        else:
            cdata_start = line.find("<![CDATA[")
            cdata_tail = (
                line[cdata_start + len("<![CDATA[") :]
                if cdata_start != -1
                else ""
            )
            if cdata_start != -1 and not cdata_tail.rstrip().endswith(_NATIVE_CDATA_CLOSE):
                in_cdata = True

        if line_end == -1:
            break
        cursor = line_end + 1

    return None


def find_native_close_line(
    text: str, start: int = 0
) -> Optional[Tuple[int, int]]:
    """Return a strict standalone native close-line span outside CDATA.

    This shared boundary helper is used by both complete-block detection and
    incremental checkpoint collection so a close marker cannot be accepted by
    one path and rejected by the other.
    """

    return _find_close_line(text, start)


def _find_example_close_line(text: str, start: int) -> Optional[Tuple[int, int]]:
    """Find an example/comment close while ignoring nested native examples.

    ``:::#`` is raw text, so prompt examples may contain complete ``:::tool``
    blocks.  Those inner blocks must not terminate the outer comment span.
    """

    cursor = start
    in_cdata = False
    nested_native_blocks = 0

    while cursor <= len(text):
        line_end = text.find("\n", cursor)
        raw_line = text[cursor:] if line_end == -1 else text[cursor:line_end]
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line

        if not in_cdata:
            if line == ":::":
                if nested_native_blocks:
                    nested_native_blocks -= 1
                else:
                    return cursor, cursor + len(raw_line)
            elif re.match(r"^:::tool[ \t]+[^\r\n]+$", line) or re.match(
                r"^:::checkpoint[ \t]*$", line
            ):
                nested_native_blocks += 1
        elif line.strip() == _NATIVE_CDATA_CLOSE:
            in_cdata = False

        if not in_cdata:
            cdata_start = line.find("<![CDATA[")
            cdata_tail = (
                line[cdata_start + len("<![CDATA[") :]
                if cdata_start != -1
                else ""
            )
            if cdata_start != -1 and not cdata_tail.rstrip().endswith(_NATIVE_CDATA_CLOSE):
                in_cdata = True

        if line_end == -1:
            break
        cursor = line_end + 1

    return None


def find_native_example_block(
    text: str, start_index: int = 0
) -> Optional[Tuple[int, int]]:
    """Return the source span of the first complete ``:::#`` raw block."""

    opener = _NATIVE_EXAMPLE_OPEN.search(text, start_index)
    if opener is None:
        return None

    close = _find_example_close_line(text, opener.end())
    if close is None:
        return None
    return opener.start(), close[1]


def find_native_tool_block(text: str, start_index: int = 0) -> Optional[NativeToolBlock]:
    """Return the first complete native tool block at/after ``start_index``."""

    cursor = start_index
    while True:
        opener = _NATIVE_TOOL_OPEN.search(text, cursor)
        example = _NATIVE_EXAMPLE_OPEN.search(text, cursor)
        if example is None or (opener is not None and opener.start() < example.start()):
            break

        example_close = _find_example_close_line(text, example.end())
        if example_close is None:
            return None
        cursor = example_close[1]

    if opener is None:
        return None

    close = _find_close_line(text, opener.end())
    if close is None:
        return None

    close_start, close_end = close
    return NativeToolBlock(
        start=opener.start(),
        end=close_end,
        tool_name=opener.group(1).strip(),
        body=text[opener.end():close_start],
    )


def _direct_opener_is_inside_example(text: str, index: int) -> bool:
    """Keep direct-marker compatibility from executing text inside ``:::#``."""

    cursor = 0
    while True:
        example = _NATIVE_EXAMPLE_OPEN.search(text, cursor)
        if example is None or example.start() > index:
            return False
        close = _find_example_close_line(text, example.end())
        if close is None:
            return True
        if example.start() <= index < close[1]:
            return True
        cursor = close[1]


def find_native_compat_tool_block(
    text: str,
    start_index: int = 0,
    valid_tool_names=None,
) -> Optional[NativeToolBlock]:
    """Find a strict block or a bounded legacy ``:::tool_name`` block.

    Some providers omit the literal ``tool`` token and emit
    ``:::ask_user_question``. Treat that form as a compatibility alias only
    when the name is declared by the current request. Prose and examples stay
    inert, and the returned source span remains unchanged so stream offsets do
    not drift.
    """

    strict = find_native_tool_block(text, start_index)
    valid_names = {str(name) for name in (valid_tool_names or ())}
    valid_names.difference_update({"tool", "checkpoint"})
    if not valid_names:
        return strict

    direct_match = None
    for candidate in _NATIVE_DIRECT_TOOL_OPEN.finditer(text, start_index):
        if candidate.group(1) not in valid_names:
            continue
        if _direct_opener_is_inside_example(text, candidate.start()):
            continue
        direct_match = candidate
        break

    if direct_match is None or (strict is not None and strict.start <= direct_match.start()):
        return strict

    close = _find_close_line(text, direct_match.end())
    if close is None:
        return None
    close_start, close_end = close
    return NativeToolBlock(
        start=direct_match.start(),
        end=close_end,
        tool_name=direct_match.group(1),
        body=text[direct_match.end():close_start],
    )


def iter_native_tool_blocks(text: str, valid_tool_names=None) -> Iterator[NativeToolBlock]:
    """Yield strict and, when bounded, compatibility native blocks in order."""

    cursor = 0
    while cursor < len(text):
        block = find_native_compat_tool_block(text, cursor, valid_tool_names)
        if block is None:
            return
        yield block
        cursor = block.end


def find_unclosed_native_tool(text: str, valid_tool_names=None):
    """Return an unclosed strict/direct declared tool opener, if present."""

    if not isinstance(text, str):
        return None

    strict_candidate = None
    for opener in _NATIVE_TOOL_OPEN.finditer(text):
        complete = find_native_tool_block(text, opener.start())
        if complete is not None and complete.start == opener.start():
            continue
        strict_candidate = (opener.start(), opener.group(1).strip(), text[opener.end():])
        break

    valid_names = {str(name) for name in (valid_tool_names or ())}
    valid_names.difference_update({"tool", "checkpoint"})
    direct_candidate = None
    if valid_names:
        for opener in _NATIVE_DIRECT_TOOL_OPEN.finditer(text):
            if opener.group(1) not in valid_names:
                continue
            if _direct_opener_is_inside_example(text, opener.start()):
                continue
            if _find_close_line(text, opener.end()) is None:
                direct_candidate = (
                    opener.start(),
                    opener.group(1),
                    text[opener.end():],
                )
                break
        if direct_candidate is None:
            partial = _NATIVE_DIRECT_TOOL_PARTIAL_OPEN.search(text)
            if (
                partial is not None
                and partial.group("name") in valid_names
                and not _direct_opener_is_inside_example(text, partial.start())
            ):
                direct_candidate = (partial.start(), partial.group("name"), "")

    candidate = strict_candidate
    if direct_candidate is not None and (
        candidate is None or direct_candidate[0] < candidate[0]
    ):
        candidate = direct_candidate
    return candidate[1:] if candidate is not None else None


def has_unclosed_native_block(text: str, valid_tool_names=None) -> bool:
    """Return whether a recognized native block opener lacks a close line."""

    if find_unclosed_native_tool(text, valid_tool_names) is not None:
        return True

    cursor = 0
    while cursor < len(text):
        tool_open = _NATIVE_TOOL_OPEN.search(text, cursor)
        checkpoint_open = _NATIVE_CHECKPOINT_OPEN.search(text, cursor)
        example_open = _NATIVE_EXAMPLE_OPEN.search(text, cursor)
        candidates = [
            match for match in (tool_open, checkpoint_open, example_open) if match
        ]
        if not candidates:
            return bool(
                _NATIVE_TOOL_PARTIAL_OPEN.search(text, cursor)
                or _NATIVE_CHECKPOINT_PARTIAL_OPEN.search(text, cursor)
                or _NATIVE_EXAMPLE_PARTIAL_OPEN.search(text, cursor)
            )

        opener = min(candidates, key=lambda match: match.start())
        if opener is example_open:
            close = _find_example_close_line(text, opener.end())
        else:
            close = _find_close_line(text, opener.end())
        if close is None:
            return True
        cursor = close[1]

    return bool(
        _NATIVE_TOOL_PARTIAL_OPEN.search(text)
        or _NATIVE_CHECKPOINT_PARTIAL_OPEN.search(text)
        or _NATIVE_EXAMPLE_PARTIAL_OPEN.search(text)
    )
