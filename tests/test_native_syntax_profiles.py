import json

import pytest

from bridge_core.parsers import NativeGrammarError, parse_grammar_to_json


def parse_standard(body):
    return json.loads(parse_grammar_to_json(body, syntax_version="standard"))


def parse_beta(body):
    return json.loads(parse_grammar_to_json(body, syntax_version="beta"))


def test_standard_v1_keeps_legacy_plus_items_and_implicit_scope_close():
    parsed = parse_standard("@@ tags = \n+ alpha\n+ beta\nnext=done")

    assert parsed == {"tags": ["alpha", "beta"], "next": "done"}


def test_beta_v2_requires_explicit_items_and_scope_end():
    parsed = parse_beta("@@ tags = \n+= alpha\n+= beta\n@@end\nnext=done")

    assert parsed == {"tags": ["alpha", "beta"], "next": "done"}


def test_beta_v2_rejects_standard_v1_batch_syntax():
    with pytest.raises(NativeGrammarError, match=r"array items use \+= value"):
        parse_beta("@@ tags = \n+ alpha\n@@end")


def test_beta_v2_rejects_implicit_array_scope_end():
    with pytest.raises(NativeGrammarError, match="unclosed array block; add @@end"):
        parse_beta("@@ tags = \n+= alpha")


def test_standard_v1_preserves_legacy_backslash_n_behavior():
    parsed = parse_standard(r"value=A\nB")

    assert parsed["value"] == "A\nB"


def test_beta_v2_preserves_literal_backslash_n_data():
    parsed = parse_beta(r"value=A\nB")

    assert parsed["value"] == r"A\nB"
