"""
Main launcher with license verification
"""
import os
import sys
import pathlib
import socket
import tempfile
import time
import re
import asyncio
from bridge_core.console_ribbon import print_section_banner

try:
    from build_identity import DISPLAY_VERSION
except (ImportError, AttributeError):
    # Keep source/dev launches compatible if the optional build metadata module
    # is unavailable. Production builds inject it into their isolated workspace.
    DISPLAY_VERSION = "v4.5"

# Fix encoding for Windows without replacing test/host-managed capture streams.
if sys.platform == 'win32':
    import io

    def _configure_windows_stream(stream):
        if not isinstance(stream, io.TextIOWrapper):
            return stream
        try:
            stream.reconfigure(
                encoding='utf-8',
                errors='replace',
                line_buffering=True,
                write_through=True,
            )
        except (AttributeError, ValueError, OSError):
            # A host-managed stream may not support reconfiguration. Keep the
            # original object; closing/replacing it would break its owner.
            pass
        return stream

    sys.stdout = _configure_windows_stream(sys.stdout)
    sys.stderr = _configure_windows_stream(sys.stderr)


def _patch_windows_asyncio_bpo39010():
    """Keep the Windows IOCP listener alive after a transient AcceptEx reset.

    Python's stock ProactorEventLoop closes the shared listening socket when a
    client aborts while AcceptEx is completing. Frequent short-lived loopback
    polling can trigger WinError 64/10054 and leave BackendOS accepting TCP but
    unable to serve HTTP. This guard only owns the accept callback; normal
    uvicorn request handling and explicit server shutdown remain unchanged.
    """
    if sys.platform != "win32":
        return

    try:
        import asyncio
        from asyncio import proactor_events, windows_events, exceptions
        import _overlapped, struct, socket as _socket

        def safe_accept(self, listener):
            self._register_with_iocp(listener)
            conn = self._get_accept_socket(listener.family)
            ov = _overlapped.Overlapped(_overlapped.NULL)
            ov.AcceptEx(listener.fileno(), conn.fileno())

            def finish_accept(trans, key, ov):
                ov.getresult()
                buf = struct.pack("@P", listener.fileno())
                conn.setsockopt(_socket.SOL_SOCKET, _overlapped.SO_UPDATE_ACCEPT_CONTEXT, buf)
                conn.settimeout(listener.gettimeout())
                return conn, conn.getpeername()

            async def accept_coro(future, conn):
                try:
                    await future
                except (OSError, exceptions.CancelledError):
                    try:
                        conn.close()
                    except Exception:
                        pass

            future = self._register(ov, listener, finish_accept)
            coro = accept_coro(future, conn)
            asyncio.tasks.ensure_future(coro, loop=self._loop)
            return future

        windows_events.IocpProactor.accept = safe_accept

        def safe_start_serving(self, protocol_factory, sock,
                               sslcontext=None, server=None, backlog=100,
                               ssl_handshake_timeout=None,
                               ssl_shutdown_timeout=None):

            def loop(f=None):
                try:
                    if f is not None:
                        conn, addr = f.result()
                        protocol = protocol_factory()
                        if sslcontext is not None:
                            self._make_ssl_transport(
                                conn, protocol, sslcontext, server_side=True,
                                extra={"peername": addr}, server=server,
                                ssl_handshake_timeout=ssl_handshake_timeout,
                                ssl_shutdown_timeout=ssl_shutdown_timeout)
                        else:
                            self._make_socket_transport(
                                conn, protocol,
                                extra={"peername": addr}, server=server)

                    if self.is_closed() or sock.fileno() == -1:
                        return
                    next_future = self._proactor.accept(sock)
                except OSError as exc:
                    # A client-side abort must not close the shared listener.
                    # Remove only the failed accept future and retry shortly.
                    self._accept_futures.pop(sock.fileno(), None)
                    if self.is_closed() or sock.fileno() == -1:
                        return
                    if self._debug:
                        proactor_events.logger.debug(
                            "Transient Proactor accept failure; retrying: %r",
                            exc,
                        )
                    self.call_later(0.05, loop)
                    return
                except exceptions.CancelledError:
                    # _stop_serving owns explicit listener closure.
                    return
                else:
                    self._accept_futures[sock.fileno()] = next_future
                    next_future.add_done_callback(loop)

            self.call_soon(loop)

        proactor_events.BaseProactorEventLoop._start_serving = safe_start_serving
        proactor_events.BaseProactorEventLoop._backendos_accept_guard_installed = True
    except Exception:
        pass


