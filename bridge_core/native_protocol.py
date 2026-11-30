"""Boundary helpers for the text-based native tool protocol."""

from dataclasses import dataclass
import json
import re
import unicodedata
from typing import Iterator, Optional, Tuple


_NATIVE_DIRECT_TOOL_OPEN = re.compile(
    r"^:::([A-Za-z_][A-Za-z0-9_-]*)[ \t]*\r?\n", re.MULTILINE
)
_NATIVE_DIRECT_TOOL_PARTIAL_OPEN = re.compile(
    r"(?:^|\r?\n):::(?P<name>[A-Za-z_][A-Za-z0-9_-]*)[ \t]*$"
)
# The default profile's examples use ``:::# <label>``. The active profile
# supplies the marker at runtime; a no-space label remains a compatibility
# form so one malformed example cannot stall the streaming scanner.
_THINK_OPEN = re.compile(r"<think(?:[ \t]+[^>]*)?>", re.IGNORECASE)
_THINK_CLOSE = re.compile(r"</think[ \t]*>", re.IGNORECASE)
_NATIVE_CDATA_CLOSE = "]]" + ">"
_NATIVE_CDATA_PAIRS = (
    ("<![CDATA[", _NATIVE_CDATA_CLOSE),
    ("「", "」"),
)
_NATIVE_FIELD_ASSIGNMENT = re.compile(
    r"^\s*([a-zA-Z0-9_.\[\]]+)\s*="
)


def _tool_open_marker(profile=None) -> str:
    return str(getattr(profile, "tool_open_marker", ":::tool") or ":::tool")


def _tool_close_marker(profile=None) -> str:
    return str(getattr(profile, "tool_close_marker", ":::") or ":::")


def _checkpoint_open_marker(profile=None) -> str:
    return str(
        getattr(profile, "checkpoint_open_marker", ":::checkpoint")
        or ":::checkpoint"
    )


def _example_open_marker(profile=None) -> str:
    return str(getattr(profile, "example_open_marker", ":::#") or ":::#")


def _native_tool_open_pattern(profile=None):
    marker = re.escape(_tool_open_marker(profile))
    return re.compile(rf"^{marker}[ \t]+([^\r\n]+)\r?\n", re.MULTILINE)


def _native_checkpoint_open_pattern(profile=None):
    marker = re.escape(_checkpoint_open_marker(profile))
    return re.compile(rf"^{marker}[ \t]*\r?\n", re.MULTILINE)


def _native_example_open_pattern(profile=None):
    marker = re.escape(_example_open_marker(profile))
    return re.compile(
        rf"^{marker}(?:(?:[ \t]+[^\r\n]*)|(?:[A-Za-z_][A-Za-z0-9_-]*))?\r?\n",
        re.MULTILINE,
    )


def _native_tool_partial_open_pattern(profile=None):
    marker = re.escape(_tool_open_marker(profile))
    return re.compile(rf"(?:^|\r?\n){marker}(?:[ \t]+[^\r\n]*)?$")


def _native_checkpoint_partial_open_pattern(profile=None):
    marker = re.escape(_checkpoint_open_marker(profile))
    return re.compile(rf"(?:^|\r?\n){marker}[ \t]*$")


def _native_example_partial_open_pattern(profile=None):
    marker = re.escape(_example_open_marker(profile))
    return re.compile(
        rf"(?:^|\r?\n){marker}(?:(?:[ \t]+[^\r\n]*)|(?:[A-Za-z_][A-Za-z0-9_-]*))?$"
    )


def _is_native_tool_line(line: str, profile=None) -> bool:
    marker = _tool_open_marker(profile)
    return line == marker or line.startswith(marker + " ") or line.startswith(marker + "\t")


def _is_boundary_decoration(value: str) -> bool:
    """Return whether wrapper noise contains only punctuation/symbols."""

    return bool(value) and all(
        unicodedata.category(char).startswith(("P", "S")) for char in value
    )


