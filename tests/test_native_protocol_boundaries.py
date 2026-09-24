import json

from bridge_core.parsers import parse_grammar_to_json
from bridge_core.native_protocol import (
    find_native_tool_block,
    has_unclosed_native_block,
    iter_native_tool_blocks,
)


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
    parsed = json.loads(parse_grammar_to_json(block.body.strip()))
    assert ":::" in parsed["code"]
    assert "print('after')" in parsed["code"]
    assert not has_unclosed_native_block(text)


def test_empty_native_tool_block_is_valid():
    block = find_native_tool_block(":::tool set_as_hub\n:::")

    assert block is not None
    assert block.tool_name == "set_as_hub"
    assert block.body == ""


def test_parity_ignores_prose_and_examples_but_detects_unclosed_blocks():
    assert not has_unclosed_native_block("Prose mentions ::: once.")
    assert not has_unclosed_native_block(":::# example\ntext\n:::")
    assert has_unclosed_native_block(":::tool run_command\ncommand=echo hi")
    assert has_unclosed_native_block(":::tool run_command")
    assert has_unclosed_native_block(":::checkpoint")


def test_multiple_native_tool_blocks_are_iterated_in_order():
    text = ":::tool first\na=1\n:::\n:::tool second\nb=2\n:::"
    blocks = list(iter_native_tool_blocks(text))

    assert [block.tool_name for block in blocks] == ["first", "second"]


def test_unicode_bullets_are_not_included_in_forgiving_batch_values():
    body = (
        "@@ commands =\n"
        "• Get-ChildItem -Force\n"
        "• git status --short\n"
        "@@+ files.path = C:\\workspace\\\n"
        "• README.md\n"
    )

    parsed = json.loads(parse_grammar_to_json(body))

    assert parsed["commands"] == ["Get-ChildItem -Force", "git status --short"]
    assert parsed["files"] == [{"path": "C:\\workspace\\README.md"}]
