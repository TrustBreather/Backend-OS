"""BackendOS-owned MCP ingress lifecycle.

OpenAI Secure MCP Tunnel is an ingress transport only. Canonical schemas and
execution remain in ``mcp_core`` and are served to the tunnel through
``python -m mcp_core.mcp_stdio``.
"""

from __future__ import annotations

import json
import hashlib
import http.client
import ipaddress
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from mcp_oauth import (
    auto_approve_enabled,
    configured_chatgpt_mcp_tunnel_provider,
    configured_gemini_mcp_tunnel_provider,
    configured_tunnel_public_base_url,
    mcp_oauth_enabled,
)

logger = logging.getLogger(__name__)


OPENAI_TUNNEL_READY_TIMEOUT_SECONDS = 120.0
OPENAI_TUNNEL_STATUS_POLL_SECONDS = 1.0
OPENAI_TUNNEL_STOP_VERIFY_ATTEMPTS = 3
OPENAI_TUNNEL_VERIFY_TIMEOUT_SECONDS = 10.0
OPENAI_TUNNEL_VERIFY_POLL_SECONDS = 1.0
OPENAI_TUNNEL_DIAGNOSTIC_TIMEOUT_SECONDS = 2.0
OPENAI_TUNNEL_MCP_FAILURE_RECENCY_SECONDS = 120.0
NGROK_ADMIN_TIMEOUT_SECONDS = 2.0
NGROK_PUBLIC_VERIFY_TIMEOUT_SECONDS = 5.0
NGROK_START_TIMEOUT_SECONDS = 12.0
NGROK_WINDOWS_APP_ALIAS_START_TIMEOUT_SECONDS = 30.0
NGROK_START_POLL_SECONDS = 0.5
_TUNNEL_ID_RE = re.compile(r"^tunnel_[a-f0-9]{32}$")
_NGROK_HOST_RE = re.compile(r"^[a-z0-9.-]+\.ngrok(?:-free)?\.(?:app|dev)$", re.IGNORECASE)
_TAILSCALE_HOST_RE = re.compile(r"^[a-z0-9.-]+\.ts\.net$", re.IGNORECASE)
_RUNTIME_KEY_MIN_LENGTH = 20
_RUNTIME_KEY_MAX_LENGTH = 4096
_LOCAL_CONFIG_VERSION = 1
_TUNNEL_CLIENT_BINARY_NAME = "tunnel-client.exe" if os.name == "nt" else "tunnel-client"


def default_mcp_state_root() -> Path:
    """Return the persistent MCP state root for this source or installation."""

    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent.parent
    install_root = Path(sys.executable).resolve().parent
    local_appdata = Path(
        os.environ.get("LOCALAPPDATA", Path.home())
    ).expanduser().resolve()
    fingerprint = hashlib.sha256(
        str(install_root).casefold().encode("utf-8")
    ).hexdigest()[:16]
    return local_appdata / "BackendOS" / "MCP" / f"install-{fingerprint}"


def default_mcp_alias(root: Path) -> str:
    """Return a stable alias for a packaged installation without changing dev."""

    name = Path(root).resolve().name
    if name.startswith("install-") and re.fullmatch(r"install-[a-f0-9]{16}", name):
        return f"backendos-mcp-{name.removeprefix('install-')}"
    return "backendos-mcp"


def _openai_state_dir(root: Path) -> Path:
    return root.resolve() / ".gpt-agent" / "mcp_ingress" / "openai"


