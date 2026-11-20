import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

import mcp_core.mcp_ingress as mcp_ingress
from mcp_core.mcp_ingress import (
    default_mcp_alias,
    default_mcp_state_root,
    McpIngressManager,
    McpIngressStatus,
    OpenAITunnelIngress,
    _managed_tunnel_client_path,
    build_backendos_mcp_command,
)


def _configure(monkeypatch, tmp_path: Path):
    binary = tmp_path / "tunnel-client.exe"
    binary.write_bytes(b"placeholder")
    key = tmp_path / "runtime.key"
    key.write_text("secret-placeholder", encoding="utf-8")
    monkeypatch.setenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", str(binary))
    monkeypatch.setenv("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE", str(key))
    monkeypatch.setenv("BACKENDOS_OPENAI_MCP_TUNNEL_ID", "tunnel_0123456789abcdef0123456789abcdef")
    return binary, key


def test_frozen_mcp_state_root_is_install_scoped_and_not_mei(monkeypatch, tmp_path):
    install_root = tmp_path / "dist_armored"
    install_root.mkdir()
    monkeypatch.setattr(mcp_ingress.sys, "frozen", True, raising=False)
    monkeypatch.setattr(mcp_ingress.sys, "executable", str(install_root / "gpt_agent.exe"), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))

    root = default_mcp_state_root()

    assert root.parent == tmp_path / "LocalAppData" / "BackendOS" / "MCP"
    assert root.name.startswith("install-")
    assert "_MEI" not in str(root)


def test_frozen_mcp_manager_separates_persistent_state_from_embedded_runtime(monkeypatch, tmp_path):
    state_root = tmp_path / "LocalAppData" / "BackendOS" / "MCP" / "install-0123456789abcdef"
    runtime_root = tmp_path / "_MEI123456"
    binary = runtime_root / "runtime" / "tunnel-client" / "tunnel-client.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"tunnel-client")
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_ALIAS", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_PROFILE", raising=False)

    manager = McpIngressManager(state_root, runtime_root=runtime_root)

    assert manager.ingress.root == state_root.resolve()
    assert manager.ingress.runtime_root == runtime_root.resolve()
    assert manager.ingress.binary == binary.resolve()
    assert manager.ingress.alias == "backendos-mcp-0123456789abcdef"
    assert manager.ingress.profile_name == manager.ingress.alias


def test_source_default_alias_remains_compatible_and_install_aliases_are_distinct(tmp_path):
    assert default_mcp_alias(tmp_path / "source-root") == "backendos-mcp"
    assert default_mcp_alias(tmp_path / "install-0123456789abcdef") == "backendos-mcp-0123456789abcdef"
    assert default_mcp_alias(tmp_path / "install-fedcba9876543210") != default_mcp_alias(
        tmp_path / "install-0123456789abcdef"
    )


def test_stale_mei_binary_config_migrates_to_current_embedded_runtime(monkeypatch, tmp_path):
    state_root = tmp_path / "persistent-state"
    runtime_root = tmp_path / "_MEI654321"
    binary = runtime_root / "runtime" / "tunnel-client" / "tunnel-client.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"tunnel-client")
    state_dir = state_root / ".gpt-agent" / "mcp_ingress" / "openai"
    state_dir.mkdir(parents=True)
    (state_dir / "config.json").write_text(
        json.dumps({
            "version": 1,
            "provider": "openai_tunnel",
            "tunnel_client_bin": str(
                tmp_path
                / "_MEI000000"
                / "runtime"
                / "tunnel-client"
                / "tunnel-client.exe"
            ),
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_ALIAS", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_PROFILE", raising=False)

    ingress = McpIngressManager(state_root, runtime_root=runtime_root).ingress

    assert ingress.binary == binary.resolve()


def test_packaged_alias_persists_across_manager_reload(monkeypatch, tmp_path):
    state_root = tmp_path / "install-0123456789abcdef"
    binary = tmp_path / "runtime" / "tunnel-client.exe"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"tunnel-client")
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    monkeypatch.setenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", str(binary))
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_ALIAS", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_PROFILE", raising=False)
    monkeypatch.setattr(
        OpenAITunnelIngress,
        "start",
        lambda self: McpIngressStatus(self.provider, "ready", True, "runtime_state=ready"),
    )

    manager = McpIngressManager(state_root)
    manager.configure_openai_tunnel(
        "tunnel_0123456789abcdef0123456789abcdef",
        "runtime-secret-key-material-1234567890",
    )
    persisted = json.loads(
        (state_root / ".gpt-agent" / "mcp_ingress" / "openai" / "config.json").read_text(encoding="utf-8")
    )
    reloaded = McpIngressManager(state_root)

    assert persisted["alias"] == "backendos-mcp-0123456789abcdef"
    assert reloaded.ingress.alias == persisted["alias"]
    assert reloaded.ingress.profile_name == persisted["alias"]


