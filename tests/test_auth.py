"""Tests for single-owner Argon2id authentication and protected API/WebSocket routes."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import app
from app.services.auth import AuthService


@pytest.fixture
def anon_client(tmp_path, monkeypatch):
    monkeypatch.setenv("FRIDAY_DATA_DIR", str(tmp_path))
    svc = AuthService(db_path=tmp_path / "auth.db")
    monkeypatch.setattr("app.services.auth._auth_service", svc)
    return TestClient(
        app,
        client=("127.0.0.1", 12345),
        base_url="http://127.0.0.1",
        headers={"host": "127.0.0.1"},
    )


def test_unauthenticated_requests_are_rejected(anon_client):
    assert anon_client.get("/api/health").status_code == 200
    assert anon_client.get("/api/auth/status").json() == {"setup_complete": False}
    assert anon_client.get("/api/models").status_code == 401
    assert anon_client.get("/api/devices").status_code == 401
    assert anon_client.post("/api/chat", json={"message": "hi"}).status_code == 401

    with pytest.raises(WebSocketDisconnect) as exc:
        with anon_client.websocket_connect("/api/ws/chat"):
            pass
    assert exc.value.code == 1008


def test_single_owner_signup_login_logout_and_argon2id_hash(anon_client, tmp_path):
    res = anon_client.post(
        "/api/auth/signup",
        json={"email": "nischal@example.com", "password": "strong-password-123", "device_name": "win-pc"},
    )
    assert res.status_code == 200
    data = res.json()
    token1 = data["token"]
    assert data["email"] == "nischal@example.com"

    # Signup is permanently closed after first owner.
    res_dup = anon_client.post(
        "/api/auth/signup",
        json={"email": "other@example.com", "password": "another-password-123"},
    )
    assert res_dup.status_code == 409

    # Verify Argon2id hash was stored in SQLite (never plaintext).
    import sqlite3
    with sqlite3.connect(tmp_path / "auth.db") as conn:
        pw_hash = conn.execute("SELECT password_hash FROM owner_account WHERE id = 1").fetchone()[0]
    assert pw_hash.startswith("$argon2id$")

    # Authenticated request works.
    me = anon_client.get("/api/auth/me", headers={"authorization": f"Bearer {token1}"})
    assert me.status_code == 200
    assert me.json()["email"] == "nischal@example.com"

    # Login issues a second device token.
    login_res = anon_client.post(
        "/api/auth/login",
        json={"email": "nischal@example.com", "password": "strong-password-123", "device_name": "android"},
    )
    assert login_res.status_code == 200
    token2 = login_res.json()["token"]
    assert token2 != token1

    # Logout revokes only token1.
    assert anon_client.post("/api/auth/logout", headers={"authorization": f"Bearer {token1}"}).status_code == 200
    assert anon_client.get("/api/auth/me", headers={"authorization": f"Bearer {token1}"}).status_code == 401
    assert anon_client.get("/api/auth/me", headers={"authorization": f"Bearer {token2}"}).status_code == 200

    # Logout-all revokes token2 as well.
    assert anon_client.post("/api/auth/logout-all", headers={"authorization": f"Bearer {token2}"}).status_code == 200
    assert anon_client.get("/api/auth/me", headers={"authorization": f"Bearer {token2}"}).status_code == 401


def test_login_rate_limiting(anon_client):
    anon_client.post(
        "/api/auth/signup",
        json={"email": "nischal@example.com", "password": "strong-password-123"},
    )
    for _ in range(5):
        r = anon_client.post(
            "/api/auth/login",
            json={"email": "nischal@example.com", "password": "wrong-password"},
        )
        assert r.status_code == 401
    blocked = anon_client.post(
        "/api/auth/login",
        json={"email": "nischal@example.com", "password": "wrong-password"},
    )
    assert blocked.status_code == 429
