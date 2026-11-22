"""OAuth 2.1 compatibility adapter for remote MCP clients.

Remote MCP connectors discover authorization from the MCP resource
server. This module owns that protocol boundary while the existing
``GPT_AGENT_TOKEN`` remains a backwards-compatible credential for local MCP
clients and internal callers.

The adapter deliberately uses opaque access tokens. It is an authorization
server and resource server for the single BackendOS instance, not a general
identity provider. Dynamic client metadata and hashed token metadata are
persisted without client secrets or raw bearer tokens so server restarts do
not invalidate registered clients or issued sessions. Authorization codes
remain process-local and short-lived.
"""

from __future__ import annotations

import base64
import hashlib
import html
import hmac
import json
import logging
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Mapping, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.config import BASE_DIR, LOCAL_TOKEN


logger = logging.getLogger("mcp_oauth")
router = APIRouter(tags=["MCP OAuth"])


class OAuthProtocolError(Exception):
    """An OAuth protocol error that must be returned as OAuth JSON."""

    def __init__(self, status_code: int, error: str, description: str):
        super().__init__(description)
        self.status_code = status_code
        self.error = error
        self.description = description


# Authorization codes remain process-local and short-lived. Raw access and
# refresh tokens are never persisted; only their hashes and validation
# metadata are durable across restarts.
authorization_codes: Dict[str, Dict[str, Any]] = {}
access_tokens: Dict[str, Dict[str, Any]] = {}
refresh_tokens: Dict[str, Dict[str, Any]] = {}
registered_clients: Dict[str, Dict[str, Any]] = {}
_store_lock = threading.RLock()
_clients_loaded = False
_tokens_loaded = False
_runtime_env_lock = threading.RLock()
_runtime_env_path: Optional[Path] = None
_runtime_env_mtime_ns: Optional[int] = None
_runtime_env_values: Dict[str, str] = {}
_initial_process_env = {
    name: os.getenv(name)
    for name in (
        "ENABLE_MCP_OAUTH",
        "MCP_OAUTH_AUTO_APPROVE",
        "MCP_OAUTH_NGROK_PUBLIC_BASE_URL",
        "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL",
        "MCP_OAUTH_SCOPES",
        "CHATGPT_MCP_TUNNEL_PROVIDER",
        "GEMINI_MCP_TUNNEL_PROVIDER",
    )
}

AUTH_CODE_TTL_SEC = 120
ACCESS_TOKEN_TTL_SEC = 30 * 24 * 3600
REFRESH_TOKEN_TTL_SEC = 365 * 24 * 3600


def _runtime_env_file() -> Path:
    configured = os.getenv("MCP_OAUTH_ENV_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    if getattr(sys, "frozen", False):
        # update_tunnel_config.get_setup_dir() persists packaged tunnel
        # settings beside the executable.  Read the same authoritative file
        # even when the process was launched with an unrelated working dir.
        return Path(sys.executable).parent.resolve() / ".env"
    cwd_env = Path.cwd() / ".env"
    return cwd_env if cwd_env.exists() else BASE_DIR / ".env"


def _dotenv_values() -> Dict[str, str]:
    """Read OAuth settings changed by the ngrok helper without a restart."""

    global _runtime_env_path, _runtime_env_mtime_ns, _runtime_env_values
    path = _runtime_env_file()
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return {}

    with _runtime_env_lock:
        if path == _runtime_env_path and mtime_ns == _runtime_env_mtime_ns:
            return _runtime_env_values
        values: Dict[str, str] = {}
        try:
            for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].lstrip()
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                    value = value[1:-1]
                values[key] = value
        except OSError:
            values = {}
        _runtime_env_path = path
        _runtime_env_mtime_ns = mtime_ns
        _runtime_env_values = values
        return values


