"""Direct security regression tests for current runtime contracts."""

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException


def test_delete_job_rejects_traversal_before_filesystem_operation(monkeypatch, tmp_path):
    from api.routers import jobs

    monkeypatch.setattr(jobs, "JOBS_DIR", tmp_path / "jobs")
    (tmp_path / "jobs").mkdir()
    rmtree_calls = []
    monkeypatch.setattr(jobs.shutil, "rmtree", lambda path: rmtree_calls.append(path))
    with pytest.raises(HTTPException) as exc_info:
        jobs.delete_job("..")
    assert exc_info.value.status_code == 400
    assert rmtree_calls == []


def test_command_runner_enforces_allow_shell_before_popen(monkeypatch, tmp_path):
    from api.models import RunCommandRequest
    from api.routers import commands

    monkeypatch.setattr(
        commands,
        "load_job_meta",
        lambda _job_id: {"workspace_path": str(tmp_path), "policy": {"allow_network": True}},
    )
    monkeypatch.setattr(commands, "resolve_job_path", lambda _job_id, path: tmp_path / path)
    monkeypatch.setattr(commands, "validate_path_security", lambda *_args: None)
    monkeypatch.setattr(commands, "check_network_allowed", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        commands.subprocess,
        "Popen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Popen must not run")),
    )

    request = RunCommandRequest(
        job_id="job-test",
        shell="bash",
        cwd=".",
        command="printf first; printf second",
        allow_shell=False,
    )
    with pytest.raises(HTTPException) as exc_info:
        commands.run_command(request, object())
    assert exc_info.value.status_code == 403


def test_qa_pass_requires_first_line_verdict():
    from bridge_core.watchdog import _qa_report_is_pass

    assert _qa_report_is_pass("[FAIL]\nEvidence mentions [PASS]") is False
    assert _qa_report_is_pass("[BLOCKED]\n[PASS]") is False
    assert _qa_report_is_pass("[PASS]\nEvidence: [PASS] is only a referenced token") is True


@pytest.mark.asyncio
async def test_external_enqueue_is_idempotent_and_owner_bound(monkeypatch):
    from api.models import SwarmExternalEnqueueRequest
    import swarm.endpoints as endpoints
    from swarm_engine import SwarmEngine

    class Engine:
        enqueue_external_task = SwarmEngine.enqueue_external_task

        def __init__(self):
            self.lock = threading.RLock()
            self.tabs = {7: object(), 8: object()}
            self.external_results = {}
            self.external_metadata = {}
            self.external_job_metadata = {}
            self.external_callbacks = {}
            self.external_webhook_secrets = {}
            self.external_parent_tabs = {}
            self.pending = []

        def _queue_injection_no_lock(self, **kwargs):
            self.pending.append(kwargs)

        def save_state(self):
            return None

    engine = Engine()
    monkeypatch.setattr(endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(endpoints, "auth_dep", lambda *_args, **_kwargs: True)

    request = SwarmExternalEnqueueRequest(tab_id=7, text="same", client_job_id="job-1")
    first = await endpoints.swarm_external_enqueue(request, authorization="Bearer test")
    second = await endpoints.swarm_external_enqueue(request, authorization="Bearer test")
    assert first["job_id"] == second["job_id"] == "job-1"
    assert second["idempotent"] is True
    assert len(engine.pending) == 1

    with pytest.raises(Exception) as exc_info:
        await endpoints.swarm_external_enqueue(
            request.model_copy(update={"tab_id": 8}), authorization="Bearer test"
        )
    assert getattr(exc_info.value, "status_code", None) == 409


def test_job_event_cursor_advances_only_through_emitted_events(monkeypatch, tmp_path):
    from api.routers import jobs

    path = tmp_path / "events.ndjson"
    path.write_text('{"n":1}\n{"n":2}\n{"n":3}\n', encoding="utf-8")
    monkeypatch.setattr(jobs, "load_job_meta", lambda _job_id: {})
    monkeypatch.setattr(jobs, "events_path", lambda _job_id: path)

    first = jobs.get_job_events("job-test", max_events=1)
    second = jobs.get_job_events("job-test", offset=first["next_offset"], max_events=1)
    assert [item["n"] for item in first["events"]] == [1]
    assert [item["n"] for item in second["events"]] == [2]


def test_sidecar_manifest_mismatch_with_embedded_trust_anchor_rejects(monkeypatch, tmp_path):
    import setup_files
    import types

    fake_payload = types.SimpleNamespace(
        PAYLOAD_SHA256="a" * 64,
        ELECTRON_TREE_SHA256="e" * 64,
        SCANNER_TREE_SHA256="s" * 64,
    )
    monkeypatch.setitem(setup_files.sys.modules, "managed_sidecar_payload", fake_payload)

    # Manifest on disk with attacker-altered tree_sha256
    tampered_manifest = {
        "tree_sha256": "f" * 64,  # does not match "e" * 64
        "files": [],
    }
    assert (
        setup_files._verify_or_use_cached_sidecar(
            tmp_path,
            "external_electron",
            tmp_path / "external_electron",
            tampered_manifest,
            strict=False,
        )
        is False
    )

    # _sidecars_need_extraction returns True on tampered manifest
    (tmp_path / "external_electron").mkdir()
    (tmp_path / "external_electron" / "bundle_manifest.json").write_text(
        '{"tree_sha256": "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff", "artifact_kind": "executable-sidecar"}',
        encoding="utf-8",
    )
    (tmp_path / "MCP-Scanner").mkdir()
    (tmp_path / "MCP-Scanner" / "bundle_manifest.json").write_text(
        '{"tree_sha256": "' + "s" * 64 + '", "artifact_kind": "executable-sidecar"}',
        encoding="utf-8",
    )
    setup_files._write_sidecar_attestation(tmp_path, {}, payload_sha256="a" * 64)
    assert setup_files._sidecars_need_extraction(tmp_path) is True


def test_supervisor_pre_exec_integrity_check_rejects_tampered_executable(tmp_path):
    import json
    import backend_os_supervisor

    sidecar_dir = tmp_path / "sidecar"
    sidecar_dir.mkdir()
    exe = sidecar_dir / "BackendOS-Electron.exe"
    exe.write_bytes(b"tampered-executable-bytes")
    manifest_path = sidecar_dir / "bundle_manifest.json"
    manifest_path.write_text(
        json.dumps({
            "files": [
                {
                    "path": "BackendOS-Electron.exe",
                    "bytes": len(b"tampered-executable-bytes"),
                    "sha256": "0" * 64,  # wrong hash
                }
            ]
        }),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError) as exc_info:
        backend_os_supervisor._verify_sidecar_file_integrity(exe, manifest_path)
    assert "Pre-exec integrity check failed" in str(exc_info.value)
