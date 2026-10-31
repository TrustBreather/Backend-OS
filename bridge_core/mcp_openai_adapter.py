# bridge_core/mcp_openai_adapter.py
"""OpenAI/MCP schema and tool-loop translation helpers.

This module is deliberately transport-neutral.  It does not own
``/v1/chat/completions``, provider routing, worker lifecycle, or persistence;
those remain in the existing API/pipeline, DelegationBroker, SwarmEngine, and
HostDriver boundaries.  The helpers here provide a reusable conversion layer
for those owners and for tests/clients that need the same wire contracts.

Responsibilities:
1. Maintain a local view of the canonical BackendOS MCP tool registry.
2. Bidirectionally convert MCP tool definitions and OpenAI function schemas.
3. Format OpenAI-compatible streaming ``delta.tool_calls`` chunks.
4. Convert MCP results into OpenAI ``role=tool`` continuation messages.
5. Parse trailing client-owned tool results without taking over execution.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger("backend_os.mcp_openai_adapter")


def mcp_tool_to_openai_function(mcp_tool: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an MCP tool definition to OpenAI function tool format.

    MCP tool format:
    {
        "name": "fs_read",
        "description": "Read file contents",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"]
        }
    }

    OpenAI function tool format:
    {
        "type": "function",
        "function": {
            "name": "fs_read",
            "description": "Read file contents",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"]
            }
        }
    }
    """
    if not isinstance(mcp_tool, dict):
        raise ValueError(f"mcp_tool must be a dict, got {type(mcp_tool)}")

    name = str(mcp_tool.get("name") or "").strip()
    if not name:
        raise ValueError("mcp_tool missing required 'name' field")

    description = str(mcp_tool.get("description") or "")
    input_schema = mcp_tool.get("inputSchema")
    if not isinstance(input_schema, dict):
        input_schema = {"type": "object", "properties": {}}

    fn: Dict[str, Any] = {
        "name": name,
        "description": description,
        "parameters": input_schema,
    }

    return {
        "type": "function",
        "function": fn,
    }


def openai_function_to_mcp_tool(openai_tool: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an OpenAI function tool to MCP tool definition format."""
    if not isinstance(openai_tool, dict):
        raise ValueError(f"openai_tool must be a dict, got {type(openai_tool)}")

    if openai_tool.get("type") == "function" and isinstance(openai_tool.get("function"), dict):
        fn = openai_tool["function"]
    elif "name" in openai_tool and "parameters" in openai_tool:
        # Bare function schema format
        fn = openai_tool
    else:
        raise ValueError("openai_tool must have type='function' and a 'function' object")

    name = str(fn.get("name") or "").strip()
    if not name:
        raise ValueError("openai_tool function missing required 'name' field")

    description = str(fn.get("description") or "")
    parameters = fn.get("parameters")
    if not isinstance(parameters, dict):
        parameters = {"type": "object", "properties": {}}

    return {
        "name": name,
        "description": description,
        "inputSchema": parameters,
    }


def openai_tool_call_to_mcp_call(tool_call: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an OpenAI tool call to an MCP execution request.

    OpenAI tool call:
    {
        "id": "call_123456",
        "type": "function",
        "function": {
            "name": "fs_read",
            "arguments": "{\"path\": \"test.txt\"}"
        }
    }

    MCP execution request:
    {
        "name": "fs_read",
        "arguments": {"path": "test.txt"},
        "call_id": "call_123456"
    }
    """
    if not isinstance(tool_call, dict):
        raise ValueError(f"tool_call must be a dict, got {type(tool_call)}")

    call_id = str(tool_call.get("id") or tool_call.get("call_id") or "").strip()
    fn = tool_call.get("function")
    if isinstance(fn, dict):
        name = str(fn.get("name") or "").strip()
        raw_args = fn.get("arguments", "{}")
    else:
        name = str(tool_call.get("name") or "").strip()
        raw_args = tool_call.get("arguments", "{}")

    if not name:
        raise ValueError("tool_call missing required function name")

    if isinstance(raw_args, str):
        try:
            arguments = json.loads(raw_args) if raw_args.strip() else {}
        except Exception:
            arguments = {"raw_arguments": raw_args}
    elif isinstance(raw_args, dict):
        arguments = raw_args
    else:
        arguments = {}

    return {
        "name": name,
        "arguments": arguments,
        "call_id": call_id,
    }


def mcp_result_to_openai_tool_result(
    call_id: str,
    result: Any,
    *,
    is_error: bool = False,
) -> Dict[str, Any]:
    """Convert an MCP tool execution result to an OpenAI continuation message.

    Result message:
    {
        "role": "tool",
        "tool_call_id": "call_123456",
        "content": "..."
    }
    """
    cid = str(call_id or "").strip()
    if not cid:
        raise ValueError("call_id is required for OpenAI tool result message")

    if isinstance(result, (dict, list)):
        content = json.dumps(result, ensure_ascii=False)
    elif result is None:
        content = "{}"
    else:
        content = str(result)

    if is_error and not content.startswith("[Error"):
        content = f"[Error]: {content}"

    return {
        "role": "tool",
        "tool_call_id": cid,
        "content": content,
    }


def format_openai_tool_call_chunk(
    call_id: str,
    function_name: str,
    arguments_delta: str = "",
    *,
    index: int = 0,
    model: str = "backendos-hub",
) -> Dict[str, Any]:
    """Format an SSE delta chunk for OpenAI streaming tool calls."""
    delta: Dict[str, Any] = {
        "tool_calls": [
            {
                "index": index,
                "id": call_id if call_id else None,
                "type": "function" if call_id else None,
                "function": {
                    "name": function_name if function_name else None,
                    "arguments": arguments_delta,
                },
            }
        ]
    }
    # Clean up None fields inside function and tool_call
    if delta["tool_calls"][0]["id"] is None:
        del delta["tool_calls"][0]["id"]
    if delta["tool_calls"][0]["type"] is None:
        del delta["tool_calls"][0]["type"]
    if delta["tool_calls"][0]["function"]["name"] is None:
        del delta["tool_calls"][0]["function"]["name"]

    return {
        "id": f"chatcmpl_{call_id}",
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": None,
            }
        ],
    }


