import json

from bridge_core.tool_result_artifacts import (
    CHATGPT_TOOL_RESULT_PART_BYTES,
    write_large_tool_result_artifact,
)


def test_large_tool_result_artifact_preserves_ordered_utf8_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "bridge_core.tool_result_artifacts.artifacts_dir",
        lambda _job_id: tmp_path / "artifacts",
    )
    content = ("αβ🙂-line\n" * 16_000) + "tail"
    artifact = write_large_tool_result_artifact(
        content,
        request_id="req-test",
        tool_call_ids=["call-1"],
        job_id="mcp_default_session",
        part_bytes=1_200,
    )

    manifest = json.loads(artifact.manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema"] == "backendos.tool_result_artifact.v1"
    assert manifest["artifact_id"] == artifact.artifact_id
    assert manifest["tool_call_ids"] == ["call-1"]
    assert manifest["total_chars"] == len(content)
    assert manifest["total_bytes"] == len(content.encode("utf-8"))
    assert manifest["part_count"] == artifact.part_count
    assert artifact.part_count > 1

    reconstructed = "".join(
        (tmp_path / "artifacts" / "chatgpt-tool-results" / artifact.artifact_id / f"part-{item['index']:04d}-of-{artifact.part_count:04d}.txt")
        .read_text(encoding="utf-8")
        for item in manifest["parts"]
    )
    assert reconstructed == content
    assert artifact.total_bytes > CHATGPT_TOOL_RESULT_PART_BYTES


def test_large_tool_result_pointer_does_not_include_result_body(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "bridge_core.tool_result_artifacts.artifacts_dir",
        lambda _job_id: tmp_path / "artifacts",
    )
    secret_body = "unique-result-body-" * 1000
    artifact = write_large_tool_result_artifact(
        secret_body,
        request_id="req-pointer",
        part_bytes=128,
    )

    pointer = artifact.pointer_prompt
    assert str(artifact.manifest_path.resolve()) in pointer
    assert "unique-result-body" not in pointer
    assert "BackendOS will not choose or fetch a part automatically" in pointer
    assert "read/file tool" in pointer