def _runtime_env(name: str, default: str = "") -> str:
    configured = os.getenv(name)
    dotenv_value = _dotenv_values().get(name)
    # core.config loads .env into os.environ during import.  If the current
    # process value still equals that initial value, prefer the latest file
    # value so the ngrok updater can rotate the public origin at runtime.
    if dotenv_value is not None and configured == _initial_process_env.get(name):
        return dotenv_value
    if configured is not None and configured.strip():
        return configured.strip()
    return dotenv_value or default


def _truthy_env(name: str, default: str = "0") -> bool:
    return _runtime_env(name, default).strip().lower() in {"1", "true", "yes", "on"}


def local_oauth_enabled() -> bool:
    """Return whether the legacy localhost OAuth endpoints are enabled."""

    return _truthy_env("ENABLE_LOCAL_OAUTH")


def mcp_oauth_enabled() -> bool:
    """Return whether remote MCP OAuth discovery and bearer auth are enabled."""

    return _truthy_env("ENABLE_MCP_OAUTH")


def configured_chatgpt_mcp_tunnel_provider() -> str:
    """Return ChatGPT's explicit MCP ingress transport selector."""

    return _runtime_env("CHATGPT_MCP_TUNNEL_PROVIDER", "").strip().lower()


def configured_gemini_mcp_tunnel_provider() -> str:
    """Return Gemini's explicit MCP ingress transport selector."""

    return _runtime_env("GEMINI_MCP_TUNNEL_PROVIDER", "").strip().lower()


def _origin_matches_tunnel_provider(origin: str, provider: str) -> bool:
    parsed = urlsplit(str(origin or "").strip())
    hostname = (parsed.hostname or "").lower()
    normalized = str(provider or "").strip().lower()
    if parsed.scheme != "https" or not hostname:
        return False
    if normalized == "ngrok":
        return hostname.endswith((".ngrok-free.dev", ".ngrok-free.app", ".ngrok.dev", ".ngrok.app"))
    if normalized == "tailscale":
        return hostname.endswith(".ts.net")
    return False


def configured_tunnel_public_base_url(provider: str) -> str:
    """Return one provider-owned public MCP origin, or an empty string.

    The public-origin boundary is intentionally strict: ngrok and Tailscale
    each own one dedicated setting and no shared/legacy origin is consulted.
    """

    normalized = str(provider or "").strip().lower()
    env_name = {
        "ngrok": "MCP_OAUTH_NGROK_PUBLIC_BASE_URL",
        "tailscale": "MCP_OAUTH_TAILSCALE_PUBLIC_BASE_URL",
    }.get(normalized)
    if not env_name:
        return ""
    specific = _runtime_env(env_name, "").strip().rstrip("/")
    return specific if _origin_matches_tunnel_provider(specific, normalized) else ""


def oauth_enabled() -> bool:
    return local_oauth_enabled() or mcp_oauth_enabled()


def auto_approve_enabled() -> bool:
    """Allow a single-user local deployment to skip a consent page.

    It is opt-in even in development.  A public tunnel should leave this off
    unless the operator explicitly accepts automatic consent for this local
    BackendOS instance.
    """

    return _truthy_env("MCP_OAUTH_AUTO_APPROVE")


def supported_scopes() -> set[str]:
    configured = _runtime_env("MCP_OAUTH_SCOPES", "mcp")
    scopes = {item.strip() for item in configured.replace(",", " ").split() if item.strip()}
    # offline_access is kept for OAuth clients that request a refresh token;
    # the resource scope that Gemini needs is ``mcp`` by default.
    return scopes | {"offline_access"}


def public_base_url(request: Request) -> str:
    """Resolve the public issuer/resource origin without leaking credentials.

    A configured provider origin is used only when the inbound public host
    matches that exact provider-owned origin.  Otherwise the request origin is
    authoritative.  This prevents one provider's OAuth metadata from ever
    borrowing the other provider's tunnel origin.
    """

    forwarded_host = request.headers.get("x-forwarded-host", "").split(",", 1)[0].strip()
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip()
    host = forwarded_host or request.headers.get("host", "") or request.url.netloc
    request_hostname = (urlsplit(f"//{host}").hostname or "").lower()
    for origin in (
        configured_tunnel_public_base_url("ngrok"),
        configured_tunnel_public_base_url("tailscale"),
    ):
        if not origin:
            continue
        if (urlsplit(origin).hostname or "").lower() == request_hostname:
            return origin.rstrip("/")

    scheme = forwarded_proto or request.url.scheme
    return f"{scheme}://{host}".rstrip("/")


