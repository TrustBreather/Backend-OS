"""Pure contract tests for the exact-process BackendOS supervisor."""

from __future__ import annotations

import importlib.util
import pathlib
import sys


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


def test_frozen_electron_uses_install_scoped_fresh_user_data(monkeypatch, tmp_path):
    install_root = tmp_path / "dist_armored"
    install_root.mkdir()
    local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(supervisor, "ROOT", install_root)
    monkeypatch.setattr(supervisor.sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))
    monkeypatch.delenv("BACKENDOS_ELECTRON_USER_DATA_DIR", raising=False)
    monkeypatch.setattr(supervisor, "_read_dotenv", lambda: {})

    config = {
        "host_token": "test-host-token",
        "backend_url": "http://127.0.0.1:3210",
        "electron_host": "127.0.0.1",
        "electron_port": 3220,
        "electron_root": str(install_root / "external_electron"),
        "runtime_port": 17842,
        "cdp_port": 65355,
    }

    environment = supervisor.electron_environment(config)
    user_data = pathlib.Path(environment["BACKENDOS_ELECTRON_USER_DATA_DIR"])

    assert user_data == supervisor._packaged_electron_user_data_dir()
    assert user_data.parent == local_appdata / "BackendOS" / "Electron"
    assert user_data.name.startswith("install-")
    assert "live-chatgpt-2026-10-29" not in str(user_data)


def test_source_electron_keeps_developer_user_data_default(monkeypatch, tmp_path):
    monkeypatch.setattr(supervisor.sys, "frozen", False, raising=False)
    monkeypatch.delenv("BACKENDOS_ELECTRON_USER_DATA_DIR", raising=False)
    monkeypatch.setattr(supervisor, "_read_dotenv", lambda: {})
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))

    config = {
        "host_token": "test-host-token",
        "backend_url": "http://127.0.0.1:3210",
        "electron_host": "127.0.0.1",
        "electron_port": 3220,
        "electron_root": str(tmp_path / "external_electron"),
        "runtime_port": 17842,
        "cdp_port": 65355,
    }

    environment = supervisor.electron_environment(config)

    assert environment["BACKENDOS_ELECTRON_USER_DATA_DIR"].endswith(
        "BackendOS\\Electron\\live-chatgpt-2026-10-29"
    )


def test_config_exposes_independent_scanner_contract_without_leaking_token(monkeypatch, tmp_path):
    scanner_root = tmp_path / "MCP-Scanner"
    monkeypatch.setenv("MCP_SCANNER_ROOT", str(scanner_root))
    monkeypatch.setenv("MCP_SCANNER_PORT", "38451")
    monkeypatch.setenv("MCP_SCANNER_BASE_URL", "http://127.0.0.1:38451/api/v1/")
    monkeypatch.setenv("MCP_SCANNER_AUTH_TOKEN", "scanner-secret")
    monkeypatch.setenv("MCP_SCANNER_AUTO_START", "1")

    config = supervisor.configured()

    assert config["scanner_root"] == str(scanner_root)
    assert config["scanner_port"] == 38451
    assert config["scanner_base_url"] == "http://127.0.0.1:38451/api/v1"
    assert config["scanner_health_url"] == "http://127.0.0.1:38451/api/v1/health"
    assert config["scanner_auth_token"] == "scanner-secret"
    assert config["auto_start_scanner"] is True


def test_supervisor_has_narrow_process_markers_and_no_global_kill():
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert "launcher.py" in source
    assert "external_electron" in source
    assert "codex-chatgpt-web" in source
    assert "taskkill /IM" not in source
    assert "for /f" not in source
    assert "_pid_from_file" in source
    assert "state_pid" in source
    assert '"mcp-scanner" in marker_text' in source


