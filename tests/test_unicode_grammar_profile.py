import json
import unicodedata

import pytest

import bridge_core.prompt_formatter as prompt_formatter
from bridge_core.native_grammar_profiles import (
    NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH,
    get_native_grammar_profile_metadata,
    resolve_native_grammar_profile,
)
from bridge_core.native_protocol import (
    find_native_close_line,
    find_native_tool_block,
    has_unclosed_native_cdata,
    normalize_attached_cdata_closes,
)
from bridge_core.parsers import NativeGrammarError, parse_grammar_to_json
from bridge_core.pipeline.draft_recovery import extract_closed_cdata_drafts
from bridge_core.pipeline.worker_handoff import extract_terminal_harvest
from bridge_core.tool_schema import validate_tool_arguments


BATCH_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "batch_demo",
            "description": "Unicode batch matrix tool",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "users": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "name": {"type": "string"},
                                "age": {"type": "integer"},
                                "tags": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "script": {"type": "string"},
                            },
                            "required": ["name"],
                        },
                    },
                    "matrix": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "integer"},
                        },
                    },
                    "command": {"type": "string"},
                },
                "required": ["items"],
            },
        },
    }
]


def parse(body: str, *, allow_batch: bool = True):
    return json.loads(
        parse_grammar_to_json(
            body,
            syntax_version=NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH,
            allow_batch=allow_batch,
        )
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "items=＠\n＋alpha\n＋beta\n－",
            {"items": ["alpha", "beta"]},
        ),
        (
            "items=＠\n－",
            {"items": []},
        ),
        (
            "users=＠\n＋\nname=Alice\nage=30\n＋\nname=Bob\nage=25\n－",
            {
                "users": [
                    {"name": "Alice", "age": 30},
                    {"name": "Bob", "age": 25},
                ]
            },
        ),
        (
            "users=＠\n＋\nname=Alice\ntags=＠\n＋admin\n＋editor\n－\n－",
            {
                "users": [
                    {"name": "Alice", "tags": ["admin", "editor"]},
                ]
            },
        ),
        (
            "matrix=＠\n＋＠\n＋1\n＋2\n－\n＋＠\n＋3\n＋4\n－\n－",
            {"matrix": [[1, 2], [3, 4]]},
        ),
        (
            "labels=＠\n＋＠config\n－",
            {"labels": ["＠config"]},
        ),
        (
            "command=「\nGet-ChildItem\n＠\n＋not-a-marker\n－\n:::\n」",
            {"command": "Get-ChildItem\n＠\n＋not-a-marker\n－\n:::"},
        ),
        (
            "content = 「\nline01: plain text\nalpha=beta\n」",
            {"content": "line01: plain text\nalpha=beta"},
        ),
        (
            "users=＠\n＋\nname=Alice\nscript=「\nline one\n＋not syntax\n」\n－",
            {
                "users": [
                    {"name": "Alice", "script": "line one\n＋not syntax"}
                ]
            },
        ),
    ],
)
def test_unicode_profile_valid_structural_matrix(body, expected):
    assert parse(body) == expected


@pytest.mark.parametrize(
    "body",
    [
        "－",
        "＋alpha",
        "items=＠\n＋alpha",
        "items=＠\n＋alpha\n－\n－",
        "items=@\n+alpha\n-",
        "items=＠\n+alpha\n－",
        "items=＠\n－\nusers=＠\n＋\nname=Alice\nname=Bob\n－",
        "command=「\nmissing close",
    ],
)
def test_unicode_profile_invalid_structural_matrix(body):
    with pytest.raises(NativeGrammarError):
        parse(body)


@pytest.mark.parametrize(
    ("body", "tool_name", "expected_error"),
    [
        (
            "items=＠\n＋\nname=Alice\n－",
            "batch_demo",
            "INVALID_TYPE",
        ),
        (
            "items=＠\n－\nusers=＠\n＋Alice\n－",
            "batch_demo",
            "INVALID_TYPE",
        ),
        (
            "items=＠\n－\nusers=＠\n＋\nname=Alice\nunknown=x\n－",
            "batch_demo",
            "UNKNOWN_PROPERTY",
        ),
    ],
)
def test_unicode_profile_schema_matrix(body, tool_name, expected_error):
    parsed = parse(body)
    error = validate_tool_arguments(
        BATCH_TOOLS,
        tool_name,
        json.dumps(parsed, ensure_ascii=False),
        phase="shape",
    )
    assert error is not None
    assert error.code == expected_error