def protected_resource_metadata_url(request: Request, path: str = "/mcp/sse") -> str:
    resource_path = path.strip("/")
    return f"{public_base_url(request)}/.well-known/oauth-protected-resource/{resource_path}"


def bearer_challenge(request: Request) -> str:
    metadata_url = protected_resource_metadata_url(request)
    return (
        'Bearer error="invalid_token", '
        'error_description="Authentication required", '
        f'resource_metadata="{metadata_url}"'
    )


def oauth_error_response(error: OAuthProtocolError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"error": error.error, "error_description": error.description},
        headers={"Cache-Control": "no-store"},
    )


def _client_store_path() -> Path:
    configured = os.getenv("MCP_OAUTH_CLIENT_STORE", "").strip()
    return Path(configured) if configured else BASE_DIR / "mcp_oauth_clients.json"


def _load_clients() -> None:
    global _clients_loaded
    with _store_lock:
        if _clients_loaded:
            return
        _clients_loaded = True
        path = _client_store_path()
        try:
            if not path.exists():
                return
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return
            for client_id, metadata in payload.items():
                if isinstance(client_id, str) and isinstance(metadata, dict):
                    registered_clients[client_id] = metadata
        except Exception as exc:  # noqa: BLE001 - fail closed for bad state
            logger.warning("[MCP OAuth] Could not load client metadata: %s", exc)
            registered_clients.clear()