def test_tunnel_status_empty_and_non_json_output_keep_diagnostics(tmp_path):
    ingress = OpenAITunnelIngress(tmp_path)

    empty = ingress._parse_status(subprocess.CompletedProcess([], 0, "", ""))
    non_json = ingress._parse_status(subprocess.CompletedProcess([], 0, "not-json", ""))
    remote_error = ingress._parse_status(
        subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                {
                    "alias": ingress.alias,
                    "runtime_state": "stopped",
                    "error": "request GET /v1/tunnels/tunnel_redacted failed: 401 Unauthorized",
                }
            ),
            "",
        )
    )

    assert empty.status == "stopped"
    assert "profile is not initialized" in empty.detail
    assert non_json.status == "error"
    assert "non-JSON output" in non_json.detail
    assert "output=not-json" in non_json.detail
    assert remote_error.status == "error"
    assert "401 Unauthorized" in remote_error.detail

    ingress.profile_dir.mkdir(parents=True, exist_ok=True)
    (ingress.profile_dir / f"{ingress.profile_name}.yaml").write_text("profile", encoding="utf-8")
    initialized_empty = ingress._parse_status(subprocess.CompletedProcess([], 0, "", ""))
    assert initialized_empty.status == "error"
    assert "empty output" in initialized_empty.detail


def _status_payload(
    ingress: OpenAITunnelIngress,
    *,
    state: str = "ready",
    process_running: bool = True,
    target_value: str = '"python.exe" "-m" "mcp_core.mcp_stdio" "--profile" "client_harness"',
    live_admin_ui=None,
    recorded_tunnel_id: str | None = None,
):
    tunnel_id = recorded_tunnel_id or ingress.tunnel_id
    return {
        "alias": ingress.alias,
        "runtime_state": state,
        "process_running": process_running,
        "tunnel_id": tunnel_id,
        "process": {
            "alias": ingress.alias,
            "profile_name": ingress.profile_name,
            "profile_dir": str(ingress.profile_dir),
            "tunnel_id": tunnel_id,
            "target_value": target_value,
        },
        "local": {"live_admin_ui": live_admin_ui or {"found": False}},
    }


def test_backendos_mcp_command_uses_owned_stdio_entrypoint(tmp_path):
    command = build_backendos_mcp_command(r"C:\Python\python.exe", tmp_path)
    assert '"C:\\\\Python\\\\python.exe"' in command
    assert '"-m"' in command
    assert '"mcp_core.mcp_stdio"' in command
    assert '"--profile" "client_harness"' in command
    assert "codex-chatgpt-web" not in command


def test_openai_ingress_connects_backendos_stdio_and_tracks_ownership(monkeypatch, tmp_path):
    binary, key = _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    invocations = []
    inventory_states = iter(["stopped", "ready"])

    def fake_run(args, timeout):
        invocations.append((list(args), timeout))
        if args[:2] == ["runtimes", "status"]:
            state = next(inventory_states)
            payload = _status_payload(
                ingress,
                state=state,
                process_running=state != "stopped",
            )
            return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")
        if args[:2] == ["runtimes", "connect"]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"running": True, "healthy": True}), "")
        raise AssertionError(args)

    monkeypatch.setattr(ingress, "_run", fake_run)

    status = ingress.start()

    assert status.ready is True
    connect = next(args for args, _timeout in invocations if args[:2] == ["runtimes", "connect"])
    assert connect[connect.index("--tunnel-client-bin") + 1] == str(binary)
    assert connect[connect.index("--runtime-api-key") + 1] == f"file:{key}"
    mcp_command = connect[connect.index("--mcp-command") + 1]
    assert "mcp_core.mcp_stdio" in mcp_command
    assert '"--profile" "client_harness"' in mcp_command
    assert "codex-chatgpt-web" not in mcp_command
    owner = json.loads(ingress.owner_file.read_text(encoding="utf-8"))
    assert owner["owner_pid"] == os.getpid()
    assert owner["status"] == "ready"
    assert "runtime_key" not in json.dumps(owner).lower()


def test_openai_ingress_refuses_unowned_active_alias(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)

    def fake_run(args, timeout):
        if args[:2] == ["runtimes", "status"]:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(_status_payload(ingress)),
                "",
            )
        raise AssertionError("connect must not run for an unowned active alias")

    monkeypatch.setattr(ingress, "_run", fake_run)

    try:
        ingress.start()
        assert False, "expected unowned alias collision to fail closed"
    except RuntimeError as exc:
        assert "already active without BackendOS ownership evidence" in str(exc)


