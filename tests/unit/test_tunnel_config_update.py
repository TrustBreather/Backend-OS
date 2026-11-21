"""Tests for the ngrok-to-.env OAuth configuration bridge."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from update_tunnel_config import get_oauth_tunnel_provider, update_oauth_env


pytestmark = pytest.mark.unit


def test_update_oauth_env_preserves_existing_values_and_is_idempotent(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "GPT_AGENT_TOKEN=keep-this-secret\nPORT=3210\n",
        encoding="utf-8",
    )

    assert update_oauth_env("https://first.ngrok-free.dev", tmp_path) is True
    first = env_path.read_text(encoding="utf-8")
    assert "GPT_AGENT_TOKEN=keep-this-secret" in first
    assert "PORT=3210" in first
    assert first.count("ENABLE_MCP_OAUTH=") == 1
    assert first.count("MCP_OAUTH_PUBLIC_BASE_URL=") == 1
    assert "MCP_OAUTH_PUBLIC_BASE_URL=https://first.ngrok-free.dev" in first

    assert update_oauth_env("https://second.ngrok-free.dev", tmp_path) is True
    second = env_path.read_text(encoding="utf-8")
    assert second.count("ENABLE_MCP_OAUTH=") == 1
    assert second.count("MCP_OAUTH_PUBLIC_BASE_URL=") == 1
    assert "MCP_OAUTH_PUBLIC_BASE_URL=https://second.ngrok-free.dev" in second


def test_update_oauth_env_can_make_ngrok_the_canonical_tunnel_provider(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TUNNEL_PROVIDER=tailscale\n"
        "MCP_OAUTH_TUNNEL_PROVIDER=tailscale\n"
        "MCP_OAUTH_PUBLIC_BASE_URL=https://old.tail1234.ts.net\n",
        encoding="utf-8",
    )

    assert update_oauth_env(
        "https://backendos-unit.ngrok-free.dev",
        tmp_path,
        tunnel_provider="ngrok",
    ) is True

    content = env_path.read_text(encoding="utf-8")
    assert "TUNNEL_PROVIDER=ngrok" in content
    assert "ENABLE_MCP_OAUTH=1" in content
    assert "MCP_OAUTH_PUBLIC_BASE_URL=https://backendos-unit.ngrok-free.dev" in content
    assert "MCP_OAUTH_TUNNEL_PROVIDER=" not in content


def test_ngrok_update_can_preserve_tailscale_oauth_origin(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "ENABLE_MCP_OAUTH=1\n"
        "MCP_OAUTH_PUBLIC_BASE_URL=https://o.tail5a8742.ts.net\n"
        "MCP_OAUTH_TUNNEL_PROVIDER=tailscale\n",
        encoding="utf-8",
    )

    assert update_oauth_env(
        "https://legacy.ngrok-free.dev",
        tmp_path,
        update_public_url=False,
    ) is True
    content = env_path.read_text(encoding="utf-8")
    assert "MCP_OAUTH_PUBLIC_BASE_URL=https://o.tail5a8742.ts.net" in content
    assert "MCP_OAUTH_TUNNEL_PROVIDER=tailscale" in content


def test_oauth_provider_derives_from_single_tunnel_selector(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("TUNNEL_PROVIDER=tailscale\n", encoding="utf-8")
    assert get_oauth_tunnel_provider(tmp_path) == "tailscale"

    env_path.write_text("TUNNEL_PROVIDER=ngrok\n", encoding="utf-8")
    assert get_oauth_tunnel_provider(tmp_path) == "ngrok"


def test_canonical_tunnel_selector_wins_over_legacy_override(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TUNNEL_PROVIDER=tailscale\nMCP_OAUTH_TUNNEL_PROVIDER=ngrok\n",
        encoding="utf-8",
    )
    assert get_oauth_tunnel_provider(tmp_path) == "tailscale"


def test_oauth_update_removes_legacy_selector_when_canonical_exists(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TUNNEL_PROVIDER=tailscale\nMCP_OAUTH_TUNNEL_PROVIDER=ngrok\n",
        encoding="utf-8",
    )

    assert update_oauth_env(
        "https://legacy.ngrok-free.dev",
        tmp_path,
        update_public_url=False,
    ) is True
    content = env_path.read_text(encoding="utf-8")
    assert "TUNNEL_PROVIDER=tailscale" in content
    assert "MCP_OAUTH_TUNNEL_PROVIDER=" not in content


def test_runtime_oauth_settings_follow_updated_env_file(tmp_path, monkeypatch):
    import mcp_oauth

    env_path = tmp_path / ".env"
    monkeypatch.setenv("MCP_OAUTH_ENV_FILE", str(env_path))
    monkeypatch.delenv("ENABLE_MCP_OAUTH", raising=False)
    monkeypatch.delenv("MCP_OAUTH_PUBLIC_BASE_URL", raising=False)
    env_path.write_text(
        "ENABLE_MCP_OAUTH=1\nMCP_OAUTH_PUBLIC_BASE_URL=https://first.ngrok-free.dev\n",
        encoding="utf-8",
    )

    request = SimpleNamespace(
        headers={},
        url=SimpleNamespace(netloc="127.0.0.1:3210", scheme="http"),
    )
    assert mcp_oauth.mcp_oauth_enabled() is True
    assert mcp_oauth.public_base_url(request) == "https://first.ngrok-free.dev"

    env_path.write_text(
        "ENABLE_MCP_OAUTH=1\nMCP_OAUTH_PUBLIC_BASE_URL=https://second.ngrok-free.dev\n",
        encoding="utf-8",
    )
    future_ns = time.time_ns() + 2_000_000
    os.utime(env_path, ns=(future_ns, future_ns))
    assert mcp_oauth.public_base_url(request) == "https://second.ngrok-free.dev"
