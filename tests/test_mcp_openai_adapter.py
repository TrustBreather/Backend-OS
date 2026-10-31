# tests/test_mcp_openai_adapter.py
"""Unit and contract tests for bridge_core.mcp_openai_adapter."""

import pytest
import json
from bridge_core.mcp_openai_adapter import (
    mcp_tool_to_openai_function,
    openai_function_to_mcp_tool,
    openai_tool_call_to_mcp_call,
    mcp_result_to_openai_tool_result,
    format_openai_tool_call_chunk,
    format_openai_tool_calls_finish,
    MCPOpenAIAdapter,
)


def test_mcp_tool_to_openai_function():
    mcp_tool = {
        "name": "fs_read",
        "description": "Read file contents",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"]
        }
    }
    openai_tool = mcp_tool_to_openai_function(mcp_tool)
    assert openai_tool["type"] == "function"
    assert openai_tool["function"]["name"] == "fs_read"
    assert openai_tool["function"]["description"] == "Read file contents"
    assert openai_tool["function"]["parameters"] == mcp_tool["inputSchema"]

    # Missing name should raise
    with pytest.raises(ValueError, match="missing required 'name' field"):
        mcp_tool_to_openai_function({"description": "no name"})

    # Non-dict should raise
    with pytest.raises(ValueError, match="must be a dict"):
        mcp_tool_to_openai_function("not a dict")  # type: ignore


def test_openai_function_to_mcp_tool():
    openai_tool = {
        "type": "function",
        "function": {
            "name": "term_run",
            "description": "Run terminal command",
            "parameters": {
                "type": "object",
                "properties": {"cmd": {"type": "string"}},
                "required": ["cmd"]
            }
        }
    }
    mcp_tool = openai_function_to_mcp_tool(openai_tool)
    assert mcp_tool["name"] == "term_run"
    assert mcp_tool["description"] == "Run terminal command"
    assert mcp_tool["inputSchema"] == openai_tool["function"]["parameters"]

    # Bare function format
    bare = {
        "name": "bare_tool",
        "description": "bare",
        "parameters": {"type": "object", "properties": {}}
    }
    mcp_bare = openai_function_to_mcp_tool(bare)
    assert mcp_bare["name"] == "bare_tool"

    with pytest.raises(ValueError):
        openai_function_to_mcp_tool({"type": "invalid"})


def test_openai_tool_call_to_mcp_call():
    # String arguments
    call_str = {
        "id": "call_abc123",
        "type": "function",
        "function": {
            "name": "fs_write",
            "arguments": json.dumps({"path": "out.txt", "content": "hello"})
        }
    }
    mcp_call = openai_tool_call_to_mcp_call(call_str)
    assert mcp_call["name"] == "fs_write"
    assert mcp_call["call_id"] == "call_abc123"
    assert mcp_call["arguments"] == {"path": "out.txt", "content": "hello"}

    # Dict arguments
    call_dict = {
        "id": "call_def456",
        "type": "function",
        "function": {
            "name": "fs_list",
            "arguments": {"path": "/"}
        }
    }
    mcp_call_dict = openai_tool_call_to_mcp_call(call_dict)
    assert mcp_call_dict["arguments"] == {"path": "/"}

    with pytest.raises(ValueError, match="missing required function name"):
        openai_tool_call_to_mcp_call({"id": "call_1", "function": {}})


def test_mcp_result_to_openai_tool_result():
    res_dict = mcp_result_to_openai_tool_result(
        "call_123",
        {"status": "success", "files": ["a.txt", "b.txt"]}
    )
    assert res_dict["role"] == "tool"
    assert res_dict["tool_call_id"] == "call_123"
    assert json.loads(res_dict["content"]) == {"status": "success", "files": ["a.txt", "b.txt"]}

    # Error handling
    res_err = mcp_result_to_openai_tool_result("call_456", "file not found", is_error=True)
    assert res_err["content"] == "[Error]: file not found"

    with pytest.raises(ValueError, match="call_id is required"):
        mcp_result_to_openai_tool_result("", "content")


def test_streaming_tool_call_formatting():
    chunk = format_openai_tool_call_chunk(
        call_id="call_999",
        function_name="execute_cmd",
        arguments_delta='{"cmd": "echo 1"}',
    )
    assert chunk["object"] == "chat.completion.chunk"
    delta = chunk["choices"][0]["delta"]
    assert delta["tool_calls"][0]["id"] == "call_999"
    assert delta["tool_calls"][0]["function"]["name"] == "execute_cmd"
    assert delta["tool_calls"][0]["function"]["arguments"] == '{"cmd": "echo 1"}'

    finish = format_openai_tool_calls_finish()
    assert finish["choices"][0]["finish_reason"] == "tool_calls"


def test_mcp_openai_adapter_modes():
    # Hub mode: only 2 control tools
    hub_adapter = MCPOpenAIAdapter(hub_mode=True)
    hub_tools = hub_adapter.list_mcp_tools()
    assert len(hub_tools) == 2
    names = {t["name"] for t in hub_tools}
    assert names == {"launch_as_worker", "close_worker"}

    # OpenAI format tools
    openai_hub_tools = hub_adapter.get_openai_tools()
    assert len(openai_hub_tools) == 2
    for t in openai_hub_tools:
        assert t["type"] == "function"
        assert t["function"]["name"] in names

    # Normal console mode: rich tools
    normal_adapter = MCPOpenAIAdapter(hub_mode=False)
    normal_tools = normal_adapter.list_mcp_tools()
    assert len(normal_tools) > 2
    assert normal_adapter.get_mcp_tool("run_command") is not None

    # Merge client tools
    client_extra = [
        {
            "type": "function",
            "function": {
                "name": "custom_client_tool",
                "description": "Custom",
                "parameters": {"type": "object"}
            }
        }
    ]
    merged = hub_adapter.merge_client_tools(client_extra)
    assert len(merged) == 3
    assert any(t["function"]["name"] == "custom_client_tool" for t in merged)


def test_mcp_openai_adapter_parse_client_turn_results():
    adapter = MCPOpenAIAdapter()
    messages = [
        {"role": "user", "content": "Run tests"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1"}, {"id": "call_2"}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "pytest passed"},
        {"role": "tool", "tool_call_id": "call_2", "content": "[Error] failed to connect"},
    ]
    results = adapter.parse_client_turn_results(messages)
    assert len(results) == 2
    assert results[0]["call_id"] == "call_1"
    assert results[0]["is_error"] is False
    assert results[1]["call_id"] == "call_2"
    assert results[1]["is_error"] is True