def _is_decorated_native_tool_line(line: str, profile=None) -> bool:
    """Accept punctuation-only decoration before an active tool opener."""

    if not getattr(profile, "uses_unicode_frame_boundary", False):
        return False
    marker = _tool_open_marker(profile)
    marker_start = line.find(marker)
    return (
        marker_start > 0
        and _is_boundary_decoration(line[:marker_start])
        and _is_native_tool_line(line[marker_start:], profile)
    )


def _native_decorated_tool_open_pattern(profile=None):
    marker = re.escape(_tool_open_marker(profile))
    return re.compile(
        rf"^(?P<native_decoration>[^\w\s\r\n]*?){marker}[ \t]+(?P<native_decorated_name>[^\r\n]+)\r?\n",
        re.MULTILINE,
    )


def _is_native_checkpoint_line(line: str, profile=None) -> bool:
    return line.rstrip(" \t") == _checkpoint_open_marker(profile)


def _is_native_example_line(line: str, profile=None) -> bool:
    return line.startswith(_example_open_marker(profile))


def _cdata_marker_in_line(line: str):
    """Return the first supported CDATA marker in a framing line."""

    candidates = [
        (line.find(open_marker), open_marker, close_marker)
        for open_marker, close_marker in _NATIVE_CDATA_PAIRS
        if line.find(open_marker) >= 0
    ]
    return min(candidates, default=(-1, None, None), key=lambda item: item[0])


def _is_inside_think(text: str, index: int) -> bool:
    """Return whether an offset is inside an opaque model thought block."""

    cursor = 0
    while True:
        opener = _THINK_OPEN.search(text, cursor)
        if opener is None or opener.start() > index:
            return False
        closer = _THINK_CLOSE.search(text, opener.end())
        if closer is None:
            return True
        if opener.start() <= index < closer.end():
            return True
        cursor = closer.end()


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
    block_body: str, declared_fields=None, *, close_marker: str = ":::"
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
    if (
        not fields
        or "\n" not in block_body
        or not any(open_marker in block_body or close_marker in block_body
                   for open_marker, close_marker in _NATIVE_CDATA_PAIRS)
    ):
        return block_body, 0

    lines = block_body.splitlines(keepends=True)
    output = []
    in_cdata = False
    current_field = None
    active_close = None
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
            cdata_start, cdata_open, cdata_close = _cdata_marker_in_line(line)
            if assignment and cdata_start >= 0:
                current_field = assignment.group(1)
                inline_tail = line[cdata_start + len(cdata_open) :]
                active_close = cdata_close
                in_cdata = not inline_tail.rstrip().endswith(cdata_close)
            output.append(raw_line)
            continue

        if line.strip() == active_close:
            output.append(raw_line)
            in_cdata = False
            current_field = None
            active_close = None
            continue

        marker_start = line.rfind(active_close) if active_close else -1
        if (
            marker_start >= 0
            and current_field in fields
            and not line[marker_start + len(active_close) :].strip()
        ):
            next_line = lines[index + 1] if index + 1 < len(lines) else ""
            next_content, _ = line_parts(next_line)
            next_is_close = next_content.strip() == close_marker
            next_assignment = _NATIVE_FIELD_ASSIGNMENT.match(next_content)
            next_is_declared = bool(next_assignment and next_assignment.group(1) in fields)
            if next_is_close or next_is_declared:
                # Preserve payload whitespace immediately before the attached
                # terminator; only the framing marker is being relocated.
                output.append(line[:marker_start] + newline)
                output.append(active_close + newline)
                in_cdata = False
                current_field = None
                active_close = None
                repairs += 1
                continue

        output.append(raw_line)

    return "".join(output), repairs


