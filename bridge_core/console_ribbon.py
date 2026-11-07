"""Shared visual system for the Backend OS terminal runtime."""

from __future__ import annotations

import copy
import logging
import os
import re
import sys
import threading
from datetime import datetime
from http import HTTPStatus
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_SUCCESS_STATUS = re.compile(r"^2\d\d$")
_SENSITIVE_QUERY_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "authorization",
    "key",
    "secret",
    "token",
}

# See2 / Backend OS palette: indigo frame, cyan identity, green health,
# amber warning, and red failure. Keep the palette small so the terminal reads
# as one product instead of a collection of unrelated ANSI styles.
_INDIGO = "\033[38;5;141m"
_CYAN = "\033[38;5;51m"
_MINT = "\033[38;5;82m"
_GOLD = "\033[38;5;221m"
_RED = "\033[38;5;203m"
_MUTED = "\033[38;5;244m"
_WHITE = "\033[38;5;255m"
_RESET = "\033[0m"

_RIBBON_TEXT = "  ╞═══◇  SEE2  ·  ACCESS STREAM  ◇═══╡"
_ASCII_RIBBON_TEXT = "  <===* SEE2 | ACCESS STREAM *===>"
_METHOD_COLORS = {
    "GET": _CYAN,
    "POST": _INDIGO,
    "PUT": _GOLD,
    "PATCH": _GOLD,
    "DELETE": _RED,
}
_DEFAULT_COMPACT_PATHS = (
    "/health",
    "/v1/swarm/ping",
    "/v1/swarm/pending_tasks",
    "/v1/bridge_settings",
)
_LOGGER_ALIASES = {
    "app": "CORE",
    "backendos.swarm": "SWARM",
    "mcp_sse_router": "MCP",
    "openai_bridge": "BRIDGE",
    "uvicorn.error": "SERVER",
    "uvicorn": "SERVER",
}


def _use_color() -> bool:
    return bool(
        hasattr(sys.stdout, "isatty")
        and sys.stdout.isatty()
        and os.environ.get("NO_COLOR") is None
    )


def _supports_unicode() -> bool:
    encoding = (getattr(sys.stdout, "encoding", None) or "").lower()
    return _use_color() or encoding in {
        "utf-8",
        "utf8",
        "utf-16",
        "utf-16-le",
        "utf-16-be",
        "cp65001",
    }


def _paint(text: str, color: str, enabled: bool | None = None) -> str:
    use_color = _use_color() if enabled is None else enabled
    return f"{color}{text}{_RESET}" if use_color else text


def _status_label(status_code: Any) -> str:
    try:
        code = int(status_code)
        return f"{code} {HTTPStatus(code).phrase}"
    except (TypeError, ValueError):
        return str(status_code)


def _status_color(status_code: Any) -> str:
    try:
        family = int(status_code) // 100
    except (TypeError, ValueError):
        return _MUTED
    return {
        2: _MINT,
        3: _GOLD,
        4: _RED,
        5: _RED,
    }.get(family, _MUTED)


def _truncate(value: str, width: int) -> str:
    if len(value) <= width:
        return value
    return value[: max(1, width - 3)] + "..."


def _access_parts(record: logging.LogRecord) -> tuple[str, str, str] | None:
    args = record.args
    if not isinstance(args, tuple) or len(args) < 5:
        return None
    _client, method, raw_path, _http_version, status_code = args[:5]
    return str(method).upper(), str(raw_path), str(status_code)


def _access_path(raw_path: str) -> str:
    try:
        return urlsplit(raw_path).path or "/"
    except ValueError:
        return raw_path.split("?", 1)[0] or "/"


def _repeat_label(count: int) -> str:
    marker = "×" if _supports_unicode() else "x"
    return f"{marker}{count}"


def _redact_path(raw_path: Any) -> str:
    """Mask credential-like query values before they reach the console."""
    path = str(raw_path)
    try:
        parsed = urlsplit(path)
        if not parsed.query:
            return path
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        safe_pairs = [
            (key, "***" if key.lower() in _SENSITIVE_QUERY_KEYS else value)
            for key, value in pairs
        ]
        return urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, urlencode(safe_pairs), parsed.fragment)
        )
    except ValueError:
        # A malformed request target should still be displayed safely.
        return re.sub(
            r"(?i)(token|api[_-]?key|authorization|secret)=[^&\s]+",
            r"\1=***",
            path,
        )


