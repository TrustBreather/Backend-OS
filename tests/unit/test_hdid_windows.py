import hashlib
import subprocess
from types import SimpleNamespace


def _fake_hardware_run(args, **kwargs):
    if args[:2] == ['reg', 'query']:
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Cryptography\n"
                "    MachineGuid    REG_SZ    0c3acd24-d1ab-4238-8504-0b002ba09360\n"
            ),
        )
    if args[:3] == ['wmic', 'csproduct', 'get']:
        return SimpleNamespace(returncode=1, stdout="")
    if args[:3] == ['wmic', 'baseboard', 'get']:
        return SimpleNamespace(returncode=1, stdout="")
    if args[:3] == ['getmac', '/fo', 'csv']:
        return SimpleNamespace(
            returncode=0,
            stdout='"EA-A0-7B-EF-5B-7F","\\Device\\Tcpip_{5C2DBCA2-D1AE-4755-8B42-040EE8A227BF}"\n',
        )
    raise AssertionError(f"unexpected command: {args!r}")


def test_auth_verifier_hdid_uses_physical_mac_column(monkeypatch):
    import auth_verifier

    monkeypatch.setattr(subprocess, "run", _fake_hardware_run)
    auth_verifier._CACHED_HDID = None

    assert auth_verifier.get_primary_mac_windows() == "EA:A0:7B:EF:5B:7F"

    normalized = "machine_id:0c3acd24-d1ab-4238-8504-0b002ba09360"
    assert auth_verifier.generate_hdid() == hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def test_get_hdid_uses_same_physical_mac_column(monkeypatch):
    import get_hdid

    monkeypatch.setattr(subprocess, "run", _fake_hardware_run)

    assert get_hdid.get_primary_mac_windows() == "EA:A0:7B:EF:5B:7F"

    normalized = "machine_id:0c3acd24-d1ab-4238-8504-0b002ba09360"
    assert get_hdid.generate_hdid() == hashlib.sha256(normalized.encode("utf-8")).hexdigest()