def has_unclosed_native_cdata(text: str) -> bool:
    """Return whether native text ends while a multiline CDATA field is open."""

    if not isinstance(text, str):
        return False

    in_cdata = False
    active_close = None
    for raw_line in text.splitlines():
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        if in_cdata:
            if line.strip() == active_close:
                in_cdata = False
                active_close = None
            continue

        cdata_start, cdata_open, cdata_close = _cdata_marker_in_line(line)
        if cdata_start == -1:
            continue
        cdata_tail = line[cdata_start + len(cdata_open) :]
        active_close = cdata_close
        in_cdata = not cdata_tail.rstrip().endswith(cdata_close)

    return in_cdata


@dataclass(frozen=True)
class NativeToolBlock:
    """A complete native tool block, including its source span."""

    start: int
    end: int
    tool_name: str
    body: str


def _find_nested_native_opener(
    text: str, start: int, profile=None, *, allow_boundary_decoration: bool = False
) -> Optional[int]:
    """Find a nested native opener outside a multiline payload."""

    cursor = start
    in_cdata = False
    active_close = None

    while cursor <= len(text):
        line_end = text.find("\n", cursor)
        raw_line = text[cursor:] if line_end == -1 else text[cursor:line_end]
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line

        if not in_cdata and (cursor != start or start != 0):
            if (
                _is_native_tool_line(line, profile)
                or (
                    allow_boundary_decoration
                    and _is_decorated_native_tool_line(line, profile)
                )
                or _is_native_checkpoint_line(line, profile)
                or _is_native_example_line(line, profile)
            ):
                return cursor

        if in_cdata:
            if line.strip() == active_close:
                in_cdata = False
                active_close = None
        else:
            cdata_start, cdata_open, cdata_close = _cdata_marker_in_line(line)
            if cdata_start != -1:
                cdata_tail = line[cdata_start + len(cdata_open):]
                if not cdata_tail.rstrip().endswith(cdata_close):
                    in_cdata = True
                    active_close = cdata_close

        if line_end == -1:
            break
        cursor = line_end + 1

    return None


def _find_close_line(
    text: str,
    start: int,
    profile=None,
    *,
    allow_boundary_decoration: bool = False,
) -> Optional[Tuple[int, int]]:
    """Find the active profile's standalone close line outside CDATA."""

    close_marker = _tool_close_marker(profile)

    cursor = start
    in_cdata = False
    active_close = None

    while cursor <= len(text):
        line_end = text.find("\n", cursor)
        raw_line = text[cursor:] if line_end == -1 else text[cursor:line_end]
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line

        decorated_close = (
            allow_boundary_decoration
            and line.startswith(close_marker)
            and _is_boundary_decoration(line[len(close_marker) :])
        )
        if not in_cdata and (line == close_marker or decorated_close):
            return cursor, cursor + len(raw_line)

        if (
            (cursor != start or start != 0)
            and not in_cdata
            and (
                _is_native_tool_line(line, profile)
                or (
                    allow_boundary_decoration
                    and _is_decorated_native_tool_line(line, profile)
                )
                or _is_native_checkpoint_line(line, profile)
                or _is_native_example_line(line, profile)
            )
        ):
            # A second native opener before the current block closes is
            # malformed nesting. Do not let the compatibility scanner execute
            # the inner tool as if it were an independent response.
            return None

        if in_cdata:
            # Multiline CDATA closes only on its standalone terminator line.
            # Literal CDATA-like text in source/data must not end the native block.
            if line.strip() == active_close:
                in_cdata = False
                active_close = None
        else:
            cdata_start, cdata_open, cdata_close = _cdata_marker_in_line(line)
            cdata_tail = (
                line[cdata_start + len(cdata_open) :]
                if cdata_start != -1
                else ""
            )
            if cdata_start != -1 and not cdata_tail.rstrip().endswith(cdata_close):
                in_cdata = True
                active_close = cdata_close

        if line_end == -1:
            break
        cursor = line_end + 1

    return None