def _persist_clients() -> None:
    path = _client_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(6)}.tmp")
    temporary.write_text(
        json.dumps(registered_clients, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(path)


def _token_store_path() -> Path:
    configured = os.getenv("MCP_OAUTH_TOKEN_STORE", "").strip()
    return Path(configured) if configured else BASE_DIR / "mcp_oauth_tokens.json"


def _load_tokens() -> None:
    global _tokens_loaded
    with _store_lock:
        if _tokens_loaded:
            return
        _tokens_loaded = True
        path = _token_store_path()
        try:
            if not path.exists():
                return
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return
            now = time.time()
            for token_hash, entry in payload.get("access_tokens", {}).items():
                if isinstance(entry, dict) and entry.get("expires_at", 0) > now:
                    access_tokens[token_hash] = entry
            for token_hash, entry in payload.get("refresh_tokens", {}).items():
                if isinstance(entry, dict) and entry.get("expires_at", 0) > now:
                    refresh_tokens[token_hash] = entry
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MCP OAuth] Could not load token metadata: %s", exc)


def _persist_tokens() -> None:
    path = _token_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    data = {
        "access_tokens": {k: v for k, v in access_tokens.items() if v.get("expires_at", 0) > now},
        "refresh_tokens": {k: v for k, v in refresh_tokens.items() if v.get("expires_at", 0) > now},
    }
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(6)}.tmp")
    temporary.write_text(
        json.dumps(data, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(path)


def _static_client_ids() -> set[str]:
    configured = os.getenv("OAUTH_CLIENT_ID", "mcp-local-client")
    return {item.strip() for item in configured.split(",") if item.strip()}


def _static_redirect_uris() -> set[str]:
    configured = os.getenv(
        "OAUTH_REDIRECT_URIS",
        "http://localhost:3000,http://127.0.0.1:3000",
    )
    return {item.strip() for item in configured.split(",") if item.strip()}


def _validate_redirect_uri(uri: str) -> None:
    parsed = urlsplit(uri)
    hostname = (parsed.hostname or "").lower()
    loopback = hostname in {"localhost", "127.0.0.1", "::1"}
    if parsed.fragment or not parsed.netloc:
        raise OAuthProtocolError(400, "invalid_redirect_uri", "redirect_uri must be an absolute URI without a fragment")
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and loopback:
        return
    raise OAuthProtocolError(
        400,
        "invalid_redirect_uri",
        "redirect_uri must use HTTPS or a loopback HTTP address",
    )


def register_client(payload: Mapping[str, Any]) -> Dict[str, Any]:
    if not mcp_oauth_enabled():
        raise OAuthProtocolError(404, "registration_not_supported", "MCP OAuth is disabled")
    redirect_uris = payload.get("redirect_uris")
    if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > 20:
        raise OAuthProtocolError(400, "invalid_client_metadata", "redirect_uris must contain 1 to 20 URIs")
    normalized_redirects = []
    for uri in redirect_uris:
        if not isinstance(uri, str) or not uri.strip():
            raise OAuthProtocolError(400, "invalid_client_metadata", "redirect_uris must contain strings")
        uri = uri.strip()
        _validate_redirect_uri(uri)
        normalized_redirects.append(uri)

    client_id = f"mcp_client_{secrets.token_urlsafe(24)}"
    metadata = {
        "client_name": str(payload.get("client_name", "Remote MCP client"))[:200],
        "redirect_uris": normalized_redirects,
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "created_at": int(time.time()),
    }
    with _store_lock:
        _load_clients()
        registered_clients[client_id] = metadata
        try:
            _persist_clients()
        except Exception as exc:  # noqa: BLE001 - do not issue non-durable ids
            registered_clients.pop(client_id, None)
            raise OAuthProtocolError(503, "temporarily_unavailable", "Could not persist OAuth client metadata") from exc
    return {"client_id": client_id, "client_id_issued_at": metadata["created_at"], **metadata}


def _lookup_client(client_id: str) -> Optional[Dict[str, Any]]:
    _load_clients()
    if client_id in registered_clients:
        return registered_clients[client_id]
    if client_id in _static_client_ids():
        return {
            "client_name": "BackendOS local OAuth client",
            "redirect_uris": sorted(_static_redirect_uris()),
            "token_endpoint_auth_method": "none",
        }
    return None


def _normalize_scope(scope: Any, *, mcp: bool) -> str:
    raw = str(scope or "")
    requested = {item.strip() for item in raw.replace(",", " ").split() if item.strip()}
    if not requested:
        requested = {"mcp"} if mcp else {"offline_access"}
    unknown = requested - supported_scopes()
    if unknown:
        raise OAuthProtocolError(400, "invalid_scope", "Unknown scope requested")
    if mcp and "mcp" not in requested:
        requested.add("mcp")
    return " ".join(sorted(requested))


def _validate_authorization_request(params: Mapping[str, Any], *, mcp: bool) -> Dict[str, Any]:
    client_id = str(params.get("client_id") or "")
    redirect_uri = str(params.get("redirect_uri") or "")
    response_type = str(params.get("response_type") or "")
    client = _lookup_client(client_id)
    if not client:
        raise OAuthProtocolError(400, "invalid_client", "Unknown client_id")
    if response_type != "code":
        raise OAuthProtocolError(400, "unsupported_response_type", "Only response_type=code is supported")
    if redirect_uri not in set(client.get("redirect_uris", [])):
        raise OAuthProtocolError(400, "invalid_request", "redirect_uri is not registered for this client")
    _validate_redirect_uri(redirect_uri)

    code_challenge = str(params.get("code_challenge") or "")
    challenge_method = str(params.get("code_challenge_method") or "")
    if mcp and (not code_challenge or challenge_method != "S256"):
        raise OAuthProtocolError(400, "invalid_request", "MCP OAuth requires PKCE with code_challenge_method=S256")

    return {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": _normalize_scope(params.get("scope"), mcp=mcp),
        "state": str(params.get("state") or ""),
        "code_challenge": code_challenge,
        "code_challenge_method": challenge_method,
        "nonce": str(params.get("nonce") or ""),
        "mcp": mcp,
        "issuer": str(params.get("issuer") or ""),
        "expires_at": time.time() + AUTH_CODE_TTL_SEC,
    }


def _normalize_resource_indicator(request: Optional[Request], value: Any) -> str:
    """Validate an RFC 8707 resource indicator against this MCP endpoint.

    ChatGPT sends the protected resource URI during both authorization and
    token requests. Bind that exact URI to the code and resulting opaque
    tokens. Empty values remain supported for existing clients that predate
    resource indicators.
    """

    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value) > 2048:
        raise OAuthProtocolError(400, "invalid_target", "resource must be a bounded MCP resource URI")
    resource = value.strip()
    if not resource or request is None:
        raise OAuthProtocolError(400, "invalid_target", "resource must identify the BackendOS MCP endpoint")
    expected = f"{public_base_url(request)}/mcp/sse"
    if resource != expected:
        raise OAuthProtocolError(400, "invalid_target", "resource must exactly match the BackendOS MCP endpoint")
    return resource


def _append_query(uri: str, values: Mapping[str, str]) -> str:
    parts = urlsplit(uri)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query.extend((key, value) for key, value in values.items() if value != "")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _consent_page(params: Mapping[str, Any]) -> HTMLResponse:
    hidden = []
    for key in (
        "client_id",
        "redirect_uri",
        "response_type",
        "state",
        "scope",
        "code_challenge",
        "code_challenge_method",
        "nonce",
        "resource",
    ):
        value = html.escape(str(params.get(key) or ""), quote=True)
        hidden.append(f'<input type="hidden" name="{key}" value="{value}">')
    body = """<!doctype html>
<meta charset="utf-8">
<title>Authorize BackendOS MCP</title>
<style>body{{font:16px system-ui;max-width:36rem;margin:8rem auto;padding:2rem}}button{{padding:.7rem 1.2rem}}</style>
<h1>Authorize BackendOS MCP</h1>
<p>An MCP client is requesting access to the BackendOS MCP tools for this server.</p>
<form method="post" action="/auth/authorize/consent">
  {hidden}
  <button type="submit">Approve MCP access</button>
</form>
""".format(hidden="\n  ".join(hidden))
    return HTMLResponse(body)


def authorize_request(request: Request, params: Mapping[str, Any], *, force_approval: bool = False):
    """Validate an authorization request and return redirect or consent HTML."""

    if not oauth_enabled():
        raise OAuthProtocolError(404, "access_denied", "OAuth is disabled")
    mcp = mcp_oauth_enabled()
    if not mcp:
        client_host = request.client.host if request.client else ""
        if client_host not in {"127.0.0.1", "::1", "localhost"}:
            raise OAuthProtocolError(403, "access_denied", "Local OAuth is only available from localhost")

    record = _validate_authorization_request(params, mcp=mcp)
    record["resource"] = _normalize_resource_indicator(request, params.get("resource")) if mcp else ""
    if mcp and not auto_approve_enabled() and not force_approval:
        return _consent_page(params)

    with _store_lock:
        _purge_expired_locked()
        code = secrets.token_urlsafe(32)
        authorization_codes[code] = record

    redirect_values = {"code": code, "state": record["state"]}
    # RFC 9207 issuer identification is required by Gemini CLI and harmless
    # for the web connector; only add it on the remote MCP flow.
    if mcp:
        redirect_values["iss"] = public_base_url(request)
    logger.info("[MCP OAuth] Issued authorization code for client_id=%s", record["client_id"])
    return RedirectResponse(_append_query(record["redirect_uri"], redirect_values), status_code=302)


def _purge_expired_locked() -> None:
    now = time.time()
    mutated = False
    for store in (authorization_codes, access_tokens, refresh_tokens):
        expired = [key for key, value in store.items() if value.get("expires_at", 0) <= now]
        for key in expired:
            store.pop(key, None)
            mutated = True
    if mutated and _tokens_loaded:
        try:
            _persist_tokens()
        except Exception:
            pass


def purge_expired() -> None:
    with _store_lock:
        _load_tokens()
        _purge_expired_locked()


def _token_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _issue_mcp_tokens(client_id: str, scope: str, resource: str = "") -> Dict[str, Any]:
    now = time.time()
    access_token = secrets.token_urlsafe(48)
    refresh_token = secrets.token_urlsafe(48)
    with _store_lock:
        _load_tokens()
        _purge_expired_locked()
        access_tokens[_token_key(access_token)] = {
            "client_id": client_id,
            "scope": scope,
            "resource": resource,
            "expires_at": now + ACCESS_TOKEN_TTL_SEC,
        }
        refresh_tokens[_token_key(refresh_token)] = {
            "client_id": client_id,
            "scope": scope,
            "resource": resource,
            "expires_at": now + REFRESH_TOKEN_TTL_SEC,
        }
        try:
            _persist_tokens()
        except Exception as exc:
            logger.warning("[MCP OAuth] Could not persist tokens: %s", exc)
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": ACCESS_TOKEN_TTL_SEC,
        "refresh_token": refresh_token,
        "scope": scope,
    }


