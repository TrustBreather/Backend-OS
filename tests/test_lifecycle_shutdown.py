import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch
from app import app
from core.config import LOCAL_TOKEN

@pytest.fixture
def client():
    return TestClient(app)

def test_lifecycle_shutdown_requires_auth(client):
    res = client.post("/v1/lifecycle/shutdown")
    assert res.status_code in (401, 403)

def test_lifecycle_shutdown_accepts_valid_token(client):
    with patch("threading.Thread") as mock_thread:
        res = client.post(
            "/v1/lifecycle/shutdown",
            headers={"Authorization": f"Bearer {LOCAL_TOKEN}"},
            json={"reason": "test_shutdown"}
        )
        assert res.status_code == 202
        data = res.json()
        assert data["status"] == "shutting_down"
        assert data["reason"] == "test_shutdown"
        assert "pid" in data
        mock_thread.assert_called_once()
