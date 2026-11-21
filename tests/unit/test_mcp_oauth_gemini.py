"""Gemini-compatible MCP OAuth discovery and PKCE contract matrix."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest

pytestmark = pytest.mark.unit

PUBLIC_HOST = "node.tail1234.ts.net"
PUBLIC_ORIGIN = f"https://{PUBLIC_HOST}"


def _pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


@pytest.fixture()
def oauth_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ENABLE_MCP_OAUTH", "1")
    monkeypatch.setenv("MCP_OAUTH_AUTO_APPROVE", "1")
    monkeypatch.setenv("MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL", PUBLIC_ORIGIN)
    monkeypatch.delenv("MCP_OAUTH_NGROK_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("MCP_OAUTH_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("MCP_PUBLIC_BASE_URL", raising=False)
    monkeypatch.setenv("MCP_OAUTH_CLIENT_STORE", str(tmp_path / "clients.json"))
    oauth_env = tmp_path / "oauth.env"
    oauth_env.write_text(
        "ENABLE_MCP_OAUTH=1\n"
        "MCP_OAUTH_AUTO_APPROVE=1\n"
        f"MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL={PUBLIC_ORIGIN}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MCP_OAUTH_ENV_FILE", str(oauth_env))

    import mcp_oauth

    # The module is intentionally process-local for codes/tokens.  Reset its
    # stores so each matrix row starts from a known state.
    mcp_oauth.authorization_codes.clear()
    mcp_oauth.access_tokens.clear()
    mcp_oauth.refresh_tokens.clear()
    mcp_oauth.registered_clients.clear()
    mcp_oauth._clients_loaded = False
    yield mcp_oauth
    mcp_oauth.authorization_codes.clear()
    mcp_oauth.access_tokens.clear()
    mcp_oauth.refresh_tokens.clear()
    mcp_oauth.registered_clients.clear()
    mcp_oauth._clients_loaded = False


@pytest.fixture()
def http_client(oauth_client):
    from fastapi.testclient import TestClient
    from app import app

    with TestClient(app, base_url=PUBLIC_ORIGIN) as client:
        yield client


def _register(client):
    response = client.post(
        "/auth/register",
        json={
            "client_name": "Gemini custom MCP",
            "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/backendos-test"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_gemini_discovery_metadata_is_complete(http_client):
    resource = http_client.get(
        "/.well-known/oauth-protected-resource/mcp/sse",
        headers={"host": PUBLIC_HOST},
    )
    assert resource.status_code == 200
    resource_payload = resource.json()
    assert resource_payload["resource"] == f"{PUBLIC_ORIGIN}/mcp/sse"
    assert resource_payload["authorization_servers"] == [PUBLIC_ORIGIN]
    assert resource_payload["bearer_methods_supported"] == ["header"]
    assert "mcp" in resource_payload["scopes_supported"]

    server = http_client.get("/.well-known/oauth-authorization-server")
    assert server.status_code == 200
    server_payload = server.json()
    assert server_payload["issuer"] == PUBLIC_ORIGIN
    assert server_payload["authorization_endpoint"].endswith("/auth/authorize")
    assert server_payload["token_endpoint"].endswith("/auth/token")
    assert server_payload["registration_endpoint"].endswith("/auth/register")
    assert server_payload["code_challenge_methods_supported"] == ["S256"]
    assert "authorization_code" in server_payload["grant_types_supported"]


def test_gemini_pkce_authorization_code_token_retry_and_refresh(http_client):
    client = _register(http_client)
    verifier = "v" * 64
    challenge = _pkce_challenge(verifier)

    authorization = http_client.get(
        "/auth/authorize",
        params={
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "response_type": "code",
            "scope": "mcp offline_access",
            "state": "gemini-state",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    assert authorization.status_code == 302
    redirect = urlsplit(authorization.headers["location"])
    redirect_query = parse_qs(redirect.query)
    assert redirect_query["state"] == ["gemini-state"]
    assert redirect_query["iss"] == [PUBLIC_ORIGIN]
    code = redirect_query["code"][0]

    wrong_verifier = http_client.post(
        "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "code_verifier": "wrong" * 16,
        },
    )
    assert wrong_verifier.status_code == 400
    assert wrong_verifier.json()["error"] == "invalid_grant"

    malformed_verifier = http_client.post(
        "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "code_verifier": "é" * 64,
        },
    )
    assert malformed_verifier.status_code == 400
    assert malformed_verifier.json()["error"] == "invalid_grant"

    token = http_client.post(
        "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    token_payload = token.json()
    assert token_payload["token_type"].lower() == "bearer"
    assert token_payload["scope"] == "mcp offline_access"
    assert token_payload["refresh_token"]

    # The same authorization code cannot be replayed after a successful grant.
    replay = http_client.post(
        "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "code_verifier": verifier,
        },
    )
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"

    mcp_call = http_client.post(
        "/mcp/sse",
        headers={"Authorization": f"Bearer {token_payload['access_token']}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert mcp_call.status_code == 200, mcp_call.text
    assert mcp_call.json()["result"] == {}

    refreshed = http_client.post(
        "/auth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": token_payload["refresh_token"],
            "client_id": client["client_id"],
        },
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"] != token_payload["access_token"]


def test_mcp_missing_or_invalid_bearer_returns_discovery_challenge(http_client):
    missing = http_client.post(
        "/mcp/sse",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert missing.status_code == 401
    assert f'resource_metadata="{PUBLIC_ORIGIN}/.well-known/oauth-protected-resource/mcp/sse"' in missing.headers["www-authenticate"]

    invalid = http_client.post(
        "/mcp/sse",
        headers={"Authorization": "Bearer expired-or-invalid"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert invalid.status_code == 401
    assert "invalid_token" in invalid.headers["www-authenticate"]


def test_mcp_requires_pkce_and_rejects_unsafe_registration(http_client):
    unsafe = http_client.post(
        "/auth/register",
        json={"client_name": "bad", "redirect_uris": ["http://evil.example/callback"]},
    )
    assert unsafe.status_code == 400
    assert unsafe.json()["error"] == "invalid_redirect_uri"

    client = _register(http_client)
    response = http_client.get(
        "/auth/authorize",
        params={
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "response_type": "code",
            "scope": "mcp",
        },
    )
    assert response.status_code == 400
    assert "PKCE" in response.json()["detail"]


def test_existing_local_bearer_remains_accepted_for_mcp(http_client):
    from core.config import LOCAL_TOKEN

    response = http_client.post(
        "/mcp/sse",
        headers={"Authorization": f"Bearer {LOCAL_TOKEN}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["result"] == {}


def test_consent_page_is_available_when_auto_approve_is_off(http_client, monkeypatch):
    monkeypatch.setenv("MCP_OAUTH_AUTO_APPROVE", "0")
    client = _register(http_client)
    verifier = "w" * 64
    response = http_client.get(
        "/auth/authorize",
        params={
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "response_type": "code",
            "scope": "mcp",
            "code_challenge": _pkce_challenge(verifier),
            "code_challenge_method": "S256",
        },
    )
    assert response.status_code == 200
    assert "Approve MCP access" in response.text


def test_mcp_root_endpoints_support_sse_and_stateless(http_client):
    from core.config import LOCAL_TOKEN

    # 1. Unauthenticated GET /mcp returns 401 with discovery challenge
    challenge_get = http_client.get("/mcp")
    assert challenge_get.status_code == 401
    auth_header = challenge_get.headers.get("www-authenticate", "")
    assert 'Bearer error="invalid_token"' in auth_header
    assert "resource_metadata=" in auth_header

    # 2. Unauthenticated POST /mcp returns 401 with discovery challenge
    challenge_post = http_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert challenge_post.status_code == 401
    assert "resource_metadata=" in challenge_post.headers.get("www-authenticate", "")

    # 3. Authenticated POST /mcp works
    authenticated_post = http_client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {LOCAL_TOKEN}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert authenticated_post.status_code == 200
    assert authenticated_post.json()["result"] == {}


def test_gemini_mcp_tools_list_defaults_to_dynamic_client_harness(http_client):
    from core.config import LOCAL_TOKEN

    response = http_client.post(
        "/mcp/sse",
        headers={"Authorization": f"Bearer {LOCAL_TOKEN}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    tool_names = [t["name"] for t in tools]
    assert tool_names == ["get_tools", "action"]


def test_mcp_tokens_survive_reload(http_client):
    import mcp_oauth

    client = _register(http_client)
    verifier = "v" * 64
    challenge = _pkce_challenge(verifier)
    authorize = http_client.get(
        "/auth/authorize",
        params={
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "response_type": "code",
            "scope": "mcp offline_access",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    code = parse_qs(urlsplit(authorize.headers["location"]).query)["code"][0]
    token = http_client.post(
        "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client["client_id"],
            "redirect_uri": client["redirect_uris"][0],
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200
    access_token = token.json()["access_token"]
    refresh_token = token.json()["refresh_token"]

    # Clear in-memory token stores to simulate process restart
    with mcp_oauth._store_lock:
        mcp_oauth.access_tokens.clear()
        mcp_oauth.refresh_tokens.clear()
        mcp_oauth._tokens_loaded = False

    # Token validation should reload from persistent disk store
    assert mcp_oauth.validate_mcp_access_token(access_token) is True

    # Refresh should also work after in-memory wipe
    with mcp_oauth._store_lock:
        mcp_oauth.access_tokens.clear()
        mcp_oauth.refresh_tokens.clear()
        mcp_oauth._tokens_loaded = False

    refreshed = http_client.post(
        "/auth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client["client_id"],
        },
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["access_token"] != access_token
