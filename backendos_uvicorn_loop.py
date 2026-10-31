"""Uvicorn loop factory for the BackendOS local control plane.

Uvicorn 0.36+ does not use the process event-loop policy when ``loop=auto``;
on Windows it explicitly chooses ``ProactorEventLoop``.  That is a poor fit
for the high-churn loopback HTTP control plane used by the Electron workers:
an aborted AcceptEx can tear down the shared listener while the Python process
and already accepted keep-alive sockets remain alive.

This module is intentionally tiny and importable by both source launches and
the PyInstaller bundle.  It is a transport/runtime choice, not application
logic.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from typing import Any


def _install_selector_diagnostic(loop: asyncio.AbstractEventLoop) -> None:
    """Opt-in selector/listener observability for live Windows diagnosis."""

    if os.getenv("BACKENDOS_DEBUG_DUMP_SELECTOR", "").strip() != "1":
        return

    def report() -> None:
        selector = getattr(loop, "_selector", None)
        entries = []
        if selector is not None:
            try:
                for key in selector.get_map().values():
                    fileobj = key.fileobj
                    probe = fileobj
                    owns_probe = False
                    if isinstance(fileobj, int):
                        try:
                            probe = socket.socket(fileno=fileobj)
                            owns_probe = True
                        except OSError:
                            probe = None
                    if probe is None or not isinstance(probe, socket.socket):
                        entries.append({
                            "fd": getattr(fileobj, "fileno", lambda: fileobj)(),
                            "type": type(fileobj).__name__,
                            "events": key.events,
                        })
                        continue
                    try:
                        sockname = probe.getsockname()
                        accept_conn = (
                            probe.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
                            if probe.type & socket.SOCK_STREAM
                            else None
                        )
                    except OSError as exc:
                        sockname = f"<socket-error:{exc.errno}>"
                        accept_conn = None
                    finally:
                        if owns_probe:
                            probe.detach()
                    entries.append({
                        "fd": probe.fileno() if isinstance(fileobj, socket.socket) else fileobj,
                        "sockname": sockname,
                        "acceptconn": accept_conn,
                        "events": key.events,
                    })
            except Exception as exc:  # pragma: no cover - diagnosis only
                entries = [{"error": type(exc).__name__}]
        print(
            f"◆ ASYNCIO    SelectorDiagnostic entries={entries}",
            flush=True,
        )
        loop.call_later(2.0, report)

    loop.call_soon(report)


def selector_event_loop_factory(*, use_subprocess: bool = False, **_: Any) -> asyncio.AbstractEventLoop:
    """Create the event loop used by the local BackendOS HTTP server.

    The production launcher runs Uvicorn without reload/workers, so
    ``use_subprocess`` is normally false.  Keep Uvicorn's subprocess-safe
    Proactor choice only for an explicitly subprocess-managed server; the
    normal Windows control plane must use Selector to avoid the observed
    AcceptEx listener-loss failure.
    """

    if sys.platform == "win32" and use_subprocess:
        loop = asyncio.ProactorEventLoop()
    else:
        loop = asyncio.SelectorEventLoop()
    print(
        f"◆ ASYNCIO    UvicornLoopFactory={type(loop).__name__} use_subprocess={use_subprocess}",
        flush=True,
    )
    _install_selector_diagnostic(loop)
    return loop