def find_native_close_line(
    text: str, start: int = 0, profile=None
) -> Optional[Tuple[int, int]]:
    """Return a strict standalone native close-line span outside CDATA.

    This shared boundary helper is used by both complete-block detection and
    incremental checkpoint collection so a close marker cannot be accepted by
    one path and rejected by the other.
    """

    return _find_close_line(text, start, profile)


def find_native_near_miss_tool(
    text: str,
    valid_tool_names=None,
    *,
    profile=None,
) -> Optional[tuple[str, str]]:
    """Find a declared tool opener that is bounded but misframed.

    This is diagnostic-only. It never returns an executable block; callers may
    use the result to enqueue grammar feedback instead of forwarding a
    tool-shaped near miss as ordinary assistant text.
    """

    if not isinstance(text, str):
        return None

    marker = _tool_open_marker(profile)
    names = sorted({str(name).strip() for name in (valid_tool_names or ()) if str(name).strip()})
    for tool_name in names:
        opener = re.compile(rf"{re.escape(marker)}[ \t]+{re.escape(tool_name)}(?=[ \t\r\n])")
        for match in opener.finditer(text):
            line_start = text.rfind("\n", 0, match.start()) + 1
            prefix = text[line_start : match.start()]
            if not prefix or _is_boundary_decoration(prefix):
                continue

            line_end = text.find("\n", match.end())
            if line_end < 0:
                continue
            close = find_native_close_line(text, line_end + 1, profile=profile)
            if close is None:
                continue
            body = text[line_end + 1 : close[0]]
            if not re.search(r"(?m)^\s*[A-Za-z0-9_.\[\]]+\s*=", body):
                continue
            return tool_name, "tool opener was not framed at a valid grammar boundary"

    return None


def find_native_standalone_boundary_near_miss_block(
    text: str,
    valid_tool_names=None,
    *,
    profile=None,
) -> Optional[NativeToolBlock]:
    """Return a complete block whose only framing defect is an attached opener.

    This helper is diagnostic/recovery-only. find_native_tool_block remains the
    authoritative strict parser and continues to reject attached openers.
    Callers that choose to recover this candidate must still run the normal body
    parser and tool-schema validation before execution/emission.
    """

    if not isinstance(text, str):
        return None

    marker = _tool_open_marker(profile)
    names = sorted(
        {
            str(name).strip()
            for name in (valid_tool_names or ())
            if str(name).strip()
        }
    )
    best: Optional[NativeToolBlock] = None
    for tool_name in names:
        opener = re.compile(
            rf"{re.escape(marker)}[ \t]+{re.escape(tool_name)}[ \t]*\r?$",
            re.MULTILINE,
        )
        for match in opener.finditer(text):
            line_start = text.rfind("\n", 0, match.start()) + 1
            prefix = text[line_start : match.start()]
            if not prefix or _is_boundary_decoration(prefix):
                continue

            line_end = text.find("\n", match.end())
            if line_end < 0:
                continue
            close = find_native_close_line(text, line_end + 1, profile=profile)
            if close is None:
                continue
            body = text[line_end + 1 : close[0]]
            if not re.search(r"(?m)^\s*[A-Za-z0-9_.\[\]]+\s*=", body):
                continue

            candidate = NativeToolBlock(
                start=match.start(),
                end=close[1],
                tool_name=tool_name,
                body=body,
            )
            if best is None or candidate.start < best.start:
                best = candidate
            break
    return best


