"""Strict provider-owned MCP tunnel configuration contract tests."""

from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import pytest

from update_tunnel_config import (
    update_mcp_tunnel_selection,
    update_ngrok_oauth_env,
    update_ngrok_oauth_origin_env,
    update_tailscale_oauth_env,
)


pytestmark = pytest.mark.unit


OBSOLETE_KEYS = (
    "TUNNEL_PROVIDER",
    "MCP_OAUTH_TUNNEL_PROVIDER",
    "MCP_OAUTH_PUBLIC_BASE_URL",
    "MCP_PUBLIC_BASE_URL",
)


def _env_keys(content: str) -> set[str]:
    return {
        line.split("=", 1)[0].strip()
        for line in content.splitlines()
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    }


def test_ngrok_update_is_chatgpt_owned_and_removes_obsolete_shared_keys(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "GPT_AGENT_TOKEN=keep-this-secret\n"
        "TUNNEL_PROVIDER=both\n"
        "MCP_OAUTH_TUNNEL_PROVIDER=tailscale\n"
        "MCP_OAUTH_PUBLIC_BASE_URL=https://old.tail1234.ts.net\n"
        "MCP_PUBLIC_BASE_URL=https://old.example.test\n"
        "GEMINI_MCP_TUNNEL_PROVIDER=tailscale\n"
        "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=https://node.tail1234.ts.net\n",
        encoding="utf-8",
    )

    assert update_ngrok_oauth_env("https://backendos-unit.ngrok-free.dev", tmp_path) is True
    content = env_path.read_text(encoding="utf-8")

    assert "GPT_AGENT_TOKEN=keep-this-secret" in content
    assert "ENABLE_MCP_OAUTH=1" in content
    assert "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok" in content
    assert "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://backendos-unit.ngrok-free.dev" in content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=tailscale" in content
    assert "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=https://node.tail1234.ts.net" in content
    for key in OBSOLETE_KEYS:
        assert key not in _env_keys(content)


def test_ngrok_origin_refresh_preserves_a_newer_openai_tunnel_selection(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "CHATGPT_MCP_TUNNEL_PROVIDER=openai_tunnel\n"
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://old.ngrok-free.dev\n",
        encoding="utf-8",
    )

    assert update_ngrok_oauth_origin_env(
        "https://backendos-unit.ngrok-free.dev",
        tmp_path,
    ) is True
    content = env_path.read_text(encoding="utf-8")

    assert "CHATGPT_MCP_TUNNEL_PROVIDER=openai_tunnel" in content
    assert "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://backendos-unit.ngrok-free.dev" in content
    assert "ENABLE_MCP_OAUTH=1" in content


def test_tailscale_update_is_gemini_owned_and_preserves_chatgpt_selection(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "CHATGPT_MCP_TUNNEL_PROVIDER=openai_tunnel\n"
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://saved.ngrok-free.dev\n",
        encoding="utf-8",
    )

    assert update_tailscale_oauth_env("https://node.tail1234.ts.net", tmp_path) is True
    content = env_path.read_text(encoding="utf-8")

    assert "CHATGPT_MCP_TUNNEL_PROVIDER=openai_tunnel" in content
    assert "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://saved.ngrok-free.dev" in content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=tailscale" in content
    assert "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=https://node.tail1234.ts.net" in content


@pytest.mark.parametrize(
    "url",
    [
        "http://backendos-unit.ngrok-free.dev",
        "https://backendos-unit.ngrok-free.dev/mcp/sse",
        "https://backendos-unit.ngrok-free.dev:443",
        "https://user@backendos-unit.ngrok-free.dev",
        "https://node.tail1234.ts.net",
        "https://example.test",
    ],
)
def test_ngrok_oauth_update_rejects_non_origin_or_wrong_vendor_url(tmp_path, url):
    assert update_ngrok_oauth_env(url, tmp_path) is False
    assert not (tmp_path / ".env").exists()


def test_tailscale_oauth_update_rejects_ngrok_origin(tmp_path):
    assert update_tailscale_oauth_env("https://backendos-unit.ngrok-free.dev", tmp_path) is False
    assert not (tmp_path / ".env").exists()


def test_tunnel_selection_is_owner_scoped_and_never_uses_both(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TUNNEL_PROVIDER=both\n"
        "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok\n"
        "GEMINI_MCP_TUNNEL_PROVIDER=tailscale\n",
        encoding="utf-8",
    )

    assert update_mcp_tunnel_selection(tmp_path, "chatgpt", "openai_tunnel") is True
    content = env_path.read_text(encoding="utf-8")
    assert "CHATGPT_MCP_TUNNEL_PROVIDER=openai_tunnel" in content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=tailscale" in content
    assert "TUNNEL_PROVIDER" not in _env_keys(content)

    assert update_mcp_tunnel_selection(tmp_path, "gemini", "disabled") is True
    content = env_path.read_text(encoding="utf-8")
    assert "CHATGPT_MCP_TUNNEL_PROVIDER=openai_tunnel" in content
    assert "GEMINI_MCP_TUNNEL_PROVIDER=disabled" in content

    with pytest.raises(ValueError, match="Unsupported chatgpt MCP tunnel provider"):
        update_mcp_tunnel_selection(tmp_path, "chatgpt", "both")
    with pytest.raises(ValueError, match="Unsupported gemini MCP tunnel provider"):
        update_mcp_tunnel_selection(tmp_path, "gemini", "ngrok")