def format_openai_tool_calls_finish(
    model: str = "backendos-hub",
) -> Dict[str, Any]:
    """Format the terminal SSE chunk ending a tool-call turn with finish_reason='tool_calls'."""
    return {
        "id": "chatcmpl_finish",
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "tool_calls",
            }
        ],
    }


class MCPOpenAIAdapter:
    """Expose canonical MCP tools through OpenAI-compatible wire helpers."""

    def __init__(self, *, hub_mode: bool = False):
        self.hub_mode = hub_mode
        self._registry: Dict[str, Dict[str, Any]] = {}
        self.load_default_tools()

    def load_default_tools(self) -> None:
        """Load built-in tools based on active mode."""
        self._registry.clear()
        try:
            if self.hub_mode:
                from mcp_core.mcp_schema import get_hub_mcp_tools_list
                tools = get_hub_mcp_tools_list()
            else:
                from mcp_core.mcp_schema import get_mcp_tools_list
                tools = get_mcp_tools_list()
            for t in tools:
                self.register_mcp_tool(t)
        except Exception as e:
            logger.warning(f"Could not load default MCP tools: {e}")

    def register_mcp_tool(self, mcp_tool: Dict[str, Any]) -> None:
        """Register an MCP tool into the local registry."""
        name = mcp_tool.get("name")
        if not name:
            raise ValueError("Tool definition must have a name")
        self._registry[name] = mcp_tool

    def get_mcp_tool(self, name: str) -> Optional[Dict[str, Any]]:
        return self._registry.get(name)

    def list_mcp_tools(self) -> List[Dict[str, Any]]:
        return list(self._registry.values())

    def get_openai_tools(self) -> List[Dict[str, Any]]:
        """Return all registered tools as OpenAI function tools."""
        return [mcp_tool_to_openai_function(t) for t in self._registry.values()]

    def merge_client_tools(self, client_tools: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """Combine registered MCP tools with any tools provided directly by the client harness."""
        tools_by_name = {t["function"]["name"]: t for t in self.get_openai_tools()}
        if isinstance(client_tools, list):
            for ct in client_tools:
                if isinstance(ct, dict) and ct.get("type") == "function" and "function" in ct:
                    name = ct["function"].get("name")
                    if name:
                        tools_by_name[name] = ct
        return list(tools_by_name.values())

    def parse_client_turn_results(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Extract tool results from trailing role='tool' messages in a turn."""
        results = []
        if not isinstance(messages, list):
            return results
        for msg in reversed(messages):
            if isinstance(msg, dict) and msg.get("role") == "tool":
                cid = msg.get("tool_call_id")
                content = msg.get("content", "")
                if cid:
                    results.append({
                        "call_id": cid,
                        "content": content,
                        "is_error": "[Error]" in str(content) or "failed" in str(content).lower()
                    })
            else:
                break
        results.reverse()
        return results