def find_native_missing_opener_near_miss(
    text: str,
    valid_tool_names=None,
    *,
    profile=None,
) -> Optional[tuple[str, str]]:
    """Find a complete Unicode-frame-shaped candidate missing only ``⟶``.

    This is diagnostic-only.  A model can concatenate explanatory prose and
    ``tool <declared-name>`` after a think-only fallback, while preserving the
    assignments and the ``⟵`` close line.  That text is not executable because
    it lacks the active profile's opener.  Recognize the bounded shape only so
    callers can request a clean re-emission instead of leaking it as prose.
    """

    if (
        not isinstance(text, str)
        or not getattr(profile, "uses_unicode_frame_boundary", False)
    ):
        return None

    marker = _tool_open_marker(profile)
    marker_prefix = marker[:-len("tool")] if marker.endswith("tool") else marker
    names = sorted({str(name).strip() for name in (valid_tool_names or ()) if str(name).strip()})
    for tool_name in names:
        # The missing marker may follow punctuation in a prose sentence, as in
        # ``... clean block.tool read_files``.  Do not match inside an
        # identifier, and leave a correctly marked opener to the normal parser.
        opener = re.compile(
            rf"(?<![A-Za-z0-9_])tool[ \t]+{re.escape(tool_name)}[ \t]*\r?\n"
        )
        for match in opener.finditer(text):
            if text[max(0, match.start() - len(marker_prefix)) : match.start()] == marker_prefix:
                continue
            close = find_native_close_line(text, match.end(), profile=profile)
            if close is None:
                continue
            body = text[match.end() : close[0]]
            if not re.search(r"(?m)^\s*[A-Za-z0-9_.\[\]]+\s*=", body):
                continue
            return tool_name, "tool opener is missing the required Unicode frame marker"

    return None


def find_native_missing_opener_near_miss_block(
    text: str,
    valid_tool_names=None,
    *,
    profile=None,
) -> Optional[NativeToolBlock]:
    """Return a safely bounded block whose only defect is a missing opener.

    This recovery helper is deliberately narrower than
    :func:`find_native_missing_opener_near_miss`: the ``tool <name>`` line must
    begin at a response line boundary, the tool must be declared, the body
    must contain assignment syntax, and the active close marker must be
    standalone.  Callers must still pass the recovered body through the
    normal grammar and schema validation before emitting or executing it.
    """

    if (
        not isinstance(text, str)
        or not getattr(profile, "uses_unicode_frame_boundary", False)
    ):
        return None

    marker = _tool_open_marker(profile)
    names = sorted({str(name).strip() for name in (valid_tool_names or ()) if str(name).strip()})
    for tool_name in names:
        opener = re.compile(
            rf"(?m)^tool[ \t]+{re.escape(tool_name)}[ \t]*\r?$"
        )
        for match in opener.finditer(text):
            marker_prefix = marker[:-len("tool")] if marker.endswith("tool") else ""
            if marker_prefix and text[max(0, match.start() - len(marker_prefix)) : match.start()] == marker_prefix:
                continue
            close = find_native_close_line(text, match.end(), profile=profile)
            if close is None:
                continue
            body = text[match.end() : close[0]]
            if not re.search(r"(?m)^\s*[A-Za-z0-9_.\[\]]+\s*=", body):
                continue
            return NativeToolBlock(
                start=match.start(),
                end=close[1],
                tool_name=tool_name,
                body=body,
            )

    return None


def find_legacy_tool_request_near_miss(
    text: str,
    valid_tool_names=None,
) -> Optional[tuple[str, str]]:
    """Find an executable-looking legacy ``<tool requests>`` wrapper.

    The legacy wrapper is not an executable BackendOS grammar.  This helper is
    deliberately diagnostic-only: it recognizes only a complete JSON object
    with the historical ``name`` + object ``input`` shape, and only when the
    requested name is one of the tools declared for the current request.
    Callers can therefore feed the provider a grammar correction without ever
    executing or forwarding the legacy block as a client-owned tool call.
    """

    if not isinstance(text, str):
        return None

    names = {
        str(name).strip()
        for name in (valid_tool_names or ())
        if str(name).strip()
    }
    if not names:
        return None

    opener = re.compile(r"<tool[ \t]+requests[ \t]*>", re.IGNORECASE)
    closer = re.compile(r"</tool[ \t]*>", re.IGNORECASE)
    for open_match in opener.finditer(text):
        close_match = closer.search(text, open_match.end())
        if close_match is None:
            continue
        payload_text = text[open_match.end() : close_match.start()].strip()
        if not payload_text.startswith("{"):
            continue
        try:
            payload = json.loads(payload_text)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        tool_name = payload.get("name")
        tool_input = payload.get("input")
        if not isinstance(tool_name, str) or tool_name not in names:
            continue
        if not isinstance(tool_input, dict):
            continue
        return (
            tool_name,
            "legacy <tool requests> wrapper is not the active native grammar; "
            "the request was not executed",
        )

    return None