def _configure_windows_event_loop():
    """Use a stable Windows loop for the local HTTP control plane.

    Short-lived local control-plane requests can be frequent. The Windows
    Proactor/IOCP accept path can tear down the shared listener after a client
    abort (WinError 64/10054), leaving a live Python process that no longer
    serves HTTP. Selector is the conservative default for BackendOS; Proactor
    remains an explicit opt-in for environments that have independently
    verified it.
    """
    if sys.platform != "win32":
        return
    policy_name = os.getenv("BACKENDOS_WINDOWS_EVENT_LOOP", "selector").strip().lower()
    if policy_name == "selector":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())



class BackendInstanceLock:
    """Keep source and packaged launches from sharing one logical port."""

    def __init__(self, port: int):
        # Use a per-port lock in the user temp directory so a source launch and
        # an EXE launch coordinate even when their working directories differ.
        self.path = pathlib.Path(tempfile.gettempdir()) / f"backend_os_port_{port}.lock"
        self._handle = None

    def acquire(self):
        if self._handle is not None:
            return self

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
            raise RuntimeError(
                f"Another BackendOS instance already owns port {self.path.stem.rsplit('_', 1)[-1]}. "
                "Stop the old launcher before starting another instance."
            ) from exc

        self._handle = handle
        return self

    def release(self):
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

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False


def _listener_probe_addresses(host: str):
    """Return IPv4/IPv6 addresses that can conflict with a local port."""

    addresses = []

    def add(family, address):
        item = (family, address)
        if item not in addresses:
            addresses.append(item)

    try:
        for family, _, _, _, sockaddr in socket.getaddrinfo(
            host,
            0,
            type=socket.SOCK_STREAM,
        ):
            add(family, sockaddr[0])
    except OSError:
        add(socket.AF_INET, host)

    # A wildcard listener can own the same logical port while a probe against
    # only 127.0.0.1 appears to succeed on Windows.
    add(socket.AF_INET, "0.0.0.0")
    add(socket.AF_INET6, "::")
    return addresses


def _configure_exclusive_probe(sock):
    """Make a bind probe reject an existing listener where supported."""

    if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    elif hasattr(socket, "SO_REUSEADDR"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)


def ensure_backend_port_available(port: int, host: str):
    """Fail closed if any local address already owns the configured port."""

    conflicts = []
    for family, address in _listener_probe_addresses(host):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                _configure_exclusive_probe(sock)
                sock.bind((address, port))
        except OSError as exc:
            conflicts.append(f"{address}: {exc}")

    if conflicts:
        details = "; ".join(conflicts[:3])
        raise RuntimeError(
            f"BackendOS port {port} is already occupied on {host} or a wildcard address. "
            f"Stop the existing instance; refusing to start a split-brain server ({details})."
        )