def test_openai_ingress_rejects_foreign_runtime_on_same_tunnel_even_with_stale_owner(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    ingress.state_dir.mkdir(parents=True, exist_ok=True)
    ingress.owner_file.write_text(
        json.dumps({
            "version": 1,
            "provider": ingress.provider,
            "alias": ingress.alias,
            "owner_pid": 999999,
            "status": "ready",
        }),
        encoding="utf-8",
    )
    invocations = []

    def fake_run(args, timeout):
        invocations.append(list(args))
        if args[:2] == ["runtimes", "status"]:
            payload = _status_payload(
                ingress,
                process_running=False,
                live_admin_ui={
                    "found": True,
                    "source_health_url_file": str(tmp_path / "health" / "codex-chatgpt-web.url"),
                },
            )
            return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")
        raise AssertionError("foreign runtime must fail closed before stop/connect")

    monkeypatch.setattr(ingress, "_run", fake_run)

    status = ingress.status()
    assert status.status == "conflict"
    assert status.ready is False
    started = ingress.start()
    assert started.status == "conflict"
    assert started.ready is False
    assert not any(call[:2] == ["runtimes", "stop"] for call in invocations)
    assert not any(call[:2] == ["runtimes", "connect"] for call in invocations)
    assert not any(args[:2] == ["runtimes", "stop"] for args in invocations)
    assert not any(args[:2] == ["runtimes", "connect"] for args in invocations)


def test_openai_ingress_reconnects_stale_alias_when_configured_tunnel_changed(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    invocations = []
    status_calls = 0

    def fake_run(args, timeout):
        nonlocal status_calls
        invocations.append(list(args))
        if args[:2] == ["runtimes", "status"]:
            status_calls += 1
            if status_calls == 1:
                payload = _status_payload(
                    ingress,
                    process_running=False,
                    recorded_tunnel_id="tunnel_fedcba9876543210fedcba9876543210",
                    live_admin_ui={
                        "found": True,
                        "source_health_url_file": str(tmp_path / "health" / "codex-chatgpt-web.url"),
                    },
                )
            else:
                payload = _status_payload(ingress)
            return subprocess.CompletedProcess(args, 0, json.dumps(payload), "")
        if args[:2] == ["runtimes", "connect"]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"running": True, "healthy": True}), "")
        raise AssertionError(args)

    monkeypatch.setattr(ingress, "_run", fake_run)

    status = ingress.start()

    assert status.ready is True
    assert any(call[:2] == ["runtimes", "connect"] for call in invocations)
    assert not any(call[:2] == ["runtimes", "stop"] for call in invocations)


def test_openai_ingress_connect_timeout_attempts_exact_alias_cleanup_and_clears_owner(monkeypatch, tmp_path):
    binary, key = _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    invocations = []

    def fake_run(args, timeout):
        invocations.append(list(args))
        if args[:2] == ["runtimes", "status"]:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(_status_payload(ingress, state="stopped", process_running=False)),
                "",
            )
        if args[:2] == ["runtimes", "connect"]:
            raise subprocess.TimeoutExpired(args, timeout)
        if args[:2] == ["runtimes", "stop"]:
            assert args[2] == ingress.alias
            return subprocess.CompletedProcess(args, 0, json.dumps({"stopped": True}), "")
        raise AssertionError(args)

    monkeypatch.setattr(ingress, "_run", fake_run)

    with pytest.raises(RuntimeError, match="OpenAI tunnel ingress connect failed") as exc_info:
        ingress.start()

    assert ["runtimes", "stop", ingress.alias, "--json"] in invocations
    assert not ingress.owner_file.exists()
    failure = str(exc_info.value)
    assert str(binary) not in failure
    assert str(key) not in failure
    assert ingress.tunnel_id not in failure


def test_openai_ingress_preserves_owner_when_alias_stop_is_not_confirmed(monkeypatch, tmp_path):
    binary, key = _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    invocations = []
    status_calls = 0

    def fake_run(args, timeout):
        nonlocal status_calls
        invocations.append(list(args))
        if args[:2] == ["runtimes", "status"]:
            status_calls += 1
            state = "stopped" if status_calls == 1 else ("starting" if status_calls == 2 else "ready")
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(_status_payload(ingress, state=state, process_running=state != "stopped")),
                "",
            )
        if args[:2] == ["runtimes", "connect"]:
            return subprocess.CompletedProcess(args, 1, "connect failed", "")
        if args[:2] == ["runtimes", "stop"]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"stopped": True}), "")
        raise AssertionError(args)

    monkeypatch.setattr(ingress, "_run", fake_run)

    with pytest.raises(RuntimeError, match="exact-alias cleanup failed") as exc_info:
        ingress.start()

    assert ["runtimes", "stop", ingress.alias, "--json"] in invocations
    assert ingress.owner_file.exists()
    assert "stop" in str(exc_info.value)
    assert str(binary) not in str(exc_info.value)
    assert str(key) not in str(exc_info.value)