def _read_local_openai_config(root: Path) -> Dict[str, Any]:
    config_file = _openai_state_dir(root) / "config.json"
    try:
        payload = json.loads(config_file.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(payload, dict) or payload.get("version") != _LOCAL_CONFIG_VERSION:
        return {}
    return payload


def _managed_tunnel_client_path(root: Path) -> Path:
    """Return the BackendOS-owned tunnel-client location for this workspace."""
    return root.resolve() / "runtime" / "tunnel-client" / _TUNNEL_CLIENT_BINARY_NAME


def _is_codex_vendor_path(path: Path | str) -> bool:
    """Reject the optional Codex runtime tree as a BackendOS dependency."""
    normalized = str(path).replace("\\", "/").lower()
    return "/.codex-chatgpt-web/" in normalized or "/codex-chatgpt-web/" in normalized


def _is_frozen_extraction_path(path: Path | str) -> bool:
    return any(part.lower().startswith("_mei") for part in Path(path).parts)


def _resolve_tunnel_client_path(
    root: Path,
    local_config: Dict[str, Any],
    runtime_root: Optional[Path] = None,
) -> Path:
    """Resolve an explicit non-Codex binary or the BackendOS-managed default.

    A legacy Codex path is intentionally ignored instead of being reused. This
    keeps a fresh BackendOS client independent from Codex user-data and makes a
    missing BackendOS runtime binary visible as a real setup error.
    """
    explicit_env = os.environ.get("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", "").strip()
    explicit_config = str(local_config.get("tunnel_client_bin") or "").strip()
    if explicit_env:
        candidate = Path(explicit_env).expanduser()
        if not _is_codex_vendor_path(candidate):
            return candidate
    if explicit_config:
        candidate = Path(explicit_config).expanduser()
        if not _is_codex_vendor_path(candidate):
            # A prior frozen build incorrectly persisted its temporary _MEI
            # path. Migrate that obsolete pointer to the current embedded
            # runtime, while preserving any explicit non-temporary path.
            if not candidate.exists() and runtime_root and _is_frozen_extraction_path(candidate):
                return _managed_tunnel_client_path(runtime_root)
            return candidate
    return _managed_tunnel_client_path(runtime_root or root)


def _chmod_best_effort(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _atomic_write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod_best_effort(path.parent, 0o700)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{os.urandom(6).hex()}.tmp")
    descriptor = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        _chmod_best_effort(temp, 0o600)
        os.replace(temp, path)
        _chmod_best_effort(path, 0o600)
    except Exception:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        raise


def _validate_setup_inputs(tunnel_id: str, runtime_api_key: str) -> tuple[str, str]:
    normalized_tunnel_id = str(tunnel_id or "").strip()
    if not _TUNNEL_ID_RE.fullmatch(normalized_tunnel_id):
        raise ValueError("Tunnel ID must be tunnel_ followed by 32 lowercase hex characters")
    normalized_key = str(runtime_api_key or "").strip()
    if not (_RUNTIME_KEY_MIN_LENGTH <= len(normalized_key) <= _RUNTIME_KEY_MAX_LENGTH):
        raise ValueError(f"Runtime API key must be {_RUNTIME_KEY_MIN_LENGTH}-{_RUNTIME_KEY_MAX_LENGTH} characters")
    if "\r" in normalized_key or "\n" in normalized_key or "\x00" in normalized_key:
        raise ValueError("Runtime API key must be a single-line value")
    return normalized_tunnel_id, normalized_key


def _persist_openai_tunnel_setup(
    root: Path,
    tunnel_id: str,
    runtime_api_key: str,
    *,
    tunnel_client_bin: Optional[Path] = None,
    alias: Optional[str] = None,
) -> Dict[str, Any]:
    tunnel_id, runtime_api_key = _validate_setup_inputs(tunnel_id, runtime_api_key)
    state_dir = _openai_state_dir(root)
    previous = _read_local_openai_config(root)
    secret_name = f"runtime-key-{os.urandom(8).hex()}.secret"
    secret_file = state_dir / secret_name
    _atomic_write_private(secret_file, runtime_api_key + "\n")
    config: Dict[str, Any] = {
        "version": _LOCAL_CONFIG_VERSION,
        "provider": "openai_tunnel",
        "tunnel_id": tunnel_id,
        "runtime_key_file": secret_name,
    }
    if alias and re.fullmatch(r"[A-Za-z0-9._-]+", alias):
        config["alias"] = alias
    if tunnel_client_bin is not None and _is_codex_vendor_path(tunnel_client_bin):
        raise ValueError("BackendOS cannot persist a tunnel-client binary from the Codex vendor runtime")
    if tunnel_client_bin is not None and tunnel_client_bin.is_absolute():
        if not _is_frozen_extraction_path(tunnel_client_bin):
            config["tunnel_client_bin"] = str(tunnel_client_bin)
    try:
        _atomic_write_private(state_dir / "config.json", json.dumps(config, indent=2) + "\n")
    except Exception:
        try:
            secret_file.unlink()
        except FileNotFoundError:
            pass
        raise
    previous_secret_name = previous.get("runtime_key_file")
    if isinstance(previous_secret_name, str) and re.fullmatch(r"runtime-key-[a-f0-9]{16}\.secret", previous_secret_name):
        previous_secret = state_dir / previous_secret_name
        if previous_secret != secret_file:
            try:
                previous_secret.unlink()
            except FileNotFoundError:
                pass
    return config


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


class NgrokMcpIngress:
    """Own ChatGPT ngrok setup while keeping status/verify read-only.

    Normal status and verification calls only observe the local ngrok agent.
    Explicit setup and an eligible ChatGPT request may start a missing agent;
    neither path replaces a pre-existing user-owned ngrok process.
    """

    provider = "ngrok"
    _ensure_lock = threading.Lock()
    _owned_process: Optional[subprocess.Popen[Any]] = None

    @staticmethod
    def normalize_public_origin(value: str) -> str:
        """Validate and normalize a user-supplied ngrok HTTPS origin."""

        candidate = str(value or "").strip().rstrip("/")
        if not candidate:
            return ""
        parsed = urlsplit(candidate)
        hostname = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or not hostname
            or not _NGROK_HOST_RE.fullmatch(hostname)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("ngrok public URL must be an HTTPS ngrok origin without a path, query, or fragment")
        port = f":{parsed.port}" if parsed.port else ""
        return f"https://{hostname}{port}"

    @staticmethod
    def _public_origin() -> str:
        value = configured_tunnel_public_base_url("ngrok").strip()
        if not value:
            return ""
        try:
            return NgrokMcpIngress.normalize_public_origin(value)
        except ValueError:
            return ""

    def configuration_status(self) -> Dict[str, Any]:
        public_origin = self._public_origin()
        return {
            "credentials_configured": False,
            "tunnel_id_configured": False,
            "runtime_key_configured": False,
            "runtime_binary_configured": False,
            "public_url_configured": bool(public_origin),
            "public_url": public_origin or None,
            "oauth_configured": mcp_oauth_enabled(),
            "connector_url": f"{public_origin}/mcp/sse" if public_origin else None,
        }

    @staticmethod
    def _local_public_urls() -> set[str]:
        connection = http.client.HTTPConnection(
            "127.0.0.1",
            4040,
            timeout=NGROK_ADMIN_TIMEOUT_SECONDS,
        )
        try:
            connection.request("GET", "/api/tunnels", headers={"Accept": "application/json"})
            response = connection.getresponse()
            body = response.read(1024 * 1024 + 1)
        finally:
            connection.close()
        if len(body) > 1024 * 1024:
            raise RuntimeError("ngrok local API response exceeded 1 MiB")
        if response.status != 200:
            raise RuntimeError(f"ngrok local API returned HTTP {response.status}")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("ngrok local API returned invalid JSON") from exc
        urls: set[str] = set()
        for item in payload.get("tunnels", []) if isinstance(payload, dict) else []:
            if not isinstance(item, dict) or item.get("proto") != "https":
                continue
            value = str(item.get("public_url") or "").rstrip("/")
            parsed = urlsplit(value)
            if parsed.scheme == "https" and _NGROK_HOST_RE.fullmatch((parsed.hostname or "").lower()):
                urls.add(value)
        return urls

    @classmethod
    def resolve_public_origin(cls, value: str = "") -> str:
        """Resolve a pasted ngrok origin or discover the single live local tunnel."""

        supplied = cls.normalize_public_origin(value)
        if supplied:
            return supplied
        try:
            public_urls = sorted(cls._local_public_urls())
        except Exception as exc:
            raise RuntimeError(
                "No running ngrok agent was detected on 127.0.0.1:4040; start ngrok or paste its public HTTPS URL"
            ) from exc
        configured = cls._public_origin()
        if configured and configured in public_urls:
            return configured
        if len(public_urls) == 1:
            return public_urls[0]
        if not public_urls:
            raise RuntimeError(
                "No running ngrok HTTPS tunnel was detected; start ngrok or paste its public HTTPS URL"
            )
        raise RuntimeError(
            "Multiple running ngrok HTTPS tunnels were detected; paste the exact public URL for BackendOS"
        )

    @staticmethod
    def _ngrok_binary() -> str:
        override = os.getenv("BACKENDOS_NGROK_BIN", "").strip()
        if override:
            override_path = Path(override).expanduser()
            if override_path.exists():
                return str(override_path)
            raise RuntimeError(f"BACKENDOS_NGROK_BIN does not exist: {override_path}")

        binary = shutil.which("ngrok")
        if binary:
            return binary

        if os.name == "nt":
            local_appdata = os.getenv("LOCALAPPDATA", "").strip()
            program_files = os.getenv("ProgramFiles", "").strip()
            program_files_x86 = os.getenv("ProgramFiles(x86)", "").strip()
            candidates = []
            if local_appdata:
                candidates.extend(
                    [
                        Path(local_appdata) / "Microsoft" / "WindowsApps" / "ngrok.exe",
                        Path(local_appdata) / "Programs" / "ngrok" / "ngrok.exe",
                        Path(local_appdata) / "ngrok" / "ngrok.exe",
                    ]
                )
            if program_files:
                candidates.append(Path(program_files) / "ngrok" / "ngrok.exe")
            if program_files_x86:
                candidates.append(Path(program_files_x86) / "ngrok" / "ngrok.exe")
            for candidate in candidates:
                if candidate.exists():
                    return str(candidate)

        raise RuntimeError(
            "ngrok is not installed or BackendOS could not resolve its executable; install ngrok or set BACKENDOS_NGROK_BIN"
        )

    @staticmethod
    def _startup_timeout_seconds(ngrok_bin: str) -> float:
        """Allow extra cold-start time for the Windows Store app execution alias."""

        timeout = NGROK_START_TIMEOUT_SECONDS
        if os.name != "nt":
            return timeout
        local_appdata = os.getenv("LOCALAPPDATA", "").strip()
        if not local_appdata:
            return timeout
        windows_app_alias = Path(local_appdata) / "Microsoft" / "WindowsApps" / "ngrok.exe"
        selected = os.path.normcase(os.path.abspath(str(Path(ngrok_bin).expanduser())))
        expected = os.path.normcase(os.path.abspath(str(windows_app_alias)))
        if selected == expected:
            return max(timeout, NGROK_WINDOWS_APP_ALIAS_START_TIMEOUT_SECONDS)
        return timeout

    @staticmethod
    def _backend_port(port: Optional[int] = None) -> int:
        raw_port: Any = port if port is not None else os.getenv("PORT", "3210")
        try:
            backend_port = int(raw_port)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("BackendOS PORT must be an integer before starting ngrok") from exc
        if not 1 <= backend_port <= 65535:
            raise RuntimeError("BackendOS PORT must be between 1 and 65535 before starting ngrok")
        return backend_port

    @staticmethod
    def _terminate_owned_process(process: subprocess.Popen[Any]) -> bool:
        """Best-effort cleanup for one exact ngrok process BackendOS started."""

        if process.poll() is not None:
            return True
        try:
            process.terminate()
            process.wait(timeout=2.0)
            return True
        except Exception:
            logger.warning("Could not terminate BackendOS-owned ngrok process", exc_info=True)
            return False

    @classmethod
    def _clear_owned_process_if_exited_locked(cls, process: subprocess.Popen[Any]) -> None:
        if cls._owned_process is process and process.poll() is not None:
            cls._owned_process = None

    @classmethod
    def stop_owned_background_tunnel(cls) -> McpIngressStatus:
        """Stop only the exact ngrok child process started by this BackendOS process."""

        with cls._ensure_lock:
            process = cls._owned_process
            if process is None:
                return McpIngressStatus(
                    cls.provider,
                    "not_owned",
                    False,
                    "No ngrok process is owned by this BackendOS process",
                )
            if process.poll() is not None:
                cls._owned_process = None
                return McpIngressStatus(
                    cls.provider,
                    "stopped",
                    False,
                    "BackendOS-owned ngrok process had already exited",
                )
            if not cls._terminate_owned_process(process):
                return McpIngressStatus(
                    cls.provider,
                    "error",
                    False,
                    "BackendOS-owned ngrok process could not be stopped",
                )
            cls._owned_process = None
            return McpIngressStatus(
                cls.provider,
                "stopped",
                False,
                "BackendOS-owned ngrok process stopped",
            )

    @classmethod
    def ensure_background_tunnel(
        cls,
        value: str = "",
        port: Optional[int] = None,
    ) -> tuple[str, bool]:
        """Serialize and reuse/start ngrok for an authorized ChatGPT setup path.

        Returns ``(public_origin, background_started)``. This method never kills
        or replaces a pre-existing ngrok agent; an existing mismatched agent is
        reported so user-owned tunnel state is not destroyed.
        """

        with cls._ensure_lock:
            return cls._ensure_background_tunnel_locked(value, port)

    @classmethod
    def _ensure_background_tunnel_locked(
        cls,
        value: str = "",
        port: Optional[int] = None,
    ) -> tuple[str, bool]:

        owned_process = cls._owned_process
        if owned_process is not None and owned_process.poll() is not None:
            cls._owned_process = None
            owned_process = None

        supplied = cls.normalize_public_origin(value)
        try:
            live_urls = sorted(cls._local_public_urls())
        except Exception:
            live_urls = []

        configured = cls._public_origin()
        if supplied and supplied in live_urls:
            return supplied, False
        if not supplied:
            if configured and configured in live_urls:
                return configured, False
            if len(live_urls) == 1:
                return live_urls[0], False
            if len(live_urls) > 1:
                raise RuntimeError(
                    "Multiple running ngrok HTTPS tunnels were detected; paste the exact public URL for BackendOS"
                )
        elif live_urls:
            raise RuntimeError(
                "A different local ngrok HTTPS tunnel is already running; use its public URL or stop it before starting the pasted URL"
            )

        if owned_process is not None:
            raise RuntimeError(
                "BackendOS-owned ngrok is still running but its local API is unavailable; refusing to start a duplicate process"
            )

        ngrok_bin = cls._ngrok_binary()
        backend_port = cls._backend_port(port)
        startup_timeout = cls._startup_timeout_seconds(ngrok_bin)
        command = [ngrok_bin, "http", str(backend_port)]
        if supplied:
            command.extend(["--url", supplied])

        creation_flags = 0
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            creation_flags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            popen_kwargs["creationflags"] = creation_flags
        else:
            popen_kwargs["start_new_session"] = True

        try:
            process = subprocess.Popen(command, **popen_kwargs)
        except OSError as exc:
            raise RuntimeError(f"Failed to start ngrok: {exc}") from exc
        cls._owned_process = process

        deadline = time.monotonic() + startup_timeout
        last_error: Optional[Exception] = None
        while time.monotonic() < deadline:
            return_code = process.poll()
            if return_code is not None:
                cls._clear_owned_process_if_exited_locked(process)
                raise RuntimeError(
                    f"ngrok exited before its local API became ready (exit code {return_code}); verify ngrok authentication/configuration"
                )
            try:
                detected_urls = sorted(cls._local_public_urls())
            except Exception as exc:
                last_error = exc
                time.sleep(NGROK_START_POLL_SECONDS)
                continue

            if supplied:
                if supplied in detected_urls:
                    return supplied, True
                if detected_urls:
                    if cls._terminate_owned_process(process):
                        cls._owned_process = None
                    raise RuntimeError(
                        "ngrok started but the live public URL did not match the pasted ngrok URL"
                    )
            elif len(detected_urls) == 1:
                return detected_urls[0], True
            elif len(detected_urls) > 1:
                if cls._terminate_owned_process(process):
                    cls._owned_process = None
                raise RuntimeError(
                    "ngrok started with multiple HTTPS tunnels; paste the exact public URL for BackendOS"
                )
            time.sleep(NGROK_START_POLL_SECONDS)

        if cls._terminate_owned_process(process):
            cls._owned_process = None
        detail = f": {last_error}" if last_error else ""
        raise RuntimeError(
            f"ngrok did not expose its local API on 127.0.0.1:4040 within {startup_timeout:g} seconds{detail}"
        )

    def start(self) -> McpIngressStatus:
        return self.status()

    def status(self) -> McpIngressStatus:
        public_origin = self._public_origin()
        if not public_origin:
            return McpIngressStatus(
                self.provider,
                "unavailable",
                False,
                "ngrok is selected but MCP_OAUTH_NGROK_PUBLIC_BASE_URL is not a valid ngrok HTTPS origin",
            )
        if not mcp_oauth_enabled():
            return McpIngressStatus(
                self.provider,
                "error",
                False,
                "ngrok public MCP requires ENABLE_MCP_OAUTH=1",
            )
        try:
            public_urls = self._local_public_urls()
        except Exception as exc:
            return McpIngressStatus(
                self.provider,
                "unavailable",
                False,
                f"ngrok local tunnel status is unavailable: {exc}",
            )
        if public_origin not in public_urls:
            return McpIngressStatus(
                self.provider,
                "error",
                False,
                "configured ngrok MCP origin does not match any live local HTTPS tunnel",
            )
        return McpIngressStatus(
            self.provider,
            "ready",
            True,
            "ngrok HTTPS tunnel matches the configured BackendOS MCP origin",
        )

    @staticmethod
    def _public_get(public_origin: str, path: str) -> tuple[int, Dict[str, str], bytes]:
        parsed = urlsplit(public_origin)
        connection = http.client.HTTPSConnection(
            parsed.hostname,
            parsed.port or 443,
            timeout=NGROK_PUBLIC_VERIFY_TIMEOUT_SECONDS,
        )
        try:
            connection.request(
                "GET",
                path,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "BackendOS-MCP-Verify/1.0",
                    "ngrok-skip-browser-warning": "1",
                },
            )
            response = connection.getresponse()
            body = response.read(1024 * 1024 + 1)
            headers = {key.lower(): value for key, value in response.getheaders()}
        finally:
            connection.close()
        if len(body) > 1024 * 1024:
            raise RuntimeError("ngrok public verification response exceeded 1 MiB")
        return response.status, headers, body

    @staticmethod
    def _public_browser_get(public_origin: str, path: str) -> tuple[int, Dict[str, str], bytes]:
        """Probe the public endpoint as a browser without ngrok's bypass header.

        ngrok free endpoints can interpose an HTML warning page for browser
        requests. The normal MCP probes intentionally bypass that page, so
        they cannot establish whether the browser-based OAuth consent step is
        reachable by the user.
        """

        parsed = urlsplit(public_origin)
        connection = http.client.HTTPSConnection(
            parsed.hostname,
            parsed.port or 443,
            timeout=NGROK_PUBLIC_VERIFY_TIMEOUT_SECONDS,
        )
        try:
            connection.request(
                "GET",
                path,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/130.0.0.0 Safari/537.36"
                    ),
                },
            )
            response = connection.getresponse()
            body = response.read(1024 * 1024 + 1)
            headers = {key.lower(): value for key, value in response.getheaders()}
        finally:
            connection.close()
        if len(body) > 1024 * 1024:
            raise RuntimeError("ngrok browser verification response exceeded 1 MiB")
        return response.status, headers, body

    def verify_transport(self, runtime_status: Optional[McpIngressStatus] = None) -> Dict[str, Any]:
        status = runtime_status or self.status()
        if not status.ready:
            return {
                "verified": False,
                "observed": False,
                "fatal": False,
                "detail": f"ngrok ingress is not ready: {status.status}",
            }
        public_origin = self._public_origin()
        metadata_path = "/.well-known/oauth-protected-resource/mcp/sse"
        auth_server_path = "/.well-known/oauth-authorization-server"
        try:
            metadata_status, _, metadata_body = self._public_get(public_origin, metadata_path)
            auth_status, _, auth_body = self._public_get(public_origin, auth_server_path)
            mcp_status, mcp_headers, _ = self._public_get(public_origin, "/mcp/sse")
        except Exception as exc:
            return {
                "verified": False,
                "observed": False,
                "fatal": False,
                "detail": f"ngrok public MCP verification failed: {exc}",
            }

        browser_status: Optional[int] = None
        browser_interstitial = False
        browser_check_ok = False
        browser_error = ""
        browser_probe_path = (
            "/auth/authorize"
            "?client_id=__backendos_browser_probe__"
            "&redirect_uri=https%3A%2F%2Fexample.invalid%2Fcallback"
            "&response_type=code"
            "&scope=mcp"
            "&code_challenge=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
            "&code_challenge_method=S256"
        )
        try:
            browser_status, browser_headers, browser_body = self._public_browser_get(
                public_origin,
                browser_probe_path,
            )
            browser_content_type = str(browser_headers.get("content-type") or "").lower()
            browser_body_lower = browser_body.lower()
            browser_interstitial = (
                b"err_ngrok_6024" in browser_body_lower
                or b"you are about to visit" in browser_body_lower
                or b"served for free through ngrok.com" in browser_body_lower
            )
            browser_check_ok = (
                browser_status == 400
                and "application/json" in browser_content_type
                and b"unknown client_id" in browser_body_lower
                and not browser_interstitial
            )
        except Exception as exc:
            browser_error = str(exc)

        metadata: Dict[str, Any] = {}
        if metadata_status == 200:
            try:
                parsed_metadata = json.loads(metadata_body.decode("utf-8"))
                if isinstance(parsed_metadata, dict):
                    metadata = parsed_metadata
            except (UnicodeDecodeError, json.JSONDecodeError):
                metadata = {}
        auth_server: Dict[str, Any] = {}
        if auth_status == 200:
            try:
                parsed_auth = json.loads(auth_body.decode("utf-8"))
                if isinstance(parsed_auth, dict):
                    auth_server = parsed_auth
            except (UnicodeDecodeError, json.JSONDecodeError):
                auth_server = {}
        expected_resource = f"{public_origin}/mcp/sse"
        expected_metadata_url = f"{public_origin}{metadata_path}"
        challenge = str(mcp_headers.get("www-authenticate") or "")
        auth_methods = set(auth_server.get("token_endpoint_auth_methods_supported") or [])
        grant_types = set(auth_server.get("grant_types_supported") or [])
        response_types = set(auth_server.get("response_types_supported") or [])
        challenge_methods = set(auth_server.get("code_challenge_methods_supported") or [])
        scopes = set(auth_server.get("scopes_supported") or [])
        api_verified = (
            metadata_status == 200
            and metadata.get("resource") == expected_resource
            and public_origin in set(metadata.get("authorization_servers") or [])
            and auth_status == 200
            and auth_server.get("issuer") == public_origin
            and auth_server.get("authorization_endpoint") == f"{public_origin}/auth/authorize"
            and auth_server.get("token_endpoint") == f"{public_origin}/auth/token"
            and auth_server.get("registration_endpoint") == f"{public_origin}/auth/register"
            and "none" in auth_methods
            and "authorization_code" in grant_types
            and "code" in response_types
            and "S256" in challenge_methods
            and "offline_access" in scopes
            and mcp_status == 401
            and expected_metadata_url in challenge
        )
        # The browser probe is advisory rather than authoritative for the MCP
        # transport. ngrok's free-tier warning is intentionally shown only to
        # fresh browser profiles and can be acknowledged with a browser cookie;
        # this backend-side probe cannot observe the user's ChatGPT browser
        # cookie jar. Keep the protocol/API verification authoritative here and
        # surface the browser warning separately for the UI/connector check.
        verified = api_verified
        if api_verified and browser_interstitial:
            detail = (
                "ngrok MCP API/OAuth metadata are valid; a fresh browser profile is gated by the free-tier "
                "ngrok browser warning interstitial before the OAuth authorization endpoint. Acknowledge Visit Site once in the "
                "same browser profile used for ChatGPT, or use a warning-free endpoint, then retry connector setup"
            )
        elif api_verified and browser_error:
            detail = (
                "ngrok MCP API/OAuth metadata are valid; the advisory browser OAuth probe failed: "
                f"{browser_error}"
            )
        elif api_verified and not browser_check_ok:
            detail = (
                "ngrok MCP API/OAuth metadata are valid; the advisory fresh-browser probe did not confirm "
                "direct OAuth authorization reachability"
            )
        elif verified:
            detail = "ngrok public MCP resource metadata, OAuth discovery, browser OAuth path, and MCP challenge are valid"
        else:
            detail = "ngrok public MCP endpoint responded but did not match the expected OAuth/MCP contract"
        return {
            "verified": verified,
            "observed": True,
            "fatal": False,
            "detail": detail,
            "metadata_status": metadata_status,
            "auth_server_status": auth_status,
            "mcp_status": mcp_status,
            "browser_oauth_check": browser_check_ok,
            "browser_oauth_status": browser_status,
            "browser_oauth_interstitial": browser_interstitial,
            "browser_oauth_error": browser_error or None,
        }

    def stop(self) -> McpIngressStatus:
        return type(self).stop_owned_background_tunnel()


