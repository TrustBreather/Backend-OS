import json
from pathlib import Path
from types import SimpleNamespace

from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
from bridge_core.pipeline.prompt_builder import (
    _chatgpt_tool_result_inline_limit,
    _chatgpt_tool_result_part_bytes,
)
from bridge_core.tool_result_artifacts import (
    CHATGPT_TOOL_RESULT_PART_BYTES,
    CHATGPT_FREE_TOOL_RESULT_INLINE_CHAR_LIMIT,
    CHATGPT_FREE_TOOL_RESULT_PART_BYTES,
    CHATGPT_TOOL_RESULT_INLINE_CHAR_LIMIT,
    write_large_tool_result_manifest,
)
import swarm_engine as swarm_engine_module


def test_large_tool_result_artifact_preserves_ordered_utf8_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "bridge_core.tool_result_artifacts.artifacts_dir",
        lambda _job_id: tmp_path / "artifacts",
    )
    first_content = ("αβ🙂-line\n" * 16_000) + "tail"
    second_content = "second-tool-result\n" * 600
    artifact = write_large_tool_result_manifest(
        [
            {
                "index": 1,
                "tool_call_id": "call-1",
                "tool_name": "read",
                "content": first_content,
            },
            {
                "index": 2,
                "tool_call_id": "call-2",
                "tool_name": "read",
                "content": second_content,
            },
        ],
        request_id="req-test",
        job_id="mcp_default_session",
        part_bytes=1_200,
    )

    manifest = json.loads(artifact.manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema"] == "backendos.tool_result_artifact.v2"
    assert manifest["artifact_id"] == artifact.artifact_id
    assert manifest["tool_call_ids"] == ["call-1", "call-2"]
    assert manifest["result_count"] == 2
    assert manifest["total_chars"] == len(first_content) + len(second_content)
    assert manifest["total_bytes"] == len(first_content.encode("utf-8")) + len(second_content.encode("utf-8"))
    assert manifest["part_count"] == artifact.part_count
    assert artifact.part_count > 1

    assert [item["tool_call_id"] for item in manifest["results"]] == [
        "call-1",
        "call-2",
    ]
    for item, expected in zip(manifest["results"], [first_content, second_content]):
        reconstructed = "".join(
            Path(part["path"]).read_text(encoding="utf-8")
            for part in item["parts"]
        )
        assert reconstructed == expected
    assert artifact.total_bytes > CHATGPT_TOOL_RESULT_PART_BYTES


def test_large_tool_result_pointer_does_not_include_result_body(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "bridge_core.tool_result_artifacts.artifacts_dir",
        lambda _job_id: tmp_path / "artifacts",
    )
    secret_body = "unique-result-body-" * 1000
    artifact = write_large_tool_result_manifest(
        [{"tool_call_id": "call-pointer", "content": secret_body}],
        request_id="req-pointer",
        part_bytes=128,
    )

    pointer = artifact.pointer_prompt
    assert str(artifact.manifest_path.resolve()) in pointer
    assert "unique-result-body" not in pointer
    assert "BackendOS will not choose or fetch a part automatically" in pointer
    assert "read/file tool" in pointer


def test_message_normalizer_preserves_per_call_identity_for_artifact_index():
    ctx = PipelineContext(
        request=SimpleNamespace(),
        messages=[
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call-read",
                        "type": "function",
                        "function": {"name": "read", "arguments": "{}"},
                    },
                    {
                        "id": "call-grep",
                        "type": "function",
                        "function": {"name": "grep", "arguments": "{}"},
                    },
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call-read",
                "content": '{"items":["alpha"]}',
            },
            {
                "role": "tool",
                "tool_call_id": "call-grep",
                "content": '{"items":["beta"]}',
            },
        ],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "grep",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ],
        bridge_settings={"inject_line_numbers": False},
    )

    MessageNormalizer.format_chat_history(ctx)

    assert [entry["tool_call_id"] for entry in ctx.tool_result_artifact_entries] == [
        "call-read",
        "call-grep",
    ]
    assert [entry["tool_name"] for entry in ctx.tool_result_artifact_entries] == [
        "read",
        "grep",
    ]


def test_free_chatgpt_capability_uses_lower_pointer_threshold_only_with_positive_evidence(
    tmp_path, monkeypatch
):
    from swarm_engine import SwarmEngine

    engine = SwarmEngine(persistence_path=tmp_path / "swarm-state.json")
    monkeypatch.setattr(swarm_engine_module, "swarm_engine", engine)
    try:
        assert engine.register_tab(
            910003,
            "electron_chatgpt",
            provider="chatgpt",
            registration_kind="electron",
            profile_id="default",
            profile_name="Default",
        )
        engine.tabs[910003].capabilities["chatgpt_account_tier"] = "free"
        assert _chatgpt_tool_result_inline_limit(910003, "chatgpt") == CHATGPT_FREE_TOOL_RESULT_INLINE_CHAR_LIMIT
        assert _chatgpt_tool_result_part_bytes(910003, "chatgpt") == CHATGPT_FREE_TOOL_RESULT_PART_BYTES
        assert CHATGPT_FREE_TOOL_RESULT_PART_BYTES < CHATGPT_FREE_TOOL_RESULT_INLINE_CHAR_LIMIT

        engine.tabs[910003].capabilities["chatgpt_account_tier"] = "unknown"
        assert _chatgpt_tool_result_inline_limit(910003, "chatgpt") == CHATGPT_TOOL_RESULT_INLINE_CHAR_LIMIT
        assert _chatgpt_tool_result_part_bytes(910003, "chatgpt") == CHATGPT_TOOL_RESULT_PART_BYTES
        assert _chatgpt_tool_result_inline_limit(910003, "gemini") == CHATGPT_TOOL_RESULT_INLINE_CHAR_LIMIT
    finally:
        engine.stop_state_writer()