def test_ingress_process_lock_blocks_a_second_owner(tmp_path):
    first = mcp_ingress._IngressProcessLock(tmp_path / "runtime.lock")
    second = mcp_ingress._IngressProcessLock(tmp_path / "runtime.lock")

    first.acquire()
    try:
        with pytest.raises(RuntimeError, match="another BackendOS process"):
            second.acquire()
    finally:
        first.release()

    second.acquire()
    second.release()


def test_openai_ingress_accepts_ready_runtime_when_connect_returns_nonzero(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    invocations = []
    status_calls = 0

    def fake_run(args, timeout):
        nonlocal status_calls
        invocations.append(list(args))
        if args[:2] == ["runtimes", "status"]:
            status_calls += 1
            state = "stopped" if status_calls == 1 else "ready"
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(_status_payload(ingress, state=state, process_running=state != "stopped")),
                "",
            )
        if args[:2] == ["runtimes", "connect"]:
            return subprocess.CompletedProcess(
                args,
                1,
                json.dumps({"healthy": True, "alias": ingress.alias}),
                "",
            )
        raise AssertionError(args)

    monkeypatch.setattr(ingress, "_run", fake_run)

    status = ingress.start()

    assert status.ready is True
    assert status.status == "ready"
    assert not any(call[:2] == ["runtimes", "stop"] for call in invocations)
    owner = json.loads(ingress.owner_file.read_text(encoding="utf-8"))
    assert owner["status"] == "ready"


def test_openai_ingress_accepts_ready_runtime_when_connect_times_out(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    invocations = []
    status_calls = 0

    def fake_run(args, timeout):
        nonlocal status_calls
        invocations.append(list(args))
        if args[:2] == ["runtimes", "status"]:
            status_calls += 1
            state = "stopped" if status_calls == 1 else "ready"
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(_status_payload(ingress, state=state, process_running=state != "stopped")),
                "",
            )
        if args[:2] == ["runtimes", "connect"]:
            raise subprocess.TimeoutExpired(args, timeout)
        raise AssertionError(args)

    monkeypatch.setattr(ingress, "_run", fake_run)

    status = ingress.start()

    assert status.ready is True
    assert status.status == "ready"
    assert not any(call[:2] == ["runtimes", "stop"] for call in invocations)
    owner = json.loads(ingress.owner_file.read_text(encoding="utf-8"))
    assert owner["status"] == "ready"


def test_openai_ingress_redacts_credential_paths_and_key_like_output(monkeypatch, tmp_path):
    binary, key = _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    raw = f"binary={binary} key=file:{key} tunnel={ingress.tunnel_id} token=sk-supersecretvalue12345"

    redacted = ingress._redact_detail(raw)

    assert str(binary) not in redacted
    assert str(key) not in redacted
    assert ingress.tunnel_id not in redacted
    assert "sk-supersecretvalue12345" not in redacted
    assert "[path]" in redacted
    assert "[tunnel-id]" in redacted
    assert "[redacted-key]" in redacted


def test_openai_ingress_transport_verification_matches_vendor_health_contract(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    health_file = tmp_path / "health.url"
    health_file.write_text("http://127.0.0.1:32123", encoding="utf-8")

    def fake_run(args, timeout):
        if args[:2] == ["runtimes", "status"]:
            return subprocess.CompletedProcess(args, 0, json.dumps(_status_payload(ingress)), "")
        if args[:2] == ["runtimes", "list"]:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps({"aliases": [{"alias": ingress.alias, "health_url_file": str(health_file)}]}),
                "",
            )
        raise AssertionError(args)

    monkeypatch.setattr(ingress, "_run", fake_run)
    monkeypatch.setattr(
        ingress,
        "_probe_local_endpoint",
        lambda _base, path: {
            "observed": True,
            "ok": True,
            "status": 200,
            "body": json.dumps({"events": []}).encode("utf-8") if path.startswith("/api/logs") else b"ok",
        },
    )

    verified = ingress.verify_transport(timeout=0)

    assert verified["verified"] is True
    assert verified["healthz_status"] == 200
    assert verified["readyz_status"] == 200
    assert verified["diagnostics_status"] == 200