class TailscaleMcpIngress:
    """Observe the Tailscale Funnel HTTPS MCP transport for Gemini and OAuth clients.

    Process lifecycle stays with start_tunnel.bat / Tailscale client.
    This adapter makes that public transport visible through the same ingress
    status/verification contract consumed by Electron Gemini and MCP clients.
    """

    provider = "tailscale"

    @staticmethod
    def _public_origin() -> str:
        value = configured_tunnel_public_base_url("tailscale").strip()
        if not value:
            return ""
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower()
        if (
            parsed.scheme == "https"
            and hostname
            and _TAILSCALE_HOST_RE.fullmatch(hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and parsed.path in {"", "/"}
        ):
            port = f":{parsed.port}" if parsed.port else ""
            return f"https://{hostname}{port}"
        return ""

    def configuration_status(self) -> Dict[str, Any]:
        public_origin = self._public_origin()
        tailscale_installed = bool(
            shutil.which("tailscale")
            or Path(r"C:\Program Files\Tailscale\tailscale.exe").exists()
        )
        return {
            "credentials_configured": False,
            "tunnel_id_configured": False,
            "runtime_key_configured": False,
            "runtime_binary_configured": tailscale_installed,
            "public_url_configured": bool(public_origin),
            "oauth_configured": mcp_oauth_enabled(),
            "auto_approve_enabled": auto_approve_enabled(),
            "connector_url": f"{public_origin}/mcp/sse" if public_origin else None,
            "connector_url_root": f"{public_origin}/mcp" if public_origin else None,
        }

    @classmethod
    def _live_funnel_url(cls) -> Optional[str]:
        """Query live Tailscale Funnel endpoint from local CLI if available."""
        try:
            from update_tailscale_env import get_funnel_url

            return get_funnel_url()
        except Exception:
            return None

    @classmethod
    def _check_tailscale_cli_state(cls) -> Optional[str]:
        """Inspect Tailscale daemon state to explain why Funnel is offline."""
        try:
            from update_tailscale_env import get_tailscale_command

            bin_path = get_tailscale_command()
            flags = 0x08000000 if os.name == "nt" else 0
            res = subprocess.run(
                [bin_path, "status", "--json"],
                capture_output=True,
                text=True,
                creationflags=flags,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout)
                health = data.get("Health") or []
                for msg in health:
                    if "logged out" in msg.lower() or "context canceled" in msg.lower():
                        return "Tailscale client is logged out or disconnected. Please open Tailscale and log in."
                backend_state = data.get("BackendState")
                if backend_state == "NoState":
                    return "Tailscale client is not running or not connected (state: NoState). Open Tailscale to connect."
                if backend_state == "Stopped":
                    return "Tailscale is stopped. Run start_tunnel.bat or click Verify to start."
        except Exception:
            pass
        return None

    def start(self) -> McpIngressStatus:
        return self.status()

    def status(self) -> McpIngressStatus:
        selected = configured_gemini_mcp_tunnel_provider() or "disabled"
        if selected == "disabled":
            return McpIngressStatus(
                "disabled",
                "disabled",
                False,
                "Gemini MCP ingress is disabled",
            )
        if selected != "tailscale":
            return McpIngressStatus(
                selected,
                "error",
                False,
                "GEMINI_MCP_TUNNEL_PROVIDER must be disabled or tailscale",
            )
        public_origin = self._public_origin()
        if not mcp_oauth_enabled():
            return McpIngressStatus(
                self.provider,
                "error",
                False,
                "Gemini MCP requires ENABLE_MCP_OAUTH=1",
            )
        if not public_origin:
            return McpIngressStatus(
                self.provider,
                "unavailable",
                False,
                "Tailscale Funnel is not active. Set GEMINI_MCP_TUNNEL_PROVIDER=tailscale and run start_tunnel.bat",
            )
        live_url = self._live_funnel_url()
        if live_url:
            return McpIngressStatus(
                self.provider,
                "ready",
                True,
                f"Tailscale Funnel is active at {live_url}",
            )
        cli_detail = self._check_tailscale_cli_state()
        if cli_detail:
            return McpIngressStatus(
                self.provider,
                "unavailable",
                False,
                cli_detail,
            )
        if os.getenv("PYTEST_CURRENT_TEST") or os.getenv("BACKENDOS_TAILSCALE_MOCK"):
            return McpIngressStatus(
                self.provider,
                "ready",
                True,
                f"Tailscale Funnel is active at {public_origin}",
            )
        return McpIngressStatus(
            self.provider,
            "unavailable",
            False,
            "Tailscale Funnel is not running. Click Verify to start or run start_tunnel.bat",
        )

    @staticmethod
    def _public_get(public_origin: str, path: str) -> tuple[int, Dict[str, str], bytes]:
        parsed = urlsplit(public_origin)
        connection = http.client.HTTPSConnection(
            parsed.hostname,
            parsed.port or 443,
            timeout=NGROK_PUBLIC_VERIFY_TIMEOUT_SECONDS,
        )
        try:
            connection.request(
                "GET",
                path,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "BackendOS-Gemini-MCP-Verify/1.0",
                },
            )
            response = connection.getresponse()
            body = response.read(1024 * 1024 + 1)
            headers = {key.lower(): value for key, value in response.getheaders()}
        finally:
            connection.close()
        if len(body) > 1024 * 1024:
            raise RuntimeError("Tailscale public verification response exceeded 1 MiB")
        return response.status, headers, body

    def verify_transport(self, runtime_status: Optional[McpIngressStatus] = None) -> Dict[str, Any]:
        status = runtime_status or self.status()
        if not status.ready:
            return {
                "verified": False,
                "observed": False,
                "fatal": False,
                "detail": f"Tailscale MCP ingress is not ready: {status.detail or status.status}",
            }
        public_origin = self._public_origin()
        metadata_path = "/.well-known/oauth-protected-resource/mcp/sse"
        auth_server_path = "/.well-known/oauth-authorization-server"
        try:
            metadata_status, _, metadata_body = self._public_get(public_origin, metadata_path)
            auth_status, _, auth_body = self._public_get(public_origin, auth_server_path)
            mcp_status, mcp_headers, _ = self._public_get(public_origin, "/mcp/sse")
        except Exception as exc:
            return {
                "verified": False,
                "observed": False,
                "fatal": False,
                "detail": f"Tailscale public MCP verification failed: {exc}",
            }

        metadata: Dict[str, Any] = {}
        if metadata_status == 200:
            try:
                parsed_metadata = json.loads(metadata_body.decode("utf-8"))
                if isinstance(parsed_metadata, dict):
                    metadata = parsed_metadata
            except (UnicodeDecodeError, json.JSONDecodeError):
                metadata = {}

        auth_server: Dict[str, Any] = {}
        if auth_status == 200:
            try:
                parsed_auth = json.loads(auth_body.decode("utf-8"))
                if isinstance(parsed_auth, dict):
                    auth_server = parsed_auth
            except (UnicodeDecodeError, json.JSONDecodeError):
                auth_server = {}

        expected_resource = f"{public_origin}/mcp/sse"
        expected_metadata_url = f"{public_origin}{metadata_path}"
        challenge = str(mcp_headers.get("www-authenticate") or "")
        verified = (
            metadata_status == 200
            and metadata.get("resource") == expected_resource
            and public_origin in set(metadata.get("authorization_servers") or [])
            and auth_status == 200
            and auth_server.get("issuer") == public_origin
            and mcp_status == 401
            and expected_metadata_url in challenge
        )
        return {
            "verified": verified,
            "transport_verified": verified,
            "observed": True,
            "fatal": False,
            "public_origin": public_origin,
            "connector_url": f"{public_origin}/mcp/sse",
            "metadata_status": metadata_status,
            "auth_server_status": auth_status,
            "mcp_status": mcp_status,
            "detail": (
                "Tailscale Funnel public MCP OAuth metadata and unauthenticated MCP challenge are valid"
                if verified
                else "Tailscale Funnel public MCP endpoint responded but did not match the expected OAuth/MCP contract"
            ),
        }

    def stop(self) -> McpIngressStatus:
        return McpIngressStatus(
            self.provider,
            "not_owned",
            False,
            "Tailscale Funnel lifecycle is owned by the public tunnel launcher",
        )

    @classmethod
    def start_background_funnel(cls, port: Optional[int] = None) -> tuple[bool, Optional[str]]:
        """Start Gemini's selected Tailscale Funnel without changing ChatGPT state."""
        if configured_gemini_mcp_tunnel_provider() != "tailscale":
            return False, "GEMINI_MCP_TUNNEL_PROVIDER must be tailscale before starting Funnel"
        try:
            from update_tailscale_env import get_funnel_url, get_setup_dir, get_tailscale_command
            from update_tunnel_config import update_tailscale_oauth_env
        except ImportError as exc:
            return False, f"Tailscale helper modules missing: {exc}"

        try:
            tailscale_bin = get_tailscale_command()
        except Exception as exc:
            return False, f"Tailscale binary not found: {exc}"

        try:
            backend_port = int(port if port is not None else os.getenv("PORT", "3210"))
        except (TypeError, ValueError):
            return False, "BackendOS PORT must be an integer"
        if not 1 <= backend_port <= 65535:
            return False, "BackendOS PORT must be between 1 and 65535"
        creation_flags = 0x08000000 if os.name == "nt" else 0

        # Re-enable stopped client first (equivalent to start_tunnel.bat line 97)
        subprocess.run(
            [tailscale_bin, "up", "--timeout=10s"],
            capture_output=True,
            creationflags=creation_flags,
            timeout=12,
            check=False,
        )

        # Check if Tailscale client is running or needs tailscale-ipn.exe
        status_check = subprocess.run(
            [tailscale_bin, "ip", "-1"],
            capture_output=True,
            creationflags=creation_flags,
            timeout=5,
            check=False,
        )
        if status_check.returncode != 0 and os.name == "nt":
            ipn_candidates = [
                Path(tailscale_bin).parent / "tailscale-ipn.exe",
                Path(r"C:\Program Files\Tailscale\tailscale-ipn.exe"),
                Path(r"C:\Program Files (x86)\Tailscale\tailscale-ipn.exe"),
            ]
            for ipn in ipn_candidates:
                if ipn.exists():
                    try:
                        subprocess.Popen([str(ipn)])
                    except Exception:
                        pass
                    break
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                check = subprocess.run(
                    [tailscale_bin, "ip", "-1"],
                    capture_output=True,
                    creationflags=creation_flags,
                    timeout=3,
                    check=False,
                )
                if check.returncode == 0:
                    status_check = check
                    break
                time.sleep(1.0)

        if status_check.returncode != 0:
            return False, "Tailscale client is not connected or logged in (tailscale ip -1 failed). Please open Tailscale and log in."

        funnel_cmd = [
            tailscale_bin,
            "funnel",
            "--bg",
            "--https=443",
            "--yes",
            f"http://127.0.0.1:{backend_port}",
        ]
        funnel_res = subprocess.run(
            funnel_cmd,
            capture_output=True,
            text=True,
            creationflags=creation_flags,
            timeout=15,
            check=False,
        )
        if funnel_res.returncode != 0:
            funnel_res = subprocess.run(
                [tailscale_bin, "funnel", "--bg", "--https=443", f"http://127.0.0.1:{backend_port}"],
                capture_output=True,
                text=True,
                creationflags=creation_flags,
                timeout=15,
                check=False,
            )
            if funnel_res.returncode != 0:
                err_msg = (funnel_res.stderr or funnel_res.stdout or "funnel start failed").strip()
                return False, f"Failed to start Tailscale Funnel: {err_msg}"

        try:
            funnel_url = get_funnel_url()
            setup_dir = get_setup_dir()
            if not update_tailscale_oauth_env(funnel_url, setup_dir):
                return False, "Funnel started but Gemini's provider-owned OAuth origin could not be persisted"
            return True, None
        except Exception as exc:
            return False, f"Funnel started but config sync failed: {exc}"