def test_unicode_profile_valid_schema_matrix():
    body = (
        "items=＠\n＋alpha\n＋beta\n－\n"
        "users=＠\n＋\nname=Alice\nage=30\n"
        "tags=＠\n＋admin\n－\n－\n"
        "matrix=＠\n＋＠\n＋1\n＋2\n－\n－\n"
        "command=Get-ChildItem\n"
    )
    parsed = parse(body)
    assert validate_tool_arguments(
        BATCH_TOOLS,
        "batch_demo",
        json.dumps(parsed, ensure_ascii=False),
        phase="shape",
    ) is None


def test_unicode_profile_direct_mode_rejects_batch_and_accepts_direct_fields():
    assert parse("command=Get-ChildItem\nshell=powershell", allow_batch=False) == {
        "command": "Get-ChildItem",
        "shell": "powershell",
    }
    with pytest.raises(NativeGrammarError, match="batch grammar is disabled"):
        parse("items=＠\n＋one\n－", allow_batch=False)


def test_unicode_profile_metadata_is_experimental_and_exact():
    profile = resolve_native_grammar_profile(NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH)
    assert profile.status == "experimental"
    assert profile.array_open_marker == "＠"
    assert profile.array_item_marker == "＋"
    assert profile.array_scope_close_marker == "－"
    assert profile.cdata_open_marker == "「"
    assert profile.cdata_close_marker == "」"
    assert any(
        item["id"] == NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH
        and item["status"] == "experimental"
        for item in get_native_grammar_profile_metadata()
    )


def test_unicode_prompt_uses_new_dialect_without_beta_factorization(monkeypatch):
    settings = {
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": True,
        "native_grammar_syntax_version": NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH,
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "qa_daemon_enabled": False,
        "native_context_compaction_enabled": False,
    }
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)
    prompt = prompt_formatter.build_tool_guidance(
        BATCH_TOOLS,
        include_swarm_tools=False,
        include_worker_handoff=False,
    )
    assert "<array_field>=＠" in prompt
    assert "items (required; array[string])" in prompt
    assert "＋<item>" in prompt
    assert "users (optional; array[object])" in prompt
    assert "<object_array_field>=＠" in prompt
    assert "standalone －" in prompt
    assert "<multiline_string_field>=「" in prompt
    assert "CALL SHAPES (placeholders; use only declared fields):" in prompt
    assert "MultilineValue ::= `「` NL CDataText NL `」`" in prompt
    assert "Follow the active grammar/EBNF exactly" in prompt
    assert 'NL ::= "\\n"' in prompt
    assert "Label ::= [^\\r\\n]+" in prompt
    assert "CDataText ::= opaque multiline payload" in prompt
    assert "ExampleText ::= opaque non-executable text" in prompt
    assert "Value ::= SingleLineValue" in prompt
    assert "Assignment rule: split at the first ASCII equals sign" in prompt
    assert "Item ::= ScalarItem | ObjectItem | NestedArrayItem" in prompt
    assert "RelativePath ::= Path" in prompt
    assert "StandaloneClose ::= －" in prompt
    assert "NestedArrayMarker ::= ＋＠" in prompt
    assert "StandaloneMultilineClose ::= 」" in prompt
    assert "Array items are elements of one array argument" in prompt
    assert "Scalar decoding: true, false, null, integers, and floats" in prompt
    assert "Item recognition priority: exact ＋＠" in prompt
    assert "Empty object items are allowed" in prompt
    assert "@@end" not in prompt
    assert "+= " not in prompt
    assert "prefix/suffix factoring" in prompt


