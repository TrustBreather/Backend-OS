"""BackendOS MCP stdio transport used by OpenAI Secure MCP Tunnel."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import nullcontext, redirect_stdout
import json
import logging
import os
import sys
from typing import IO, Any, Optional

from mcp_core.mcp_protocol import default_mcp_request, handle_mcp_jsonrpc


MAX_MCP_STDIO_MESSAGE_BYTES = 5 * 1024 * 1024
logger = logging.getLogger("backendos.mcp_stdio")


def _jsonrpc_error(code: int, message: str, request_id: Any = None) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _write_message(stdout: IO[str], payload: dict[str, Any]) -> None:
    wire_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    binary_stdout = getattr(stdout, "buffer", None)
    if binary_stdout is not None:
        binary_stdout.write(wire_text.encode("utf-8"))
        binary_stdout.flush()
        return

    stdout.write(wire_text)
    stdout.flush()


async def serve_stdio(
    *,
    stdin: Optional[IO[str]] = None,
    stdout: Optional[IO[str]] = None,
    profile: Optional[str] = None,
) -> int:
    input_stream = stdin or sys.stdin
    output_stream = stdout or sys.stdout
    request = default_mcp_request()
    pending_requests: set[asyncio.Task] = set()

    async def dispatch(payload: dict[str, Any]) -> None:
        response = await handle_mcp_jsonrpc(
            payload,
            request=request,
            profile=profile,
            logger=logger,
        )
        if response is not None:
            # _write_message performs no await, so writes remain atomic with
            # respect to other asyncio tasks in this event loop. JSON-RPC IDs
            # make out-of-order completion valid and allow one deferred action
            # to remain pending while another request is processed.
            _write_message(output_stream, response)

    # MCP stdio reserves stdout exclusively for framed JSON-RPC messages.
    # BackendOS modules may emit human-facing banners with print() while a
    # request is handled (for example when SwarmEngine is lazily imported).
    # Route those diagnostics to stderr for the lifetime of the real stdio
    # server while keeping protocol responses pinned to the original stdout.
    stdout_guard = redirect_stdout(sys.stderr) if stdout is None else nullcontext()
    with stdout_guard:
        while True:
            line = await asyncio.to_thread(input_stream.readline)
            if line == "":
                if pending_requests:
                    if stdin is None:
                        # The real tunnel transport disappeared. Do not keep a
                        # deferred action alive after its stdio peer is gone.
                        for task in pending_requests:
                            task.cancel()
                        await asyncio.gather(*pending_requests, return_exceptions=True)
                    else:
                        # In-memory/file fixtures represent a finite request
                        # batch, not a peer disconnect; drain their responses.
                        await asyncio.gather(*pending_requests, return_exceptions=False)
                return 0
            if not line.strip():
                continue
            if len(line.encode("utf-8", errors="replace")) > MAX_MCP_STDIO_MESSAGE_BYTES:
                _write_message(output_stream, _jsonrpc_error(-32600, "MCP stdio message too large"))
                continue

            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                _write_message(output_stream, _jsonrpc_error(-32700, "Parse error"))
                continue

            if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
                request_id = payload.get("id") if isinstance(payload, dict) else None
                _write_message(output_stream, _jsonrpc_error(-32600, "Invalid Request", request_id))
                continue

            task = asyncio.create_task(dispatch(payload))
            pending_requests.add(task)
            task.add_done_callback(pending_requests.discard)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="BackendOS MCP stdio server")
    parser.add_argument(
        "--profile",
        choices=("standard", "hub", "backendos_hub", "legacy", "console", "client_harness"),
        default=os.environ.get("BACKENDOS_MCP_PROFILE") or None,
        help="Optional explicit MCP surface override; default resolves BackendOS settings dynamically.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(serve_stdio(profile=args.profile))


if __name__ == "__main__":
    raise SystemExit(main())