def test_runtime_oauth_origin_reload_requires_matching_inbound_host(tmp_path, monkeypatch):
    import mcp_oauth

    env_path = tmp_path / ".env"
    monkeypatch.setenv("MCP_OAUTH_ENV_FILE", str(env_path))
    for key in (
        "ENABLE_MCP_OAUTH",
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL",
        "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    env_path.write_text(
        "ENABLE_MCP_OAUTH=1\n"
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://first.ngrok-free.dev\n",
        encoding="utf-8",
    )
    first_request = SimpleNamespace(
        headers={"host": "first.ngrok-free.dev"},
        url=SimpleNamespace(netloc="first.ngrok-free.dev", scheme="https"),
    )
    local_request = SimpleNamespace(
        headers={"host": "127.0.0.1:3210"},
        url=SimpleNamespace(netloc="127.0.0.1:3210", scheme="http"),
    )
    assert mcp_oauth.mcp_oauth_enabled() is True
    assert mcp_oauth.public_base_url(first_request) == "https://first.ngrok-free.dev"
    assert mcp_oauth.public_base_url(local_request) == "http://127.0.0.1:3210"

    env_path.write_text(
        "ENABLE_MCP_OAUTH=1\n"
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://second.ngrok-free.dev\n",
        encoding="utf-8",
    )
    future_ns = time.time_ns() + 2_000_000
    os.utime(env_path, ns=(future_ns, future_ns))
    second_request = SimpleNamespace(
        headers={"host": "second.ngrok-free.dev"},
        url=SimpleNamespace(netloc="second.ngrok-free.dev", scheme="https"),
    )
    assert mcp_oauth.public_base_url(second_request) == "https://second.ngrok-free.dev"


def test_packaged_runtime_oauth_reload_reads_executable_env_when_cwd_differs(tmp_path, monkeypatch):
    import mcp_oauth

    exe_dir = tmp_path / "client"
    cwd_dir = tmp_path / "other-cwd"
    exe_dir.mkdir()
    cwd_dir.mkdir()
    expected_origin = "https://backendos-unit.ngrok-free.dev"
    (exe_dir / ".env").write_text(
        "ENABLE_MCP_OAUTH=1\n"
        f"MCP_OAUTH_NGROK_PUBLIC_BASE_URL={expected_origin}\n",
        encoding="utf-8",
    )
    (cwd_dir / ".env").write_text(
        "ENABLE_MCP_OAUTH=1\n"
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(cwd_dir)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "gpt_agent.exe"))
    monkeypatch.delenv("MCP_OAUTH_ENV_FILE", raising=False)
    monkeypatch.delenv("MCP_OAUTH_NGROK_PUBLIC_BASE_URL", raising=False)
    mcp_oauth._runtime_env_path = None
    mcp_oauth._runtime_env_mtime_ns = None
    mcp_oauth._runtime_env_values = {}

    assert mcp_oauth._runtime_env_file() == exe_dir / ".env"
    assert mcp_oauth.configured_tunnel_public_base_url("ngrok") == expected_origin


def test_public_origin_selection_keeps_ngrok_and_tailscale_lanes_independent(tmp_path, monkeypatch):
    import mcp_oauth

    env_path = tmp_path / ".env"
    env_path.write_text(
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://backendos-unit.ngrok-free.dev\n"
        "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=https://node.tail1234.ts.net\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MCP_OAUTH_ENV_FILE", str(env_path))
    monkeypatch.delenv("MCP_OAUTH_NGROK_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL", raising=False)

    ngrok_request = SimpleNamespace(
        headers={"x-forwarded-host": "backendos-unit.ngrok-free.dev", "x-forwarded-proto": "https"},
        url=SimpleNamespace(netloc="127.0.0.1:3210", scheme="http"),
    )
    tailscale_request = SimpleNamespace(
        headers={"host": "node.tail1234.ts.net"},
        url=SimpleNamespace(netloc="node.tail1234.ts.net", scheme="https"),
    )
    assert mcp_oauth.public_base_url(ngrok_request) == "https://backendos-unit.ngrok-free.dev"
    assert mcp_oauth.public_base_url(tailscale_request) == "https://node.tail1234.ts.net"


def test_provider_specific_origin_rejects_wrong_tunnel_vendor(tmp_path, monkeypatch):
    import mcp_oauth

    env_path = tmp_path / ".env"
    env_path.write_text(
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL=https://wrong.tail1234.ts.net\n"
        "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL=https://wrong.ngrok-free.dev\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MCP_OAUTH_ENV_FILE", str(env_path))
    monkeypatch.delenv("MCP_OAUTH_NGROK_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL", raising=False)

    assert mcp_oauth.configured_tunnel_public_base_url("ngrok") == ""
    assert mcp_oauth.configured_tunnel_public_base_url("tailscale") == ""