def print_startup_logo():
    """Print the TrustBreather startup identity with gradient colors."""
    ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

    def _strip_ansi(s: str) -> str:
        return ANSI_RE.sub("", s)

    def _vlen(s: str) -> int:
        return len(_strip_ansi(s))

    def _ljust_vis(s: str, width: int) -> str:
        pad = width - _vlen(s)
        return s + (" " * pad if pad > 0 else "")

    def _center_vis(s: str, width: int) -> str:
        vis = _vlen(s)
        if vis >= width:
            return s
        left = (width - vis) // 2
        right = width - vis - left
        return (" " * left) + s + (" " * right)

    def _safe_print(s: str) -> None:
        """
        Print while tolerating Windows console encodings (e.g., cp1252) that can't encode box-drawing chars.
        """
        try:
            print(s)
        except UnicodeEncodeError:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            print(s.encode(enc, errors="replace").decode(enc, errors="replace"))

    # Skip banner in CI mode or if NO_BANNER env var is set
    if os.environ.get("CI", "").lower() in ("true", "1") or os.environ.get("NO_BANNER", "").lower() in ("true", "1"):
        return

    # Check if stdout supports colors (not redirected)
    has_color = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
    if os.environ.get("NO_COLOR") is not None:
        has_color = False

    # ANSI color codes
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"

    # Gradient colors (256-color palette)
    COLORS = [
        "\033[38;5;27m",  # Dark blue
        "\033[38;5;33m",  # Medium blue
        "\033[38;5;39m",  # Light blue
        "\033[38;5;45m",  # Cyan
        "\033[38;5;51m",  # Bright cyan
        "\033[38;5;87m",  # Light cyan
    ]

    # Text
    BRAND_NAME = "TrustBreather"
    TOOL_NAME = "Backend OS"
    VERSION = os.environ.get("APP_VERSION", DISPLAY_VERSION)

    # Compact ANSI rendering of the See2 attribution mark for terminal startup.
    SEE2_MARK = [
        "                        ",
        "      \033[38;5;51m▄\033[0m\033[38;5;51m▄\033[0m \033[38;5;51m▀\033[0m\033[38;5;51m▀\033[0m\033[38;5;51m▄\033[0m \033[38;5;33m▀\033[0m\033[38;5;33m▀\033[0m \033[38;5;33m▄\033[0m\033[38;5;33m▄\033[0m      ",
        "    \033[38;5;51m▄\033[0m\033[38;5;51m▀\033[0m\033[38;5;51m▄\033[0m\033[38;5;51m▄\033[0m\033[38;5;51m▄\033[0m\033[38;5;51m\033[48;5;51m▀\033[0m\033[38;5;51m▀\033[0m\033[38;5;51m▀\033[0m\033[38;5;51m\033[48;5;51m▀\033[0m\033[38;5;51m\033[48;5;51m▀\033[0m    \033[38;5;33m▀\033[0m\033[38;5;33m▄\033[0m    ",
        "   \033[38;5;51m\033[48;5;51m▀\033[0m  \033[38;5;51m\033[48;5;51m▀\033[0m\033[38;5;51m\033[48;5;51m▀\033[0m\033[38;5;51m▄\033[0m\033[38;5;51m▄\033[0m\033[38;5;51m▄\033[0m  \033[38;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m▄\033[0m  \033[38;5;33m\033[48;5;33m▀\033[0m   ",
        "   \033[38;5;51m\033[48;5;51m▀\033[0m  \033[38;5;51m\033[48;5;51m▀\033[0m\033[38;5;51m▄\033[0m\033[38;5;51m\033[48;5;51m▀\033[0m\033[38;5;51m▀\033[0m\033[38;5;33m▀\033[0m\033[38;5;33m▀\033[0m\033[38;5;33m▄\033[0m\033[38;5;33m▄\033[0m\033[38;5;33m▄\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m▀\033[0m\033[38;5;33m▀\033[0m  \033[38;5;33m\033[48;5;33m▀\033[0m   ",
        "    \033[38;5;51m▀\033[0m\033[38;5;51m▄\033[0m  \033[38;5;51m▀\033[0m\033[38;5;51m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m\033[48;5;33m▀\033[0m\033[38;5;33m▀\033[0m\033[38;5;33m▄\033[0m\033[38;5;33m▀\033[0m    ",
        "      \033[38;5;51m▀\033[0m\033[38;5;51m▀\033[0m \033[38;5;51m▄\033[0m\033[38;5;51m▄\033[0m  \033[38;5;33m▄\033[0m\033[38;5;33m▄\033[0m \033[38;5;33m▀\033[0m\033[38;5;33m▀\033[0m      ",
        "                        ",
    ]

    # Box settings (same style as app.py)
    BOX_WIDTH = 85  # content width between borders
    PADDING = "  "  # 2 spaces prefix (matches app.py)
    BORDER_COLOR = "\033[38;5;105m"  # iOS Soft Indigo (Glass/Premium feel)

    def make_box_line(content=""):
        """Create a box line with exact width matching (ANSI-safe)"""
        # trim by visible length if needed (rare here)
        content = content or ""
        # pad by visible length (ignores ANSI)
        content = _ljust_vis(content, BOX_WIDTH)
        # hard cut if still overflow in raw (very rare)
        if _vlen(content) > BOX_WIDTH:
            content = _strip_ansi(content)[:BOX_WIDTH]
        return f"{PADDING}{BOLD}{BORDER_COLOR}║{RESET}{content}{BOLD}{BORDER_COLOR}║{RESET}"

    def make_border_line(char="═", is_top=True):
        """Create top/bottom border line with exact width"""
        border = char * BOX_WIDTH
        if is_top:
            return f"{PADDING}{BOLD}{BORDER_COLOR}╔{border}╗{RESET}"
        return f"{PADDING}{BOLD}{BORDER_COLOR}╚{border}╝{RESET}"

    # Legacy startup artwork retained as a source asset only; it is no longer
    # part of the emitted product identity.
    legacy_logo_art = [
        f"                                ",
        f"                                ",
        f"           \033[38;5;59m▄\033[0m\033[38;5;144m▄\033[0m\033[38;5;59m\033[48;5;223m▀\033[0m\033[38;5;101m\033[48;5;223m▀\033[0m\033[38;5;144m\033[48;5;101m▀\033[0m\033[38;5;102m▀\033[0m\033[38;5;59m▀\033[0m              ",
        f"         \033[38;5;59m▄\033[0m\033[38;5;95m\033[48;5;222m▀\033[0m\033[38;5;186m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;229m▀\033[0m\033[38;5;229m\033[48;5;144m▀\033[0m\033[38;5;95m\033[48;5;59m▀\033[0m\033[38;5;144m▄\033[0m\033[38;5;59m\033[48;5;180m▀\033[0m\033[38;5;102m\033[48;5;138m▀\033[0m\033[38;5;59m\033[48;5;144m▀\033[0m\033[38;5;144m▄\033[0m\033[38;5;59m▄\033[0m   \033[38;5;95m▄\033[0m       {COLORS[0]}  ██████╗  █████╗ ███╗   ██╗ ██████╗       ",
        f"        \033[38;5;59m▄\033[0m\033[38;5;144m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;229m▀\033[0m\033[38;5;144m\033[48;5;180m▀\033[0m\033[38;5;180m\033[48;5;95m▀\033[0m\033[38;5;144m\033[48;5;144m▀\033[0m\033[38;5;138m\033[48;5;144m▀\033[0m\033[38;5;58m\033[48;5;181m▀\033[0m\033[38;5;138m\033[48;5;180m▀\033[0m\033[38;5;187m\033[48;5;138m▀\033[0m\033[38;5;101m\033[48;5;138m▀\033[0m\033[38;5;59m▄\033[0m          {COLORS[1]}  ██╔══██╗██╔══██╗████╗  ██║██╔═══██╗      ",
        f"        \033[38;5;101m\033[48;5;95m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;223m\033[48;5;229m▀\033[0m\033[38;5;173m\033[48;5;222m▀\033[0m\033[38;5;137m\033[48;5;180m▀\033[0m\033[38;5;180m\033[48;5;222m▀\033[0m\033[38;5;180m\033[48;5;222m▀\033[0m\033[38;5;137m\033[48;5;137m▀\033[0m\033[38;5;95m\033[48;5;138m▀\033[0m\033[38;5;144m\033[48;5;138m▀\033[0m\033[38;5;187m\033[48;5;101m▀\033[0m\033[38;5;102m\033[48;5;144m▀\033[0m\033[38;5;138m▄\033[0m        {COLORS[2]}  ██████╔╝███████║██╔██╗ ██║██║   ██║      ",
        f"        \033[38;5;59m▀\033[0m\033[38;5;222m\033[48;5;143m▀\033[0m\033[38;5;215m\033[48;5;221m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;180m\033[48;5;222m▀\033[0m\033[38;5;137m\033[48;5;222m▀\033[0m\033[38;5;94m\033[48;5;179m▀\033[0m\033[38;5;137m\033[48;5;138m▀\033[0m\033[38;5;180m\033[48;5;101m▀\033[0m\033[38;5;144m\033[48;5;95m▀\033[0m\033[38;5;59m\033[48;5;59m▀\033[0m\033[38;5;59m▄\033[0m      {COLORS[3]}  ██╔══██╗██╔══██║██║╚██╗██║██║   ██║      ",
        f"      \033[38;5;59m\033[48;5;59m▀\033[0m\033[38;5;59m\033[48;5;59m▀\033[0m \033[38;5;59m▀\033[0m\033[38;5;180m\033[48;5;59m▀\033[0m\033[38;5;215m\033[48;5;180m▀\033[0m\033[38;5;215m\033[48;5;221m▀\033[0m\033[38;5;221m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;221m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;179m\033[48;5;222m▀\033[0m\033[38;5;179m\033[48;5;215m▀\033[0m\033[38;5;179m\033[48;5;222m▀\033[0m\033[38;5;186m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;143m▀\033[0m\033[38;5;138m▀\033[0m      {COLORS[4]}  ██████╔╝██║  ██║██║ ╚████║╚██████╔╝      ",
        f"           \033[38;5;59m▀\033[0m\033[38;5;137m▀\033[0m\033[38;5;180m\033[48;5;59m▀\033[0m\033[38;5;215m\033[48;5;137m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;143m▀\033[0m\033[38;5;215m\033[48;5;137m▀\033[0m\033[38;5;179m\033[48;5;95m▀\033[0m\033[38;5;101m▀\033[0m        {COLORS[5]}  ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝ ╚═════╝       ",
        f"             \033[38;5;137m\033[48;5;137m▀\033[0m\033[38;5;95m\033[48;5;101m▀\033[0m\033[38;5;95m\033[48;5;59m▀\033[0m  \033[38;5;59m▄\033[0m\033[38;5;144m▄\033[0m\033[38;5;137m\033[48;5;180m▀\033[0m\033[38;5;137m\033[48;5;95m▀\033[0m\033[38;5;59m▀\033[0m         ",
        f"              \033[38;5;101m▀\033[0m\033[38;5;137m▀\033[0m\033[38;5;137m\033[48;5;59m▀\033[0m\033[38;5;138m\033[48;5;59m▀\033[0m\033[38;5;138m▀\033[0m\033[38;5;101m▀\033[0m\033[38;5;59m▀\033[0m           ",
        f"                                ",
    ]

    # Build lines (no ANSI inside padding stage except the 3 lines below where we handle it safely)
    logo_lines = [
        "",
        make_border_line("═"),
        make_box_line(""),
    ]

    # Render the product name as a large terminal wordmark, matching the visual
    # weight of the historical BANO block instead of showing a small text label.
    brand_glyphs = {
        "A": (" ███ ", "█   █", "█████", "█   █", "█   █"),
        "B": ("████ ", "█   █", "████ ", "█   █", "████ "),
        "E": ("█████", "█    ", "████ ", "█    ", "█████"),
        "H": ("█   █", "█   █", "█████", "█   █", "█   █"),
        "R": ("████ ", "█   █", "████ ", "█ █  ", "█  ██"),
        "S": (" ████", "█    ", " ███ ", "    █", "████ "),
        "T": ("█████", "  █  ", "  █  ", "  █  ", "  █  "),
        "U": ("█   █", "█   █", "█   █", "█   █", " ███ "),
    }
    brand_rows = [
        " ".join(brand_glyphs[ch][row] for ch in BRAND_NAME.upper())
        for row in range(5)
    ]
    for row, brand_row in enumerate(brand_rows):
        if has_color:
            brand_row = f"{BOLD}{COLORS[row]}{brand_row}{RESET}"
        logo_lines.append(make_box_line(_center_vis(brand_row, BOX_WIDTH)))

    logo_lines += [
        make_box_line(""),
    ]

    if has_color:
        # Keep the product identity on the same cyan-blue axis as the
        # TrustBreather and See2 marks. Reserve green for health/success lines.
        title = f"{BOLD}{COLORS[4]}{TOOL_NAME}{RESET}"
        ver_styled = f"{BOLD}{COLORS[5]}{VERSION}{RESET}"
    else:
        title = TOOL_NAME
        ver_styled = VERSION

    see2_lines = SEE2_MARK if has_color else [_strip_ansi(line) for line in SEE2_MARK]

    logo_lines += [
        make_box_line(_center_vis(title, BOX_WIDTH)),
        make_box_line(_center_vis(ver_styled, BOX_WIDTH)),
    ]
    logo_lines.extend(
        make_box_line(_center_vis(line, BOX_WIDTH))
        for line in see2_lines
    )
    logo_lines += [
        make_box_line(""),
        make_border_line("═", is_top=False),
        "",
    ]

    if has_color:
        _safe_print("")  # Empty line before logo
        for line in logo_lines:
            _safe_print(line)
        _safe_print("")  # Empty line after logo
    else:
        _safe_print("")
        for line in logo_lines:
            _safe_print(line)
        _safe_print("")