def _basic_client_id(headers: Mapping[str, str]) -> str:
    value = headers.get("authorization", "")
    if not value.lower().startswith("basic "):
        return ""
    try:
        decoded = base64.b64decode(value[6:].strip()).decode("utf-8")
        return decoded.split(":", 1)[0]
    except Exception:
        return ""


def exchange_token(
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    request: Optional[Request] = None,
) -> Dict[str, Any]:
    """Exchange an authorization code or refresh token."""

    if not oauth_enabled():
        raise OAuthProtocolError(404, "invalid_request", "OAuth is disabled")
    grant_type = str(body.get("grant_type") or ("refresh_token" if body.get("refresh_token") else "authorization_code"))
    client_id = str(body.get("client_id") or _basic_client_id(headers))

    if grant_type == "refresh_token":
        if not mcp_oauth_enabled():
            raise OAuthProtocolError(400, "invalid_grant", "MCP OAuth is disabled")
        token = str(body.get("refresh_token") or "")
        requested_resource = _normalize_resource_indicator(request, body.get("resource"))
        with _store_lock:
            _load_tokens()
            _purge_expired_locked()
            entry = refresh_tokens.get(_token_key(token))
            if not entry or entry["client_id"] != client_id:
                raise OAuthProtocolError(400, "invalid_grant", "Invalid refresh token")
            stored_resource = str(entry.get("resource") or "")
            if stored_resource and requested_resource != stored_resource:
                raise OAuthProtocolError(400, "invalid_target", "resource must match the refresh token's original MCP resource")
            if not stored_resource and requested_resource:
                stored_resource = requested_resource
            scope = entry["scope"]
            refresh_tokens.pop(_token_key(token), None)
            try:
                _persist_tokens()
            except Exception:
                pass
        return _issue_mcp_tokens(client_id, scope, stored_resource)

    if grant_type != "authorization_code":
        raise OAuthProtocolError(400, "unsupported_grant_type", "Only authorization_code and refresh_token are supported")

    code = str(body.get("code") or "")
    redirect_uri = str(body.get("redirect_uri") or "")
    code_verifier = str(body.get("code_verifier") or "")
    requested_resource = _normalize_resource_indicator(request, body.get("resource"))
    with _store_lock:
        _purge_expired_locked()
        entry = authorization_codes.get(code)
        if not entry:
            raise OAuthProtocolError(400, "invalid_grant", "Invalid, expired, or already used authorization code")
        if entry["client_id"] != client_id or entry["redirect_uri"] != redirect_uri:
            raise OAuthProtocolError(400, "invalid_grant", "Authorization code binding mismatch")
        stored_resource = str(entry.get("resource") or "")
        if stored_resource and requested_resource != stored_resource:
            raise OAuthProtocolError(400, "invalid_target", "resource must match the authorization request's MCP resource")
        if not stored_resource and requested_resource:
            # Upgrade a legacy authorization code only when the token request
            # names this server's one canonical MCP resource.
            stored_resource = requested_resource
        if entry.get("mcp"):
            if not code_verifier:
                raise OAuthProtocolError(400, "invalid_grant", "code_verifier is required")
            try:
                expected = base64.urlsafe_b64encode(
                    hashlib.sha256(code_verifier.encode("ascii")).digest()
                ).decode("ascii").rstrip("=")
            except UnicodeEncodeError as exc:
                raise OAuthProtocolError(400, "invalid_grant", "PKCE code_verifier must be ASCII") from exc
            if not hmac.compare_digest(expected, entry["code_challenge"]):
                raise OAuthProtocolError(400, "invalid_grant", "PKCE verification failed")
        # Single-use semantics: remove only after every binding/PKCE check.
        authorization_codes.pop(code, None)

    if not entry.get("mcp"):
        return {
            "access_token": LOCAL_TOKEN,
            "token_type": "bearer",
            "expires_in": 31536000,
            "scope": entry["scope"],
        }
    logger.info("[MCP OAuth] Access token issued for client_id=%s", client_id)
    return _issue_mcp_tokens(client_id, entry["scope"], stored_resource)


