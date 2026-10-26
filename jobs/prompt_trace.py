"""Durable sidecar storage for sanitized prompt-boundary diagnostics."""

import json
import os
import pathlib
import re
from typing import Any, Mapping

from core.config import BASE_DIR


PROMPT_TRACE_DIR = BASE_DIR / "swarm" / "prompt-traces"
_SAFE_TRACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def prompt_trace_path(request_id: str) -> pathlib.Path:
    """Return the sidecar path for one validated request identifier."""

    if not isinstance(request_id, str) or not _SAFE_TRACE_ID.fullmatch(request_id):
        raise ValueError("invalid prompt trace request_id")
    return PROMPT_TRACE_DIR / f"{request_id}.json"


def write_prompt_trace(request_id: str, event: Mapping[str, Any]) -> str:
    """Atomically persist one already-sanitized prompt trace event.

    The caller owns redaction: this store never receives raw prompt text or
    tool schemas. The returned path is relative to BackendOS ``.gpt-agent`` so
    it can be correlated from ``bridge_debug.log`` without embedding a machine
    specific absolute path in the event.
    """

    if not isinstance(event, Mapping):
        raise TypeError("prompt trace event must be a mapping")

    path = prompt_trace_path(request_id)
    PROMPT_TRACE_DIR.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(
        dict(event),
        ensure_ascii=True,
        sort_keys=True,
        indent=2,
    )

    try:
        temporary_path.write_text(payload + "\n", encoding="utf-8")
        temporary_path.replace(path)
    finally:
        try:
            if temporary_path.exists():
                temporary_path.unlink()
        except OSError:
            pass

    try:
        return path.relative_to(BASE_DIR).as_posix()
    except ValueError:
        # This should not happen while PROMPT_TRACE_DIR is derived from BASE_DIR,
        # but returning a stable path is safer than exposing an absolute path.
        return os.path.join("swarm", "prompt-traces", path.name).replace("\\", "/")
