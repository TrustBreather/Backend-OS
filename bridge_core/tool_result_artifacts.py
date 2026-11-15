"""Durable, mechanical storage for oversized client tool results.

This module deliberately does not decide which part a model needs.  It only
stores the complete result, writes an ordered manifest, and returns a short
pointer suitable for a browser composer.  The model may then use one of its
declared read capabilities to inspect the manifest or any part.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from jobs.artifacts import artifacts_dir

# The reference ChatGPT Web Instant composer boundary is 211,256 characters.
# Keep a margin for the surrounding turn envelope; this is a transport guard,
# not a model/context heuristic.
CHATGPT_TOOL_RESULT_INLINE_CHAR_LIMIT = 180_000
CHATGPT_TOOL_RESULT_PART_BYTES = 120_000
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class ToolResultArtifact:
    artifact_id: str
    manifest_path: Path
    total_chars: int
    total_bytes: int
    part_count: int

    @property
    def pointer_prompt(self) -> str:
        """Return the only provider-visible content for the large result."""

        return (
            "[BACKENDOS OVERSIZED TOOL RESULT]\n"
            "The complete tool result was stored without summarization. "
            "BackendOS will not choose or fetch a part automatically.\n"
            f"manifest_path={self.manifest_path.resolve()}\n"
            f"artifact_id={self.artifact_id}\n"
            f"parts={self.part_count}\n"
            f"total_chars={self.total_chars}\n"
            f"total_bytes={self.total_bytes}\n"
            "If the current task needs the result, use the active declared "
            "read/file tool to read the manifest first, then choose any part "
            "by its exact path. Otherwise continue without reading it.\n"
            "[END BACKENDOS OVERSIZED TOOL RESULT]"
        )


def _safe_storage_job_id(job_id: str | None) -> str:
    """Use a valid, stable artifact bucket without trusting provider IDs."""

    candidate = str(job_id or "").strip()
    if _SAFE_ID.fullmatch(candidate):
        return candidate
    return "mcp_default_session"


def _write_atomic(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _utf8_parts(data: bytes, part_bytes: int) -> Iterable[bytes]:
    """Yield UTF-8 byte chunks without cutting through a code point."""

    if part_bytes <= 0:
        raise ValueError("part_bytes must be positive")
    start = 0
    while start < len(data):
        end = min(start + part_bytes, len(data))
        while end > start and end < len(data) and (data[end] & 0xC0) == 0x80:
            end -= 1
        if end == start:
            # A single UTF-8 code point cannot exceed the configured bound in
            # practice, but never loop forever if a caller supplies a tiny
            # bound or malformed input.
            end = min(start + part_bytes, len(data))
            while end < len(data) and (data[end] & 0xC0) == 0x80:
                end += 1
        yield data[start:end]
        start = end


def write_large_tool_result_artifact(
    content: str,
    *,
    request_id: str,
    tool_call_ids: Iterable[str] = (),
    job_id: str | None = None,
    part_bytes: int = CHATGPT_TOOL_RESULT_PART_BYTES,
) -> ToolResultArtifact:
    """Persist one complete oversized result and its ordered part manifest."""

    text = str(content or "")
    encoded = text.encode("utf-8")
    storage_job_id = _safe_storage_job_id(job_id)
    artifact_id = (
        f"chatgpt_tool_result_{re.sub(r'[^A-Za-z0-9_-]', '-', str(request_id or 'req'))}"
        f"_{uuid.uuid4().hex[:10]}"
    )
    group_dir = artifacts_dir(storage_job_id) / "chatgpt-tool-results" / artifact_id
    group_dir.mkdir(parents=True, exist_ok=False)

    parts = []
    try:
        raw_parts = list(_utf8_parts(encoded, int(part_bytes)))
        for index, raw_part in enumerate(raw_parts, start=1):
            part_name = f"part-{index:04d}-of-{len(raw_parts):04d}.txt"
            part_path = group_dir / part_name
            _write_atomic(part_path, raw_part)
            part_text = raw_part.decode("utf-8")
            parts.append(
                {
                    "index": index,
                    "path": str(part_path.resolve()),
                    "bytes": len(raw_part),
                    "chars": len(part_text),
                    "sha256": hashlib.sha256(raw_part).hexdigest(),
                }
            )

        manifest = {
            "schema": "backendos.tool_result_artifact.v1",
            "artifact_id": artifact_id,
            "source": "chatgpt_tool_result",
            "request_id": str(request_id or ""),
            "tool_call_ids": [str(value) for value in tool_call_ids if str(value)],
            "encoding": "utf-8",
            "total_chars": len(text),
            "total_bytes": len(encoded),
            "content_sha256": hashlib.sha256(encoded).hexdigest(),
            "part_count": len(parts),
            "parts": parts,
            "reconstruction": "concatenate parts in ascending index order",
        }
        manifest_path = group_dir / "manifest.json"
        _write_atomic(
            manifest_path,
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    except Exception:
        # The group was created by this call and is incomplete; do not leave a
        # manifest that advertises a partial result.  The original caller keeps
        # its inline payload when this function raises.
        for child in group_dir.glob("*"):
            try:
                child.unlink()
            except OSError:
                pass
        try:
            group_dir.rmdir()
            group_dir.parent.rmdir()
        except OSError:
            pass
        raise

    return ToolResultArtifact(
        artifact_id=artifact_id,
        manifest_path=manifest_path,
        total_chars=len(text),
        total_bytes=len(encoded),
        part_count=len(parts),
    )