def live_log_ribbon(use_color: bool | None = None) -> str:
    """Return the compact See2 separator used around access-log groups."""
    enabled = _use_color() if use_color is None else bool(use_color and os.environ.get("NO_COLOR") is None)
    if enabled:
        return f"{_INDIGO}{_RIBBON_TEXT}{_RESET}"
    return _RIBBON_TEXT if _supports_unicode() else _ASCII_RIBBON_TEXT


def print_live_log_ribbon() -> None:
    """Print one separator before the server starts emitting access logs."""
    print(live_log_ribbon())
    print()


def print_section_banner(title: str) -> None:
    """Print a compact, high-contrast lifecycle section."""
    title = " ".join(str(title).split())
    inner_width = max(48, min(76, len(title) + 14))
    glyph = "◇" if _supports_unicode() else "*"
    content = f" {glyph}  {title} "
    content = content.center(inner_width)

    if _supports_unicode():
        top = f"╭{'─' * inner_width}╮"
        body = f"│{content}│"
        bottom = f"╰{'─' * inner_width}╯"
    else:
        top = f"+{'-' * inner_width}+"
        body = f"|{content}|"
        bottom = f"+{'-' * inner_width}+"

    if _use_color():
        print(f"  {_INDIGO}{top}{_RESET}")
        print(f"  {_INDIGO}│{_RESET}{_CYAN}{content}{_RESET}{_INDIGO}│{_RESET}")
        print(f"  {_INDIGO}{bottom}{_RESET}")
    else:
        print(f"  {top}")
        print(f"  {body}")
        print(f"  {bottom}")
    print()


def print_runtime_info(label: str, value: Any) -> None:
    """Print an aligned endpoint/status line for startup output."""
    label = " ".join(str(label).upper().split())
    marker = "◆" if _supports_unicode() else ">"
    if _use_color():
        print(f"  {_CYAN}{marker}{_RESET} {_INDIGO}{label:<10}{_RESET} {_WHITE}{value}{_RESET}")
    else:
        print(f"  {marker} {label:<10} {value}")


class RuntimeLogFormatter(logging.Formatter):
    """Compact formatter for core/runtime logs without repeated ``INFO:``."""

    _LEVELS = {
        "DEBUG": ("·", _MUTED),
        "INFO": ("◆", _CYAN),
        "WARNING": ("▲", _GOLD),
        "ERROR": ("✖", _RED),
        "CRITICAL": ("✖", _RED),
    }

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        style: str = "%",
        use_colors: bool | None = None,
        **_: Any,
    ) -> None:
        # Uvicorn's default format contains ``%(levelprefix)s``. This
        # formatter builds its own prefix, so retain only the message/exception
        # formatting and deliberately do not evaluate that Uvicorn template.
        super().__init__()
        self._message_formatter = logging.Formatter()
        self.use_colors = _use_color() if use_colors is None else bool(use_colors)

    def format(self, record: logging.LogRecord) -> str:
        message = self._message_formatter.format(record)
        message = message.replace("\n", "\n    ")
        timestamp = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
        marker, level_color = self._LEVELS.get(record.levelname, ("·", _MUTED))
        logger_name = _LOGGER_ALIASES.get(record.name, record.name.upper())
        logger_name = _truncate(logger_name, 10)
        if self.use_colors:
            return (
                f"{_MUTED}{timestamp}{_RESET} "
                f"{level_color}{marker}{_RESET} "
                f"{_CYAN}{logger_name:<10}{_RESET} {message}"
            )
        return f"{timestamp} {marker} {logger_name:<10} {message}"


class AccessRibbonFilter(logging.Filter):
    """Mark every N successful access records for a console ribbon."""

    def __init__(self, every: int | str = 12) -> None:
        super().__init__()
        try:
            parsed_every = int(every)
        except (TypeError, ValueError):
            parsed_every = 12
        self.every = max(0, parsed_every)
        self._success_count = 0
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        parts = _access_parts(record)
        status_code = getattr(record, "status_code", None)
        if status_code is None and parts is not None:
            status_code = parts[2]

        if self.every == 0 or not _SUCCESS_STATUS.fullmatch(str(status_code)):
            return True

        with self._lock:
            self._success_count += 1
            should_insert = self._success_count % self.every == 0
        if should_insert:
            record._see2_ribbon = True
        return True


