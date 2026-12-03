"""
Tests for services.api_key_service.APIKeyService (C1 coverage sprint).

Uses a temp-file SQLite DB (to avoid :memory: isolation issues)
with get_database_connection patched.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.api_key_service import APIKeyService, get_api_key_service
from services.exceptions import DatabaseError, ValidationError


# ---------------------------------------------------------------------------
# DDL for required tables
# ---------------------------------------------------------------------------

_DDL = """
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


# ---------------------------------------------------------------------------
# Fixture: isolated APIKeyService with temp SQLite DB
# ---------------------------------------------------------------------------

@pytest.fixture
def api_key_svc():
    from database.connection import DatabaseConnection
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    # Create schema + seed users BEFORE DatabaseConnection (which sets WAL)
    conn = sqlite3.connect(path)
    conn.executescript(_DDL)
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) "
        "VALUES ('user1', 'testuser', 'hash', 'user', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) "
        "VALUES ('user2', 'otheruser', 'hash', 'user', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()
    db = DatabaseConnection(db_url=f"sqlite:///{path}")
    with patch("services.api_key_service.get_database_connection", return_value=db):
        svc = APIKeyService()
    yield svc
    try:
        os.unlink(path)
    except OSError:
        pass


# ===========================================================================
# Tests: generate_api_key
# ===========================================================================

class TestGenerateApiKey:
    def test_returns_dict_with_key(self, api_key_svc):
        result = api_key_svc.generate_api_key("user1", "MyKey")
        assert "key" in result
        assert result["key"].startswith("4s1t_")

    def test_returns_metadata(self, api_key_svc):
        result = api_key_svc.generate_api_key("user1", "MyKey", description="Test key")
        assert result["name"] == "MyKey"
        assert result["description"] == "Test key"

    def test_with_expiration(self, api_key_svc):
        result = api_key_svc.generate_api_key("user1", "ExpiringKey", expires_days=30)
        assert result["expires_at"] is not None

    def test_without_expiration(self, api_key_svc):
        result = api_key_svc.generate_api_key("user1", "NoExpiry")
        assert result["expires_at"] is None

    def test_with_provider_model_override(self, api_key_svc):
        result = api_key_svc.generate_api_key(
            "user1", "DevKey",
            provider_override="openai",
            model_override="gpt-4",
        )
        assert result["provider_override"] == "openai"
        assert result["model_override"] == "gpt-4"

    def test_empty_user_id_raises_error(self, api_key_svc):
        # ValidationError is caught internally and re-raised as AuthError
        from services.exceptions import AuthError
        with pytest.raises(AuthError):
            api_key_svc.generate_api_key("", "MyKey")

    def test_short_name_raises_error(self, api_key_svc):
        from services.exceptions import AuthError
        with pytest.raises(AuthError):
            api_key_svc.generate_api_key("user1", "ab")  # < 3 chars

    def test_long_name_raises_error(self, api_key_svc):
        from services.exceptions import AuthError
        with pytest.raises(AuthError):
            api_key_svc.generate_api_key("user1", "x" * 101)  # > 100 chars


# ===========================================================================
# Tests: validate_api_key
# ===========================================================================

class TestValidateApiKey:
    def test_valid_key_returns_dict(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "TestKey")
        result = api_key_svc.validate_api_key(gen["key"])
        assert result is not None
        assert result["user_id"] == "user1"

    def test_invalid_key_returns_none(self, api_key_svc):
        result = api_key_svc.validate_api_key("4s1t_nonexistentkey")
        assert result is None

    def test_returns_user_role(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "TestKey")
        result = api_key_svc.validate_api_key(gen["key"])
        assert result["role"] == "user"

    def test_returns_provider_model_override(self, api_key_svc):
        gen = api_key_svc.generate_api_key(
            "user1", "DevKey", provider_override="p1", model_override="m1"
        )
        result = api_key_svc.validate_api_key(gen["key"])
        assert result["provider_override"] == "p1"
        assert result["model_override"] == "m1"


# ===========================================================================
# Tests: get_user_api_keys
# ===========================================================================

class TestGetUserApiKeys:
    def test_empty_for_new_user(self, api_key_svc):
        keys = api_key_svc.get_user_api_keys("user1")
        assert keys == []

    def test_returns_created_keys(self, api_key_svc):
        api_key_svc.generate_api_key("user1", "Key1")
        api_key_svc.generate_api_key("user1", "Key2")
        keys = api_key_svc.get_user_api_keys("user1")
        assert len(keys) == 2

    def test_does_not_return_other_users_keys(self, api_key_svc):
        api_key_svc.generate_api_key("user1", "Key1")
        api_key_svc.generate_api_key("user2", "Key2")
        keys = api_key_svc.get_user_api_keys("user1")
        assert len(keys) == 1


# ===========================================================================
# Tests: revoke_api_key
# ===========================================================================

class TestRevokeApiKey:
    def test_revoke_existing_returns_true(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "ToRevoke")
        result = api_key_svc.revoke_api_key(gen["id"], "user1")
        assert result is True

    def test_revoke_nonexistent_raises_validation(self, api_key_svc):
        with pytest.raises(ValidationError):
            api_key_svc.revoke_api_key("nonexistent-id", "user1")

    def test_revoke_wrong_user_raises_validation(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "ToRevoke")
        with pytest.raises(ValidationError):
            api_key_svc.revoke_api_key(gen["id"], "user2")

    def test_revoked_key_invalid(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "ToRevoke")
        api_key_svc.revoke_api_key(gen["id"], "user1")
        result = api_key_svc.validate_api_key(gen["key"])
        assert result is None


# ===========================================================================
# Tests: delete_api_key
# ===========================================================================

class TestDeleteApiKey:
    def test_delete_existing_returns_true(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "ToDelete")
        result = api_key_svc.delete_api_key(gen["id"], "user1")
        assert result is True

    def test_delete_removes_key(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "ToDelete")
        api_key_svc.delete_api_key(gen["id"], "user1")
        keys = api_key_svc.get_user_api_keys("user1")
        assert len(keys) == 0

    def test_delete_nonexistent_raises_validation(self, api_key_svc):
        with pytest.raises(ValidationError):
            api_key_svc.delete_api_key("nonexistent-id", "user1")

    def test_delete_wrong_user_raises_validation(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "ToDelete")
        with pytest.raises(ValidationError):
            api_key_svc.delete_api_key(gen["id"], "user2")


# ===========================================================================
# Tests: update_api_key
# ===========================================================================

class TestUpdateApiKey:
    def test_update_name(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "OldName")
        result = api_key_svc.update_api_key(gen["id"], "user1", name="NewName")
        assert result is True

    def test_update_description(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "KeyA")
        result = api_key_svc.update_api_key(gen["id"], "user1", description="Updated")
        assert result is True

    def test_update_no_fields_returns_true(self, api_key_svc):
        gen = api_key_svc.generate_api_key("user1", "KeyA")
        result = api_key_svc.update_api_key(gen["id"], "user1")
        assert result is True


# ===========================================================================
# Tests: get_api_key_service singleton
# ===========================================================================

class TestGetApiKeyServiceSingleton:
    def test_returns_instance(self):
        import services.api_key_service as mod
        from database.connection import DatabaseConnection
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.executescript(_DDL)
        conn.commit()
        conn.close()
        db = DatabaseConnection(db_url=f"sqlite:///{path}")
        try:
            with patch("services.api_key_service.get_database_connection", return_value=db):
                mod.api_key_service = None
                svc = get_api_key_service()
                assert isinstance(svc, APIKeyService)
                mod.api_key_service = None
        finally:
            os.unlink(path)