def test_scanner_launch_uses_exact_built_cli_and_keeps_secret_out_of_argv(monkeypatch, tmp_path):
    scanner_root = tmp_path / "MCP-Scanner"
    cli = scanner_root / "dist" / "cli" / "index.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// fixture\n", encoding="utf-8")
    (scanner_root / "package.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(supervisor.shutil, "which", lambda _name: sys.executable)
    config = {
        "scanner_root": str(scanner_root),
        "scanner_port": 38450,
        "scanner_auth_token": "never-in-argv",
    }

    command = supervisor.scanner_launch_command(config)
    environment = supervisor.scanner_environment(config)

    assert command == [sys.executable, str(cli.resolve()), "serve", "--port", "38450"]
    assert "never-in-argv" not in " ".join(command)
    assert environment["MCP_AUTH_TOKEN"] == "never-in-argv"
    assert environment["MCP_SCANNER_PORT"] == "38450"


def test_scanner_launch_prefers_packaged_executable(tmp_path):
    scanner_root = tmp_path / "MCP-Scanner"
    scanner_root.mkdir(parents=True)
    executable = scanner_root / "MCP-Scanner.exe"
    executable.write_bytes(b"sea")
    config = {
        "scanner_root": str(scanner_root),
        "scanner_port": 38450,
        "scanner_auth_token": "never-in-argv",
    }

    command = supervisor.scanner_launch_command(config)

    assert command == [str(executable.resolve()), "serve", "--port", "38450"]


def test_scanner_process_ownership_requires_exact_cli_marker(monkeypatch, tmp_path):
    scanner_root = tmp_path / "MCP-Scanner"
    config = {"scanner_root": str(scanner_root), "scanner_port": 38450}
    marker = supervisor.scanner_markers(config)[0]

    class FakeProcess:
        def __init__(self, _pid):
            pass

        def name(self):
            return "node.exe"

    monkeypatch.setattr(supervisor.psutil, "Process", FakeProcess)
    monkeypatch.setattr(
        supervisor,
        "command_line",
        lambda _pid: f'node.exe "{marker}" serve --port 38450',
    )
    assert supervisor._marker_matches(1234, (marker,)) is True

    monkeypatch.setattr(
        supervisor,
        "command_line",
        lambda _pid: "node.exe C:\\unrelated\\server.js --port 38450",
    )
    assert supervisor._marker_matches(1234, (marker,)) is False


def test_scanner_markers_recognize_generic_and_packaged_invocations(monkeypatch, tmp_path):
    scanner_root = tmp_path / "MCP-Scanner"
    config = {"scanner_root": str(scanner_root), "scanner_port": 38450}
    markers = supervisor.scanner_markers(config)

    class FakeProcess:
        def __init__(self, _pid):
            pass

        def name(self):
            return "node.exe"

    monkeypatch.setattr(supervisor.psutil, "Process", FakeProcess)

    # Dev checkout path with dist/cli/index.js
    monkeypatch.setattr(
        supervisor,
        "command_line",
        lambda _pid: r'D:\node.exe "C:\Users\NCO\MCP-Scanner\dist\cli\index.js" serve --port 38450',
    )
    assert any(supervisor._marker_matches(1234, (m,)) for m in markers) is True


def test_executable_sidecar_process_names_are_owned(monkeypatch, tmp_path):
    electron_root = tmp_path / "external_electron"
    electron_root.mkdir(parents=True)
    electron_executable = electron_root / "BackendOS-Electron.exe"
    electron_executable.write_bytes(b"electron")
    scanner_root = tmp_path / "MCP-Scanner"
    scanner_root.mkdir(parents=True)
    scanner_executable = scanner_root / "MCP-Scanner.exe"
    scanner_executable.write_bytes(b"scanner")

    class FakeProcess:
        def __init__(self, _pid):
            pass

        def name(self):
            return self._name

    monkeypatch.setattr(supervisor.psutil, "Process", FakeProcess)
    monkeypatch.setattr(supervisor, "command_line", lambda _pid: str(electron_executable))
    FakeProcess._name = "BackendOS-Electron.exe"
    assert supervisor._marker_matches(1234, (str(electron_root),)) is True

    monkeypatch.setattr(supervisor, "command_line", lambda _pid: f'{scanner_executable} serve --port 38450')
    FakeProcess._name = "MCP-Scanner.exe"
    assert supervisor._marker_matches(1234, (str(scanner_root),)) is True


def test_scanner_reuse_requires_matching_owned_process(monkeypatch):
    config = {"scanner_port": 38450}
    monkeypatch.setattr(supervisor, "scanner_markers", lambda _config: ("exact-scanner-marker",))
    monkeypatch.setattr(
        supervisor,
        "service_status",
        lambda _config: {"scanner": {"health_http": 200, "health": {"status": "ok"}}},
    )
    monkeypatch.setattr(supervisor, "_matching_process_pids", lambda _markers: [])

    try:
        supervisor.start_scanner(config)
    except RuntimeError as exc:
        assert "no process matches" in str(exc)
    else:
        raise AssertionError("foreign healthy endpoint must not be reused")

    monkeypatch.setattr(supervisor, "_matching_process_pids", lambda _markers: [1234])
    monkeypatch.setattr(supervisor, "_ensure_owned_or_empty", lambda *_args, **_kwargs: None)
    result = supervisor.start_scanner(config)
    assert result["action"] == "reuse"


def test_electron_launch_prefers_direct_binary_and_keeps_ownership_marker(tmp_path):
    electron_root = tmp_path / "external_electron"
    electron_package = electron_root / "node_modules" / "electron"
    electron_dist = electron_package / "dist"
    electron_dist.mkdir(parents=True)
    executable = electron_dist / "electron.exe"
    executable.write_bytes(b"fixture")
    (electron_package / "path.txt").write_text("electron.exe\n", encoding="utf-8")

    command = supervisor.electron_launch_command(electron_root)

    assert command == [str(executable.resolve()), str(electron_root)]
    assert "npm" not in command[0].lower()
    assert "external_electron" in command[1]


def test_electron_launch_prefers_packaged_sidecar_executable(tmp_path):
    electron_root = tmp_path / "external_electron"
    electron_root.mkdir(parents=True)
    executable = electron_root / "BackendOS-Electron.exe"
    executable.write_bytes(b"electron-sidecar")

    command = supervisor.electron_launch_command(electron_root)

    assert command == [str(executable.resolve())]


def test_start_electron_accepts_packaged_executable_without_package_json(tmp_path, monkeypatch):
    electron_root = tmp_path / "external_electron"
    electron_root.mkdir(parents=True)
    executable = electron_root / "BackendOS-Electron.exe"
    executable.write_bytes(b"electron-sidecar")

    config = {
        "electron_root": str(electron_root),
        "electron_port": 3220,
        "host_token": "token",
        "backend_url": "http://127.0.0.1:3210",
        "electron_host": "127.0.0.1",
        "runtime_port": 17842,
        "cdp_port": 65355,
    }

    spawned = []
    monkeypatch.setattr(
        supervisor,
        "service_status",
        lambda _cfg: {"electron": {"health_http": 503 if not spawned else 200}},
    )
    monkeypatch.setattr(supervisor, "_ensure_owned_or_empty", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(supervisor, "_spawn", lambda cmd, **_kwargs: spawned.append(cmd))
    monkeypatch.setattr(supervisor, "wait_until", lambda fn, **_kwargs: fn())

    result = supervisor.start_electron(config)
    assert result["action"] == "started"
    assert spawned == [[str(executable.resolve())]]


def test_start_electron_rejects_missing_module(tmp_path, monkeypatch):
    empty_root = tmp_path / "empty_electron"
    empty_root.mkdir()
    config = {
        "electron_root": str(empty_root),
    }
    monkeypatch.setattr(supervisor, "service_status", lambda _cfg: {"electron": {"health_http": 503}})
    import pytest

    with pytest.raises(RuntimeError, match="Electron module is missing"):
        supervisor.start_electron(config)


def test_windows_spawn_does_not_exempt_visible_electron_from_no_window_flag():
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert 'name != "electron"' not in source
    assert "CREATE_NO_WINDOW" in source


def test_repair_healthy_electron_restores_provider_studio_visibility(monkeypatch):
    config = {
        "electron_url": "http://127.0.0.1:3220",
        "host_token": "test-token",
    }
    monkeypatch.setattr(
        supervisor,
        "service_status",
        lambda _config: {
            "electron": {
                "health_http": 200,
                "health": {"providers": {"gemini": {"state": "idle"}}},
            }
        },
    )
    monkeypatch.setattr(supervisor, "bool_value", lambda *_args, **_kwargs: True)
    calls = []

    def fake_http_json(url, *, token="", method="GET", **_kwargs):
        calls.append((url, token, method))
        return 200, {"status": "ok"}

    monkeypatch.setattr(supervisor, "http_json", fake_http_json)

    result = supervisor.repair_electron(config)

    assert result["action"] == "healthy_or_not_quarantined"
    assert calls == [
        ("http://127.0.0.1:3220/v1/ui/show", "test-token", "POST")
    ]


def test_trace_schema_excludes_secrets_and_raw_prompt_fields():
    source = MODULE_PATH.read_text(encoding="utf-8")
    assert '"cdp_targets"' in source
    assert '"backend_workers"' in source
    assert "webhook_secret" not in source.split("def lifecycle_trace", 1)[1].lower()
    assert "current_task_payload" not in source.split("def lifecycle_trace", 1)[1].lower()
    assert "cookie" not in source.split("def lifecycle_trace", 1)[1].lower()
    assert "authorization" not in source.split("def lifecycle_trace", 1)[1].lower()