def test_openai_ingress_transport_verification_rejects_recent_internal_mcp_failure(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    monkeypatch.setattr(ingress, "status", lambda: McpIngressStatus("openai_tunnel", "ready", True, "ready"))
    monkeypatch.setattr(ingress, "_discover_local_health_base_url", lambda: "http://127.0.0.1:32123")
    event = {
        "time": datetime.now(timezone.utc).isoformat(),
        "message": "dispatcher received MCP upstream error; posted error response to control plane",
        "attrs": {
            "failure_source": "client_internal",
            "status_code": 502,
            "upstream_response_received": False,
            "rpc_method": "initialize",
        },
    }
    monkeypatch.setattr(
        ingress,
        "_probe_local_endpoint",
        lambda _base, path: {
            "observed": True,
            "ok": True,
            "status": 200,
            "body": json.dumps({"events": [event]}).encode("utf-8") if path.startswith("/api/logs") else b"ok",
        },
    )

    verified = ingress.verify_transport(timeout=0)

    assert verified["verified"] is False
    assert verified["fatal"] is True
    assert "initialize" in verified["detail"]


def test_openai_ingress_transport_verification_rejects_non_loopback_health_url(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    health_file = tmp_path / "health.url"
    health_file.write_text("http://example.com:8080", encoding="utf-8")
    monkeypatch.setattr(
        ingress,
        "_run",
        lambda args, timeout: subprocess.CompletedProcess(
            args,
            0,
            json.dumps({"aliases": [{"alias": ingress.alias, "health_url_file": str(health_file)}]}),
            "",
        ),
    )

    with pytest.raises(RuntimeError, match="not loopback"):
        ingress._discover_local_health_base_url()


def test_openai_ingress_transport_verification_normalizes_localhost_to_loopback(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)
    health_file = tmp_path / "health.url"
    health_file.write_text("http://localhost:32123/", encoding="utf-8")
    monkeypatch.setattr(
        ingress,
        "_run",
        lambda args, timeout: subprocess.CompletedProcess(
            args,
            0,
            json.dumps({"aliases": [{"alias": ingress.alias, "health_url_file": str(health_file)}]}),
            "",
        ),
    )

    assert ingress._discover_local_health_base_url() == "http://127.0.0.1:32123"


def test_ingress_manager_verify_reuses_runtime_status_and_exposes_transport_evidence(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    manager = McpIngressManager(tmp_path)
    status = McpIngressStatus("openai_tunnel", "ready", True, "runtime_state=ready")
    status_calls = 0

    def fake_status():
        nonlocal status_calls
        status_calls += 1
        return status

    def fake_verify_transport(*, runtime_status=None):
        assert runtime_status is status
        return {
            "verified": True,
            "observed": True,
            "fatal": False,
            "detail": "MCP transport has no recent internal failures",
            "healthz_status": 200,
            "readyz_status": 200,
            "diagnostics_status": 200,
        }

    monkeypatch.setattr(manager.ingress, "status", fake_status)
    monkeypatch.setattr(manager.ingress, "verify_transport", fake_verify_transport)

    result = manager.verify()

    assert status_calls == 1
    assert result["provider"] == "openai_tunnel"
    assert result["status"] == "ready"
    assert result["ready"] is True
    assert result["transport_verified"] is True
    assert result["verification_observed"] is True
    assert result["verification_fatal"] is False
    assert result["healthz_status"] == 200
    assert result["readyz_status"] == 200
    assert result["diagnostics_status"] == 200


def test_ingress_manager_cached_status_never_runs_tunnel_probe(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    manager = McpIngressManager(tmp_path)

    def unexpected_probe():
        raise AssertionError("cached_status must not invoke tunnel-client status")

    monkeypatch.setattr(manager.ingress, "status", unexpected_probe)

    status = manager.cached_status()

    assert status.provider == "openai_tunnel"
    assert status.status == "starting"
    assert status.ready is False


def test_ingress_manager_records_redacted_error_for_cached_http_reads(monkeypatch, tmp_path):
    binary, key = _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    manager = McpIngressManager(tmp_path)
    secret_error = RuntimeError(
        f"binary={binary} key=file:{key} tunnel={manager.ingress.tunnel_id} token=sk-supersecretvalue12345"
    )

    def failed_probe():
        raise secret_error

    monkeypatch.setattr(manager.ingress, "status", failed_probe)

    with pytest.raises(RuntimeError):
        manager.status()

    cached = manager.cached_status()
    public = cached.public_dict()
    encoded = json.dumps(public)
    assert public["status"] == "error"
    assert public["ready"] is False
    assert str(binary) not in encoded
    assert str(key) not in encoded
    assert manager.ingress.tunnel_id not in encoded
    assert "sk-supersecretvalue12345" not in encoded


def test_ingress_manager_configure_persists_runtime_key_outside_public_config(monkeypatch, tmp_path):
    binary = tmp_path / "tunnel-client.exe"
    binary.write_bytes(b"placeholder")
    monkeypatch.setenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", str(binary))
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_TUNNEL_ID", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE", raising=False)
    monkeypatch.delenv("BACKENDOS_MCP_INGRESS_PROVIDER", raising=False)
    tunnel_id = "tunnel_0123456789abcdef0123456789abcdef"
    runtime_key = "runtime-secret-key-material-1234567890"
    monkeypatch.setattr(
        OpenAITunnelIngress,
        "start",
        lambda self: McpIngressStatus(self.provider, "ready", True, "runtime_state=ready"),
    )

    manager = McpIngressManager(tmp_path)
    assert manager.ingress.provider == "disabled"

    result = manager.configure_openai_tunnel(tunnel_id, runtime_key)

    state_dir = tmp_path / ".gpt-agent" / "mcp_ingress" / "openai"
    config_file = state_dir / "config.json"
    config_text = config_file.read_text(encoding="utf-8")
    config = json.loads(config_text)
    secret_file = state_dir / config["runtime_key_file"]
    assert result["connected"] is True
    assert result["credentials_configured"] is True
    assert result["runtime_binary_configured"] is True
    assert runtime_key not in config_text
    assert "runtime_api_key" not in config_text
    assert secret_file.read_text(encoding="utf-8").strip() == runtime_key
    assert runtime_key not in json.dumps(result)

    reloaded = McpIngressManager(tmp_path)
    assert isinstance(reloaded.ingress, OpenAITunnelIngress)
    assert reloaded.ingress.tunnel_id == tunnel_id
    assert reloaded.ingress.runtime_key_file == secret_file
    assert reloaded.configuration_status()["credentials_configured"] is True


def test_backendos_uses_managed_tunnel_binary_instead_of_codex_vendor_path(monkeypatch, tmp_path):
    managed = _managed_tunnel_client_path(tmp_path)
    managed.parent.mkdir(parents=True)
    managed.write_bytes(b"placeholder")
    monkeypatch.setenv(
        "BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN",
        r"C:\Users\NCO\.codex-chatgpt-web\bin\tunnel-client.exe",
    )
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")

    ingress = OpenAITunnelIngress(tmp_path)

    assert ingress.binary == managed
    assert ".codex-chatgpt-web" not in str(ingress.binary)
    assert ingress.configuration_status()["runtime_binary_configured"] is True


def test_configure_persists_managed_binary_not_codex_vendor_binary(monkeypatch, tmp_path):
    managed = _managed_tunnel_client_path(tmp_path)
    managed.parent.mkdir(parents=True)
    managed.write_bytes(b"placeholder")
    monkeypatch.setenv(
        "BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN",
        r"C:\Users\NCO\.codex-chatgpt-web\bin\tunnel-client.exe",
    )
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    monkeypatch.setattr(
        OpenAITunnelIngress,
        "start",
        lambda self: McpIngressStatus(self.provider, "ready", True, "runtime_state=ready"),
    )

    manager = McpIngressManager(tmp_path)
    result = manager.configure_openai_tunnel(
        "tunnel_0123456789abcdef0123456789abcdef",
        "runtime-secret-key-material-1234567890",
    )

    config = json.loads((tmp_path / ".gpt-agent" / "mcp_ingress" / "openai" / "config.json").read_text())
    assert result["connected"] is True
    assert config["tunnel_client_bin"] == str(managed)
    assert ".codex-chatgpt-web" not in json.dumps(config)


def test_ingress_manager_invalid_setup_does_not_clobber_existing_credentials(monkeypatch, tmp_path):
    binary = tmp_path / "tunnel-client.exe"
    binary.write_bytes(b"placeholder")
    monkeypatch.setenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", str(binary))
    monkeypatch.delenv("BACKENDOS_MCP_INGRESS_PROVIDER", raising=False)
    monkeypatch.setattr(
        OpenAITunnelIngress,
        "start",
        lambda self: McpIngressStatus(self.provider, "ready", True, "runtime_state=ready"),
    )
    manager = McpIngressManager(tmp_path)
    manager.configure_openai_tunnel(
        "tunnel_0123456789abcdef0123456789abcdef",
        "runtime-secret-key-material-1234567890",
    )
    state_dir = tmp_path / ".gpt-agent" / "mcp_ingress" / "openai"
    config_before = (state_dir / "config.json").read_bytes()
    secret_name = json.loads(config_before.decode("utf-8"))["runtime_key_file"]
    secret_before = (state_dir / secret_name).read_bytes()

    with pytest.raises(ValueError, match="Tunnel ID"):
        manager.configure_openai_tunnel("not-a-tunnel", "replacement-runtime-key-material-123456")

    assert (state_dir / "config.json").read_bytes() == config_before
    assert (state_dir / secret_name).read_bytes() == secret_before


def test_ingress_manager_setup_reports_missing_runtime_binary_without_exposing_key(monkeypatch, tmp_path):
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_TUNNEL_ID", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE", raising=False)
    monkeypatch.delenv("BACKENDOS_MCP_INGRESS_PROVIDER", raising=False)
    runtime_key = "runtime-secret-key-material-1234567890"
    manager = McpIngressManager(tmp_path)

    result = manager.configure_openai_tunnel(
        "tunnel_0123456789abcdef0123456789abcdef",
        runtime_key,
    )

    assert result["connected"] is False
    assert result["credentials_configured"] is True
    assert result["runtime_binary_configured"] is False
    assert "TUNNEL_CLIENT_BIN" in result["detail"]
    assert runtime_key not in json.dumps(result)


def test_openai_ingress_status_error_does_not_claim_unowned_active_alias(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)

    connect_called = []

    def fake_run(args, timeout):
        if args[:2] == ["runtimes", "status"]:
            if not connect_called:
                return subprocess.CompletedProcess(
                    args,
                    1,
                    "",
                    "401 Unauthorized",
                )
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps({
                    "runtime_state": "ready",
                    "process_running": True,
                    "process": {
                        "alias": ingress.alias,
                        "profile_name": ingress.profile_name,
                        "profile_dir": str(ingress.profile_dir),
                        "tunnel_id": ingress.tunnel_id,
                        "target_value": "mcp_core.mcp_stdio client_harness",
                    },
                }),
                "",
            )
        if args[:2] == ["runtimes", "connect"]:
            connect_called.append(True)
            return subprocess.CompletedProcess(args, 0, '{"connected": true}', "")
        if args[:2] == ["runtimes", "stop"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(ingress, "_run", fake_run)

    status = ingress.start()
    assert connect_called, "connect must run to recover from pre-connect status error"
    assert status.ready is True
    assert status.status == "ready"


def test_launcher_submodule_dispatch(monkeypatch):
    import launcher_entry

    dispatched = []
    monkeypatch.setattr(
        "runpy.run_module",
        lambda mod, run_name=None, alter_sys=False: dispatched.append((mod, run_name)),
    )
    monkeypatch.setattr(
        launcher_entry.sys,
        "argv",
        ["launcher_entry.py", "-m", "other_module", "--flag"],
    )
    assert launcher_entry._dispatch_submodule() is True
    assert dispatched == [("other_module", "__main__")]
    assert launcher_entry.sys.argv == ["launcher_entry.py", "--flag"]

    mcp_called = []
    monkeypatch.setattr(
        "mcp_core.mcp_stdio.main",
        lambda argv=None: mcp_called.append(True) or 0,
    )
    monkeypatch.setattr(
        launcher_entry.sys,
        "argv",
        ["launcher_entry.py", "-m", "mcp_core.mcp_stdio", "--profile", "client_harness"],
    )
    with pytest.raises(SystemExit) as exc:
        launcher_entry._dispatch_submodule()
    assert exc.value.code == 0
    assert mcp_called == [True]
    assert launcher_entry.sys.argv == ["launcher_entry.py", "--profile", "client_harness"]


def test_openai_ingress_run_handles_invalid_bytes_without_unicodedecodeerror(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)

    fake_completed = subprocess.CompletedProcess(
        args=["fake"],
        returncode=0,
        stdout=b'{"alias": "' + ingress.alias.encode() + b'", "runtime_state": "stopped", "extra": "\xa0"}',
        stderr=b"warning with \xa0 invalid byte",
    )
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: fake_completed)

    result = ingress._run(["runtimes", "status", ingress.alias, "--json"], timeout=5.0)
    assert isinstance(result.stdout, str)
    assert isinstance(result.stderr, str)
    assert "\ufffd" in result.stdout
    assert "\ufffd" in result.stderr

    status = ingress._parse_status(result)
    assert status.status == "stopped"


def test_openai_ingress_status_without_runtime_key_does_not_raise(monkeypatch, tmp_path):
    binary = tmp_path / "tunnel-client.exe"
    binary.write_bytes(b"placeholder")
    monkeypatch.setenv("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", str(binary))
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE", raising=False)
    monkeypatch.delenv("BACKENDOS_OPENAI_MCP_TUNNEL_ID", raising=False)

    ingress = OpenAITunnelIngress(tmp_path)
    assert ingress.runtime_key_file == Path("") or not ingress.runtime_key_file.is_file()

    status = ingress.status()
    assert status.status == "stopped"
    assert status.ready is False
    assert "not configured" in status.detail


def test_openai_ingress_stop_alias_accepts_remote_error_when_stop_succeeds(monkeypatch, tmp_path):
    _configure(monkeypatch, tmp_path)
    ingress = OpenAITunnelIngress(tmp_path)

    stop_called = []
    status_called = []

    def fake_run(args, timeout):
        if args[:2] == ["runtimes", "stop"]:
            stop_called.append(True)
            return subprocess.CompletedProcess(args, 0, json.dumps({"stopped": True}), "")
        if args[:2] == ["runtimes", "status"]:
            status_called.append(True)
            # Remote API returns 401 token_invalidated
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps({
                    "alias": ingress.alias,
                    "runtime_state": "stopped",
                    "error": "request GET /v1/tunnels/tunnel_xxx failed: 401 token_invalidated: Your API key has been invalidated.",
                }),
                "",
            )
        raise AssertionError(f"unexpected run args: {args}")

    monkeypatch.setattr(ingress, "_run", fake_run)

    # _stop_alias must not raise RuntimeError on 401 remote status error
    ingress._stop_alias()
    assert len(stop_called) == 1
    assert len(status_called) == 1


