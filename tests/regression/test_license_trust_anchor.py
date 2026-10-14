"""Regression coverage for license trust-anchor and expiry hardening."""

import pytest
from pathlib import Path


def _reset_license_cache(auth_verifier, monkeypatch):
    monkeypatch.setattr(
        auth_verifier,
        "_LICENSE_CACHE",
        {"is_valid": False, "message": "", "timestamp": 0},
    )


def _stub_signed_license(auth_verifier, monkeypatch, payload):
    _reset_license_cache(auth_verifier, monkeypatch)
    monkeypatch.setattr(
        auth_verifier,
        "read_license_file",
        lambda: {"payload": payload, "sig": "test-signature"},
    )
    monkeypatch.setattr(auth_verifier, "load_public_key", lambda: object())
    monkeypatch.setattr(auth_verifier, "verify_signature", lambda *_args: True)


def test_public_key_cannot_be_overridden_by_environment_or_neighbor_file(monkeypatch, tmp_path):
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    import auth_verifier

    attacker_private_key = ed25519.Ed25519PrivateKey.generate()
    attacker_public_key = attacker_private_key.public_key()
    attacker_pem = attacker_public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    monkeypatch.setenv("PUBLIC_KEY_PEM", attacker_pem)
    monkeypatch.setattr(auth_verifier, "get_license_path", lambda: tmp_path / "license.json")
    (tmp_path / "public_key.pem").write_text(attacker_pem, encoding="utf-8")

    loaded_key = auth_verifier.load_public_key()
    embedded_key = serialization.load_pem_public_key(
        auth_verifier.PUBLIC_KEY_PEM.encode("utf-8")
    )

    assert loaded_key is not None
    assert loaded_key.public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    ) == embedded_key.public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )


def test_license_without_expires_at_fails_closed(monkeypatch):
    import auth_verifier

    payload = {"issued": "2026-01-01T00:00:00", "expires": "2099-01-01T00:00:00", "hdid": "machine"}
    _stub_signed_license(auth_verifier, monkeypatch, payload)

    valid, message = auth_verifier.verify_license_file()

    assert valid is False
    assert message == "License missing required expires_at"


@pytest.mark.parametrize("environment", [None, "production", "staging"])
def test_skip_hdid_is_rejected_outside_explicit_development(monkeypatch, environment):
    import auth_verifier

    payload = {
        "issued_at": 1,
        "expires_at": 4_000_000_000,
        "hdid": "SKIP",
    }
    _stub_signed_license(auth_verifier, monkeypatch, payload)
    if environment is None:
        monkeypatch.delenv("ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setattr(auth_verifier, "get_trusted_time", lambda: 1_700_000_000)

    valid, message = auth_verifier.verify_license_file()

    assert valid is False
    assert message == "License HDID=SKIP is only allowed in explicit development"


def test_skip_hdid_requires_explicit_development(monkeypatch):
    import auth_verifier

    payload = {
        "issued_at": 1,
        "expires_at": 4_000_000_000,
        "hdid": "SKIP",
    }
    _stub_signed_license(auth_verifier, monkeypatch, payload)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setattr(auth_verifier, "get_trusted_time", lambda: 1_700_000_000)

    valid, message = auth_verifier.verify_license_file()

    assert valid is True
    assert message == "License verified successfully"


def test_test_license_payload_uses_expiry_and_requires_real_hdid():
    from generate_license import build_test_license_payload

    payload = build_test_license_payload("machine-123", issued_at=1_700_000_000)

    assert payload["issued_at"] == 1_700_000_000
    assert payload["expires_at"] == 1_700_000_000 + 365 * 24 * 60 * 60
    assert "expires" not in payload
    assert payload["hdid"] == "machine-123"

    with pytest.raises(ValueError, match="real HDID"):
        build_test_license_payload("SKIP", issued_at=1_700_000_000)


def test_runtime_license_bypass_controls_are_not_in_security_paths():
    root = Path(__file__).resolve().parents[2]

    for relative_path in ("app.py", "core/security.py"):
        source = (root / relative_path).read_text(encoding="utf-8")
        assert "ALLOW_LICENSE_BYPASS_FOR_DEV" not in source
        assert "BACKEND_OS_ALLOW_INVALID_LICENSE_AUTH" not in source


def test_production_build_compiles_core_security_boundary():
    root = Path(__file__).resolve().parents[2]
    build_source = (root / "build_armored.py").read_text(encoding="utf-8")
    spec_source = (root / "build.spec").read_text(encoding="utf-8")

    assert '"core/security.py"' in build_source
    assert '"core/security",' in spec_source


def test_nuitka_package_target_normalizes_output_to_package_path():
    target = Path("core/security.py")

    assert target.stem == "security"
    assert target.with_suffix(".pyd").as_posix() == "core/security.pyd"

    build_source = (Path(__file__).resolve().parents[2] / "build_armored.py").read_text(
        encoding="utf-8"
    )
    assert "relative_target_path = pathlib.Path(target)" in build_source
    assert "relative_target_path.with_suffix(\".pyd\")" in build_source
