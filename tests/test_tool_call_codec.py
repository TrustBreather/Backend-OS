import json

import pytest

from bridge_core.parsers import NativeGrammarError
from bridge_core.tool_calls.codec import (
    extract_optional_openai_tool_calls,
    native_tool_field_names,
    normalize_native_tool_name_for_schema,
    parse_tool_block_payload,
)


def test_normalize_native_tool_name_is_bounded_to_known_punctuation():
    assert normalize_native_tool_name_for_schema(r"fixture\_echo") == "fixture_echo"
    assert normalize_native_tool_name_for_schema("fixture-echo") == "fixture-echo"
    assert normalize_native_tool_name_for_schema(r"unknown\x") == r"unknown\x"


def test_native_tool_field_names_includes_nested_object_and_array_paths():
    fields = native_tool_field_names(
        [
            {
                "type": "function",
                "function": {
                    "name": "fixture",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "top": {
                                "type": "object",
                                "properties": {"nested": {"type": "string"}},
                            },
                            "rows": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {"value": {"type": "integer"}},
                                },
                            },
                        },
                    },
                },
            }
        ]
    )
    assert fields["fixture"] >= {"top", "top.nested", "rows", "rows[0].value"}


def test_extract_optional_openai_tool_calls_filters_against_declared_contract():
    text = json.dumps(
        {
            "content": "before",
            "tool_calls": [
                {
                    "id": "call_ok",
                    "type": "function",
                    "function": {"name": "allowed", "arguments": {"value": 1}},
                },
                {
                    "id": "call_bad",
                    "type": "function",
                    "function": {"name": "forbidden", "arguments": {}},
                },
            ],
        }
    )
    content, calls = extract_optional_openai_tool_calls(text, {"allowed"})
    assert content == "before"
    assert [call["id"] for call in calls] == ["call_ok"]
    assert calls[0]["function"] == {"name": "allowed", "arguments": '{"value":1}'}


def test_parse_tool_block_payload_accepts_json_and_native_grammar():
    assert json.loads(parse_tool_block_payload('{"value": 1}', syntax_version="beta")) == {"value": 1}
    assert json.loads(parse_tool_block_payload('value="ok"', syntax_version="beta")) == {"value": "ok"}
    with pytest.raises(NativeGrammarError):
        parse_tool_block_payload("invalid @@ unclosed", syntax_version="beta")


def test_stream_orchestrator_keeps_private_compatibility_aliases():
    from bridge_core.pipeline import stream_orchestrator

    assert stream_orchestrator._extract_optional_openai_tool_calls is extract_optional_openai_tool_calls
    assert stream_orchestrator._native_tool_field_names is native_tool_field_names
    assert stream_orchestrator._normalize_native_tool_name_for_schema is normalize_native_tool_name_for_schema
    assert stream_orchestrator._parse_tool_block_payload is parse_tool_block_payload
