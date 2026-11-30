import json

import pytest

from bridge_core.parsers import NativeGrammarError, parse_grammar_to_json
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.prompt_formatter import convert_schema_to_grammar_prompt
from bridge_core.native_protocol import (
    find_native_close_line,
    find_native_compat_tool_block,
    find_native_example_block,
    find_legacy_tool_request_near_miss,
    find_native_missing_opener_near_miss,
    find_native_near_miss_tool,
    find_native_tool_block,
    find_unclosed_native_tool,
    classify_unclosed_native_tool_boundary,
    has_unclosed_native_cdata,
    has_unclosed_native_block,
    iter_native_tool_blocks,
    normalize_attached_cdata_closes,
)
from bridge_core.pipeline.worker_handoff import (
    build_worker_handoff_instruction,
    extract_terminal_harvest,
)
from bridge_core.pipeline.draft_recovery import DraftStore, extract_closed_cdata_drafts


def parse_beta(body):
    return parse_grammar_to_json(body, syntax_version="beta")


def test_batch_syntax_is_rejected_when_batch_mode_is_disabled():
    batch_body = "@@+ items[]\n+= one\n@@end"

    for syntax_version in ("standard", "beta"):
        try:
            parse_grammar_to_json(
                batch_body,
                syntax_version=syntax_version,
                allow_batch=False,
            )
        except NativeGrammarError as exc:
            assert "batch array/scope grammar is disabled" in str(exc)
        else:
            raise AssertionError(
                f"batch syntax must be rejected for {syntax_version} when disabled"
            )

    direct_body = "items[0]=one"
    assert json.loads(
        parse_grammar_to_json(
            direct_body,
            syntax_version="beta",
            allow_batch=False,
        )
    ) == {"items": ["one"]}


def test_unicode_direct_array_append_is_compatible_and_new_guidance_is_indexed():
    # Existing Gemini companion artifacts advertised ``queries[]`` while the
    # Unicode direct parser accepted only indexed paths.  Accept the already
    # emitted direct form, but guide every new task toward unambiguous indexes.
    assert json.loads(
        parse_grammar_to_json(
            "queries[]=localhost\nqueries[]=target\nqueries[]=gateway",
            syntax_version="unicode_frame_v1",
            allow_batch=False,
        )
    ) == {"queries": ["localhost", "target", "gateway"]}

    guidance = convert_schema_to_grammar_prompt(
        [{
            "type": "function",
            "function": {
                "name": "search_codebase",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "queries": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["queries"],
                },
            },
        }],
        use_batch_mode=False,
        syntax_version="unicode_frame_v1",
    )
    assert "queries[0] (required; string)" in guidance
    assert "do not use queries[]" in guidance
    assert "queries[] (required; string)" not in guidance


def test_near_miss_native_opener_is_diagnostic_only():
    profile = resolve_native_grammar_profile("unicode_frame_v1")

    assert find_native_near_miss_tool(
        "I will inspect tests.⟶tool pwsh\ncommand=ls tests\n⟵",
        {"pwsh"},
        profile=profile,
    ) == (
        "pwsh",
        "tool opener was not framed at a valid grammar boundary",
    )
    assert find_native_near_miss_tool(
        "⟶tool pwsh\ncommand=ls tests\n⟵",
        {"pwsh"},
        profile=profile,
    ) is None


def test_missing_unicode_opener_is_diagnostic_only_and_requires_a_bounded_shape():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    missing_opener = (
        "Let me emit one clean block.tool read_files\n"
        "files[0].path=C:\\Temp\\ee_status.txt\n"
        "⟵"
    )

    assert find_native_missing_opener_near_miss(
        missing_opener,
        {"read_files"},
        profile=profile,
    ) == (
        "read_files",
        "tool opener is missing the required Unicode frame marker",
    )
    assert find_native_compat_tool_block(
        missing_opener,
        valid_tool_names={"read_files"},
        profile=profile,
    ) is None
    assert find_native_missing_opener_near_miss(
        "Explain how to use tool read_files in prose.",
        {"read_files"},
        profile=profile,
    ) is None
    assert find_native_missing_opener_near_miss(
        "⟶tool read_files\nfiles[0].path=C:\\Temp\\ee_status.txt\n⟵",
        {"read_files"},
        profile=profile,
    ) is None


