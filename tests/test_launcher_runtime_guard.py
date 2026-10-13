import socket

import pytest

import launcher


def test_listener_probe_includes_wildcard_addresses():
    addresses = launcher._listener_probe_addresses("127.0.0.1")

    assert (socket.AF_INET, "127.0.0.1") in addresses
    assert (socket.AF_INET, "0.0.0.0") in addresses
    assert (socket.AF_INET6, "::") in addresses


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