def _find_example_close_line(
    text: str, start: int, profile=None
) -> Optional[Tuple[int, int]]:
    """Find an example/comment close while ignoring nested native examples.

    The active example marker is raw text, so prompt examples may contain
    complete active tool blocks. Those inner blocks must not terminate the
    outer comment span.
    """

    cursor = start
    in_cdata = False
    active_close = None
    nested_native_blocks = 0

    while cursor <= len(text):
        line_end = text.find("\n", cursor)
        raw_line = text[cursor:] if line_end == -1 else text[cursor:line_end]
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line

        if not in_cdata:
            if line == _tool_close_marker(profile):
                if nested_native_blocks:
                    nested_native_blocks -= 1
                else:
                    return cursor, cursor + len(raw_line)
            elif _is_native_tool_line(line, profile) or _is_native_checkpoint_line(
                line, profile
            ):
                nested_native_blocks += 1
        elif line.strip() == active_close:
            in_cdata = False
            active_close = None

        if not in_cdata:
            cdata_start, cdata_open, cdata_close = _cdata_marker_in_line(line)
            cdata_tail = (
                line[cdata_start + len(cdata_open) :]
                if cdata_start != -1
                else ""
            )
            if cdata_start != -1 and not cdata_tail.rstrip().endswith(cdata_close):
                in_cdata = True
                active_close = cdata_close

        if line_end == -1:
            break
        cursor = line_end + 1

    return None


def find_native_example_block(
    text: str, start_index: int = 0, profile=None
) -> Optional[Tuple[int, int]]:
    """Return the source span of the first complete profile raw block."""

    opener = _native_example_open_pattern(profile).search(text, start_index)
    if opener is None:
        return None

    close = _find_example_close_line(text, opener.end(), profile)
    if close is None:
        return None
    return opener.start(), close[1]


def find_native_tool_block(
    text: str, start_index: int = 0, profile=None
) -> Optional[NativeToolBlock]:
    """Return the first complete native tool block at/after ``start_index``."""

    cursor = start_index
    tool_open = _native_tool_open_pattern(profile)
    decorated_tool_open = (
        _native_decorated_tool_open_pattern(profile)
        if getattr(profile, "uses_unicode_frame_boundary", False)
        else None
    )
    while True:
        opener = tool_open.search(text, cursor)
        decorated_opener = (
            decorated_tool_open.search(text, cursor)
            if decorated_tool_open is not None
            else None
        )
        example = _native_example_open_pattern(profile).search(text, cursor)
        think = _THINK_OPEN.search(text, cursor)
        first_candidate = min(
            (
                candidate
                for candidate in (opener, decorated_opener, example)
                if candidate is not None
            ),
            key=lambda candidate: candidate.start(),
            default=None,
        )
        if think is not None and (
            first_candidate is None or think.start() < first_candidate.start()
        ):
            closer = _THINK_CLOSE.search(text, think.end())
            if closer is None:
                return None
            cursor = closer.end()
            continue

        chosen_opener = min(
            (candidate for candidate in (opener, decorated_opener) if candidate),
            key=lambda candidate: candidate.start(),
            default=None,
        )
        if example is None or (
            chosen_opener is not None and chosen_opener.start() < example.start()
        ):
            break

        example_close = _find_example_close_line(text, example.end(), profile)
        if example_close is None:
            return None
        cursor = example_close[1]

    if chosen_opener is None:
        return None

    decorated = chosen_opener is decorated_opener
    close = _find_close_line(
        text,
        chosen_opener.end(),
        profile,
        allow_boundary_decoration=decorated,
    )
    if close is None:
        return None

    close_start, close_end = close
    return NativeToolBlock(
        start=chosen_opener.start(),
        end=close_end,
        tool_name=(
            chosen_opener.group("native_decorated_name")
            if decorated
            else chosen_opener.group(1)
        ).strip(),
        body=text[chosen_opener.end():close_start],
    )


