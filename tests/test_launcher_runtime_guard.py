import socket
import io
import asyncio
import pathlib

import pytest

import launcher


def test_listener_probe_includes_wildcard_addresses():
    addresses = launcher._listener_probe_addresses("127.0.0.1")

    assert (socket.AF_INET, "127.0.0.1") in addresses
    assert (socket.AF_INET, "0.0.0.0") in addresses
    assert (socket.AF_INET6, "::") in addresses


def test_windows_stream_configurator_preserves_host_managed_streams():
    stream = io.StringIO()

    assert launcher._configure_windows_stream(stream) is stream
    stream.write("capture remains usable")
    assert stream.getvalue() == "capture remains usable"


def test_windows_event_loop_defaults_to_selector_for_local_http(monkeypatch):
    previous_policy = asyncio.get_event_loop_policy()
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.delenv("BACKENDOS_WINDOWS_EVENT_LOOP", raising=False)
    try:
        launcher._configure_windows_event_loop()
        assert isinstance(asyncio.get_event_loop_policy(), asyncio.WindowsSelectorEventLoopPolicy)
    finally:
        asyncio.set_event_loop_policy(previous_policy)


def test_launcher_passes_explicit_backendos_uvicorn_loop_factory():
    source = pathlib.Path(launcher.__file__).read_text(encoding="utf-8")

    assert 'loop="backendos_uvicorn_loop:selector_event_loop_factory"' in source


def test_backendos_uvicorn_loop_factory_uses_selector_on_windows(monkeypatch):
    import backendos_uvicorn_loop

    monkeypatch.setattr(backendos_uvicorn_loop.sys, "platform", "win32")

    loop = backendos_uvicorn_loop.selector_event_loop_factory(use_subprocess=False)
    try:
        assert isinstance(loop, asyncio.SelectorEventLoop)
    finally:
        loop.close()


def test_port_guard_rejects_existing_loopback_listener():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    try:
        with pytest.raises(RuntimeError, match="already occupied"):
            launcher.ensure_backend_port_available(port, "127.0.0.1")
    finally:
        listener.close()


def test_instance_lock_rejects_second_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher.tempfile, "gettempdir", lambda: str(tmp_path))

    first = launcher.BackendInstanceLock(3210).acquire()
    try:
        with pytest.raises(RuntimeError, match="already owns port"):
            launcher.BackendInstanceLock(3210).acquire()
    finally:
        first.release()

    with launcher.BackendInstanceLock(3210):
        pass
