from pathlib import Path


def test_session_auth_cache_is_short_lived_and_license_fingerprint_bound(monkeypatch, tmp_path):
    import auth_verifier

    license_path = tmp_path / "license.json"
    license_path.write_text("license-v1", encoding="utf-8")
    calls = {"count": 0}

    monkeypatch.setattr(auth_verifier, "get_license_path", lambda: Path(license_path))

    def fake_verify_license():
        calls["count"] += 1
        return True, "ok"

    monkeypatch.setattr(auth_verifier, "verify_license_file", fake_verify_license)
    monkeypatch.setenv("BACKENDOS_SESSION_VERIFY_CACHE_SECONDS", "5")
    previous_token = auth_verifier._SESSION_TOKEN
    try:
        auth_verifier.set_session_token("session-test-token")

        expected = (True, "Session and License verified successfully")
        assert auth_verifier.verify_session("session-test-token") == expected
        assert auth_verifier.verify_session("session-test-token") == expected
        assert calls["count"] == 1

        license_path.write_text("license-v2-with-a-different-size", encoding="utf-8")
        assert auth_verifier.verify_session("session-test-token") == expected
        assert calls["count"] == 2
    finally:
        auth_verifier.set_session_token(previous_token)


def test_default_session_auth_lease_is_bounded_to_one_minute(monkeypatch):
    import auth_verifier

    monkeypatch.delenv("BACKENDOS_SESSION_VERIFY_CACHE_SECONDS", raising=False)

    assert auth_verifier._session_verify_cache_ttl_seconds() == 60.0
