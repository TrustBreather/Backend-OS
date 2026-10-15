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


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("profile", ["standard", "beta", "unicode_batch_v1"])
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
    if profile == "standard":
        assert ":::tool <tool_name>" in prompt
    else:
        assert "ToolCall ::= LineStart" in prompt
    if batch:
        assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
        if profile == "standard":
            assert "ScalarBatch" in prompt
            assert '"+ " Suffix' in prompt
        elif profile == "unicode_batch_v1":
            assert "items=＠" in prompt
            assert "＋alpha" in prompt
            assert "standalone －" in prompt
            assert "＠" in prompt
        else:
            assert "ScalarArray" in prompt
            assert '"+= " Suffix' in prompt
            assert "@@end" in prompt
    else:
        assert "BATCH ARRAY/SCOPE GRAMMAR: OFF" not in prompt
        if profile == "unicode_batch_v1":
            assert "direct path=value assignments" in prompt
        else:
            assert "items[0].field=value" in prompt


@pytest.mark.parametrize("profile", ["standard", "beta", "unicode_batch_v1"])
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
        if profile == "unicode_batch_v1"
        else "batch array/scope grammar is disabled"
    )
    with pytest.raises(NativeGrammarError, match=expected_error):
        parse_grammar_to_json(
            body,
            syntax_version=profile,
            allow_batch=False,
        )