def validate_mcp_access_token(
    token: str,
    required_scope: str = "mcp",
    resource: Optional[str] = None,
) -> bool:
    if not mcp_oauth_enabled() or not token:
        return False
    with _store_lock:
        _load_tokens()
        _purge_expired_locked()
        entry = access_tokens.get(_token_key(token))
        if not entry:
            return False
        if required_scope not in set(str(entry.get("scope", "")).split()):
            return False
        stored_resource = str(entry.get("resource") or "")
        return not stored_resource or stored_resource == str(resource or "")


def protected_resource_metadata(request: Request, resource_path: str = "mcp/sse") -> Dict[str, Any]:
    base = public_base_url(request)
    normalized = "/" + resource_path.strip("/") if resource_path.strip("/") else "/mcp/sse"
    return {
        "resource": f"{base}{normalized}",
        "authorization_servers": [base],
        "scopes_supported": sorted(supported_scopes() - {"offline_access"}),
        "bearer_methods_supported": ["header"],
        "resource_name": "BackendOS MCP",
    }


def authorization_server_metadata(request: Request) -> Dict[str, Any]:
    base = public_base_url(request)
    scopes = sorted(supported_scopes())
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/auth/authorize",
        "token_endpoint": f"{base}/auth/token",
        "registration_endpoint": f"{base}/auth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        # DCR clients are public clients; this implementation does not issue
        # or validate client secrets, so advertise only the method it owns.
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": scopes,
        "client_id_metadata_document_supported": False,
    }