class AccessCompactFilter(logging.Filter):
    """Collapse noisy successful heartbeat requests into periodic summaries."""

    def __init__(
        self,
        every: int | str = 8,
        paths: str | tuple[str, ...] = _DEFAULT_COMPACT_PATHS,
    ) -> None:
        super().__init__()
        try:
            parsed_every = int(every)
        except (TypeError, ValueError):
            parsed_every = 8
        self.every = max(0, parsed_every)
        if isinstance(paths, str):
            paths = tuple(item.strip() for item in paths.split(",") if item.strip())
        self.paths = frozenset(paths)
        self._counts: dict[tuple[str, str, str], int] = {}
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        parts = _access_parts(record)
        if self.every <= 1 or parts is None:
            return True

        method, raw_path, status_code = parts
        path = _access_path(raw_path)
        if method != "GET" or not _SUCCESS_STATUS.fullmatch(status_code) or path not in self.paths:
            return True

        key = (method, path, status_code)
        with self._lock:
            count = self._counts.get(key, 0) + 1
            if count == 1:
                self._counts[key] = count
                return True
            if count < self.every:
                self._counts[key] = count
                return False
            self._counts[key] = 0

        record._see2_compact_count = count
        return True


class AccessRibbonFormatter(logging.Formatter):
    """Render Uvicorn access records as a clean, credential-safe event line."""

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        style: str = "%",
        use_colors: bool | None = None,
        **_: Any,
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt, style=style)
        self.use_colors = _use_color() if use_colors is None else bool(use_colors)

    def format(self, record: logging.LogRecord) -> str:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5:
            client, method, raw_path, _http_version, status_code = args[:5]
            timestamp = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
            method = str(method).upper()
            path = _truncate(_redact_path(raw_path), 72)
            status = _status_label(status_code)
            compact_count = getattr(record, "_see2_compact_count", 0)
            if compact_count > 1:
                status = f"{status} {_repeat_label(compact_count)}"
            client = _truncate(str(client), 21)
            if self.use_colors:
                method_text = _paint(f"{method:<7}", _METHOD_COLORS.get(method, _CYAN), True)
                path_text = _paint(f"{path:<72}", _WHITE, True)
                status_text = _paint(f"{status:<15}", _status_color(status_code), True)
                client_text = _paint(f"· {client}", _MUTED, True)
                rendered = (
                    f"{_paint(timestamp, _MUTED, True)}  "
                    f"{_paint('→', _INDIGO, True)} {method_text} "
                    f"{path_text} {status_text} {client_text}"
                )
            else:
                rendered = f"{timestamp}  {method:<7} {path:<72} {status:<15} · {client}"
        else:
            rendered = logging.Formatter().format(record)

        if getattr(record, "_see2_ribbon", False):
            return f"{live_log_ribbon(self.use_colors)}\n{rendered}"
        return rendered


def build_uvicorn_log_config() -> dict[str, Any]:
    """Build Uvicorn's config with the shared runtime/access formatters."""
    import uvicorn

    config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    every = os.environ.get("ACCESS_RIBBON_EVERY", "12")
    compact_every = os.environ.get("ACCESS_COMPACT_EVERY", "8")
    compact_paths = os.environ.get(
        "ACCESS_COMPACT_PATHS", ",".join(_DEFAULT_COMPACT_PATHS)
    )
    config["formatters"]["default"]["()"] = "bridge_core.console_ribbon.RuntimeLogFormatter"
    config["formatters"]["access"]["()"] = "bridge_core.console_ribbon.AccessRibbonFormatter"
    config.setdefault("filters", {})["see2_access_ribbon"] = {
        "()": "bridge_core.console_ribbon.AccessRibbonFilter",
        "every": every,
    }
    config["filters"]["see2_access_compact"] = {
        "()": "bridge_core.console_ribbon.AccessCompactFilter",
        "every": compact_every,
        "paths": compact_paths,
    }
    config["handlers"]["access"]["filters"] = [
        "see2_access_compact",
        "see2_access_ribbon",
    ]
    return config