def test_legacy_tool_request_near_miss_is_diagnostic_and_request_scoped():
    legacy = (
        "Measured data is authoritative.\n\n"
        "<tool requests>\n"
        '{"name":"editor","input":{"path":"C:\\\\work\\\\report.md","new_text":"fixed"}}\n'
        "</tool>"
    )

    assert find_legacy_tool_request_near_miss(legacy, {"editor", "run_commands"}) == (
        "editor",
        "legacy <tool requests> wrapper is not the active native grammar; "
        "the request was not executed",
    )
    assert find_legacy_tool_request_near_miss(legacy, {"run_commands"}) is None
    assert find_legacy_tool_request_near_miss(
        '<tool requests>{"name":"editor","input":"example only"}</tool>',
        {"editor"},
    ) is None


def test_unclosed_native_cdata_only_matches_an_open_multiline_field():
    assert has_unclosed_native_cdata("content=<![CDATA[\nline one\n") is True
    assert has_unclosed_native_cdata(
        "content=<![CDATA[\nline one\n]]>\n"
    ) is False
    assert has_unclosed_native_cdata(
        "pattern=**/*.png\npath=apps/web/public\n"
    ) is False


def test_close_marker_inside_cdata_is_not_a_tool_boundary():
    text = (
        ":::tool run_command\n"
        "code=<![CDATA[\n"
        "print('before')\n"
        ":::\n"
        "print('after')\n"
        "]]" + ">\n"
        ":::"
    )

    block = find_native_tool_block(text)

    assert block is not None
    assert ":::" in block.body
    assert "print('after')" in block.body
    parsed = json.loads(parse_beta(block.body.strip()))
    assert ":::" in parsed["code"]
    assert "print('after')" in parsed["code"]
    assert not has_unclosed_native_block(text)


def test_multiline_cdata_preserves_literal_terminator_text():
    text = (
        ":::tool fs_write\n"
        "content=<![CDATA[\n"
        "prefix]]>suffix\n"
        "]]" + ">\n"
        ":::"
    )

    block = find_native_tool_block(text)

    assert block is not None
    parsed = json.loads(parse_beta(block.body.strip()))
    assert parsed["content"] == "prefix]]>suffix"


def test_multiline_cdata_requires_standalone_terminator_line():
    text = (
        ":::tool fs_write\n"
        "content=<![CDATA[\n"
        "line one\n"
        "line two]]>\n"
        ":::"
    )

    assert find_native_tool_block(text) is None
    assert has_unclosed_native_block(text)


def test_multiline_cdata_normalizes_lf_and_crlf_framing_once():
    for syntax_version in ("standard", "beta"):
        lf = json.loads(
            parse_grammar_to_json(
                "content=<![CDATA[\nline\n]]>", syntax_version=syntax_version
            )
        )["content"]
        crlf = json.loads(
            parse_grammar_to_json(
                "content=<![CDATA[\r\nline\r\n]]>", syntax_version=syntax_version
            )
        )["content"]

        assert lf == "line"
        assert crlf == "line"


def test_two_string_cdata_fields_use_the_same_direct_normalization():
    parsed = json.loads(
        parse_beta(
            "old_string=<![CDATA[\nOLD\n]]>\n"
            "new_string=<![CDATA[\r\nNEW\r\n]]>"
        )
    )

    assert parsed == {"old_string": "OLD", "new_string": "NEW"}


def test_multiline_cdata_preserves_intentional_boundary_whitespace():
    parsed = json.loads(
        parse_beta("content=<![CDATA[\n\n  line  \n\n]]>")
    )

    assert parsed["content"] == "\n  line  \n"


def test_scalar_value_preserves_backslash_n_in_windows_paths():
    body = r"file_path=C:\tests\fixtures\netsh_localized.txt"

    parsed = json.loads(parse_beta(body))

    assert parsed["file_path"] == r"C:\tests\fixtures\netsh_localized.txt"


def test_scalar_value_preserves_backslash_t_literal():
    body = r"command=Write-Output ('PROBE_T=[A\tB]')"

    parsed = json.loads(parse_beta(body))

    assert parsed["command"] == r"Write-Output ('PROBE_T=[A\tB]')"


def test_large_cdata_payload_is_not_cut_at_one_mib():
    content = "x" * (1024 * 1024 + 1)
    parsed = json.loads(
        parse_beta(f"content=<![CDATA[{content}]]>")
    )

    assert parsed["content"] == content


