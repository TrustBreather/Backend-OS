import json

import pytest

import bridge_core.prompt_formatter as prompt_formatter
from bridge_core.parsers import NativeGrammarError, parse_grammar_to_json


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "demo",
            "description": "Matrix demo",
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                    }
                },
            },
        },
    }
]


def _settings(native, batch, profile):
    return {
        "use_native_grammar_protocol": native,
        "use_native_grammar_batch_mode": batch,
        "native_grammar_syntax_version": profile,
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "qa_daemon_enabled": False,
    }


def test_explicit_settings_snapshot_overrides_later_global_profile(monkeypatch):
    request_snapshot = _settings(True, False, "unicode_frame_v1")
    later_global = _settings(True, True, "standard")
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: later_global,
    )

    prompt = prompt_formatter.build_tool_guidance(
        TOOLS,
        settings=request_snapshot,
    )

    assert 'NativeOpen ::= "⟶tool " ToolName' in prompt
    assert "RESULT CONTEXT: ⟶tool_result <tool_name> ... ⟵" in prompt
    assert ":::tool <tool_name>" not in prompt
    assert "direct path=value assignments" in prompt
    assert "<array_field>=＠" not in prompt


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    "profile",
    ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"],
)
def test_prompt_matrix_keeps_protocol_batch_and_profile_independent(
    monkeypatch, native, batch, profile
):
    settings = _settings(native, batch, profile)
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda settings=settings: settings,
    )

    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    if not native:
        assert "Params (JSON)" in prompt
        assert ":::tool <tool_name>" not in prompt
        assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
        return

    assert "Params (Flat Grammar)" in prompt
    assert "RESULT PATH CONTEXT" in prompt
    ascii_outer = profile in {"standard", "beta", "unicode_batch_v1"}
    if ascii_outer:
        assert "RESULT CONTEXT: :::tool_result <tool_name> ... :::" in prompt
        if profile in {"standard", "beta"}:
            assert "result=<![CDATA[...]]>" in prompt
            assert "result=「...」" not in prompt
        else:
            assert "result=「...」" in prompt
    else:
        assert "RESULT CONTEXT: ⟶tool_result <tool_name> ... ⟵" in prompt
        assert "result=「...」" in prompt
    if profile == "standard":
        assert ":::tool <tool_name>" in prompt
    elif profile == "unicode_frame_v1":
        assert ":::tool <tool_name>" not in prompt
        assert ":::checkpoint" not in prompt
        assert ":::#" not in prompt
        assert "⟶checkpoint" not in prompt
        assert "ActionBlock ::= NativeCall | ExampleBlock" in prompt
        assert "NativeCall ::= LineStart NativeOpen" in prompt
        assert "NativeOpen ::=" in prompt
        assert "ExampleBlock ::= LineStart ExampleOpen NL ExampleText CloseLine" in prompt
        assert "CDataText ::= opaque multiline payload" in prompt
        assert "ExampleText ::= opaque non-executable text" in prompt
        assert "AnyText ::= opaque payload lines" not in prompt
        assert "SINGLE-LINE VALUE RULE" in prompt
        assert "Value ::= SingleLineValue" in prompt
        assert "SingleLineValue ::= !`「`" in prompt
        assert "Do not use 「...」 as inline quote syntax" in prompt
        if batch:
            assert '"⟶tool " ToolName' in prompt
            assert "standalone ⟵" in prompt
            assert "⟶#" in prompt
            assert "Statement ::= MultilineAssignment | ArrayAssignment | Assignment" in prompt
            assert "ObjectStatement ::= RelativeMultilineAssignment | RelativeArrayAssignment | RelativeAssignment" in prompt
    else:
        assert "ToolCall ::= LineStart" in prompt
    if batch:
        assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
        if profile == "standard":
            assert "ScalarBatch" in prompt
            assert '"+ " Suffix' in prompt
        elif profile in {"unicode_batch_v1", "unicode_frame_v1"}:
            assert "<array_field>=＠" in prompt
            assert "＋<item>" in prompt
            assert "standalone －" in prompt
            assert "＠" in prompt
        else:
            assert "ScalarArray" in prompt
            assert '"+= " Suffix' in prompt
            assert "@@end" in prompt
    else:
        assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
        if profile in {"unicode_batch_v1", "unicode_frame_v1"}:
            assert "direct path=value assignments" in prompt
        else:
            assert "items[0].field=value" in prompt


def test_unicode_frame_prompt_declares_checkpoint_as_normal_tool_when_enabled(
    monkeypatch,
):
    settings = _settings(True, True, "unicode_frame_v1")
    settings["qa_daemon_enabled"] = True
    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda settings=settings: settings,
    )

    prompt = prompt_formatter.build_tool_guidance(TOOLS)

    assert "⟶tool checkpoint" in prompt
    assert "⟶checkpoint" not in prompt
    assert ":::checkpoint" not in prompt
    assert ":::#" not in prompt
    assert 'NativeOpen ::= "⟶tool " ToolName' in prompt
    assert "The ⟶checkpoint alternative is the declared checkpoint control tool" not in prompt
    assert "checkpoint` is a schema-declared tool" in prompt
    assert "⟶tool_result <tool_name>" in prompt
    assert "Never emit ⟶tool_result" in prompt
    assert "path_base=<directory> before result=「...」" in prompt
    assert "relative path joined to that base" in prompt
    assert "never emit it yourself" in prompt


@pytest.mark.parametrize("profile", ["unicode_batch_v1", "unicode_frame_v1"])
def test_unicode_values_distinguish_single_line_and_multiline_forms(profile):
    single_line = json.loads(
        parse_grammar_to_json(
            "content=one line",
            syntax_version=profile,
            allow_batch=True,
        )
    )
    multiline = json.loads(
        parse_grammar_to_json(
            "content=「\nline one\n」",
            syntax_version=profile,
            allow_batch=True,
        )
    )

    assert single_line == {"content": "one line"}
    assert multiline == {"content": "line one"}
    with pytest.raises(NativeGrammarError, match="unterminated Unicode CDATA"):
        parse_grammar_to_json(
            "content=「one」",
            syntax_version=profile,
            allow_batch=True,
        )


@pytest.mark.parametrize(
    "profile",
    ["standard", "beta", "unicode_batch_v1", "unicode_frame_v1"],
)
def test_direct_assignments_are_accepted_when_batch_is_off(profile):
    direct = json.loads(
        parse_grammar_to_json(
            "items[0]=one\nitems[1]=two",
            syntax_version=profile,
            allow_batch=False,
        )
    )

    assert direct == {"items": ["one", "two"]}


@pytest.mark.parametrize(
    ("profile", "body"),
    [
        ("standard", "@@ items = \n+ one\n+ two"),
        ("beta", "@@ items = \n+= one\n+= two\n@@end"),
        ("unicode_batch_v1", "items=＠\n＋one\n＋two\n－"),
        ("unicode_frame_v1", "items=＠\n＋one\n＋two\n－"),
    ],
)
def test_profile_batch_dialect_is_accepted_only_when_batch_is_enabled(
    profile, body
):
    parsed = json.loads(
        parse_grammar_to_json(
            body,
            syntax_version=profile,
            allow_batch=True,
        )
    )

    assert parsed == {"items": ["one", "two"]}

    expected_error = (
        "Unicode batch grammar is disabled"
        if profile in {"unicode_batch_v1", "unicode_frame_v1"}
        else "batch array/scope grammar is disabled"
    )
    with pytest.raises(NativeGrammarError, match=expected_error):
        parse_grammar_to_json(
            body,
            syntax_version=profile,
            allow_batch=False,
        )