def _direct_opener_is_inside_example(text: str, index: int, profile=None) -> bool:
    """Keep direct-marker compatibility from executing text inside examples."""

    cursor = 0
    while True:
        example = _native_example_open_pattern(profile).search(text, cursor)
        if example is None or example.start() > index:
            return False
        close = _find_example_close_line(text, example.end(), profile)
        if close is None:
            return True
        if example.start() <= index < close[1]:
            return True
        cursor = close[1]


def find_native_compat_tool_block(
    text: str,
    start_index: int = 0,
    valid_tool_names=None,
    *,
    profile=None,
) -> Optional[NativeToolBlock]:
    """Find a strict block or a bounded legacy ``:::tool_name`` block.

    Some providers omit the literal ``tool`` token and emit
    ``:::ask_user_question``. Treat that form as a compatibility alias only
    when the name is declared by the current request. Prose and examples stay
    inert, and the returned source span remains unchanged so stream offsets do
    not drift.
    """

    strict = find_native_tool_block(text, start_index, profile)
    if _tool_open_marker(profile) != ":::tool":
        if strict is None and getattr(profile, "uses_unicode_frame_boundary", False):
            # Compatibility fallback: if a provider outputs standard :::tool markers under unicode_frame_v1,
            # allow standard native block parsing rather than silently ignoring the tool call.
            strict = find_native_tool_block(text, start_index, profile=None)
        return strict
    valid_names = {str(name) for name in (valid_tool_names or ())}
    valid_names.difference_update({"tool", "checkpoint"})
    if not valid_names:
        return strict

    direct_match = None
    for candidate in _NATIVE_DIRECT_TOOL_OPEN.finditer(text, start_index):
        if candidate.group(1) not in valid_names:
            continue
        if _direct_opener_is_inside_example(text, candidate.start(), profile):
            continue
        if _is_inside_think(text, candidate.start()):
            continue
        direct_match = candidate
        break

    strict_opener = _native_tool_open_pattern(profile).search(text, start_index)
    if (
        strict is None
        and strict_opener is not None
        and (direct_match is None or strict_opener.start() < direct_match.start())
    ):
        # An earlier strict block is incomplete/malformed. The later direct
        # opener is inside that malformed response and must not be executed.
        return None

    if direct_match is None or (strict is not None and strict.start <= direct_match.start()):
        return strict

    close = _find_close_line(text, direct_match.end(), profile)
    if close is None:
        return None
    close_start, close_end = close
    return NativeToolBlock(
        start=direct_match.start(),
        end=close_end,
        tool_name=direct_match.group(1),
        body=text[direct_match.end():close_start],
    )


def iter_native_tool_blocks(
    text: str, valid_tool_names=None, *, profile=None
) -> Iterator[NativeToolBlock]:
    """Yield strict and, when bounded, compatibility native blocks in order."""

    cursor = 0
    while cursor < len(text):
        block = find_native_compat_tool_block(
            text,
            cursor,
            valid_tool_names,
            profile=profile,
        )
        if block is None:
            return
        yield block
        cursor = block.end