def _metadata_response(payload: Dict[str, Any]) -> JSONResponse:
    return JSONResponse(
        payload,
        headers={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "no-store",
        },
    )


@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
async def protected_resource_metadata_root(request: Request):
    if not mcp_oauth_enabled():
        return JSONResponse({"error": "not_found"}, status_code=404)
    return _metadata_response(protected_resource_metadata(request))


@router.get("/.well-known/oauth-protected-resource/{resource_path:path}", include_in_schema=False)
async def protected_resource_metadata_path(request: Request, resource_path: str):
    if not mcp_oauth_enabled():
        return JSONResponse({"error": "not_found"}, status_code=404)
    return _metadata_response(protected_resource_metadata(request, resource_path))


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
@router.get("/.well-known/openid-configuration", include_in_schema=False)
async def authorization_server_metadata_route(request: Request):
    if not mcp_oauth_enabled():
        return JSONResponse({"error": "not_found"}, status_code=404)
    return _metadata_response(authorization_server_metadata(request))


@router.post("/auth/register", include_in_schema=False)
async def register_client_route(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return oauth_error_response(OAuthProtocolError(400, "invalid_client_metadata", "JSON body is required"))
    try:
        response = register_client(payload if isinstance(payload, dict) else {})
    except OAuthProtocolError as error:
        return oauth_error_response(error)
    return JSONResponse(response, status_code=201, headers={"Cache-Control": "no-store"})