def test_empty_native_tool_block_is_valid():
    block = find_native_tool_block(":::tool set_as_hub\n:::")

    assert block is not None
    assert block.tool_name == "set_as_hub"
    assert block.body == ""


def test_unicode_frame_profile_uses_directional_boundary_without_affecting_legacy():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    text = (
        "⟶tool write\n"
        "file_path=.cache/parser-test.txt\n"
        "content=「\n"
        "line one\n"
        "⟵\n"
        "line two\n"
        "」\n"
        "⟵"
    )

    block = find_native_tool_block(text, profile=profile)

    assert block is not None
    assert block.tool_name == "write"
    assert "⟵" in block.body
    parsed = json.loads(
        parse_grammar_to_json(
            block.body.strip(),
            syntax_version="unicode_frame_v1",
            allow_batch=True,
        )
    )
    assert parsed["content"] == "line one\n⟵\nline two"
    assert find_native_tool_block(text) is None

    legacy = ":::tool write\ncontent=「\nline\n」\n:::"
    assert find_native_tool_block(legacy, profile=profile) is None
    assert find_native_tool_block(legacy) is not None


def test_unicode_frame_parser_ignores_punctuation_wrapper_noise_at_boundaries():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    text = (
        "<⟶tool pwsh\n"
        "command=「\n"
        "Write-Output 'hello'\n"
        "」\n"
        "description=Inspect one command\n"
        "⟵\""
    )

    block = find_native_tool_block(text, profile=profile)

    assert block is not None
    assert block.start == 0
    assert block.tool_name == "pwsh"
    assert block.body.endswith("description=Inspect one command\n")
    assert find_native_tool_block(text) is None


def test_unicode_frame_profile_detects_unclosed_outer_block():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    text = "⟶tool write\nfile_path=one.txt"

    assert find_unclosed_native_tool(
        text,
        valid_tool_names={"write"},
        profile=profile,
    ) == ("write", "file_path=one.txt")
    assert has_unclosed_native_block(
        text,
        valid_tool_names={"write"},
        profile=profile,
    ) is True


@pytest.mark.parametrize(
    ("syntax_version", "body", "expected"),
    [
        (
            "unicode_frame_v1",
            "code=「\nconst value = 1;\n」\n⟵Knights",
            "attached_close",
        ),
        (
            "beta",
            "command=echo ok\n:::trailing",
            "attached_close",
        ),
        (
            "unicode_frame_v1",
            "code=「\n⟵Knights\n」\n",
            "missing_close",
        ),
        (
            "unicode_frame_v1",
            "code=「\nconst value = 1;\n」\n",
            "missing_close",
        ),
    ],
)
def test_unclosed_boundary_classifier_is_profile_aware_and_ignores_inner_payload(
    syntax_version,
    body,
    expected,
):
    assert classify_unclosed_native_tool_boundary(
        body,
        profile=resolve_native_grammar_profile(syntax_version),
    ) == expected


def test_unicode_frame_inert_example_heading_is_not_an_unclosed_executable_block():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    text = (
        "⟶# Plaintext Response (No Tools)\n"
        "This is ordinary assistant prose, not a tool call.\n"
    )

    assert find_unclosed_native_tool(
        text,
        valid_tool_names={"write"},
        profile=profile,
    ) is None
    assert has_unclosed_native_block(
        text,
        valid_tool_names={"write"},
        profile=profile,
    ) is False


def test_unicode_frame_checkpoint_uses_the_normal_tool_call_boundary():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    text = (
        "⟶tool checkpoint\n"
        "intent=「\n"
        "Review the completed work.\n"
        "」\n"
        "⟵"
    )

    block = find_native_tool_block(text, profile=profile)

    assert block is not None
    assert block.tool_name == "checkpoint"
    assert "intent=「" in block.body


def test_unicode_frame_profile_uses_checkpoint_and_example_boundaries():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    text = (
        "⟶# illustrative example\n"
        "⟶tool write\n"
        "content=example\n"
        "⟵\n"
        "⟵\n"
        "⟶checkpoint\n"
        "intent=run QA\n"
        "⟵\n"
        "⟶tool write\n"
        "content=real\n"
        "⟵"
    )

    example = find_native_example_block(text, profile=profile)
    assert example is not None
    assert text[example[0] : example[1]].startswith("⟶# illustrative")
    assert find_native_example_block(text) is None

    blocks = list(iter_native_tool_blocks(text, profile=profile))
    assert [block.body for block in blocks] == ["content=real\n"]
    assert find_native_close_line("intent\n⟵\nrest", profile=profile) == (7, 8)
    assert not has_unclosed_native_block(
        "⟶checkpoint\nintent=run QA\n⟵", profile=profile
    )
    assert has_unclosed_native_block(
        "⟶checkpoint\nintent=run QA", profile=profile
    )


