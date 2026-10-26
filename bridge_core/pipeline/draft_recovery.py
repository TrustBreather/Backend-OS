"""Scoped, one-shot draft values for native grammar retry recovery."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re
import secrets
import threading
import time
from typing import Any, Callable, Iterable, Optional

from bridge_core.native_protocol import normalize_cdata_payload
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile

_CDATA_START = re.compile(
    r"^\s*([a-zA-Z0-9_.\[\]]+)\s*=\s*<!\[CDATA\[(.*)$"
)
_UNICODE_CDATA_START = re.compile(
    r"^\s*([a-zA-Z0-9_.\[\]]+)\s*=\s*「(.*)$"
)
_UNICODE_PATH = re.compile(
    r"^[A-Za-z0-9_]+(?:\[[0-9]+\])?(?:\.[A-Za-z0-9_]+(?:\[[0-9]+\])?)*$"
)
_OBJECT_SCOPE_OPEN = re.compile(r"^@@\+\s*(.+)$")
DRAFT_TOKEN_PREFIX = "@draft-"
_DRAFT_TOKEN = re.compile(
    rf"^{re.escape(DRAFT_TOKEN_PREFIX)}[0-9a-f]{{12}}$"
)


class DraftRecoveryError(ValueError):
    """Raised when a draft token cannot be safely resolved."""


@dataclass(frozen=True)
class ExtractedDraft:
    field_path: str
    value: str


@dataclass(frozen=True)
class DraftOffer:
    token: str
    field_path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class DraftPreview:
    """A resolved draft view whose tokens have not been consumed yet."""

    original: Any
    resolved: Any
    was_json: bool
    tool_name: str
    owner_tab_id: int
    parent_tab_id: Optional[int]
    offers: tuple[DraftOffer, ...]

    def output(self) -> Any:
        if not self.offers:
            return self.original
        if self.was_json:
            return json.dumps(self.resolved, ensure_ascii=False, separators=(",", ":"))
        return self.resolved


@dataclass
class _DraftRecord:
    token: str
    tool_name: str
    field_path: str
    owner_tab_id: int
    parent_tab_id: Optional[int]
    value: str
    sha256: str
    created_at: float
    expires_at: float


def extract_closed_cdata_drafts(
    block_body: str,
    *,
    include_incomplete: bool = False,
    syntax_version: str | None = None,
    include_unframed_unicode: bool = False,
    declared_fields: Iterable[str] | None = None,
) -> list[ExtractedDraft]:
    """Extract reusable CDATA assignments from a raw native block body.

    The scanner tracks native object-array scopes so each draft receives the
    same canonical argument path that the parser will produce. It does not
    repair malformed non-CDATA statements by default; those remain on the
    normal grammar feedback path. Unicode callers may opt in to
    schema-bound recovery of an unframed multiline assignment, while an
    unterminated or ambiguous value remains excluded unless explicitly
    requested by the unclosed-block path.
    """

    profile = resolve_native_grammar_profile(syntax_version)
    uses_unicode = profile.uses_unicode_batch_rules
    tool_close_marker = profile.tool_close_marker

    if (
            not isinstance(block_body, str)
            or (
                uses_unicode
                and "「" not in block_body
                and not (include_unframed_unicode and declared_fields)
            )
        or (
            not uses_unicode
            and "<![CDATA[" not in block_body
        )
    ):
        return []

    if uses_unicode:
        return _extract_unicode_cdata_drafts(
            block_body,
            include_incomplete=include_incomplete,
            include_unframed=include_unframed_unicode,
            declared_fields=declared_fields,
            tool_close_marker=tool_close_marker,
        )

    lines = block_body.split("\n")
    drafts: list[ExtractedDraft] = []
    current_object_scope: Optional[str] = None
    object_scope_stack: list[Optional[str]] = []
    array_context = False
    array_counters: dict[str, int] = {}

    def qualify_path(path: str) -> str:
        if not current_object_scope:
            return path
        scope_base = current_object_scope.split("[", 1)[0]
        if path.startswith(scope_base + "[") or path == scope_base:
            return path
        return f"{current_object_scope}.{path}"

    def advance_scope(line: str) -> bool:
        """Track only scope transitions needed to canonicalize CDATA paths."""

        nonlocal current_object_scope, array_context
        if line == "@@end":
            if array_context:
                array_context = False
            elif object_scope_stack:
                current_object_scope = object_scope_stack.pop()
            return True

        match = _OBJECT_SCOPE_OPEN.match(line)
        if match is None:
            if line.startswith("@@"):
                array_context = True
            return False

        tail = match.group(1).strip()
        key_part = tail.split("=", 1)[0].strip()
        # @@+ array.field = prefix is a factored object array, not an object
        # scope. Its items cannot contain CDATA in Beta grammar.
        if "=" in tail and "." in key_part:
            array_context = True
            return True

        base_path = key_part[:-2] if key_part.endswith("[]") else key_part
        base_path = qualify_path(base_path)
        object_scope_stack.append(current_object_scope)
        index = array_counters.get(base_path, -1) + 1
        array_counters[base_path] = index
        current_object_scope = f"{base_path}[{index}]"
        array_context = False
        return True

    index = 0
    while index < len(lines):
        match = _CDATA_START.match(lines[index])
        if match is None:
            advance_scope(lines[index].strip())
            index += 1
            continue

        field_path = qualify_path(match.group(1))
        first_value = match.group(2)
        if "]]>" in first_value:
            value, _ = first_value.rsplit("]]>", 1)
            drafts.append(ExtractedDraft(field_path=field_path, value=value))
            index += 1
            continue

        buffer = [first_value]
        cursor = index + 1
        closed = False
        while cursor < len(lines):
            current = lines[cursor]
            if current.strip() == "]]>":
                buffer.append("")
                closed = True
                break
            buffer.append(current)
            cursor += 1

        if closed:
            drafts.append(
                ExtractedDraft(
                    field_path=field_path,
                    value=normalize_cdata_payload("\n".join(buffer)),
                )
            )
            index = cursor + 1
        else:
            if include_incomplete:
                # A final standalone ::: belongs to the malformed outer tool
                # block, not to the CDATA payload. Preserve all other content
                # verbatim so the feedback token can restore the exact draft
                # while the model repairs the missing CDATA terminator.
                incomplete_lines = list(buffer)
                while incomplete_lines and not incomplete_lines[-1].strip():
                    incomplete_lines.pop()
                if incomplete_lines and incomplete_lines[-1].strip() == tool_close_marker:
                    incomplete_lines.pop()
                drafts.append(
                    ExtractedDraft(
                        field_path=field_path,
                        value=normalize_cdata_payload("\n".join(incomplete_lines)),
                    )
                )
            index = cursor

    return drafts


def _extract_unicode_cdata_drafts(
    block_body: str,
    *,
    include_incomplete: bool = False,
    include_unframed: bool = False,
    declared_fields: Iterable[str] | None = None,
    tool_close_marker: str = ":::",
) -> list[ExtractedDraft]:
    """Extract fullwidth multiline drafts while tracking Unicode array scopes."""

    lines = block_body.split("\n")
    drafts: list[ExtractedDraft] = []
    frames: list[dict[str, Any]] = []
    array_counters: dict[str, int] = {}
    known_fields = {
        str(field).strip()
        for field in (declared_fields or ())
        if str(field).strip()
    }

    def qualify(path: str) -> str:
        if not frames:
            return path
        frame = frames[-1]
        if frame.get("kind") != "object" or not frame.get("item"):
            return path
        return f"{frame['item']}.{path}"

    def start_item(line: str) -> str | None:
        if not frames or not line.startswith("＋"):
            return None
        frame = frames[-1]
        array_path = frame["path"]
        item_index = array_counters.get(array_path, 0)
        array_counters[array_path] = item_index + 1
        item_path = f"{array_path}[{item_index}]"
        if line == "＋":
            frame["item"] = item_path
            frame["kind"] = "object"
            return item_path
        if line == "＋＠":
            frame["item"] = item_path
            frame["kind"] = "array"
            array_counters[item_path] = 0
            frames.append({"path": item_path, "item": None, "kind": None})
            return item_path
        frame["item"] = item_path
        frame["kind"] = "scalar"
        return item_path

    def advance_scope(line: str) -> None:
        if line == "－":
            if frames:
                frames.pop()
            return
        if line.startswith("＋"):
            start_item(line)
            return
        if "=" not in line:
            return
        path, raw_value = line.split("=", 1)
        path = path.strip()
        if raw_value.strip() == "＠":
            qualified = qualify(path)
            array_counters[qualified] = 0
            frames.append({"path": qualified, "item": None, "kind": None})

    def declared_assignment(line: str) -> tuple[str, str] | None:
        if "=" not in line:
            return None
        path, raw_value = line.split("=", 1)
        path = path.strip()
        if not _UNICODE_PATH.fullmatch(path):
            return None
        qualified = qualify(path)
        if path not in known_fields and qualified not in known_fields:
            return None
        return qualified, raw_value.strip()

    def recover_unframed_assignment(
        index: int,
        field_path: str,
        first_value: str,
    ) -> tuple[ExtractedDraft, int] | None:
        cursor = index + 1
        continuation: list[str] = []
        while cursor < len(lines):
            candidate = lines[cursor]
            stripped = candidate.strip()
            if stripped.startswith(tool_close_marker):
                # A close marker with trailing characters (for example
                # ``⟵Kn}]``) is an ambiguous outer-frame boundary. It must
                # never become part of a recovered field or a draft token.
                if stripped != tool_close_marker:
                    return None
                break
            if stripped in {"＋", "－"} or stripped.startswith("＋"):
                break
            assignment = declared_assignment(candidate)
            if assignment is not None:
                break
            continuation.append(candidate)
            cursor += 1
        if not continuation:
            return None
        if not any(line.strip() for line in continuation):
            return None
        value_lines = [first_value] if first_value else []
        value_lines.extend(continuation)
        return ExtractedDraft(field_path=field_path, value="\n".join(value_lines)), cursor

    def read_value(index: int, first_tail: str) -> tuple[str, int, bool]:
        buffer = [first_tail] if first_tail else []
        cursor = index + 1
        while cursor < len(lines):
            current = lines[cursor]
            if current.strip() == "」":
                buffer.append("")
                return normalize_cdata_payload("\n".join(buffer)), cursor + 1, True
            buffer.append(current)
            cursor += 1
        if include_incomplete:
            while buffer and not buffer[-1].strip():
                buffer.pop()
            if buffer and buffer[-1].strip() == tool_close_marker:
                buffer.pop()
            return normalize_cdata_payload("\n".join(buffer)), cursor, False
        return "", cursor, False

    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue

        if line.startswith("＋「"):
            item_path = start_item("＋")
            if item_path is not None:
                value, next_index, closed = read_value(
                    index,
                    line[len("＋「") :],
                )
                if closed or include_incomplete:
                    drafts.append(
                        ExtractedDraft(field_path=item_path, value=value)
                    )
                index = next_index
                continue

        match = _UNICODE_CDATA_START.match(lines[index])
        if match is None:
            if include_unframed:
                assignment = declared_assignment(lines[index])
                if assignment is not None:
                    recovered = recover_unframed_assignment(
                        index,
                        assignment[0],
                        assignment[1],
                    )
                    if recovered is not None:
                        draft, index = recovered
                        drafts.append(draft)
                        continue
            advance_scope(line)
            index += 1
            continue

        field_path = qualify(match.group(1))
        first_tail = match.group(2)
        # An inline close is malformed framing, not a safely recoverable
        # multiline field. Do not let it consume following assignments and
        # mint a token for the wrong field; continue scanning for a later
        # canonical Unicode multiline assignment.
        if first_tail.strip().endswith("」"):
            index += 1
            continue
        value, next_index, closed = read_value(index, first_tail)
        if closed or include_incomplete:
            drafts.append(ExtractedDraft(field_path=field_path, value=value))
        index = next_index

    return drafts


class DraftStore:
    """Thread-safe in-memory store for one-shot, owner-bound draft values."""

    def __init__(
        self,
        ttl_seconds: float = 600.0,
        max_draft_chars: int = 16 * 1024 * 1024,
        max_total_chars: int = 64 * 1024 * 1024,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.max_draft_chars = int(max_draft_chars)
        self.max_total_chars = int(max_total_chars)
        self._clock = clock
        self._records: dict[str, _DraftRecord] = {}
        self._lock = threading.RLock()

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def _purge_expired(self, now: Optional[float] = None) -> None:
        current = self._clock() if now is None else now
        expired = [
            token
            for token, record in self._records.items()
            if record.expires_at <= current
        ]
        for token in expired:
            self._records.pop(token, None)

    def register(
        self,
        extracted: Iterable[ExtractedDraft],
        *,
        tool_name: str,
        owner_tab_id: int,
        parent_tab_id: Optional[int] = None,
    ) -> list[DraftOffer]:
        """Register complete drafts and return prompt-safe token metadata."""

        candidates = list(extracted)
        if not candidates:
            return []

        now = self._clock()
        with self._lock:
            self._purge_expired(now)
            current_total = sum(len(record.value) for record in self._records.values())
            incoming_total = sum(len(item.value) for item in candidates)
            if any(len(item.value) > self.max_draft_chars for item in candidates):
                return []
            if current_total + incoming_total > self.max_total_chars:
                return []

            offers: list[DraftOffer] = []
            for item in candidates:
                token = f"{DRAFT_TOKEN_PREFIX}{secrets.token_hex(6)}"
                while token in self._records:
                    token = f"{DRAFT_TOKEN_PREFIX}{secrets.token_hex(6)}"
                digest = hashlib.sha256(item.value.encode("utf-8")).hexdigest()
                self._records[token] = _DraftRecord(
                    token=token,
                    tool_name=str(tool_name),
                    field_path=item.field_path,
                    owner_tab_id=int(owner_tab_id),
                    parent_tab_id=(
                        int(parent_tab_id) if parent_tab_id is not None else None
                    ),
                    value=item.value,
                    sha256=digest,
                    created_at=now,
                    expires_at=now + self.ttl_seconds,
                )
                offers.append(
                    DraftOffer(
                        token=token,
                        field_path=item.field_path,
                        sha256=digest,
                        size=len(item.value),
                    )
                )
            return offers

    def revoke(self, tokens: Iterable[str]) -> None:
        with self._lock:
            for token in tokens:
                self._records.pop(token, None)

    def _collect_tokens(
        self, value: Any, path: str = ""
    ) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        if isinstance(value, str) and _DRAFT_TOKEN.fullmatch(value):
            found.append((value, path))
        elif isinstance(value, dict):
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                found.extend(self._collect_tokens(child, child_path))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                child_path = f"{path}[{index}]"
                found.extend(self._collect_tokens(child, child_path))
        return found

    @staticmethod
    def _field_matches(record_field: str, actual_path: str) -> bool:
        # Draft paths are canonicalized from the original native block. A
        # leaf-name fallback would allow two same-named fields (for example
        # left.content and right.content) to silently exchange their values.
        return record_field == actual_path

    def _validate_references_locked(
        self,
        references: list[tuple[str, str]],
        *,
        tool_name: str,
        owner_tab_id: int,
        parent_tab_id: Optional[int],
    ) -> list[_DraftRecord]:
        self._purge_expired()
        records: list[_DraftRecord] = []
        seen: set[str] = set()
        for token, path in references:
            record = self._records.get(token)
            if record is None:
                raise DraftRecoveryError(f"draft token {token} is unknown or expired")
            if record.tool_name != str(tool_name):
                raise DraftRecoveryError(f"draft token {token} is not valid for this tool")
            if record.owner_tab_id != int(owner_tab_id):
                raise DraftRecoveryError(f"draft token {token} belongs to another session")
            if (
                record.parent_tab_id is not None
                and (
                    parent_tab_id is None
                    or record.parent_tab_id != int(parent_tab_id)
                )
            ):
                raise DraftRecoveryError(f"draft token {token} belongs to another parent session")
            if not self._field_matches(record.field_path, path):
                raise DraftRecoveryError(f"draft token {token} is not valid for field {path}")
            if token not in seen:
                seen.add(token)
                records.append(record)
        return records

    def inspect_json(
        self,
        tool_args: Any,
        *,
        tool_name: str,
        owner_tab_id: int,
        parent_tab_id: Optional[int] = None,
    ) -> list[DraftOffer]:
        """Validate draft references without consuming them.

        Schema feedback uses this read-only view to re-offer valid tokens when
        a required field or basic type fails before tool delivery.
        """
        if isinstance(tool_args, str):
            try:
                parsed = json.loads(tool_args)
            except (TypeError, ValueError, json.JSONDecodeError):
                return []
        else:
            parsed = tool_args

        references = self._collect_tokens(parsed)
        if not references:
            return []

        with self._lock:
            records = self._validate_references_locked(
                references,
                tool_name=tool_name,
                owner_tab_id=owner_tab_id,
                parent_tab_id=parent_tab_id,
            )
            return [
                DraftOffer(
                    token=record.token,
                    field_path=record.field_path,
                    sha256=record.sha256,
                    size=len(record.value),
                )
                for record in records
            ]

    def preview_json(
        self,
        tool_args: Any,
        *,
        tool_name: str,
        owner_tab_id: int,
        parent_tab_id: Optional[int] = None,
    ) -> DraftPreview:
        """Resolve draft values into a copy without consuming their tokens."""
        was_json = isinstance(tool_args, str)
        if was_json:
            try:
                parsed = json.loads(tool_args)
            except (TypeError, ValueError, json.JSONDecodeError):
                return DraftPreview(
                    original=tool_args,
                    resolved=tool_args,
                    was_json=True,
                    tool_name=str(tool_name),
                    owner_tab_id=int(owner_tab_id),
                    parent_tab_id=(int(parent_tab_id) if parent_tab_id is not None else None),
                    offers=(),
                )
        else:
            parsed = tool_args

        references = self._collect_tokens(parsed)
        if not references:
            return DraftPreview(
                original=tool_args,
                resolved=parsed,
                was_json=was_json,
                tool_name=str(tool_name),
                owner_tab_id=int(owner_tab_id),
                parent_tab_id=(int(parent_tab_id) if parent_tab_id is not None else None),
                offers=(),
            )

        with self._lock:
            records = self._validate_references_locked(
                references,
                tool_name=tool_name,
                owner_tab_id=owner_tab_id,
                parent_tab_id=parent_tab_id,
            )
            record_by_token = {record.token: record for record in records}
            resolved = deepcopy(parsed)

            def replace(value: Any, path: str = "") -> Any:
                if isinstance(value, str) and _DRAFT_TOKEN.fullmatch(value):
                    return record_by_token[value].value
                if isinstance(value, dict):
                    return {
                        key: replace(child, f"{path}.{key}" if path else str(key))
                        for key, child in value.items()
                    }
                if isinstance(value, list):
                    return [replace(child, f"{path}[{i}]") for i, child in enumerate(value)]
                return value

            resolved = replace(resolved)
            offers = tuple(
                DraftOffer(
                    token=record.token,
                    field_path=record.field_path,
                    sha256=record.sha256,
                    size=len(record.value),
                )
                for record in records
            )
            return DraftPreview(
                original=tool_args,
                resolved=resolved,
                was_json=was_json,
                tool_name=str(tool_name),
                owner_tab_id=int(owner_tab_id),
                parent_tab_id=(int(parent_tab_id) if parent_tab_id is not None else None),
                offers=offers,
            )

    def commit_preview(self, preview: DraftPreview) -> None:
        """Atomically consume exactly the tokens captured by a preview."""
        if not preview.offers:
            return
        with self._lock:
            self._purge_expired()
            for offer in preview.offers:
                record = self._records.get(offer.token)
                if record is None:
                    raise DraftRecoveryError(
                        f"draft token {offer.token} changed or expired before commit"
                    )
                if (
                    record.sha256 != offer.sha256
                    or record.tool_name != preview.tool_name
                    or record.owner_tab_id != preview.owner_tab_id
                    or record.parent_tab_id != preview.parent_tab_id
                    or record.field_path != offer.field_path
                ):
                    raise DraftRecoveryError(
                        f"draft token {offer.token} changed before commit"
                    )
            for offer in preview.offers:
                self._records.pop(offer.token, None)

    def resolve_json(
        self,
        tool_args: Any,
        *,
        tool_name: str,
        owner_tab_id: int,
        parent_tab_id: Optional[int] = None,
    ) -> Any:
        """Resolve exact draft scalar values atomically before delivery."""
        preview = self.preview_json(
            tool_args,
            tool_name=tool_name,
            owner_tab_id=owner_tab_id,
            parent_tab_id=parent_tab_id,
        )
        self.commit_preview(preview)
        return preview.output()


draft_store = DraftStore()