def test_unicode_non_batch_prompt_defines_complete_framing_grammar(monkeypatch):
    settings = {
        "use_native_grammar_protocol": True,
        "use_native_grammar_batch_mode": False,
        "native_grammar_syntax_version": NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH,
        "native_hub_agent_enabled": False,
        "native_sub_agent_enabled": False,
        "qa_daemon_enabled": False,
        "native_context_compaction_enabled": False,
    }
    monkeypatch.setattr(prompt_formatter, "get_bridge_settings", lambda: settings)
    prompt = prompt_formatter.build_tool_guidance(
        BATCH_TOOLS,
        include_swarm_tools=False,
        include_worker_handoff=False,
    )

    assert "LineStart ::= &{at_line_start}" in prompt
    assert 'NL ::= "\\n"' in prompt
    assert "MultilineAssignment ::= Path = 「 NL CDataText NL 」 NL" in prompt
    assert "ParamAssignment ::= Path = Value NL" in prompt
    assert "CDataText ::= opaque multiline payload" in prompt
    assert "ExampleText ::= opaque non-executable text" in prompt
    assert "Value ::= SingleLineValue" in prompt
    assert "Assignment rule: split at the first ASCII equals sign" in prompt
    assert "Scalar decoding: true, false, null, integers, and floats" in prompt
    assert "RelativePath ::= Path" in prompt
    assert "StandaloneMultilineClose ::= 」" in prompt
    assert "＠" not in prompt
    assert "＋" not in prompt
    assert "－" not in prompt


def test_unicode_boundary_scanner_keeps_close_marker_inside_fullwidth_cdata():
    text = ":::tool batch_demo\ncommand=「\n:::\n－\n」\n:::"
    block = find_native_tool_block(text)
    assert block is not None
    assert block.tool_name == "batch_demo"
    assert block.body.endswith("」\n")
    assert find_native_close_line(text, block.start) is not None


def test_unicode_boundary_and_cdata_recovery_matrix():
    assert has_unclosed_native_cdata("command=「\nline\n") is True
    assert has_unclosed_native_cdata("command=「\nline\n」\n") is False

    body = "command=「\nline」\nnext=value\n"
    normalized, repairs = normalize_attached_cdata_closes(
        body,
        declared_fields={"command", "next"},
    )
    assert repairs == 1
    assert normalized == "command=「\nline\n」\nnext=value\n"


def test_unicode_draft_recovery_preserves_nested_paths_and_items():
    body = (
        "users=＠\n"
        "＋\n"
        "name=Alice\n"
        "script=「\n"
        "line one\n"
        "」\n"
        "－\n"
        "items=＠\n"
        "＋「\n"
        "item body\n"
        "」\n"
        "－"
    )
    drafts = extract_closed_cdata_drafts(
        body,
        syntax_version=NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH,
    )
    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("users[0].script", "line one"),
        ("items[0]", "item body"),
    ]


def test_unicode_draft_recovery_keeps_incomplete_payload():
    drafts = extract_closed_cdata_drafts(
        "command=「\npartial payload",
        include_incomplete=True,
        syntax_version=NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH,
    )
    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("command", "partial payload")
    ]


def test_unicode_stream_split_and_normalization_contract():
    body = "users=＠\n＋\nname=Alice\nscript=「\nline\n」\n－"
    for split in range(1, len(body)):
        left, right = body[:split], body[split:]
        assert parse(left + right) == {
            "users": [{"name": "Alice", "script": "line"}]
        }

    assert unicodedata.normalize("NFC", "＠＋－「」") == "＠＋－「」"
    assert unicodedata.normalize("NFKC", "＠＋－「」") != "＠＋－「」"


def test_unicode_terminal_harvest_fallback_parses_fullwidth_profile():
    text = (
        ":::tool swarmExternalHarvest\n"
        "job_id=job-1\n"
        "close_after_harvest=false\n"
        "content=「\n"
        "final report\n"
        "」\n"
        ":::"
    )
    handoff = extract_terminal_harvest(text, "job-1")
    assert handoff is not None
    assert handoff.content == "final report"
    assert handoff.close_after_harvest is False