def test_unicode_frame_boundary_survives_all_concatenation_splits():
    profile = resolve_native_grammar_profile("unicode_frame_v1")
    text = "⟶tool write\nfile_path=one.txt\ncontent=value\n⟵"

    for split in range(len(text) + 1):
        reassembled = text[:split] + text[split:]
        block = find_native_tool_block(reassembled, profile=profile)
        assert block is not None, split
        assert block.tool_name == "write"


def test_declared_direct_marker_is_recovered_without_global_text_heuristic():
    text = ":::ask_user_question\nquestion=Continue?\n:::"

    assert find_native_tool_block(text) is None
    block = find_native_compat_tool_block(
        text,
        valid_tool_names={"ask_user_question"},
    )

    assert block is not None
    assert block.tool_name == "ask_user_question"
    assert block.body == "question=Continue?\n"


def test_direct_marker_requires_declared_tool_name_and_ignores_examples():
    direct = ":::not_declared\nvalue=1\n:::"
    example = ":::# example\n:::ask_user_question\nquestion=raw\n:::\n:::"

    assert find_native_compat_tool_block(
        direct,
        valid_tool_names={"ask_user_question"},
    ) is None
    assert find_native_compat_tool_block(
        example,
        valid_tool_names={"ask_user_question"},
    ) is None


def test_declared_direct_marker_without_close_enters_global_feedback_detection():
    text = ":::ask_user_question\nquestion=Continue?"

    assert find_unclosed_native_tool(
        text,
        valid_tool_names={"ask_user_question"},
    ) == ("ask_user_question", "question=Continue?")
    assert has_unclosed_native_block(
        text,
        valid_tool_names={"ask_user_question"},
    ) is True
    assert has_unclosed_native_block(
        ":::unknown_tool\nvalue=1",
        valid_tool_names={"ask_user_question"},
    ) is False


def test_nested_native_opener_cannot_be_executed_as_inner_compat_tool():
    text = (
        ":::tool edit\n"
        "file_path=C:\\workspace\\file.txt\n"
        "old_string=before\n"
        ":::tool write\n"
        "file_path=C:\\workspace\\other.txt\n"
        "content=payload\n"
        ":::\n"
    )

    assert find_native_tool_block(text) is None
    assert find_native_compat_tool_block(
        text,
        valid_tool_names={"edit", "write"},
    ) is None
    assert find_unclosed_native_tool(
        text,
        valid_tool_names={"edit", "write"},
    ) == ("edit", "file_path=C:\\workspace\\file.txt\nold_string=before\n")


def test_parity_ignores_prose_and_examples_but_detects_unclosed_blocks():
    assert not has_unclosed_native_block("Prose mentions ::: once.")
    assert not has_unclosed_native_block(":::# example\ntext\n:::")
    assert has_unclosed_native_block(":::tool run_command\ncommand=echo hi")
    assert has_unclosed_native_block(":::tool run_command")
    assert has_unclosed_native_block(":::checkpoint")


def test_checkpoint_close_line_requires_standalone_marker_and_respects_cdata():
    assert find_native_close_line("intent\n:::\nmore") == (7, 10)
    assert find_native_close_line("intent\n:::not-a-close\nmore\n:::") == (
        27,
        30,
    )
    assert find_native_close_line("intent\n  :::\nmore\n:::") == (18, 21)
    assert find_native_close_line(
        "summary=<![CDATA[\nline\n:::\nmore\n]]>\n:::\n"
    ) == (36, 39)


def test_example_comment_hides_nested_native_tools_from_parser():
    text = (
        ":::# set_as_hub rồi subagent\n"
        ":::tool set_as_hub\n"
        ":::\n"
        ":::tool subagent\n"
        "prompt=raw example\n"
        ":::\n"
        ":::\n"
        ":::tool real_tool\n"
        "value=1\n"
        ":::"
    )

    blocks = list(iter_native_tool_blocks(text))

    assert [block.tool_name for block in blocks] == ["real_tool"]
    assert not has_unclosed_native_block(text)


