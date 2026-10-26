import json

import pytest

from bridge_core.tool_schema import validate_tool_arguments
from bridge_core.pipeline.draft_recovery import (
    DraftRecoveryError,
    DraftStore,
    ExtractedDraft,
    extract_closed_cdata_drafts,
)


def test_extracts_only_closed_cdata_and_preserves_content():
    body = (
        "file_path=C:\\project\\main.py\n"
        "new_string=<![CDATA[\n"
        "line 1\n"
        "C:\\Users\\NCO\\file.py\n"
        "]] >\n"
    ).replace("]] >", "]]>")
    body += "old_string=<![CDATA[\nunterminated\n"

    drafts = extract_closed_cdata_drafts(body)

    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("new_string", "line 1\nC:\\Users\\NCO\\file.py")
    ]


def test_unclosed_cdata_can_be_offered_as_a_feedback_draft():
    body = (
        "content=<![CDATA[\n"
        "line one\n"
        "line two\n"
        ":::\n"
    )

    assert extract_closed_cdata_drafts(body) == []
    drafts = extract_closed_cdata_drafts(body, include_incomplete=True)

    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("content", "line one\nline two")
    ]


def test_unicode_unframed_multiline_field_can_be_offered_as_a_draft():
    body = (
        "file_path=C:\\project\\main.py\n"
        "content=line one\n"
        "bare continuation\n"
        "line three\n"
        "next=value\n"
    )

    drafts = extract_closed_cdata_drafts(
        body,
        syntax_version="unicode_batch_v1",
        include_unframed_unicode=True,
        declared_fields={"file_path", "content", "next"},
    )

    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("content", "line one\nbare continuation\nline three")
    ]


def test_unicode_unframed_draft_rejects_attached_outer_close_suffix():
    body = (
        "pattern=*\n"
        "path=C:\\Users\\NCO\\OneDrive\\Desktop\\workspace\n"
        "⟵Kn}]\n"
    )

    drafts = extract_closed_cdata_drafts(
        body,
        syntax_version="unicode_frame_v1",
        include_unframed_unicode=True,
        declared_fields={"pattern", "path"},
    )

    assert drafts == []


def test_extracts_compact_cdata_form():
    drafts = extract_closed_cdata_drafts("content=<![CDATA[hello]]>\n")

    assert len(drafts) == 1
    assert drafts[0].field_path == "content"
    assert drafts[0].value == "hello"


@pytest.mark.parametrize("syntax_version", ["unicode_batch_v1", "unicode_frame_v1"])
def test_unicode_inline_close_does_not_steal_following_content_draft(
    syntax_version,
):
    body = (
        "file_path=「C:\\project\\main.py」\n"
        "content=「\n"
        "line one\n"
        "line two\n"
        "」\n"
    )

    drafts = extract_closed_cdata_drafts(
        body,
        syntax_version=syntax_version,
        include_unframed_unicode=True,
        declared_fields={"file_path", "content"},
    )

    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("content", "line one\nline two"),
    ]


def test_cdata_normalization_preserves_intentional_blank_lines_and_spaces():
    body = (
        "content=<![CDATA[\n"
        "\n"
        "  line one  \n"
        "\n"
        "]] >\n"
    ).replace("]] >", "]]>")

    drafts = extract_closed_cdata_drafts(body)

    assert drafts[0].value == "\n  line one  \n"


def test_inline_cdata_keeps_boundary_spaces_unchanged():
    drafts = extract_closed_cdata_drafts("content=<![CDATA[  hello  ]]>")

    assert drafts[0].value == "  hello  "


def test_resolves_nested_draft_once_for_the_owner_and_tool():
    store = DraftStore(clock=lambda: 100.0)
    offers = store.register(
        [ExtractedDraft("files[0].content", "exact\nsource")],
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    )
    token = offers[0].token

    resolved = store.resolve_json(
        json.dumps({"files": [{"content": token}]}),
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    )

    assert json.loads(resolved) == {"files": [{"content": "exact\nsource"}]}
    with pytest.raises(DraftRecoveryError, match="unknown or expired"):
        store.resolve_json(
            json.dumps({"content": token}),
            tool_name="edit",
            owner_tab_id=456,
            parent_tab_id=123,
        )


@pytest.mark.parametrize(
    ("tool_name", "owner_tab_id", "parent_tab_id", "message"),
    [
        ("write_file", 456, 123, "not valid for this tool"),
        ("edit", 789, 123, "belongs to another session"),
        ("edit", 456, 999, "belongs to another parent session"),
    ],
)
def test_draft_scope_rejects_wrong_owner_tool_or_parent(
    tool_name, owner_tab_id, parent_tab_id, message
):
    store = DraftStore(clock=lambda: 100.0)
    token = store.register(
        [ExtractedDraft("content", "secret source")],
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    )[0].token

    with pytest.raises(DraftRecoveryError, match=message):
        store.resolve_json(
            json.dumps({"content": token}),
            tool_name=tool_name,
            owner_tab_id=owner_tab_id,
            parent_tab_id=parent_tab_id,
        )