def test_ingress_manager_reconfigure_succeeds_when_prior_ingress_has_invalidated_token(monkeypatch, tmp_path):
    binary, _ = _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("BACKENDOS_MCP_INGRESS_PROVIDER", "openai_tunnel")
    manager = McpIngressManager(tmp_path)

    # Simulate prior ingress owned by this PID
    manager.ingress._write_owner("ready")
    assert manager.ingress._owner() is not None

    connected = []

    def fake_run(self, args, timeout=None):
        if args[:2] == ["runtimes", "stop"]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"stopped": True}), "")
        if args[:2] == ["runtimes", "status"]:
            if not connected:
                # Prior tunnel or pre-connect status: returns 401 / stopped
                return subprocess.CompletedProcess(
                    args,
                    0,
                    json.dumps({
                        "alias": self.alias,
                        "runtime_state": "stopped",
                        "error": "request GET /v1/tunnels/old failed: 401 token_invalidated",
                    }),
                    "",
                )
            # After connect runs, returns ready
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps({
                    "alias": self.alias,
                    "runtime_state": "ready",
                    "process_running": True,
                    "process": {
                        "alias": self.alias,
                        "profile_name": self.profile_name,
                        "profile_dir": str(self.profile_dir),
                        "tunnel_id": self.tunnel_id,
                        "target_value": "mcp_core.mcp_stdio client_harness",
                    },
                }),
                "",
            )
        if args[:2] == ["runtimes", "connect"]:
            connected.append(True)
            return subprocess.CompletedProcess(args, 0, json.dumps({"connected": True}), "")
        raise AssertionError(f"unexpected args: {args}")

    monkeypatch.setattr(OpenAITunnelIngress, "_run", fake_run)

    new_tunnel_id = "tunnel_0123456789abcdef0123456789abcdef"
    new_runtime_key = "new-valid-runtime-secret-key-12345678"

    result = manager.configure_openai_tunnel(new_tunnel_id, new_runtime_key)

    assert result["credentials_configured"] is True
    assert result["connected"] is True
    assert result["status"] == "ready"
    assert len(connected) == 1


def test_endpoint_mcp_ingress_configure_returns_structured_error_instead_of_500(monkeypatch):
    from fastapi.testclient import TestClient
    from app import app
    from core.config import LOCAL_TOKEN

    client = TestClient(app)

    def failing_configure(tunnel_id, key):
        raise RuntimeError("simulated unexpected failure in ingress configure")

    class FakeManager:
        def configure_openai_tunnel(self, tunnel_id, key):
            raise RuntimeError("simulated unexpected failure in ingress configure")

    monkeypatch.setattr("app._mcp_ingress_manager", FakeManager())

    res = client.post(
        "/v1/system/mcp-ingress/configure",
        headers={"Authorization": f"Bearer {LOCAL_TOKEN}"},
        json={
            "tunnel_id": "tunnel_0123456789abcdef0123456789abcdef",
            "runtime_api_key": "some-valid-length-api-key-here-12345",
        },
    )

    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "error"
    assert data["connected"] is False
    assert "simulated unexpected failure" in data["detail"]