def get_setup_dir():
    """Get setup directory"""
    if getattr(sys, 'frozen', False):
        return pathlib.Path(sys.executable).parent
    else:
        return pathlib.Path(__file__).parent


def refresh_packaged_bundle_assets(setup_dir: pathlib.Path) -> bool:
    """Refresh BackendOS-owned assets for a packaged launch.

    A normal user launch may follow a manual EXE replacement, so it repairs a
    stale Extension bundle on a best-effort basis.  An updater-launched
    candidate is stricter: returning ``False`` makes the helper roll back to
    the already-known working EXE.
    """

    refresh_requested_by_update = os.getenv("BACKENDOS_REFRESH_MANAGED_ASSETS", "") == "1"

    def configured_true(name: str) -> bool:
        value = os.getenv(name, "")
        if not value:
            try:
                for raw_line in (setup_dir / ".env").read_text(encoding="utf-8").splitlines():
                    line = raw_line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        key, candidate = line.split("=", 1)
                        if key.strip() == name:
                            value = candidate.strip().strip("'\"")
                            break
            except OSError:
                pass
        return value.strip().lower() in {"1", "true", "yes", "on"}

    required_managed_sidecars = configured_true("BACKENDOS_ELECTRON_AUTO_START") or configured_true(
        "MCP_SCANNER_AUTO_START"
    )
    if not getattr(sys, "frozen", False):
        return True

    refresh_label = "after update" if refresh_requested_by_update else "at packaged startup"
    print(f"Refreshing managed BackendOS bundle assets {refresh_label}...")
    try:
        from setup_files import refresh_managed_bundle_assets

        if refresh_managed_bundle_assets(setup_dir):
            print()
            return True
        if refresh_requested_by_update or required_managed_sidecars:
            print("❌ Failed to refresh required managed sidecars; refusing to start BackendOS.")
            print()
            return False
        print("⚠️ Managed bundle refresh failed; continuing with the existing local bundle.")
    except ImportError as exc:
        if refresh_requested_by_update or required_managed_sidecars:
            print(f"❌ ERROR: Cannot refresh required managed sidecars: {exc}")
            print()
            return False
        print(f"⚠️ Cannot refresh managed bundle assets: {exc}")
    print()
    return True