def test_native_tool_examples_inside_think_are_opaque_and_not_duplicated():
    text = (
        "<think>\n"
        "I will show an example:\n"
        ":::tool write\n"
        "file_path=inside-think.txt\n"
        "content=example\n"
        ":::\n"
        "</think>\n"
        ":::tool write\n"
        "file_path=real.txt\n"
        "content=real\n"
        ":::\n"
    )

    blocks = list(iter_native_tool_blocks(text))

    assert [block.tool_name for block in blocks] == ["write"]
    assert blocks[0].body == "file_path=real.txt\ncontent=real\n"
    assert not has_unclosed_native_block(text)


def test_no_space_example_marker_does_not_hide_following_tool_block():
    text = (
        ":::#glob\n"
        "pattern=**\n"
        "path=C:\\workspace\n"
        ":::\n"
        ":::tool pwsh\n"
        "command=Get-ChildItem\n"
        ":::\n"
    )

    example = find_native_example_block(text)
    blocks = list(iter_native_tool_blocks(text))

    assert example is not None
    assert [block.tool_name for block in blocks] == ["pwsh"]
    assert not has_unclosed_native_block(text)


def test_unclosed_example_comment_is_not_an_executable_recovery_condition():
    text = ":::# example\n:::tool subagent\n:::\n"

    assert not has_unclosed_native_block(text)


def test_inline_protocol_references_in_prose_are_not_native_blocks():
    text = (
        "ToolCall | :::tool <name> | executes a real tool\n"
        "Checkpoint | :::checkpoint | starts QA\n"
        "No native block follows."
    )

    assert find_native_tool_block(text) is None
    assert not has_unclosed_native_block(text)


def test_native_opener_must_start_at_line_boundary():
    text = "prefix :::tool run_command\ncommand=echo hi\n:::"

    assert find_native_tool_block(text) is None
    assert not has_unclosed_native_block(text)


def test_multiple_native_tool_blocks_are_iterated_in_order():
    text = ":::tool first\na=1\n:::\n:::tool second\nb=2\n:::"
    blocks = list(iter_native_tool_blocks(text))

    assert [block.tool_name for block in blocks] == ["first", "second"]


def test_attached_cdata_close_is_recovered_using_declared_next_field():
    body = (
        "file_path=C:\\work\\server.py\n"
        "old_string=<![CDATA[\n"
        "old line\n"
        "old end]]>\n"
        "new_string=<![CDATA[\n"
        "new line\n"
        "new end]]>\n"
        ":::\n"
    )

    normalized, repairs = normalize_attached_cdata_closes(
        body,
        {"file_path", "old_string", "new_string"},
    )
    block = find_native_tool_block(":::tool edit\n" + normalized)

    assert repairs == 2
    assert block is not None
    assert json.loads(parse_beta(block.body.strip())) == {
        "file_path": "C:\\work\\server.py",
        "old_string": "old line\nold end",
        "new_string": "new line\nnew end",
    }


def test_recovered_cdata_fields_become_independent_scoped_draft_tokens():
    body = (
        "old_string=<![CDATA[\n"
        "old line\n"
        "old end]]>\n"
        "new_string=<![CDATA[\n"
        "new line\n"
        "new end]]>\n"
        ":::\n"
    )
    normalized, repairs = normalize_attached_cdata_closes(
        body,
        {"old_string", "new_string"},
    )
    drafts = extract_closed_cdata_drafts(normalized)

    assert repairs == 2
    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("old_string", "old line\nold end"),
        ("new_string", "new line\nnew end"),
    ]

    store = DraftStore(clock=lambda: 100.0)
    offers = store.register(
        drafts,
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    )
    resolved = store.resolve_json(
        json.dumps(
            {
                "old_string": offers[0].token,
                "new_string": offers[1].token,
            }
        ),
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    )

    assert json.loads(resolved) == {
        "old_string": "old line\nold end",
        "new_string": "new line\nnew end",
    }


def test_attached_cdata_close_is_not_recovered_without_schema_boundary():
    body = "old_string=<![CDATA[\nsource]]>\nunknown_field=next\n:::\n"

    normalized, repairs = normalize_attached_cdata_closes(
        body,
        {"old_string"},
    )

    assert repairs == 0
    assert normalized == body


