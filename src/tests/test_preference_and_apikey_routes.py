"""
Tests for api/preference_routes.py and api/api_key_routes.py (C1 coverage sprint).

Uses FastAPI TestClient with dependency overrides to bypass authentication.
Uses temp-file SQLite DB + patched get_database_connection.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.security_dependencies import require_2fa

FAKE_USER = {
    "id": "user1",
    "username": "testuser",
    "role": "user",
    "mfa_verified": True,
}


async def _fake_require_2fa():
    return FAKE_USER


# ---------------------------------------------------------------------------
# DDL for tables used by preference routes
# ---------------------------------------------------------------------------

_PREF_DDL = """
CREATE TABLE IF NOT EXISTS user_model_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    route TEXT NOT NULL,
    provider_name TEXT,
    model_id TEXT,
    updated_at TEXT,
    UNIQUE(user_id, route)
);

CREATE TABLE IF NOT EXISTS user_model_favourites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    model_id TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, provider_name, model_id)
);
"""

# DDL for api_key service
_API_KEY_DDL = """
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE api_keys (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    key_hash TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    scopes TEXT DEFAULT 'read',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT,
    last_used_at TEXT,
    is_active INTEGER DEFAULT 1,
    provider_override TEXT,
    model_override TEXT,
    FOREIGN KEY (user_id) REFERENCES users (id)
);
"""


# ===========================================================================
# Preference routes tests
# ===========================================================================

class TestPreferenceRoutes:
    @pytest.fixture
    def client(self):
        from database.connection import DatabaseConnection
        import api.preference_routes as pref_mod
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.executescript(_PREF_DDL)
        conn.commit()
        conn.close()
        db = DatabaseConnection(db_url=f"sqlite:///{path}")

        app = FastAPI()
        from api.preference_routes import router
        app.include_router(router)
        app.dependency_overrides[require_2fa] = _fake_require_2fa

        with patch("api.preference_routes.get_database_connection", return_value=db):
            with TestClient(app) as c:
                yield c

        try:
            os.unlink(path)
        except OSError:
            pass

    def test_get_preferences_empty(self, client):
        resp = client.get("/api/v1/user/preferences")
        assert resp.status_code == 200
        data = resp.json()
        assert "preferences" in data
        assert "favourites" in data
        assert data["preferences"] == {}
        assert data["favourites"] == []

    def test_put_preferences_valid_route(self, client):
        resp = client.put("/api/v1/user/preferences", json={
            "preferences": {
                "webui": {"provider_name": "provider_a", "model_id": "model-x"}
            }
        })
        assert resp.status_code == 200
        data = resp.json()
        assert "webui" in data["preferences"]
        assert data["preferences"]["webui"]["model_id"] == "model-x"

    def test_put_preferences_invalid_route_returns_422(self, client):
        resp = client.put("/api/v1/user/preferences", json={
            "preferences": {"unknown_route": {}}
        })
        assert resp.status_code == 422

    def test_put_preferences_multiple_routes(self, client):
        resp = client.put("/api/v1/user/preferences", json={
            "preferences": {
                "webui": {"provider_name": "p1", "model_id": "m1"},
                "api": {"provider_name": "p2", "model_id": "m2"},
            }
        })
        assert resp.status_code == 200
        data = resp.json()
        assert "webui" in data["preferences"]
        assert "api" in data["preferences"]

    def test_add_favourite_returns_201(self, client):
        resp = client.post("/api/v1/user/favourites/provider_a/model-x")
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "added"

    def test_add_favourite_idempotent(self, client):
        client.post("/api/v1/user/favourites/provider_a/model-x")
        resp = client.post("/api/v1/user/favourites/provider_a/model-x")
        assert resp.status_code == 201

    def test_remove_favourite_returns_204(self, client):
        client.post("/api/v1/user/favourites/provider_a/model-x")
        resp = client.delete("/api/v1/user/favourites/provider_a/model-x")
        assert resp.status_code == 204

    def test_remove_nonexistent_favourite_returns_204(self, client):
        # No-op if not pinned
        resp = client.delete("/api/v1/user/favourites/no_provider/no_model")
        assert resp.status_code == 204

    def test_get_preferences_shows_favourites(self, client):
        client.post("/api/v1/user/favourites/provider_a/model-x")
        resp = client.get("/api/v1/user/preferences")
        data = resp.json()
        assert len(data["favourites"]) == 1


# ===========================================================================
# API key routes tests
# ===========================================================================

class TestAPIKeyRoutes:
    @pytest.fixture
    def client_and_svc(self):
        from database.connection import DatabaseConnection
        from services.api_key_service import APIKeyService
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.executescript(_API_KEY_DDL)
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at) "
            "VALUES ('user1', 'testuser', 'hash', 'user', '2026-01-01T00:00:00')"
        )
        conn.commit()
        conn.close()
        db = DatabaseConnection(db_url=f"sqlite:///{path}")
        with patch("services.api_key_service.get_database_connection", return_value=db):
            svc = APIKeyService()

        from api.api_key_routes import router, get_api_key_service
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[require_2fa] = _fake_require_2fa
        app.dependency_overrides[get_api_key_service] = lambda: svc

        with TestClient(app) as c:
            yield c, svc

        try:
            os.unlink(path)
        except OSError:
            pass

    @pytest.fixture
    def client(self, client_and_svc):
        return client_and_svc[0]

    @pytest.fixture
    def svc(self, client_and_svc):
        return client_and_svc[1]

    def test_list_keys_empty(self, client):
        resp = client.get("/api/v1/api-keys")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_create_key_returns_201(self, client):
        resp = client.post("/api/v1/api-keys", json={"name": "TestKey"})
        assert resp.status_code == 201
        data = resp.json()
        assert "key" in data
        assert data["key"].startswith("4s1t_")

    def test_create_key_appears_in_list(self, client):
        client.post("/api/v1/api-keys", json={"name": "TestKey"})
        resp = client.get("/api/v1/api-keys")
        assert len(resp.json()) == 1

    def test_create_key_with_overrides(self, client):
        resp = client.post("/api/v1/api-keys", json={
            "name": "DevKey",
            "provider_override": "openai",
            "model_override": "gpt-4",
        })
        assert resp.status_code == 201
        data = resp.json()
        assert data["provider_override"] == "openai"
        assert data["model_override"] == "gpt-4"

    def test_create_key_short_name_returns_error(self, client):
        # Name too short (< 3 chars) — Pydantic min_length=3 catches it → 422
        resp = client.post("/api/v1/api-keys", json={"name": "ab"})
        assert resp.status_code == 422

    def test_update_key_name(self, client, svc):
        gen = svc.generate_api_key("user1", "OriginalName")
        resp = client.patch(f"/api/v1/api-keys/{gen['id']}", json={"name": "UpdatedName"})
        assert resp.status_code == 200
        assert resp.json()["name"] == "UpdatedName"

    def test_revoke_key_returns_204(self, client, svc):
        gen = svc.generate_api_key("user1", "ToRevoke")
        resp = client.post(f"/api/v1/api-keys/{gen['id']}/revoke")
        assert resp.status_code == 204

    def test_revoke_nonexistent_key_returns_404(self, client):
        resp = client.post("/api/v1/api-keys/nonexistent-id/revoke")
        assert resp.status_code == 404

    def test_delete_key_returns_204(self, client, svc):
        gen = svc.generate_api_key("user1", "ToDelete")
        resp = client.delete(f"/api/v1/api-keys/{gen['id']}")
        assert resp.status_code == 204

    def test_delete_nonexistent_key_returns_404(self, client):
        resp = client.delete("/api/v1/api-keys/nonexistent-id")
        assert resp.status_code == 404

    def test_delete_key_removes_from_list(self, client, svc):
        gen = svc.generate_api_key("user1", "ToDelete")
        client.delete(f"/api/v1/api-keys/{gen['id']}")
        resp = client.get("/api/v1/api-keys")
        assert resp.json() == []