def test_expired_draft_is_not_resolvable():
    now = [100.0]
    store = DraftStore(ttl_seconds=10, clock=lambda: now[0])
    token = store.register(
        [ExtractedDraft("content", "source")],
        tool_name="edit",
        owner_tab_id=456,
    )[0].token
    now[0] = 111.0

    with pytest.raises(DraftRecoveryError, match="unknown or expired"):
        store.resolve_json(
            json.dumps({"content": token}),
            tool_name="edit",
            owner_tab_id=456,
        )


def test_non_draft_arguments_pass_through_without_store_access():
    store = DraftStore(clock=lambda: 100.0)
    args = json.dumps({"content": "ordinary literal @draft-not-valid"})

    assert store.resolve_json(args, tool_name="edit", owner_tab_id=456) == args


def test_inspect_json_reoffers_valid_draft_without_consuming_it():
    store = DraftStore(clock=lambda: 100.0)
    token = store.register(
        [ExtractedDraft("old_string", "old\nsource")],
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    )[0].token

    args = json.dumps({"old_string": token})
    offers = store.inspect_json(
        args,
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    )

    assert [offer.token for offer in offers] == [token]
    assert store.resolve_json(
        args,
        tool_name="edit",
        owner_tab_id=456,
        parent_tab_id=123,
    ) == json.dumps({"old_string": "old\nsource"}, ensure_ascii=False, separators=(",", ":"))


def test_preview_then_commit_consumes_draft_only_after_validation_passes():
    store = DraftStore(clock=lambda: 100.0)
    token = store.register(
        [ExtractedDraft("content", "long source")],
        tool_name="write",
        owner_tab_id=456,
    )[0].token
    args = json.dumps({"content": token})

    preview = store.preview_json(
        args,
        tool_name="write",
        owner_tab_id=456,
    )
    assert preview.resolved == {"content": "long source"}
    assert store.inspect_json(
        args,
        tool_name="write",
        owner_tab_id=456,
    )

    store.commit_preview(preview)
    with pytest.raises(DraftRecoveryError, match="changed or expired"):
        store.commit_preview(preview)


def test_preview_commit_rejects_expired_token_without_consuming_other_state():
    now = [100.0]
    store = DraftStore(ttl_seconds=10, clock=lambda: now[0])
    token = store.register(
        [ExtractedDraft("content", "source")],
        tool_name="write",
        owner_tab_id=456,
    )[0].token
    preview = store.preview_json(
        json.dumps({"content": token}),
        tool_name="write",
        owner_tab_id=456,
    )

    now[0] = 111.0
    with pytest.raises(DraftRecoveryError, match="changed or expired"):
        store.commit_preview(preview)


def test_resolved_schema_failure_keeps_draft_available_for_feedback():
    store = DraftStore(clock=lambda: 100.0)
    token = store.register(
        [ExtractedDraft("content", "short")],
        tool_name="write",
        owner_tab_id=456,
    )[0].token
    tool = {
        "type": "function",
        "function": {
            "name": "write",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "minLength": 20},
                },
                "required": ["content"],
            },
        },
    }
    args = json.dumps({"content": token})
    preview = store.preview_json(
        args,
        tool_name="write",
        owner_tab_id=456,
    )

    error = validate_tool_arguments(
        [tool],
        "write",
        preview.resolved,
        phase="resolved",
    )

    assert error is not None
    assert error.code == "MIN_LENGTH"
    assert store.inspect_json(
        args,
        tool_name="write",
        owner_tab_id=456,
    )


def test_extracts_cdata_with_canonical_object_array_paths():
    body = (
        "@@+ left[]\n"
        "content=<![CDATA[\nLEFT\n]]>\n"
        "@@end\n"
        "@@+ right[]\n"
        "content=<![CDATA[\nRIGHT\n]]>\n"
        "@@end\n"
    )

    drafts = extract_closed_cdata_drafts(body)

    assert [(draft.field_path, draft.value) for draft in drafts] == [
        ("left[0].content", "LEFT"),
        ("right[0].content", "RIGHT"),
    ]


def test_same_leaf_draft_tokens_cannot_be_exchanged():
    store = DraftStore(clock=lambda: 100.0)
    offers = store.register(
        [
            ExtractedDraft("left[0].content", "LEFT"),
            ExtractedDraft("right[0].content", "RIGHT"),
        ],
        tool_name="opaque-tool",
        owner_tab_id=1,
    )

    with pytest.raises(DraftRecoveryError, match="not valid for field"):
        store.resolve_json(
            json.dumps(
                {
                    "left": [{"content": offers[1].token}],
                    "right": [{"content": offers[0].token}],
                }
            ),
            tool_name="opaque-tool",
            owner_tab_id=1,
        )


def test_draft_restore_is_generic_for_two_arbitrary_string_fields():
    store = DraftStore(clock=lambda: 100.0)
    offers = store.register(
        [
            ExtractedDraft("first_value", "first\nvalue"),
            ExtractedDraft("second_value", "second\nvalue"),
        ],
        tool_name="client.tool.v7",
        owner_tab_id=7,
        parent_tab_id=3,
    )

    resolved = store.resolve_json(
        json.dumps(
            {
                "first_value": offers[0].token,
                "second_value": offers[1].token,
            }
        ),
        tool_name="client.tool.v7",
        owner_tab_id=7,
        parent_tab_id=3,
    )

    assert json.loads(resolved) == {
        "first_value": "first\nvalue",
        "second_value": "second\nvalue",
    }