def main():
    """Main entry point with authentication"""
    if len(sys.argv) >= 3 and sys.argv[1] == "-m":
        module_name = sys.argv[2]
        sys.argv = [sys.argv[0]] + sys.argv[3:]
        if module_name == "mcp_core.mcp_stdio":
            from mcp_core.mcp_stdio import main as mcp_main

            sys.exit(mcp_main())
        import runpy

        runpy.run_module(module_name, run_name="__main__", alter_sys=True)
        return

    print_section_banner("Backend OS Launcher")
    
    # Import auth verifier
    try:
        from auth_verifier import check_license
    except ImportError as e:
        print(f"[ERROR] Cannot import auth_verifier: {e}")
        print("Please ensure auth_verifier.py is in the same directory.")
        if sys.stdin and sys.stdin.isatty():
            input("\nPress Enter to exit...")
        sys.exit(1)
    
    # Security checks (anti-debugging, integrity)
    try:
        from anti_debugging import perform_security_checks
        is_secure, security_message = perform_security_checks()
        if not is_secure:
            print_section_banner("SECURITY CHECK FAILED")
            print()
            print(f"Error: {security_message}")
            print()
            print("Application cannot run due to security restrictions.")
            print()
            input("Press Enter to exit...")
            sys.exit(1)
    except ImportError:
        # anti_debugging module not available
        if os.environ.get("DEBUG", "False").lower() not in ("true", "1", "t", "y", "yes") and getattr(sys, 'frozen', False):
            print_section_banner("CRITICAL: SECURITY MODULE MISSING")
            print()
            print("The anti_debugging module could not be loaded.")
            print("Running without security modules in Production is not allowed.")
            print()
            input("Press Enter to exit...")
            sys.exit(1)
        pass
    except Exception as e:
        # Security check failed - be strict
        print_section_banner("SECURITY CHECK FAILED")
        print()
        print(f"Error: {e}")
        print()
        print("Application cannot run due to security restrictions.")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    # Start background monitor (fails silently if module missing or error)
    try:
        from anti_debugging import start_security_monitor
        start_security_monitor()
    except Exception:
        pass
    
    # Check license
    print("Verifying license...")
    is_valid, message = check_license()
    
    if not is_valid:
        print_section_banner("LICENSE VERIFICATION FAILED")
        print()
        print(f"Error: {message}")
        print()
        license_path = get_setup_dir() / "license.json"
        print(f"Expected license file: {license_path}")
        print()
        print("Please ensure license.json file exists and is valid.")
        print("Contact support if you need a license.")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    print(f"✅ {message}")
    print()
    
    # Setup files if needed (do this first so logo appears cleanly)
    # Use same directory as exe (or script if not frozen)
    if getattr(sys, 'frozen', False):
        setup_dir = pathlib.Path(sys.executable).parent.resolve()
    else:
        setup_dir = pathlib.Path(__file__).parent.resolve()
    
    env_file = setup_dir / ".env"
    
    if not env_file.exists():
        print("Setup files not found. Generating...")
        print()
        try:
            from setup_files import setup_all_files
            if not setup_all_files():
                print("❌ Failed to generate setup files")
                if sys.stdin and sys.stdin.isatty():
                    input("\nPress Enter to exit...")
                sys.exit(1)
        except ImportError as e:
            print(f"❌ ERROR: Cannot import setup_files: {e}")
            if sys.stdin and sys.stdin.isatty():
                input("\nPress Enter to exit...")
            sys.exit(1)
        print()
    else:
        # Existing .env: ensure new release defaults (Electron, MCP Scanner) are present while preserving user config
        try:
            from setup_files import create_env_file, _read_env_value
            token = _read_env_value(env_file, "GPT_AGENT_TOKEN")
            create_env_file(setup_dir, token)
        except Exception as e:
            print(f"⚠️ Warning: Could not ensure .env defaults: {e}")

    # A packaged EXE owns the Extension bundle and the shipped launcher files.
    # Refresh them at every packaged startup so a manual EXE replacement also
    # repairs stale extension bus files on the next launch.  User-owned config
    # (.env, license, bridge settings and local data) remains excluded by
    # refresh_managed_bundle_assets().
    if not refresh_packaged_bundle_assets(setup_dir):
        sys.exit(1)
    
    

    # Clear screen and display startup logo after successful authentication and setup

    if sys.platform == 'win32':
        os.system('cls')
    else:
        os.system('clear')
    
    # Flush output to ensure logo displays immediately
    sys.stdout.flush()
    
    # Display startup logo
    print_startup_logo()
    
    # Flush again after logo
    sys.stdout.flush()
    
    # ChatGPT and Gemini own independent tunnel selectors. The launcher may
    # start both processes, but there is no composite/shared tunnel state.
    print("ℹ️  Note: Start provider-owned public tunnels separately:")
    print("   - Double-click: start_tunnel.bat")
    print("   - CHATGPT_MCP_TUNNEL_PROVIDER=ngrok|openai_tunnel|disabled")
    print("   - GEMINI_MCP_TUNNEL_PROVIDER=tailscale|disabled")
    print("   - Then run: python update_tunnel_config.py")
    print()
    
    # Start server
    
    try:
        import uvicorn
        from dotenv import load_dotenv
        
        # Load .env file
        load_dotenv()
        
        host = os.getenv("HOST", "127.0.0.1")
        env_port = int(os.getenv("PORT", "3210"))

        # The Extension is pinned to the configured port. Do not silently
        # switch to 3211+ and leave clients attached to a different process.
        with BackendInstanceLock(env_port):
            ensure_backend_port_available(env_port, host)
            port = env_port

            from bridge_core.console_ribbon import (
                build_uvicorn_log_config,
                print_live_log_ribbon,
                print_runtime_info,
            )
            print_section_banner("Starting Backend OS Server")
            print_runtime_info("SERVER", f"http://{host}:{port}")
            print_runtime_info("API DOCS", f"http://{host}:{port}/docs")
            print_runtime_info("HEALTH", f"http://{host}:{port}/health")
            print("\nPress Ctrl+C to stop the server\n")
            print_live_log_ribbon()

            _configure_windows_event_loop()
            print_runtime_info(
                "ASYNCIO",
                type(asyncio.get_event_loop_policy()).__name__,
            )

            if os.getenv("BACKENDOS_DEBUG_DUMP_STACK", "").strip() == "1":
                # Opt-in live diagnosis only.  This is intentionally disabled
                # by default and writes no prompt/token data; it lets us tell
                # an event-loop stall from a listener/acceptor failure.
                import faulthandler
                faulthandler.dump_traceback_later(
                    5.0,
                    repeat=True,
                    file=sys.stderr,
                )

            uvicorn.run(
                "app:app",
                host=host,
                port=port,
                # Uvicorn 0.54's ``auto`` factory overrides the policy above
                # and selects Windows Proactor/IOCP.  Use the explicit
                # BackendOS factory so transient loopback disconnects
                # cannot remove the shared listener.
                loop="backendos_uvicorn_loop:selector_event_loop_factory",
                reload=False,  # Disabled for exe
                log_level="info",
                log_config=build_uvicorn_log_config(),
            )
    except Exception as e:
        print(f"❌ ERROR: Failed to start server: {e}")
        import traceback
        traceback.print_exc()
        if sys.stdin and sys.stdin.isatty():
            input("\nPress Enter to exit...")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n\nServer stopped by user.")
        sys.exit(0)
    except Exception as e:
        print(f"❌ ERROR: {e}")
        import traceback
        traceback.print_exc()
        if sys.stdin and sys.stdin.isatty():
            input("\nPress Enter to exit...")
        sys.exit(1)

if __name__ == "__main__":
    main()

