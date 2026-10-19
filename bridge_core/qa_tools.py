"""Backend-owned, read-oriented tools exposed to the QA reviewer."""

from __future__ import annotations

import json
import os
import pathlib
import re
import time
import copy
from typing import Any

from bridge_core.backend_tool_registry import backend_tool_registry
from bridge_core.native_protocol import iter_native_tool_blocks
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.parsers import parse_grammar_to_json


QA_INTERNAL_TOOL_NAMES = frozenset(
    {
        "run_command",
        "fs_list",
        "fs_read",
        "fs_search",
    }
)

# QA reviewers often need to inspect source files larger than the generic
# MCP preview, but returning unbounded file contents would overwhelm the model
# context. Keep this enlargement scoped to QA internal fs_read calls.
QA_FS_READ_DEFAULT_BYTES = 256 * 1024
QA_FS_READ_MAX_BYTES = 4 * 1024 * 1024

_THINK_BLOCK = re.compile(r"<think>[\s\S]*?(?:</think>|$)", re.IGNORECASE)
_XML_TOOL_CALL = re.compile(
    r"<call:(?P<name>[A-Za-z0-9_]+)>(?P<body>[\s\S]*?)</call:(?P=name)>",
    re.IGNORECASE,
)


def extract_qa_tool_calls(
    text: str, syntax_version: str | None = None
) -> list[dict[str, Any]]:
    """Extract complete QA work-tool calls from one browser stream turn.

    Browser-backed QA does not enter the OpenAI bridge request pipeline, so it
    needs a small protocol adapter at the external-stream boundary. This
    helper deliberately accepts both native and legacy XML wire forms while
    returning only the backend-owned QA tool set.
    """

    if not isinstance(text, str) or not text.strip():
        return []

    clean_text = _THINK_BLOCK.sub("", text)
    calls: list[dict[str, Any]] = []
    profile = resolve_native_grammar_profile(syntax_version)
    native_profiles = [profile if syntax_version is not None else None]
    if profile.uses_unicode_frame_boundary:
        # A worker can remain on the legacy ASCII envelope while a dashboard
        # switches the parent session to the experimental frame profile.
        native_profiles.append(resolve_native_grammar_profile("unicode_batch_v1"))

    native_blocks = []
    active_profile = native_profiles[0]
    for candidate_profile in native_profiles:
        native_blocks = list(
            iter_native_tool_blocks(clean_text, profile=candidate_profile)
        )
        if native_blocks:
            active_profile = candidate_profile
            break

    for block in native_blocks:
        if block.tool_name not in QA_INTERNAL_TOOL_NAMES:
            continue
        try:
            parse_syntax = syntax_version
            if (
                active_profile is not None
                and active_profile.uses_unicode_batch_rules
                and "<![CDATA[" in block.body
                and "「" not in block.body
            ):
                parse_syntax = "standard"
            args = json.loads(
                parse_grammar_to_json(
                    block.body.strip(),
                    syntax_version=parse_syntax,
                )
            )
            if not isinstance(args, dict):
                raise ValueError("tool arguments must be an object")
            calls.append({"name": block.tool_name, "args": args})
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            calls.append(
                {
                    "name": block.tool_name,
                    "args": None,
                    "error": f"Native QA tool arguments are invalid: {exc}",
                }
            )

    for match in _XML_TOOL_CALL.finditer(clean_text):
        tool_name = match.group("name")
        if tool_name not in QA_INTERNAL_TOOL_NAMES:
            continue
        try:
            args = json.loads(match.group("body").strip())
            if not isinstance(args, dict):
                raise ValueError("tool arguments must be an object")
            calls.append({"name": tool_name, "args": args})
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            calls.append(
                {
                    "name": tool_name,
                    "args": None,
                    "error": f"XML QA tool arguments are invalid: {exc}",
                }
            )

    return calls


def ensure_qa_job_context(job_id: str) -> str:
    """Create the backend-owned job context used by QA internal tools."""

    from jobs.artifacts import job_dir
    from jobs.manager import append_event, validate_job_id

    validate_job_id(job_id)
    job_path = job_dir(job_id)
    meta_path = job_path / "job.json"
    if meta_path.exists():
        return str((json.loads(meta_path.read_text(encoding="utf-8"))).get("workspace_path", ""))

    workspace_value = os.getenv("QA_MCP_WORKSPACE") or os.getenv("MCP_WORKSPACE")
    workspace = pathlib.Path(workspace_value or pathlib.Path.cwd())
    if str(workspace) == ".":
        workspace = pathlib.Path.cwd()
    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    job_path.mkdir(parents=True, exist_ok=True)
    meta = {
        "job_id": job_id,
        "goal": "BackendOS QA checkpoint review",
        "workspace_path": str(workspace),
        "policy": {
            "workspace_jail": False,
            "allow_network": False,
            "require_approval_patterns": [],
            "allow_external_cwd": False,
        },
        "status": "OK",
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    append_event(
        job_id,
        {
            "level": "info",
            "type": "job_created",
            "workspace": str(workspace),
            "goal": meta["goal"],
        },
    )
    return str(workspace)


def get_qa_internal_tools() -> list[dict[str, Any]]:
    """Project the internal MCP tools into the prompt tool schema."""
    definitions = copy.deepcopy(backend_tool_registry.definitions(QA_INTERNAL_TOOL_NAMES))
    for tool in definitions:
        function = tool.get("function", {})
        if function.get("name") != "fs_read":
            continue
        parameters = function.get("parameters", {})
        properties = parameters.get("properties", {})
        max_bytes = properties.get("max_bytes")
        if isinstance(max_bytes, dict):
            max_bytes["default"] = QA_FS_READ_DEFAULT_BYTES
            max_bytes["maximum"] = QA_FS_READ_MAX_BYTES
            max_bytes["description"] = (
                "Maximum bytes to read. QA default is 262144; use start_line/end_line "
                "or offsets for larger files. Hard maximum is 4194304."
            )
    return definitions


async def execute_qa_internal_tool(
    tool_name: str, tool_args: Any, request: Any, job_id: str = "mcp_default_session"
) -> str:
    """Execute one QA tool through BackendOS MCP code, never through a client."""

    if tool_name not in QA_INTERNAL_TOOL_NAMES:
        raise ValueError(f"tool {tool_name!r} is not an allowed QA internal tool")
    # Keep the QA workspace backend-owned. Do not allow model/client input to
    # redirect execution to another persisted job.
    if isinstance(tool_args, dict):
        tool_args = {**tool_args, "job_id": job_id}
    elif isinstance(tool_args, str):
        import json

        args_obj = json.loads(tool_args)
        if not isinstance(args_obj, dict):
            raise ValueError("internal QA tool arguments must be an object")
        args_obj["job_id"] = job_id
        tool_args = args_obj
    else:
        raise ValueError("internal QA tool arguments must be an object")

    if tool_name == "fs_read":
        raw_max_bytes = tool_args.get("max_bytes", QA_FS_READ_DEFAULT_BYTES)
        try:
            requested_max_bytes = int(raw_max_bytes)
        except (TypeError, ValueError):
            requested_max_bytes = QA_FS_READ_DEFAULT_BYTES
        tool_args["max_bytes"] = max(
            1,
            min(requested_max_bytes, QA_FS_READ_MAX_BYTES),
        )

    result_blocks, is_error = await backend_tool_registry.execute(
        tool_name, tool_args, request
    )
    result_text = "\n\n".join(
        str(block.get("text", block)) if isinstance(block, dict) else str(block)
        for block in result_blocks
    )
    return f"[ERROR] {result_text}" if is_error else result_text
