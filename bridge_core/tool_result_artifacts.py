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
# Conservative Free/Luna guard. The pinned upstream browser budget is measured
# in tokens; this lower character guard intentionally leaves room for the
# hidden product reserve and the current-turn envelope. It applies only after
# the Electron DOM probe positively reports the Free profile.
CHATGPT_FREE_TOOL_RESULT_INLINE_CHAR_LIMIT = 32_000
# Keep a Free read-part below the lower inline guard even after the read tool's
# path/result wrapper is added to the continuation payload. UTF-8 bytes are a
# conservative upper bound for character count here.
CHATGPT_FREE_TOOL_RESULT_PART_BYTES = 20_000
CHATGPT_TOOL_RESULT_PART_BYTES = 120_000
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class ToolResultArtifact:
    artifact_id: str
    manifest_path: Path
    total_chars: int
    total_bytes: int
    part_count: int
    result_count: int = 1

    @property
    def pointer_prompt(self) -> str:
        """Return the only provider-visible content for the large result."""

        return (
            "[BACKENDOS OVERSIZED TOOL RESULT]\n"
            "The complete tool result was stored without summarization. "
            "BackendOS will not choose or fetch a part automatically.\n"
            f"manifest_path={self.manifest_path.resolve()}\n"
            f"artifact_id={self.artifact_id}\n"
            f"results={self.result_count}\n"
            f"parts={self.part_count}\n"
            f"total_chars={self.total_chars}\n"
            f"total_bytes={self.total_bytes}\n"
            "If the current task needs the result, use the active declared "
            "read/file tool to read the manifest first, select the needed "
            "tool_call_id, then choose its part by exact path. Otherwise "
            "continue without reading it.\n"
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


def _normalize_result_entries(entries: Iterable[dict]) -> list[dict]:
    normalized = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise TypeError("tool result artifact entries must be objects")
        normalized.append(
            {
                "index": int(entry.get("index") or index),
                "tool_call_id": str(
                    entry.get("tool_call_id") or entry.get("id") or ""
                ),
                "tool_name": str(entry.get("tool_name") or ""),
                "content": str(entry.get("content") or ""),
            }
        )
    if not normalized:
        raise ValueError("at least one tool result entry is required")
    return normalized


def write_large_tool_result_manifest(
    entries: Iterable[dict],
    *,
    request_id: str,
    job_id: str | None = None,
    part_bytes: int = CHATGPT_TOOL_RESULT_PART_BYTES,
) -> ToolResultArtifact:
    """Persist one request index with independently addressable tool results."""

    normalized_entries = _normalize_result_entries(entries)
    storage_job_id = _safe_storage_job_id(job_id)
    artifact_id = (
        f"chatgpt_tool_result_{re.sub(r'[^A-Za-z0-9_-]', '-', str(request_id or 'req'))}"
        f"_{uuid.uuid4().hex[:10]}"
    )
    group_dir = artifacts_dir(storage_job_id) / "chatgpt-tool-results" / artifact_id
    group_dir.mkdir(parents=True, exist_ok=False)

    manifest_results = []
    total_chars = 0
    total_bytes = 0
    total_parts = 0
    try:
        for result_index, entry in enumerate(normalized_entries, start=1):
            content = entry["content"]
            encoded = content.encode("utf-8")
            result_dir = group_dir / f"result-{result_index:04d}"
            result_dir.mkdir(parents=False, exist_ok=False)
            raw_parts = list(_utf8_parts(encoded, int(part_bytes))) or [b""]
            part_records = []
            for part_index, raw_part in enumerate(raw_parts, start=1):
                part_name = f"part-{part_index:04d}-of-{len(raw_parts):04d}.txt"
                part_path = result_dir / part_name
                _write_atomic(part_path, raw_part)
                part_text = raw_part.decode("utf-8")
                part_records.append(
                    {
                        "index": part_index,
                        "path": str(part_path.resolve()),
                        "bytes": len(raw_part),
                        "chars": len(part_text),
                        "sha256": hashlib.sha256(raw_part).hexdigest(),
                    }
                )

            manifest_results.append(
                {
                    "index": result_index,
                    "tool_call_id": entry["tool_call_id"],
                    "tool_name": entry["tool_name"],
                    "total_chars": len(content),
                    "total_bytes": len(encoded),
                    "content_sha256": hashlib.sha256(encoded).hexdigest(),
                    "part_count": len(part_records),
                    "parts": part_records,
                }
            )
            total_chars += len(content)
            total_bytes += len(encoded)
            total_parts += len(part_records)

        manifest = {
            "schema": "backendos.tool_result_artifact.v2",
            "artifact_id": artifact_id,
            "source": "chatgpt_tool_result",
            "request_id": str(request_id or ""),
            "tool_call_ids": [item["tool_call_id"] for item in normalized_entries],
            "encoding": "utf-8",
            "result_count": len(manifest_results),
            "total_chars": total_chars,
            "total_bytes": total_bytes,
            "part_count": total_parts,
            "results": manifest_results,
            "selection": (
                "select by tool_call_id; concatenate parts in ascending index order "
                "within the selected result"
            ),
        }
        manifest_path = group_dir / "manifest.json"
        _write_atomic(
            manifest_path,
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    except Exception:
        for child in group_dir.rglob("*"):
            if child.is_file():
                try:
                    child.unlink()
                except OSError:
                    pass
        for directory in sorted(
            (item for item in group_dir.rglob("*") if item.is_dir()),
            key=lambda item: len(item.parts),
            reverse=True,
        ):
            try:
                directory.rmdir()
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
        total_chars=total_chars,
        total_bytes=total_bytes,
        part_count=total_parts,
        result_count=len(manifest_results),
    )


def write_large_tool_result_artifact(
    content: str,
    *,
    request_id: str,
    tool_call_ids: Iterable[str] = (),
    job_id: str | None = None,
    part_bytes: int = CHATGPT_TOOL_RESULT_PART_BYTES,
) -> ToolResultArtifact:
    """Backward-compatible wrapper for one result entry."""

    return write_large_tool_result_manifest(
        [
            {
                "tool_call_id": next(
                    (str(value) for value in tool_call_ids if str(value)),
                    "",
                ),
                "content": str(content or ""),
            }
        ],
        request_id=request_id,
        job_id=job_id,
        part_bytes=part_bytes,
    )
