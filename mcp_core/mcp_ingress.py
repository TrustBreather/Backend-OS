"""BackendOS-owned MCP ingress lifecycle.

OpenAI Secure MCP Tunnel is an ingress transport only. Canonical schemas and
execution remain in ``mcp_core`` and are served to the tunnel through
``python -m mcp_core.mcp_stdio``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional


OPENAI_TUNNEL_READY_TIMEOUT_SECONDS = 120.0
OPENAI_TUNNEL_STATUS_POLL_SECONDS = 1.0
_TUNNEL_ID_RE = re.compile(r"^tunnel_[a-f0-9]{32}$")


def _redact_tunnel_text(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = re.sub(r"tunnel_[a-f0-9]{32}", "[tunnel-id]", text)
    text = re.sub(r"sk-[A-Za-z0-9_-]{12,}", "[redacted-key]", text)
    return text[:2000]


def _quote_tunnel_command_arg(value: str) -> str:
    if not value or "\n" in value or "\r" in value:
        raise ValueError("Tunnel MCP command arguments must be non-empty single-line strings")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_backendos_mcp_command(
    python_executable: str,
    workspace: Path,
    *,
    surface_profile: str = "client_harness",
) -> str:
    command = [python_executable, "-m", "mcp_core.mcp_stdio", "--profile", surface_profile]
    # tunnel-client parses mcp.command using backslash escapes on every platform.
    return " ".join(_quote_tunnel_command_arg(part) for part in command)


@dataclass(frozen=True)
class McpIngressStatus:
    provider: str
    status: str
    ready: bool
    detail: str

    def public_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "status": self.status,
            "ready": self.ready,
            "detail": _redact_tunnel_text(self.detail),
        }


class DisabledMcpIngress:
    provider = "disabled"

    def start(self) -> McpIngressStatus:
        return McpIngressStatus(self.provider, "disabled", False, "MCP ingress is disabled")

    def status(self) -> McpIngressStatus:
        return self.start()

    def stop(self) -> McpIngressStatus:
        return self.start()


class OpenAITunnelIngress:
    provider = "openai_tunnel"

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.binary = Path(os.environ.get("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", "")).expanduser()
        self.tunnel_id = os.environ.get("BACKENDOS_OPENAI_MCP_TUNNEL_ID", "").strip()
        self.runtime_key_file = Path(
            os.environ.get("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE", "")
        ).expanduser()
        self.alias = os.environ.get("BACKENDOS_OPENAI_MCP_ALIAS", "backendos-mcp").strip() or "backendos-mcp"
        self.profile_name = os.environ.get("BACKENDOS_OPENAI_MCP_PROFILE", "backendos-mcp").strip() or "backendos-mcp"
        self.surface_profile = (
            os.environ.get("BACKENDOS_OPENAI_MCP_SURFACE_PROFILE", "client_harness").strip()
            or "client_harness"
        )
        self.state_dir = self.root / ".gpt-agent" / "mcp_ingress" / "openai"
        self.profile_dir = self.state_dir / "profiles"
        self.owner_file = self.state_dir / "owner.json"

    def _redact_detail(self, value: Any) -> str:
        text = _redact_tunnel_text(value)
        for candidate in (self.runtime_key_file, self.binary, self.profile_dir):
            raw = str(candidate)
            if not raw:
                continue
            text = text.replace(raw, "[path]")
            text = text.replace(raw.replace("\\", "\\\\"), "[path]")
        return text

    def _validate(self) -> None:
        if not _TUNNEL_ID_RE.fullmatch(self.tunnel_id):
            raise RuntimeError("BACKENDOS_OPENAI_MCP_TUNNEL_ID must be tunnel_ followed by 32 lowercase hex characters")
        if not self.binary.is_absolute() or not self.binary.is_file():
            raise RuntimeError("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN must reference an existing absolute tunnel-client binary")
        if not self.runtime_key_file.is_absolute() or not self.runtime_key_file.is_file():
            raise RuntimeError("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE must reference an existing absolute runtime key file")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", self.alias):
            raise RuntimeError("BACKENDOS_OPENAI_MCP_ALIAS contains unsupported characters")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", self.profile_name):
            raise RuntimeError("BACKENDOS_OPENAI_MCP_PROFILE contains unsupported characters")
        if self.surface_profile not in {"client_harness", "hub", "backendos_hub", "standard", "legacy", "console"}:
            raise RuntimeError("BACKENDOS_OPENAI_MCP_SURFACE_PROFILE contains an unsupported MCP profile")

    def _run(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.binary), *args],
            cwd=str(self.root),
            env={**os.environ, "MCP_STDIO_SEND_INITIALIZED_NOTIFICATION": "true"},
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )

    def _owner(self) -> Optional[Dict[str, Any]]:
        try:
            payload = json.loads(self.owner_file.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else None
        except Exception:
            return None

    def _write_owner(self, status: str) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "provider": self.provider,
            "alias": self.alias,
            "owner_pid": os.getpid(),
            "status": status,
        }
        temp = self.owner_file.with_suffix(".tmp")
        temp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, self.owner_file)

    def _clear_owner(self) -> None:
        try:
            self.owner_file.unlink()
        except FileNotFoundError:
            pass

    @staticmethod
    def _same_path(left: Any, right: Any) -> bool:
        try:
            return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))
        except Exception:
            return False

    def _parse_status(self, completed: subprocess.CompletedProcess[str]) -> McpIngressStatus:
        raw = (completed.stdout or completed.stderr or "").strip()
        if completed.returncode != 0:
            if re.search(
                r"not found|unknown alias|\balias\b[^\r\n]{0,160}\bis not known\b",
                raw,
                re.IGNORECASE,
            ):
                return McpIngressStatus(self.provider, "stopped", False, "runtime_state=stopped")
            return McpIngressStatus(self.provider, "error", False, self._redact_detail(raw or f"exit {completed.returncode}"))
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("local runtime status is not an object")
            if parsed.get("alias") not in {None, self.alias}:
                raise ValueError("local runtime status returned a different alias")
            state = parsed.get("runtime_state") or "stopped"
            if state not in {"stopped", "starting", "healthy", "ready"}:
                raise ValueError("local runtime status has an unsupported state")

            process_running = bool(parsed.get("process_running"))
            process = parsed.get("process") if isinstance(parsed.get("process"), dict) else {}
            recorded_tunnel_id = str(process.get("tunnel_id") or parsed.get("tunnel_id") or "")
            live_admin = (
                parsed.get("local", {}).get("live_admin_ui", {})
                if isinstance(parsed.get("local"), dict)
                else {}
            )

            if state == "stopped":
                return McpIngressStatus(self.provider, "stopped", False, "runtime_state=stopped")

            if not process_running:
                if recorded_tunnel_id and recorded_tunnel_id != self.tunnel_id:
                    # The local alias/profile belongs to an older BackendOS tunnel.
                    # tunnel-client may borrow a live admin UI from that old tunnel
                    # (for example the Codex runtime), which makes runtime_state look
                    # ready even though this alias has no process. Treat the stale
                    # local identity as stopped so the explicit connect below can
                    # reconcile the alias to the currently configured tunnel.
                    return McpIngressStatus(
                        self.provider,
                        "stopped",
                        False,
                        "runtime_state=stopped; stale alias tunnel identity differs from configured tunnel",
                    )
                if isinstance(live_admin, dict) and live_admin.get("found"):
                    source_health = str(live_admin.get("source_health_url_file") or "")
                    return McpIngressStatus(
                        self.provider,
                        "conflict",
                        False,
                        self._redact_detail(
                            "configured alias has no running process but the tunnel id resolves to "
                            f"another live runtime (source_health_url_file={source_health or 'unknown'})"
                        ),
                    )
                return McpIngressStatus(
                    self.provider,
                    "stopped",
                    False,
                    "runtime_state=stopped; recorded alias process is not running",
                )

            identity_errors = []
            if str(process.get("alias") or self.alias) != self.alias:
                identity_errors.append("alias")
            if str(process.get("profile_name") or "") != self.profile_name:
                identity_errors.append("profile_name")
            if not self._same_path(process.get("profile_dir") or "", self.profile_dir):
                identity_errors.append("profile_dir")
            if str(process.get("tunnel_id") or parsed.get("tunnel_id") or "") != self.tunnel_id:
                identity_errors.append("tunnel_id")
            target_value = str(process.get("target_value") or "")
            if "mcp_core.mcp_stdio" not in target_value:
                identity_errors.append("mcp_command")
            if self.surface_profile not in target_value:
                identity_errors.append("mcp_surface_profile")

            if identity_errors:
                return McpIngressStatus(
                    self.provider,
                    "conflict",
                    False,
                    "runtime identity mismatch: " + ", ".join(identity_errors),
                )

            return McpIngressStatus(
                self.provider,
                str(state),
                state == "ready",
                f"runtime_state={state}; runtime_identity=backendos",
            )
        except Exception as exc:
            return McpIngressStatus(self.provider, "error", False, f"invalid tunnel status: {self._redact_detail(str(exc))}")

    def status(self) -> McpIngressStatus:
        self._validate()
        completed = self._run(["runtimes", "status", self.alias, "--json"], timeout=15.0)
        return self._parse_status(completed)

    def _stop_alias(self) -> None:
        completed = self._run(["runtimes", "stop", self.alias, "--json"], timeout=15.0)
        combined = f"{completed.stdout}\n{completed.stderr}"
        if completed.returncode != 0 and not re.search(
            r"not found|not running|unknown alias|\balias\b[^\r\n]{0,160}\bis not known\b",
            combined,
            re.IGNORECASE,
        ):
            raise RuntimeError(f"Failed to stop OpenAI tunnel ingress: {self._redact_detail(combined)}")

    def _cleanup_failed_start(self) -> Optional[str]:
        cleanup_error: Optional[str] = None
        try:
            self._stop_alias()
        except Exception as exc:
            cleanup_error = self._redact_detail(str(exc))
        finally:
            self._clear_owner()
        return cleanup_error

    def _reconcile_failed_connect(self) -> Optional[McpIngressStatus]:
        """Accept a failed connect only when authoritative runtime status is ready."""
        try:
            current = self.status()
        except Exception:
            return None
        if not current.ready:
            return None
        self._write_owner("ready")
        return current

    def start(self) -> McpIngressStatus:
        self._validate()
        self.profile_dir.mkdir(parents=True, exist_ok=True)

        before = self.status()
        owner = self._owner()
        if before.status == "conflict":
            # A same-tunnel foreign runtime is an ownership conflict, not a
            # BackendOS process-fatal condition. Keep the conflict visible and
            # fail closed without stopping or reconnecting the foreign alias.
            return before
        if before.status != "stopped":
            if owner and owner.get("provider") == self.provider and owner.get("alias") == self.alias:
                stale_pid = owner.get("owner_pid")
                if stale_pid != os.getpid():
                    # The marker proves BackendOS ownership; recover only that exact alias.
                    self._stop_alias()
            else:
                raise RuntimeError(
                    f"OpenAI tunnel alias {self.alias!r} is already active without BackendOS ownership evidence"
                )

        self._write_owner("starting")
        command = build_backendos_mcp_command(
            sys.executable,
            self.root,
            surface_profile=self.surface_profile,
        )
        try:
            completed = self._run(
                [
                    "runtimes", "connect",
                    "--alias", self.alias,
                    "--profile", self.profile_name,
                    "--profile-dir", str(self.profile_dir),
                    "--tunnel-client-bin", str(self.binary),
                    "--tunnel-id", self.tunnel_id,
                    "--runtime-api-key", f"file:{self.runtime_key_file}",
                    "--mcp-command", command,
                    "--json",
                ],
                timeout=OPENAI_TUNNEL_READY_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            reconciled = self._reconcile_failed_connect()
            if reconciled is not None:
                return reconciled
            cleanup_error = self._cleanup_failed_start()
            detail = self._redact_detail(str(exc))
            if cleanup_error:
                raise RuntimeError(
                    f"OpenAI tunnel ingress connect failed: {detail}; exact-alias cleanup failed: {cleanup_error}"
                ) from exc
            raise RuntimeError(f"OpenAI tunnel ingress connect failed: {detail}") from exc
        if completed.returncode != 0:
            detail = self._redact_detail(completed.stderr or completed.stdout or f"exit {completed.returncode}")
            reconciled = self._reconcile_failed_connect()
            if reconciled is not None:
                return reconciled
            cleanup_error = self._cleanup_failed_start()
            if cleanup_error:
                raise RuntimeError(
                    f"OpenAI tunnel ingress connect failed: {detail}; exact-alias cleanup failed: {cleanup_error}"
                )
            raise RuntimeError(f"OpenAI tunnel ingress connect failed: {detail}")

        deadline = time.monotonic() + OPENAI_TUNNEL_READY_TIMEOUT_SECONDS
        last = McpIngressStatus(self.provider, "starting", False, "waiting for ready state")
        while time.monotonic() < deadline:
            last = self.status()
            if last.ready:
                self._write_owner("ready")
                return last
            if last.status in {"error", "stopped"}:
                break
            time.sleep(OPENAI_TUNNEL_STATUS_POLL_SECONDS)

        try:
            self._stop_alias()
        finally:
            self._clear_owner()
        raise RuntimeError(f"OpenAI tunnel ingress did not become ready: {last.detail}")

    def stop(self) -> McpIngressStatus:
        owner = self._owner()
        if not owner or owner.get("owner_pid") != os.getpid() or owner.get("alias") != self.alias:
            return McpIngressStatus(self.provider, "not_owned", False, "No tunnel runtime owned by this BackendOS process")
        current = self.status()
        if current.status == "conflict":
            return McpIngressStatus(
                self.provider,
                "conflict",
                False,
                "BackendOS ownership marker does not match the active tunnel runtime; refusing stop",
            )
        if current.status == "stopped":
            self._clear_owner()
            return current
        try:
            self._stop_alias()
        finally:
            self._clear_owner()
        return McpIngressStatus(self.provider, "stopped", False, "BackendOS-owned tunnel runtime stopped")


class McpIngressManager:
    def __init__(self, root: Optional[Path] = None):
        self.root = (root or Path.cwd()).resolve()
        provider = os.environ.get("BACKENDOS_MCP_INGRESS_PROVIDER", "disabled").strip().lower()
        if provider in {"", "disabled", "off", "none"}:
            self.ingress: Any = DisabledMcpIngress()
        elif provider == "openai_tunnel":
            self.ingress = OpenAITunnelIngress(self.root)
        else:
            raise RuntimeError(
                "BACKENDOS_MCP_INGRESS_PROVIDER must be disabled or openai_tunnel; "
                "tailscale_funnel/ngrok remain on the existing HTTP/SSE path until their adapter phases"
            )

        # The tunnel CLI is an external process and its status probe can take
        # seconds. Keep that authoritative probe serialized, while exposing a
        # separate immutable last-known snapshot for HTTP/UI reads. Dashboard
        # status must never synchronously launch tunnel-client.
        self._operation_lock = threading.RLock()
        self._status_lock = threading.Lock()
        initial_status = (
            McpIngressStatus("disabled", "disabled", False, "MCP ingress is disabled")
            if self.ingress.provider == "disabled"
            else McpIngressStatus(
                self.ingress.provider,
                "starting",
                False,
                "MCP ingress status has not been refreshed yet",
            )
        )
        self._last_status = initial_status

    def _store_status(self, status: McpIngressStatus) -> McpIngressStatus:
        with self._status_lock:
            self._last_status = status
        return status

    def _error_status(self, action: str, exc: Exception) -> McpIngressStatus:
        redactor = getattr(self.ingress, "_redact_detail", _redact_tunnel_text)
        detail = redactor(str(exc))
        return self._store_status(
            McpIngressStatus(
                self.ingress.provider,
                "error",
                False,
                f"{action} failed: {detail}",
            )
        )

    def cached_status(self) -> McpIngressStatus:
        """Return the last-known ingress state without spawning any process."""
        with self._status_lock:
            return self._last_status

    def start(self) -> McpIngressStatus:
        with self._operation_lock:
            try:
                return self._store_status(self.ingress.start())
            except Exception as exc:
                self._error_status("MCP ingress startup", exc)
                raise

    def status(self) -> McpIngressStatus:
        with self._operation_lock:
            try:
                return self._store_status(self.ingress.status())
            except Exception as exc:
                self._error_status("MCP ingress status refresh", exc)
                raise

    def stop(self) -> McpIngressStatus:
        with self._operation_lock:
            try:
                return self._store_status(self.ingress.stop())
            except Exception as exc:
                self._error_status("MCP ingress shutdown", exc)
                raise
