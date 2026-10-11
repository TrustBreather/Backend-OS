"""Backend-owned tool registry shared by QA, native, and MCP adapters."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Dict, List

from fastapi import HTTPException, Request

from api.models import FsListRequest, FsReadRequest, RunCommandRequest
from api.routers.commands import run_command
from api.routers.fs import fs_list, fs_read, fs_search
from mcp_core.mcp_schema import get_mcp_tools_list

logger = logging.getLogger("backendos.tool_registry")

QA_TOOL_NAMES = frozenset({"run_command", "fs_list", "fs_read", "fs_search"})
_os_heavy_semaphore = asyncio.Semaphore(20)
ToolHandler = Callable[[Dict[str, Any], Request], Awaitable[tuple[List[Dict[str, Any]], bool]]]


def _text_block(text: str) -> List[Dict[str, Any]]:
    return [{"type": "text", "text": text.strip()}]


class BackendToolRegistry:
    """Own schemas and execution for backend-native, non-client tools."""

    def __init__(self) -> None:
        self._handlers: dict[str, ToolHandler] = {
            "run_command": self._run_command,
            "fs_list": self._fs_list,
            "fs_read": self._fs_read,
            "fs_search": self._fs_search,
        }
        all_tools = {
            tool.get("name"): tool
            for tool in get_mcp_tools_list()
            if isinstance(tool, dict) and tool.get("name")
        }
        self._definitions = {
            name: {
                "type": "function",
                "function": {
                    "name": name,
                    "description": all_tools.get(name, {}).get("description", ""),
                    "parameters": all_tools.get(name, {}).get(
                        "inputSchema", {"type": "object"}
                    ),
                },
            }
            for name in self._handlers
        }

    def has(self, tool_name: str) -> bool:
        return tool_name in self._handlers

    def definitions(self, names: frozenset[str] | None = None) -> list[dict[str, Any]]:
        selected = names or frozenset(self._definitions)
        return [self._definitions[name] for name in self._definitions if name in selected]

    async def execute(
        self, tool_name: str, args: Dict[str, Any], request: Request
    ) -> tuple[List[Dict[str, Any]], bool]:
        handler = self._handlers.get(tool_name)
        if handler is None:
            return _text_block(f"Tool '{tool_name}' is not supported."), True
        try:
            return await handler(args, request)
        except HTTPException as exc:
            return _text_block(f"Execution failed (HTTP {exc.status_code}): {exc.detail}"), True
        except Exception as exc:
            logger.error("Backend tool %s failed", tool_name, exc_info=True)
            return _text_block(f"Execution failed with error: {exc}"), True

    async def _run_command(
        self, args: Dict[str, Any], request: Request
    ) -> tuple[List[Dict[str, Any]], bool]:
        req = RunCommandRequest(
            job_id=args.get("job_id", "mcp_default_session"),
            command=args.get("command", ""),
            shell=args.get("shell", "powershell"),
            cwd=args.get("cwd", "."),
            timeout_sec=args.get("timeout_sec", 30),
            requires_admin=args.get("requires_admin", False),
        )
        async with _os_heavy_semaphore:
            response = await asyncio.to_thread(run_command, req, request)
        text = f"Status: {response.status}\nExit Code: {response.exit_code}\nSummary: {response.summary}"
        if response.stdout_raw:
            text += f"\n\n--- STDOUT ---\n{response.stdout_raw}"
        if response.stderr_raw:
            text += f"\n\n--- STDERR ---\n{response.stderr_raw}"
        return _text_block(text), False

    async def _fs_list(
        self, args: Dict[str, Any], request: Request
    ) -> tuple[List[Dict[str, Any]], bool]:
        req = FsListRequest(
            job_id=args.get("job_id", "mcp_default_session"),
            path=args.get("path", "."),
            pattern=args.get("pattern", "*"),
            recursive=args.get("recursive", False),
            directories_only=args.get("directories_only", False),
        )
        response = await asyncio.to_thread(fs_list, req, request)
        text = f"Status: {response.status}\nSummary: {response.summary}\nEntries:\n" + "\n".join(response.entries)
        return _text_block(text), False

    async def _fs_read(
        self, args: Dict[str, Any], request: Request
    ) -> tuple[List[Dict[str, Any]], bool]:
        req = FsReadRequest(
            job_id=args.get("job_id", "mcp_default_session"),
            path=args.get("path", ""),
            max_bytes=args.get("max_bytes", 50000),
            start_line=args.get("start_line"),
            end_line=args.get("end_line"),
            include_line_numbers=args.get("include_line_numbers", False),
        )
        response = await asyncio.to_thread(fs_read, req, request)
        if type(response).__name__ == "JSONResponse":
            body = json.loads(response.body.decode("utf-8"))
            return _text_block(f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"), True
        text = f"Status: {response.status}\nTruncated: {response.truncated}\nContent:\n{response.content}"
        if getattr(response, "truncated", False):
            text += "\n\n[... Content truncated; use start_line/end_line for the next range ...]"
        return _text_block(text), False

    async def _fs_search(
        self, args: Dict[str, Any], request: Request
    ) -> tuple[List[Dict[str, Any]], bool]:
        from api.models import FsSearchRequest

        req = FsSearchRequest(
            job_id=args.get("job_id", "mcp_default_session"),
            query=args.get("query", ""),
            path=args.get("path", "."),
            is_regex=args.get("is_regex", False),
            case_sensitive=args.get("case_sensitive", True),
            file_pattern=args.get("file_pattern", "*"),
        )
        response = await asyncio.to_thread(fs_search, req, request)
        if type(response).__name__ == "JSONResponse":
            body = json.loads(response.body.decode("utf-8"))
            return _text_block(f"Status: FAILED\nSummary: {body.get('summary', 'Unknown error')}"), True
        text = f"Status: {response.status}\nSummary: {response.summary}"
        if getattr(response, "matches", None):
            text += "\n\nMatches:\n" + "\n".join(
                f"[{item['file']}:{item['line_number']}] {item['content']}"
                for item in response.matches
            )
        return _text_block(text), False


backend_tool_registry = BackendToolRegistry()