def test_missing_cdata_close_is_not_guessed_or_repaired():
    body = (
        "old_string=<![CDATA[\n"
        "source\n"
        "new_string=next\n"
        ":::\n"
    )

    normalized, repairs = normalize_attached_cdata_closes(
        body,
        {"old_string", "new_string"},
    )

    assert repairs == 0
    assert normalized == body


def test_array_items_use_explicit_plus_equals_marker():
    body = (
        "@@ commands =\n"
        "+= Get-ChildItem -Force\n"
        "+= git status --short\n"
        "@@end\n"
        "@@+ files.path = C:\\workspace\\\n"
        "+= README.md\n"
        "@@end\n"
    )

    parsed = json.loads(parse_beta(body))

    assert parsed["commands"] == ["Get-ChildItem -Force", "git status --short"]
    assert parsed["files"] == [{"path": "C:\\workspace\\README.md"}]


def test_markdown_bullets_are_rejected_in_object_array_scope():
    body = (
        "@@+ questions\n"
        "- id = files\n"
        "@@end\n"
    )

    try:
        parse_beta(body)
    except NativeGrammarError as exc:
        assert "line 2" in str(exc)
        assert "markdown bullets" in str(exc)
    else:
        raise AssertionError("markdown bullet must not be recovered as tool syntax")


def test_object_array_keeps_hyphens_inside_explicit_values():
    body = "@@+ questions\nquestion=Read file-name.md from C:\\workspace\\\n@@end"

    parsed = json.loads(parse_beta(body))

    assert parsed["questions"][0]["question"] == (
        "Read file-name.md from C:\\workspace\\"
    )


def test_nested_object_batch_uses_explicit_parent_index():
    body = (
        "@@+ questions\n"
        "id=files\n"
        "question=Choose a file\n"
        "@@+ questions[0].options\n"
        "label=Summary\n"
        "description=Read a short summary\n"
        "@@end\n"
        "@@+ questions[0].options\n"
        "label=Full\n"
        "description=Read the complete file\n"
        "@@end\n"
        "@@end\n"
    )

    parsed = json.loads(parse_beta(body))

    assert parsed["questions"][0]["options"] == [
        {"label": "Summary", "description": "Read a short summary"},
        {"label": "Full", "description": "Read the complete file"},
    ]


def test_worker_handoff_uses_native_protocol_when_enabled():
    prompt = build_worker_handoff_instruction(
        "sub-test123",
        use_native_grammar=True,
        close_after_harvest=True,
    )

    assert "<call:swarmExternalHarvest>" not in prompt
    block = find_native_tool_block(prompt)

    assert block is not None
    assert block.tool_name == "swarmExternalHarvest"
    parsed = json.loads(parse_beta(block.body.strip()))
    assert parsed["job_id"] == "sub-test123"
    assert parsed["close_after_harvest"] is True
    assert parsed["content"] == "<final result>"


def test_worker_handoff_uses_unicode_frame_profile_boundary():
    prompt = build_worker_handoff_instruction(
        "frame-job123",
        use_native_grammar=True,
        close_after_harvest=True,
        syntax_version="unicode_frame_v1",
    )

    assert "⟶tool swarmExternalHarvest" in prompt
    assert "⟵" in prompt
    block = find_native_tool_block(
        prompt,
        profile=resolve_native_grammar_profile("unicode_frame_v1"),
    )
    assert block is not None
    parsed = json.loads(
        parse_grammar_to_json(
            block.body.strip(),
            syntax_version="unicode_frame_v1",
            allow_batch=True,
        )
    )
    assert parsed["job_id"] == "frame-job123"
    assert parsed["close_after_harvest"] is True
    assert parsed["content"] == "<final result>"
    handoff = extract_terminal_harvest(
        prompt[prompt.index("⟶tool swarmExternalHarvest") :].strip(),
        "frame-job123",
        syntax_version="unicode_frame_v1",
    )
    assert handoff is not None
    assert handoff.content == "<final result>"


def test_worker_handoff_uses_xml_protocol_when_native_is_disabled():
    prompt = build_worker_handoff_instruction("sub-test123", use_native_grammar=False)

    assert ":::tool swarmExternalHarvest" not in prompt
    assert '<call:swarmExternalHarvest>{"job_id": "sub-test123"' in prompt
    assert '"close_after_harvest": false' in prompt