def find_unclosed_native_tool(text: str, valid_tool_names=None, *, profile=None):
    """Return an unclosed strict/direct declared tool opener, if present."""

    if not isinstance(text, str):
        return None

    strict_candidate = None
    tool_open = _native_tool_open_pattern(profile)
    for opener in tool_open.finditer(text):
        if _is_inside_think(text, opener.start()):
            continue
        complete = find_native_tool_block(text, opener.start(), profile)
        if complete is not None and complete.start == opener.start():
            continue
        nested_start = _find_nested_native_opener(text, opener.end(), profile)
        body_end = nested_start if nested_start is not None else len(text)
        strict_candidate = (
            opener.start(),
            opener.group(1).strip(),
            text[opener.end():body_end],
        )
        break

    valid_names = {str(name) for name in (valid_tool_names or ())}
    valid_names.difference_update({"tool", "checkpoint"})
    direct_candidate = None
    if valid_names and _tool_open_marker(profile) == ":::tool":
        for opener in _NATIVE_DIRECT_TOOL_OPEN.finditer(text):
            if opener.group(1) not in valid_names:
                continue
            if _direct_opener_is_inside_example(text, opener.start(), profile):
                continue
            if _is_inside_think(text, opener.start()):
                continue
            if _find_close_line(text, opener.end(), profile) is None:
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
                and not _direct_opener_is_inside_example(text, partial.start(), profile)
                and not _is_inside_think(text, partial.start())
            ):
                direct_candidate = (partial.start(), partial.group("name"), "")

    candidate = strict_candidate
    if direct_candidate is not None and (
        candidate is None or direct_candidate[0] < candidate[0]
    ):
        candidate = direct_candidate
    return candidate[1:] if candidate is not None else None


def classify_unclosed_native_tool_boundary(block_body: str, *, profile=None) -> str:
    """Classify the outer-boundary failure without inspecting field payloads."""

    if not isinstance(block_body, str):
        return "missing_close"

    tool_close_marker = _tool_close_marker(profile)
    in_cdata = False
    active_cdata_close = None
    for raw_line in block_body.splitlines():
        line = raw_line.strip()
        if in_cdata:
            if line == active_cdata_close:
                in_cdata = False
                active_cdata_close = None
            continue

        if line.startswith(tool_close_marker):
            return "attached_close" if line != tool_close_marker else "missing_close"

        marker_start, marker_open, marker_close = _cdata_marker_in_line(raw_line)
        if marker_start >= 0:
            cdata_tail = raw_line[marker_start + len(marker_open) :]
            if not cdata_tail.rstrip().endswith(marker_close):
                in_cdata = True
                active_cdata_close = marker_close

    return "missing_close"


def has_unclosed_native_block(
    text: str, valid_tool_names=None, *, profile=None
) -> bool:
    """Return whether an executable native block opener lacks a close line.

    ``example_open_marker`` frames inert prompt/documentation text.  It remains
    meaningful to the scanner so a complete example can shield nested tool
    syntax, but an incomplete example must never be promoted into an
    executable recovery condition.  In particular, a model using the example
    marker as an ordinary prose heading must not trigger a follow-up task.
    """

    if find_unclosed_native_tool(text, valid_tool_names, profile=profile) is not None:
        return True

    cursor = 0
    while cursor < len(text):
        tool_open = _native_tool_open_pattern(profile).search(text, cursor)
        checkpoint_open = _native_checkpoint_open_pattern(profile).search(text, cursor)
        candidates = [match for match in (tool_open, checkpoint_open) if match]
        if not candidates:
            return bool(
                _native_tool_partial_open_pattern(profile).search(text, cursor)
                or _native_checkpoint_partial_open_pattern(profile).search(
                    text, cursor
                )
            )

        opener = min(candidates, key=lambda match: match.start())
        close = _find_close_line(text, opener.end(), profile)
        if close is None:
            return True
        cursor = close[1]

    return bool(
        _native_tool_partial_open_pattern(profile).search(text)
        or _native_checkpoint_partial_open_pattern(profile).search(text)
    )
