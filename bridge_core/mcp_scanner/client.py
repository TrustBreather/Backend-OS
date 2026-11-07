"""REST client for the independent MCP-Scanner service."""

from __future__ import annotations

import os
from typing import Any, Mapping
from urllib.parse import quote

import httpx


DEFAULT_SCANNER_BASE_URL = "http://127.0.0.1:38450/api/v1"
DEFAULT_SCANNER_TIMEOUT_SECONDS = 10.0


class MCPScannerError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
        remediation: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.details = details or {}
        self.remediation = remediation

    def public_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": str(self)}
        if self.status_code is not None:
            payload["status_code"] = self.status_code
        if self.remediation:
            payload["remediation"] = self.remediation
        if self.details:
            payload["details"] = self.details
        return payload


def _sanitize_details(data: Any, depth: int = 0) -> Any:
    if depth > 4:
        return "[truncated]"
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for k, v in data.items():
            k_lower = str(k).lower()
            if any(s in k_lower for s in ("token", "secret", "password", "authorization", "cookie", "key")):
                sanitized[k] = "[redacted]"
            else:
                sanitized[k] = _sanitize_details(v, depth + 1)
        return sanitized
    if isinstance(data, list):
        return [_sanitize_details(item, depth + 1) for item in data[:20]]
    return data


def _normalize_base_url(value: Any) -> str:
    raw = str(value or DEFAULT_SCANNER_BASE_URL).strip().rstrip("/")
    if not raw:
        raw = DEFAULT_SCANNER_BASE_URL
    if not raw.endswith("/api/v1"):
        raw = f"{raw}/api/v1"
    if not (raw.startswith("http://") or raw.startswith("https://")):
        raise MCPScannerError("SCANNER_CONFIG_INVALID", "MCP-Scanner base URL must use http or https")
    return raw


class MCPScannerClient:
    def __init__(
        self,
        *,
        base_url: str = DEFAULT_SCANNER_BASE_URL,
        auth_token: str | None = None,
        timeout_seconds: float = DEFAULT_SCANNER_TIMEOUT_SECONDS,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = _normalize_base_url(base_url)
        self.auth_token = str(auth_token or "").strip()
        self.timeout_seconds = max(0.25, min(float(timeout_seconds), 120.0))
        self._client = client

    @classmethod
    def from_settings(
        cls,
        settings: Mapping[str, Any] | None,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> "MCPScannerClient":
        settings = settings or {}
        base_url = (
            os.environ.get("MCP_SCANNER_BASE_URL")
            or settings.get("mcp_scanner_base_url")
            or DEFAULT_SCANNER_BASE_URL
        )
        auth_token = os.environ.get("MCP_SCANNER_AUTH_TOKEN") or os.environ.get("MCP_AUTH_TOKEN")
        raw_timeout_ms = settings.get("mcp_scanner_timeout_ms", 10000)
        try:
            timeout_seconds = float(raw_timeout_ms) / 1000.0
        except (TypeError, ValueError):
            timeout_seconds = DEFAULT_SCANNER_TIMEOUT_SECONDS
        return cls(
            base_url=str(base_url),
            auth_token=auth_token,
            timeout_seconds=timeout_seconds,
            client=client,
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        timeout_seconds = self.timeout_seconds if timeout is None else max(0.25, float(timeout))
        owned_client = self._client is None
        client = self._client or httpx.AsyncClient(timeout=timeout_seconds)
        try:
            response = await client.request(
                method,
                f"{self.base_url}{path}",
                headers=self._headers(),
                json=json_body,
                timeout=timeout_seconds,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
            raise MCPScannerError(
                "SCANNER_UNAVAILABLE",
                f"MCP-Scanner is unavailable: {exc.__class__.__name__}",
            ) from exc
        except httpx.HTTPError as exc:
            raise MCPScannerError(
                "SCANNER_TRANSPORT_ERROR",
                f"MCP-Scanner transport failed: {exc.__class__.__name__}",
            ) from exc
        finally:
            if owned_client:
                await client.aclose()

        if response.status_code == 401:
            err_payload: dict[str, Any] = {}
            try:
                raw_json = response.json()
                if isinstance(raw_json, dict):
                    err_payload = raw_json
            except Exception:
                pass

            err_obj = err_payload.get("error") if isinstance(err_payload.get("error"), dict) else err_payload
            err_code = str(err_obj.get("code") or "SCANNER_AUTH_FAILED")
            err_msg = str(err_obj.get("message") or "MCP-Scanner rejected the configured bearer token")
            err_remediation = err_obj.get("remediation")
            raise MCPScannerError(
                err_code,
                err_msg,
                status_code=401,
                details=_sanitize_details(err_payload),
                remediation=err_remediation,
            )
        if response.status_code >= 400:
            err_payload: dict[str, Any] = {}
            try:
                raw_json = response.json()
                if isinstance(raw_json, dict):
                    err_payload = raw_json
            except Exception:
                pass

            err_obj = err_payload.get("error") if isinstance(err_payload.get("error"), dict) else err_payload
            err_code = str(err_obj.get("code") or "SCANNER_HTTP_ERROR")
            err_msg = err_obj.get("message")
            err_remediation = err_obj.get("remediation")

            formatted_msg = err_msg or f"MCP-Scanner returned HTTP {response.status_code}"

            raise MCPScannerError(
                err_code,
                formatted_msg,
                status_code=response.status_code,
                details=_sanitize_details(err_payload),
                remediation=err_remediation,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise MCPScannerError(
                "SCANNER_INVALID_RESPONSE",
                "MCP-Scanner returned a non-JSON response",
                status_code=response.status_code,
            ) from exc
        if not isinstance(payload, dict):
            raise MCPScannerError(
                "SCANNER_INVALID_RESPONSE",
                "MCP-Scanner response must be a JSON object",
                status_code=response.status_code,
            )
        return payload

    async def health(self, timeout: float | None = None) -> dict[str, Any]:
        req_timeout = timeout if timeout is not None else min(self.timeout_seconds, 2.0)
        return await self._request("GET", "/health", timeout=req_timeout)

    async def servers(self) -> dict[str, Any]:
        return await self._request("GET", "/servers")

    async def tools(self) -> dict[str, Any]:
        return await self._request("GET", "/tools")

    async def search(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/tools/search", json_body=payload)

    async def schemas(self, tool_ids: list[str]) -> dict[str, Any]:
        return await self._request("POST", "/tools/schemas", json_body={"toolIds": tool_ids})

    async def call(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        timeout_ms: int,
        auto_enable: bool = False,
    ) -> dict[str, Any]:
        server = quote(str(server_id), safe="")
        tool = quote(str(tool_name), safe="")
        return await self._request(
            "POST",
            f"/servers/{server}/tools/{tool}/call",
            json_body={"arguments": arguments, "timeoutMs": timeout_ms, "autoEnable": auto_enable},
        )

    async def enable_server(self, server_id: str) -> dict[str, Any]:
        server = quote(str(server_id), safe="")
        return await self._request("POST", f"/servers/{server}/enable")

    async def disable_server(self, server_id: str) -> dict[str, Any]:
        server = quote(str(server_id), safe="")
        return await self._request("POST", f"/servers/{server}/disable")