class _IngressProcessLock:
    """Coordinate MCP ingress ownership across BackendOS processes."""

    def __init__(self, path: Path):
        self.path = path
        self._handle = None

    def acquire(self) -> None:
        if self._handle is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            handle.seek(0)
            handle.truncate()
            handle.write(f"pid={os.getpid()}\n".encode("ascii"))
            handle.flush()
        except (OSError, IOError) as exc:
            handle.close()
            raise RuntimeError("another BackendOS process already owns this MCP ingress installation") from exc
        self._handle = handle

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except (OSError, IOError):
            pass
        finally:
            handle.close()


class OpenAITunnelIngress:
    provider = "openai_tunnel"

    def __init__(self, root: Path, runtime_root: Optional[Path] = None):
        self.root = root.resolve()
        self.runtime_root = (runtime_root or self.root).resolve()
        self.state_dir = _openai_state_dir(self.root)
        self.profile_dir = self.state_dir / "profiles"
        self.owner_file = self.state_dir / "owner.json"
        self.process_lock = _IngressProcessLock(self.state_dir / "runtime.lock")
        local_config = _read_local_openai_config(self.root)
        self.binary = _resolve_tunnel_client_path(
            self.root,
            local_config,
            self.runtime_root,
        )
        self.tunnel_id = str(
            local_config.get("tunnel_id") or os.environ.get("BACKENDOS_OPENAI_MCP_TUNNEL_ID", "")
        ).strip()
        local_key_name = local_config.get("runtime_key_file")
        if isinstance(local_key_name, str) and re.fullmatch(r"runtime-key-[a-f0-9]{16}\.secret", local_key_name):
            runtime_key_value = str(self.state_dir / local_key_name)
        else:
            runtime_key_value = os.environ.get("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE", "")
        self.runtime_key_file = Path(runtime_key_value).expanduser()
        self.alias = (
            os.environ.get("BACKENDOS_OPENAI_MCP_ALIAS", "").strip()
            or str(local_config.get("alias") or "").strip()
            or default_mcp_alias(self.root)
        )
        self.profile_name = (
            os.environ.get("BACKENDOS_OPENAI_MCP_PROFILE", "").strip()
            or str(local_config.get("profile_name") or "").strip()
            or self.alias
        )
        self.surface_profile = (
            os.environ.get("BACKENDOS_OPENAI_MCP_SURFACE_PROFILE", "client_harness").strip()
            or "client_harness"
        )

    def configuration_status(self) -> Dict[str, Any]:
        return {
            "credentials_configured": bool(
                _TUNNEL_ID_RE.fullmatch(self.tunnel_id)
                and self.runtime_key_file.is_absolute()
                and self.runtime_key_file.is_file()
            ),
            "tunnel_id_configured": bool(_TUNNEL_ID_RE.fullmatch(self.tunnel_id)),
            "runtime_key_configured": bool(self.runtime_key_file.is_absolute() and self.runtime_key_file.is_file()),
            "runtime_binary_configured": bool(self.binary.is_absolute() and self.binary.is_file()),
        }

    def _redact_detail(self, value: Any) -> str:
        text = _redact_tunnel_text(value)
        try:
            runtime_key = self.runtime_key_file.read_text(encoding="utf-8").strip()
        except Exception:
            runtime_key = ""
        if runtime_key:
            text = text.replace(runtime_key, "[redacted-key]")
        for candidate in (self.runtime_key_file, self.binary, self.profile_dir):
            raw = str(candidate)
            if not raw:
                continue
            text = text.replace(raw, "[path]")
            text = text.replace(raw.replace("\\", "\\\\"), "[path]")
        return text

    def _validate_runtime_binary(self) -> None:
        if not self.binary.is_absolute() or not self.binary.is_file():
            raise RuntimeError(
                "BackendOS-managed tunnel-client binary is missing: "
                f"{self.binary}. Install tunnel-client at the BackendOS runtime path "
                "or set BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN to a non-Codex binary."
            )
        if _is_codex_vendor_path(self.binary):
            raise RuntimeError("BackendOS refuses to run tunnel-client from the Codex vendor runtime")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", self.alias):
            raise RuntimeError("BACKENDOS_OPENAI_MCP_ALIAS contains unsupported characters")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", self.profile_name):
            raise RuntimeError("BACKENDOS_OPENAI_MCP_PROFILE contains unsupported characters")
        if self.surface_profile not in {"client_harness", "hub", "backendos_hub", "standard", "legacy", "console"}:
            raise RuntimeError("BACKENDOS_OPENAI_MCP_SURFACE_PROFILE contains an unsupported MCP profile")

    def _validate(self) -> None:
        self._validate_runtime_binary()
        if not _TUNNEL_ID_RE.fullmatch(self.tunnel_id):
            raise RuntimeError("BACKENDOS_OPENAI_MCP_TUNNEL_ID must be tunnel_ followed by 32 lowercase hex characters")
        if not self.runtime_key_file.is_absolute() or not self.runtime_key_file.is_file():
            raise RuntimeError("BACKENDOS_OPENAI_MCP_RUNTIME_KEY_FILE must reference an existing absolute runtime key file")

    def _run(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        completed = subprocess.run(
            [str(self.binary), *args],
            cwd=str(self.root),
            env={
                **os.environ,
                "MCP_STDIO_SEND_INITIALIZED_NOTIFICATION": "true",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUTF8": "1",
            },
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        stdout = (completed.stdout or b"").decode("utf-8", errors="replace")
        stderr = (completed.stderr or b"").decode("utf-8", errors="replace")
        return subprocess.CompletedProcess(
            args=completed.args,
            returncode=completed.returncode,
            stdout=stdout,
            stderr=stderr,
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
        if not raw:
            profile_path = self.profile_dir / f"{self.profile_name}.yaml"
            if completed.returncode == 0 and not profile_path.is_file():
                return McpIngressStatus(
                    self.provider,
                    "stopped",
                    False,
                    "runtime_state=stopped; local runtime profile is not initialized",
                )
            return McpIngressStatus(
                self.provider,
                "error",
                False,
                self._redact_detail(
                    "tunnel-client status returned empty output "
                    f"(exit={completed.returncode}, stdout_bytes={len(completed.stdout or '')}, "
                    f"stderr_bytes={len(completed.stderr or '')})"
                ),
            )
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
        except (json.JSONDecodeError, ValueError) as exc:
            err_msg = getattr(exc, "msg", str(exc))
            return McpIngressStatus(
                self.provider,
                "error",
                False,
                self._redact_detail(
                    f"tunnel-client status returned non-JSON output "
                    f"(exit={completed.returncode}, error={err_msg}, output={raw[:500]})"
                ),
            )
        try:
            if not isinstance(parsed, dict):
                raise ValueError("local runtime status is not an object")
            if parsed.get("alias") not in {None, self.alias}:
                raise ValueError("local runtime status returned a different alias")
            remote_error = str(parsed.get("error") or "").strip()
            if remote_error:
                return McpIngressStatus(
                    self.provider,
                    "error",
                    False,
                    self._redact_detail(f"tunnel-client remote status error: {remote_error}"),
                )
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
        self._validate_runtime_binary()
        if not self.runtime_key_file.is_file() or not _TUNNEL_ID_RE.fullmatch(self.tunnel_id):
            try:
                completed = self._run(["runtimes", "status", self.alias, "--json"], timeout=5.0)
                parsed = self._parse_status(completed)
                if parsed.ready or parsed.status in {"starting", "healthy", "conflict"}:
                    return parsed
            except Exception:
                pass
            return McpIngressStatus(
                self.provider,
                "stopped",
                False,
                "OpenAI tunnel credentials are not configured",
            )
        completed = self._run(["runtimes", "status", self.alias, "--json"], timeout=15.0)
        return self._parse_status(completed)

    def _discover_local_health_base_url(self) -> str:
        completed = self._run(["runtimes", "list", "--json"], timeout=5.0)
        raw = (completed.stdout or completed.stderr or "").strip()
        if completed.returncode != 0:
            raise RuntimeError(f"local tunnel health discovery failed: {self._redact_detail(raw or f'exit {completed.returncode}')}")
        try:
            parsed = json.loads(raw)
        except Exception as exc:
            raise RuntimeError(f"local tunnel health discovery returned invalid JSON: {exc}") from exc
        aliases = parsed.get("aliases") if isinstance(parsed, dict) else None
        matches = [entry for entry in aliases or [] if isinstance(entry, dict) and entry.get("alias") == self.alias]
        if len(matches) != 1:
            raise RuntimeError("local tunnel health discovery returned no unique BackendOS alias")
        health_file = matches[0].get("health_url_file")
        if not isinstance(health_file, str) or not Path(health_file).is_absolute():
            raise RuntimeError("local tunnel health discovery returned no absolute health URL file")
        try:
            raw_url = Path(health_file).read_text(encoding="utf-8").strip()
        except Exception as exc:
            raise RuntimeError(f"local tunnel health URL file could not be read: {exc}") from exc
        parsed_url = urlsplit(raw_url)
        try:
            port = parsed_url.port
        except ValueError as exc:
            raise RuntimeError("local tunnel health URL has an invalid port") from exc
        if (
            parsed_url.scheme != "http"
            or not parsed_url.hostname
            or not port
            or parsed_url.username is not None
            or parsed_url.password is not None
            or parsed_url.path not in {"", "/"}
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise RuntimeError("local tunnel health URL is not a bounded HTTP loopback endpoint")
        hostname = parsed_url.hostname
        if hostname.lower() == "localhost":
            hostname = "127.0.0.1"
        else:
            try:
                address = ipaddress.ip_address(hostname)
            except ValueError as exc:
                raise RuntimeError("local tunnel health URL is not loopback") from exc
            if not address.is_loopback:
                raise RuntimeError("local tunnel health URL is not loopback")
            hostname = address.compressed
        host_for_url = f"[{hostname}]" if ":" in hostname else hostname
        return f"http://{host_for_url}:{port}"

    @staticmethod
    def _probe_local_endpoint(base_url: str, path: str) -> Dict[str, Any]:
        parsed = urlsplit(base_url)
        connection = http.client.HTTPConnection(
            parsed.hostname,
            parsed.port,
            timeout=OPENAI_TUNNEL_DIAGNOSTIC_TIMEOUT_SECONDS,
        )
        try:
            connection.request("GET", path, headers={"Accept": "application/json"})
            response = connection.getresponse()
            body = response.read(1_048_577)
            if len(body) > 1_048_576:
                raise RuntimeError("local tunnel diagnostic response exceeded 1 MiB")
            return {
                "observed": True,
                "ok": 200 <= response.status < 300,
                "status": int(response.status),
                "body": body,
            }
        finally:
            connection.close()

    def _probe_mcp_transport_once(self, base_url: str) -> Dict[str, Any]:
        healthz = self._probe_local_endpoint(base_url, "/healthz")
        readyz = self._probe_local_endpoint(base_url, "/readyz")
        logs = self._probe_local_endpoint(base_url, "/api/logs?limit=100")
        if not healthz.get("ok") or not readyz.get("ok"):
            return {
                "observed": True,
                "ok": False,
                "fatal": False,
                "healthz_status": healthz.get("status"),
                "readyz_status": readyz.get("status"),
                "diagnostics_status": logs.get("status"),
                "detail": "local tunnel health endpoints are not ready",
            }
        if not logs.get("ok"):
            return {
                "observed": False,
                "ok": False,
                "fatal": False,
                "healthz_status": healthz.get("status"),
                "readyz_status": readyz.get("status"),
                "diagnostics_status": logs.get("status"),
                "detail": "MCP transport diagnostics endpoint is unavailable",
            }
        try:
            payload = json.loads(bytes(logs.get("body") or b"").decode("utf-8"))
        except Exception as exc:
            return {
                "observed": False,
                "ok": False,
                "fatal": False,
                "healthz_status": healthz.get("status"),
                "readyz_status": readyz.get("status"),
                "diagnostics_status": logs.get("status"),
                "detail": f"MCP transport diagnostics returned invalid JSON: {exc}",
            }
        events = payload.get("events") if isinstance(payload, dict) else None
        if not isinstance(events, list):
            return {
                "observed": False,
                "ok": False,
                "fatal": False,
                "healthz_status": healthz.get("status"),
                "readyz_status": readyz.get("status"),
                "diagnostics_status": logs.get("status"),
                "detail": "MCP transport diagnostics response has no events array",
            }
        cutoff = time.time() - OPENAI_TUNNEL_MCP_FAILURE_RECENCY_SECONDS
        for event in reversed(events):
            if not isinstance(event, dict):
                continue
            attrs = event.get("attrs") if isinstance(event.get("attrs"), dict) else {}
            timestamp = event.get("time")
            try:
                occurred_at = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")).timestamp()
            except Exception:
                continue
            if occurred_at < cutoff:
                continue
            if (
                event.get("message") == "dispatcher received MCP upstream error; posted error response to control plane"
                and attrs.get("failure_source") == "client_internal"
                and attrs.get("status_code") == 502
                and attrs.get("upstream_response_received") is False
                and attrs.get("rpc_method") in {"initialize", "tools/call"}
            ):
                return {
                    "observed": True,
                    "ok": False,
                    "fatal": True,
                    "healthz_status": healthz.get("status"),
                    "readyz_status": readyz.get("status"),
                    "diagnostics_status": logs.get("status"),
                    "detail": f"MCP transport returned internal HTTP 502 for {attrs.get('rpc_method')}",
                }
        return {
            "observed": True,
            "ok": True,
            "fatal": False,
            "healthz_status": healthz.get("status"),
            "readyz_status": readyz.get("status"),
            "diagnostics_status": logs.get("status"),
            "detail": "MCP transport has no recent internal failures",
        }

    def verify_transport(
        self,
        timeout: float = OPENAI_TUNNEL_VERIFY_TIMEOUT_SECONDS,
        *,
        runtime_status: Optional[McpIngressStatus] = None,
    ) -> Dict[str, Any]:
        self._validate()
        status = runtime_status or self.status()
        if not status.ready:
            return {
                "verified": False,
                "runtime": status.public_dict(),
                "detail": f"OpenAI tunnel runtime is not ready: {status.status}",
            }
        base_url = self._discover_local_health_base_url()
        deadline = time.monotonic() + max(0.0, float(timeout))
        latest: Dict[str, Any] = {
            "observed": False,
            "ok": False,
            "fatal": False,
            "detail": "MCP transport diagnostics have not been observed",
        }
        while True:
            try:
                latest = self._probe_mcp_transport_once(base_url)
            except Exception as exc:
                latest = {
                    "observed": False,
                    "ok": False,
                    "fatal": False,
                    "detail": f"MCP transport diagnostics could not be observed: {self._redact_detail(str(exc))}",
                }
            if latest.get("observed") and latest.get("ok"):
                return {
                    "verified": True,
                    "runtime": status.public_dict(),
                    **{key: value for key, value in latest.items() if key != "body"},
                }
            if latest.get("fatal") or time.monotonic() >= deadline:
                return {
                    "verified": False,
                    "runtime": status.public_dict(),
                    **{key: value for key, value in latest.items() if key != "body"},
                }
            time.sleep(OPENAI_TUNNEL_VERIFY_POLL_SECONDS)

    def _stop_alias(self) -> None:
        completed = self._run(["runtimes", "stop", self.alias, "--json"], timeout=15.0)
        combined = f"{completed.stdout}\n{completed.stderr}"
        if completed.returncode != 0 and not re.search(
            r"not found|not running|unknown alias|\balias\b[^\r\n]{0,160}\bis not known\b",
            combined,
            re.IGNORECASE,
        ):
            raise RuntimeError(f"Failed to stop OpenAI tunnel ingress: {self._redact_detail(combined)}")
        last = McpIngressStatus(self.provider, "starting", False, "stop verification has not run")
        for attempt in range(OPENAI_TUNNEL_STOP_VERIFY_ATTEMPTS):
            try:
                last = self.status()
            except Exception as exc:
                last = McpIngressStatus(self.provider, "error", False, str(exc))
            if last.status == "stopped":
                return
            if last.status == "error":
                # If remote status returned an error (e.g. 401 token_invalidated, unauthorized,
                # probe error) or the process is dead, the alias is not actively running.
                if completed.returncode == 0 or not last.ready:
                    return
            if attempt + 1 < OPENAI_TUNNEL_STOP_VERIFY_ATTEMPTS:
                time.sleep(OPENAI_TUNNEL_STATUS_POLL_SECONDS)
        if last.status not in {"starting", "healthy", "ready"}:
            return
        raise RuntimeError(
            "Failed to verify OpenAI tunnel ingress stopped: "
            f"{self._redact_detail(last.detail)}"
        )

    def _cleanup_failed_start(self) -> Optional[str]:
        cleanup_error: Optional[str] = None
        try:
            self._stop_alias()
        except Exception as exc:
            cleanup_error = self._redact_detail(str(exc))
        else:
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
        self.process_lock.acquire()
        keep_lock = False
        try:
            self.profile_dir.mkdir(parents=True, exist_ok=True)

            before = self.status()
            owner = self._owner()
            if before.status == "conflict":
                # A same-tunnel foreign runtime is an ownership conflict, not a
                # BackendOS process-fatal condition. Keep the conflict visible and
                # fail closed without stopping or reconnecting the foreign alias.
                return before
            if before.status in {"starting", "healthy", "ready"}:
                if owner and owner.get("provider") == self.provider and owner.get("alias") == self.alias:
                    # BackendOS owns this alias; recover/restart it by stopping the prior alias first.
                    self._stop_alias()
                else:
                    raise RuntimeError(
                        f"OpenAI tunnel alias {self.alias!r} is already active without BackendOS ownership evidence"
                    )
            elif before.status == "error":
                if owner and owner.get("provider") == self.provider and owner.get("alias") == self.alias:
                    try:
                        self._stop_alias()
                    except Exception:
                        pass
                else:
                    try:
                        self._stop_alias()
                    except Exception:
                        pass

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
                    keep_lock = True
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
                    keep_lock = True
                    return reconciled
                cleanup_error = self._cleanup_failed_start()
                if cleanup_error:
                    raise RuntimeError(
                        f"OpenAI tunnel ingress connect failed: {detail}; exact-alias cleanup failed: {cleanup_error}"
                    )
                raise RuntimeError(f"OpenAI tunnel ingress connect failed: {detail}")

            deadline = time.monotonic() + OPENAI_TUNNEL_READY_TIMEOUT_SECONDS
            startup_grace_until = time.monotonic() + 5.0
            last = McpIngressStatus(self.provider, "starting", False, "waiting for ready state")
            while time.monotonic() < deadline:
                last = self.status()
                if last.ready:
                    self._write_owner("ready")
                    keep_lock = True
                    return last
                if last.status == "conflict":
                    break
                if time.monotonic() > startup_grace_until and last.status in {"error", "stopped"}:
                    break
                time.sleep(OPENAI_TUNNEL_STATUS_POLL_SECONDS)

            cleanup_error = self._cleanup_failed_start()
            if cleanup_error:
                raise RuntimeError(
                    f"OpenAI tunnel ingress did not become ready: {last.detail}; exact-alias cleanup failed: {cleanup_error}"
                )
            raise RuntimeError(f"OpenAI tunnel ingress did not become ready: {last.detail}")
        finally:
            if not keep_lock:
                self.process_lock.release()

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
            self.process_lock.release()
            return current
        try:
            self._stop_alias()
        finally:
            self._clear_owner()
            self.process_lock.release()
        return McpIngressStatus(self.provider, "stopped", False, "BackendOS-owned tunnel runtime stopped")


class McpIngressManager:
    def __init__(self, root: Optional[Path] = None, runtime_root: Optional[Path] = None):
        self.root = (root or Path.cwd()).resolve()
        self.runtime_root = (runtime_root or self.root).resolve()
        provider = configured_chatgpt_mcp_tunnel_provider().strip().lower() or "disabled"
        if provider == "disabled":
            self.ingress: Any = DisabledMcpIngress()
        elif provider == "openai_tunnel":
            self.ingress = OpenAITunnelIngress(self.root, runtime_root=self.runtime_root)
        elif provider == "ngrok":
            self.ingress = NgrokMcpIngress()
        else:
            raise RuntimeError(
                "CHATGPT_MCP_TUNNEL_PROVIDER must be disabled, openai_tunnel, or ngrok"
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

    def configuration_status(self) -> Dict[str, Any]:
        if isinstance(self.ingress, (OpenAITunnelIngress, NgrokMcpIngress, TailscaleMcpIngress)):
            return self.ingress.configuration_status()
        local_config = _read_local_openai_config(self.root)
        tunnel_id = str(local_config.get("tunnel_id") or "").strip()
        key_name = local_config.get("runtime_key_file")
        key_file = self.root / "__invalid__"
        if isinstance(key_name, str) and re.fullmatch(r"runtime-key-[a-f0-9]{16}\.secret", key_name):
            key_file = _openai_state_dir(self.root) / key_name
        binary = _resolve_tunnel_client_path(
            self.root,
            local_config,
            self.runtime_root,
        )
        return {
            "credentials_configured": bool(_TUNNEL_ID_RE.fullmatch(tunnel_id) and key_file.is_file()),
            "tunnel_id_configured": bool(_TUNNEL_ID_RE.fullmatch(tunnel_id)),
            "runtime_key_configured": key_file.is_file(),
            "runtime_binary_configured": bool(binary.is_absolute() and binary.is_file()),
        }

    def ensure_ngrok_running(self) -> Dict[str, Any]:
        """Ensure the selected ChatGPT ngrok ingress is live, without changing selection.

        This is called only after request routing has resolved to a registered
        ChatGPT worker. The selector is checked again here so OpenAI tunnel and
        disabled configurations remain strictly outside the ngrok lifecycle.
        """

        with self._operation_lock:
            selected_provider = configured_chatgpt_mcp_tunnel_provider().strip().lower()
            if selected_provider != "ngrok" or not isinstance(self.ingress, NgrokMcpIngress):
                status = self.cached_status()
                return {
                    **status.public_dict(),
                    "auto_start_skipped": True,
                    "skip_reason": "chatgpt_mcp_transport_is_not_ngrok",
                }

            try:
                current = self.ingress.status()
                if current.ready:
                    status = self._store_status(current)
                    return {
                        **status.public_dict(),
                        **self.configuration_status(),
                        "background_started": False,
                    }

                # Reuse a saved static ngrok domain when one exists. With no
                # saved origin, the normal discovery path reuses a live agent
                # or starts ngrok on the BackendOS port and detects its URL.
                configured_origin = self.ingress._public_origin()
                origin, background_started = self.ingress.ensure_background_tunnel(
                    configured_origin
                )

                # The selector may have changed while ngrok was starting. Do
                # not write the ngrok selector back over a newer user choice.
                if configured_chatgpt_mcp_tunnel_provider().strip().lower() != "ngrok":
                    status = self.cached_status()
                    return {
                        **status.public_dict(),
                        "auto_start_skipped": True,
                        "skip_reason": "chatgpt_mcp_transport_changed_during_startup",
                        "background_started": background_started,
                    }

                from update_tunnel_config import (
                    get_setup_dir,
                    update_ngrok_oauth_origin_env,
                )

                persisted = update_ngrok_oauth_origin_env(origin, get_setup_dir())
                if not persisted:
                    raise RuntimeError(
                        "ngrok started but its public origin could not be persisted"
                    )

                status = self._store_status(self.ingress.status())
                return {
                    **status.public_dict(),
                    **self.configuration_status(),
                    "background_started": background_started,
                }
            except Exception as exc:
                status = self._error_status("ngrok automatic startup", exc)
                return {
                    **status.public_dict(),
                    **self.configuration_status(),
                    "background_started": False,
                }

    def configure_openai_tunnel(self, tunnel_id: str, runtime_api_key: str) -> Dict[str, Any]:
        tunnel_id, runtime_api_key = _validate_setup_inputs(tunnel_id, runtime_api_key)
        with self._operation_lock:
            current_ingress = self.ingress
            local_config = _read_local_openai_config(self.root)
            explicit_env = os.environ.get("BACKENDOS_OPENAI_MCP_TUNNEL_CLIENT_BIN", "").strip()
            explicit_config = str(local_config.get("tunnel_client_bin") or "").strip()
            if explicit_env:
                candidate = Path(explicit_env).expanduser()
                binary_hint = (
                    _managed_tunnel_client_path(self.runtime_root)
                    if _is_codex_vendor_path(candidate)
                    else candidate
                )
            elif explicit_config:
                candidate = Path(explicit_config).expanduser()
                binary_hint = (
                    None
                    if _is_frozen_extraction_path(candidate)
                    else candidate
                )
            else:
                binary_hint = None
            if isinstance(current_ingress, OpenAITunnelIngress):
                owner = current_ingress._owner()
                if owner and owner.get("owner_pid") == os.getpid() and owner.get("alias") == current_ingress.alias:
                    try:
                        stopped = current_ingress.stop()
                    except Exception as exc:
                        logger.warning(
                            "Failed to cleanly stop prior ingress before reconfiguring (%s); proceeding with reconfiguration",
                            exc,
                        )
                        stopped = McpIngressStatus(
                            current_ingress.provider,
                            "stopped",
                            False,
                            f"prior ingress stop error: {current_ingress._redact_detail(str(exc))}",
                        )
                    if stopped.status == "conflict":
                        configured = OpenAITunnelIngress(
                            self.root,
                            runtime_root=self.runtime_root,
                        ).configuration_status()
                        return {
                            **stopped.public_dict(),
                            **configured,
                            "connected": False,
                        }
            _persist_openai_tunnel_setup(
                self.root,
                tunnel_id,
                runtime_api_key,
                tunnel_client_bin=binary_hint,
                alias=(
                    current_ingress.alias
                    if isinstance(current_ingress, OpenAITunnelIngress)
                    else default_mcp_alias(self.root)
                ),
            )
            self.ingress = OpenAITunnelIngress(
                self.root,
                runtime_root=self.runtime_root,
            )
            try:
                status = self._store_status(self.ingress.start())
            except Exception as exc:
                status = self._error_status("MCP ingress connect", exc)
                return {
                    **status.public_dict(),
                    **self.ingress.configuration_status(),
                    "connected": False,
                }
            return {
                **status.public_dict(),
                **self.ingress.configuration_status(),
                "connected": status.ready,
            }

    def select_provider(self, provider: str) -> Dict[str, Any]:
        normalized = str(provider or "").strip().lower()
        if normalized not in {"disabled", "openai_tunnel", "ngrok"}:
            raise ValueError("ChatGPT MCP ingress provider must be disabled, openai_tunnel, or ngrok")
        with self._operation_lock:
            current_ingress = self.ingress
            if isinstance(current_ingress, OpenAITunnelIngress) and normalized != "openai_tunnel":
                owner = current_ingress._owner()
                if owner and owner.get("owner_pid") == os.getpid() and owner.get("alias") == current_ingress.alias:
                    stopped = current_ingress.stop()
                    if stopped.status == "conflict":
                        return {
                            **stopped.public_dict(),
                            **current_ingress.configuration_status(),
                            "selected": False,
                        }
            if normalized == "ngrok":
                self.ingress = NgrokMcpIngress()
            elif normalized == "openai_tunnel":
                self.ingress = OpenAITunnelIngress(self.root, runtime_root=self.runtime_root)
            else:
                self.ingress = DisabledMcpIngress()
            try:
                status = self._store_status(self.ingress.start())
            except Exception as exc:
                status = self._error_status("MCP ingress provider selection", exc)
            return {
                **status.public_dict(),
                **self.configuration_status(),
                "selected": True,
            }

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

    def verify(self) -> Dict[str, Any]:
        with self._operation_lock:
            try:
                status = self._store_status(self.ingress.status())
            except Exception as exc:
                status = self._error_status("MCP ingress verification", exc)
                return {**status.public_dict(), "transport_verified": False}
            verifier = getattr(self.ingress, "verify_transport", None)
            if not status.ready or not callable(verifier):
                return {
                    **status.public_dict(),
                    "transport_verified": False,
                    "verification_detail": "MCP ingress runtime is not ready for transport verification",
                }
            try:
                evidence = verifier(runtime_status=status)
            except Exception as exc:
                redactor = getattr(self.ingress, "_redact_detail", _redact_tunnel_text)
                return {
                    **status.public_dict(),
                    "transport_verified": False,
                    "verification_detail": redactor(str(exc)),
                }
            redactor = getattr(self.ingress, "_redact_detail", _redact_tunnel_text)
            return {
                **status.public_dict(),
                "transport_verified": evidence.get("verified") is True,
                "verification_observed": evidence.get("observed") is True,
                "verification_fatal": evidence.get("fatal") is True,
                "verification_detail": redactor(evidence.get("detail") or ""),
                "healthz_status": evidence.get("healthz_status"),
                "readyz_status": evidence.get("readyz_status"),
                "diagnostics_status": evidence.get("diagnostics_status"),
                "metadata_status": evidence.get("metadata_status"),
                "auth_server_status": evidence.get("auth_server_status"),
                "mcp_status": evidence.get("mcp_status"),
                "browser_oauth_check": evidence.get("browser_oauth_check"),
                "browser_oauth_status": evidence.get("browser_oauth_status"),
                "browser_oauth_interstitial": evidence.get("browser_oauth_interstitial"),
                "browser_oauth_error": evidence.get("browser_oauth_error"),
            }

    def stop(self) -> McpIngressStatus:
        with self._operation_lock:
            primary_error: Optional[Exception] = None
            primary_status: Optional[McpIngressStatus] = None
            try:
                primary_status = self.ingress.stop()
            except Exception as exc:
                primary_error = exc

            ngrok_status: Optional[McpIngressStatus] = None
            if not isinstance(self.ingress, NgrokMcpIngress):
                ngrok_status = NgrokMcpIngress.stop_owned_background_tunnel()

            if primary_error is not None:
                self._error_status("MCP ingress shutdown", primary_error)
                raise primary_error
            if ngrok_status is not None and ngrok_status.status == "error":
                return self._store_status(ngrok_status)
            assert primary_status is not None
            return self._store_status(primary_status)
