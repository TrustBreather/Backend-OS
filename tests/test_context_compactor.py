import json

from bridge_core import context_compactor


def test_compaction_bootstrap_references_snapshot_file_without_inlining_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(context_compactor, "_snapshot_dir", lambda: tmp_path)
    summary = "Intent: preserve this exact checkpoint.\nNext: read the file before acting."

    snapshot = context_compactor.save_context_snapshot(
        tab_id=41,
        summary=summary,
        reason="test_rotation",
    )
    bootstrap = context_compactor.build_compaction_bootstrap(snapshot, previous_tab_id=41)

    assert snapshot.path.is_absolute()
    assert snapshot.path.exists()
    assert snapshot.path.suffix == ".md"
    assert snapshot.path.read_text(encoding="utf-8") == summary + "\n"
    metadata_path = tmp_path / f"{snapshot.context_id}.json"
    assert metadata_path.exists()
    assert json.loads(metadata_path.read_text(encoding="utf-8"))["summary"] == summary
    assert len(snapshot.path.read_text(encoding="utf-8").splitlines()) == len(summary.splitlines())
    assert "\\n" not in snapshot.path.read_text(encoding="utf-8")
    assert bootstrap == (
        "[BACKENDOS CONTEXT ROTATION — CONTINUE SESSION]\n"
        "Read the snapshot first.\n"
        f"snapshot_path={snapshot.path.resolve()}\n"
        "[BACKENDOS CONTEXT ROTATION — END]\n"
    )
    assert summary not in bootstrap
