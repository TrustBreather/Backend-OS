"""Pure contract tests for the exact-process BackendOS supervisor."""

from __future__ import annotations

import importlib.util
import pathlib


ROOT = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "backend_os_supervisor.py"
SPEC = importlib.util.spec_from_file_location("backend_os_supervisor", MODULE_PATH)
assert SPEC and SPEC.loader
supervisor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(supervisor)


def test_config_uses_local_backend_and_electron_contract(monkeypatch):
    monkeypatch.setenv("PORT", "3210")
    monkeypatch.setenv("BACKENDOS_ELECTRON_HOST_PORT", "3220")
    monkeypatch.setenv("BACKENDOS_CODEX_CHATGPT_PORT", "17842")
    monkeypatch.setenv("BACKENDOS_CODEX_CHATGPT_EMBEDDED_CDP_PORT", "65355")
    monkeypatch.setenv("BACKENDOS_ELECTRON_HOST_TOKEN", "test-local-token")
    config = supervisor.configured()
    assert config["backend_url"] == "http://127.0.0.1:3210"
    assert config["electron_url"] == "http://127.0.0.1:3220"
    assert config["runtime_port"] == 17842
    assert config["cdp_port"] == 65355
    assert config["host_token"] == "test-local-token"


def test_supervisor_has_narrow_process_markers_and_no_global_kill():
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert "launcher.py" in source
    assert "external_electron" in source
    assert "codex-chatgpt-web" in source
    assert "taskkill /IM" not in source
    assert "for /f" not in source
    assert "_pid_from_file" in source
    assert "state_pid" in source


def test_trace_schema_excludes_secrets_and_raw_prompt_fields():
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert '"cdp_targets"' in source
    assert '"backend_workers"' in source
    assert "webhook_secret" not in source.split("def lifecycle_trace", 1)[1].lower()
    assert "current_task_payload" not in source.split("def lifecycle_trace", 1)[1].lower()
    assert "cookie" not in source.split("def lifecycle_trace", 1)[1].lower()
    assert "authorization" not in source.split("def lifecycle_trace", 1)[1].lower()
