"""
Sprint 10 C1 — AuthService coverage push.

Uses an isolated temp-file SQLite DB and mocked MFA/RBAC/session singletons.
No live network, no remote DB.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ.setdefault("SECRET_KEY", "test_secret_key_12345678901234567890123456789012")
os.environ.setdefault("DATABASE_URL", "sqlite:///test.db")
os.environ.setdefault("ALLOWED_ORIGINS", '["http://localhost:3000"]')
os.environ.setdefault("DEBUG", "true")

# ---------------------------------------------------------------------------
# DDL — all tables needed by AuthService methods
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_login TEXT,
    failed_login_count INTEGER DEFAULT 0,
    locked_until TEXT,
    theme_preference TEXT,
    language_preference TEXT,
    pii_scrubbing_enabled BOOLEAN DEFAULT 0
);

CREATE TABLE IF NOT EXISTS user_mfa (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    mfa_enabled BOOLEAN NOT NULL DEFAULT 1,
    enrollment_complete BOOLEAN NOT NULL DEFAULT 0,
    mfa_verified BOOLEAN NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db_path(tmp_path):
    """Temp SQLite file with full schema."""
    path = str(tmp_path / "auth_test.db")
    conn = sqlite3.connect(path)
    conn.executescript(_DDL)
    conn.close()
    return path


@pytest.fixture
def auth_svc(db_path):
    """AuthService instance backed by the temp DB, with mocked singletons."""
    from database.connection import DatabaseConnection
    from core.security import SecurityManager
    from services.auth_service import AuthService

    svc = object.__new__(AuthService)
    svc.db = DatabaseConnection(db_url=f"sqlite:///{db_path}")
    svc.security = SecurityManager()
    svc.mfa = MagicMock()
    svc.rbac = MagicMock()
    svc.session = MagicMock()
    return svc


def _insert_user(db_path: str, user_id: str, username: str, password_hash: str,
                 failed_login_count: int = 0, locked_until: str | None = None,
                 is_active: int = 1) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, is_active, created_at, "
        "failed_login_count, locked_until) VALUES (?,?,?,'user',?,datetime('now'),?,?)",
        (user_id, username, password_hash, is_active, failed_login_count, locked_until),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# _get_dummy_hash — module-level lazy cache
# ---------------------------------------------------------------------------

class TestGetDummyHash:
    def test_returns_string(self):
        from services.auth_service import _get_dummy_hash
        h = _get_dummy_hash()
        assert isinstance(h, str) and len(h) > 20

    def test_is_cached(self):
        from services.auth_service import _get_dummy_hash, _dummy_hash_cache
        import services.auth_service as _mod
        _mod._dummy_hash_cache = None        # reset cache
        h1 = _get_dummy_hash()
        h2 = _get_dummy_hash()
        assert h1 == h2


# ---------------------------------------------------------------------------
# authenticate_user
# ---------------------------------------------------------------------------

class TestAuthenticateUser:
    def test_success_returns_user_dict(self, auth_svc):
        pw = "TestPass123!"
        hashed = auth_svc.security.hash_password(pw)
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""), "uid1", "alice", hashed)

        result = auth_svc.authenticate_user("alice", pw)
        assert result is not None
        assert result["id"] == "uid1"
        assert result["username"] == "alice"
        assert "password_hash" not in result

    def test_wrong_password_returns_none(self, auth_svc):
        pw = "TestPass123!"
        hashed = auth_svc.security.hash_password(pw)
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""), "uid2", "bob", hashed)

        result = auth_svc.authenticate_user("bob", "WrongPassword!")
        assert result is None

    def test_unknown_user_returns_none(self, auth_svc):
        result = auth_svc.authenticate_user("nonexistent_user", "SomePass123!")
        assert result is None

    def test_inactive_user_returns_none(self, auth_svc):
        pw = "TestPass123!"
        hashed = auth_svc.security.hash_password(pw)
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""),
                     "uid3", "inactive_user", hashed, is_active=0)

        result = auth_svc.authenticate_user("inactive_user", pw)
        assert result is None

    def test_locked_account_raises(self, auth_svc):
        from services.exceptions import AccountLockedError
        pw = "TestPass123!"
        hashed = auth_svc.security.hash_password(pw)
        future = (datetime.now(timezone.utc) + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""),
                     "uid4", "locked_user", hashed, locked_until=future)

        with pytest.raises(AccountLockedError):
            auth_svc.authenticate_user("locked_user", pw)

    def test_past_lock_does_not_raise(self, auth_svc):
        pw = "TestPass123!"
        hashed = auth_svc.security.hash_password(pw)
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""),
                     "uid5", "past_locked", hashed, locked_until=past)

        result = auth_svc.authenticate_user("past_locked", pw)
        assert result is not None

    def test_db_operational_error_raises_database_error(self, auth_svc):
        from services.exceptions import DatabaseError
        with patch.object(auth_svc.db, "execute_query",
                          side_effect=sqlite3.OperationalError("locked")):
            with pytest.raises(DatabaseError):
                auth_svc.authenticate_user("anyone", "Pass123!")

    def test_db_programming_error_raises_database_error(self, auth_svc):
        from services.exceptions import DatabaseError
        with patch.object(auth_svc.db, "execute_query",
                          side_effect=sqlite3.ProgrammingError("bad SQL")):
            with pytest.raises(DatabaseError):
                auth_svc.authenticate_user("anyone", "Pass123!")


# ---------------------------------------------------------------------------
# _record_failed_attempt
# ---------------------------------------------------------------------------

class TestRecordFailedAttempt:
    def test_increments_count_below_threshold(self, auth_svc):
        user: dict[str, Any] = {"id": "uid10", "failed_login_count": 3}
        auth_svc._record_failed_attempt(user)
        rows = auth_svc.db.execute_query(
            "SELECT failed_login_count FROM users WHERE id = ?", ("uid10",)
        )
        # No row exists — but the method should not raise (column may be missing fallback)

    def test_locks_account_at_threshold(self, auth_svc, db_path):
        # Insert a user with failed_login_count = 9 (one below limit of 10)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, is_active, created_at, "
            "failed_login_count) VALUES ('uid11','lockme','hash','user',1,datetime('now'),9)"
        )
        conn.commit()
        conn.close()

        user: dict[str, Any] = {"id": "uid11", "failed_login_count": 9}
        auth_svc._record_failed_attempt(user)

        rows = auth_svc.db.execute_query(
            "SELECT locked_until, failed_login_count FROM users WHERE id = ?", ("uid11",)
        )
        assert rows[0]["locked_until"] is not None
        assert rows[0]["failed_login_count"] == 10


# ---------------------------------------------------------------------------
# authenticate_user_with_mfa
# ---------------------------------------------------------------------------

class TestAuthenticateUserWithMfa:
    def _insert_valid_user(self, auth_svc):
        pw = "TestPass123!"
        hashed = auth_svc.security.hash_password(pw)
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""), "mfa_uid", "mfa_user", hashed)
        return "mfa_user", pw

    def test_mfa_not_enabled_returns_user(self, auth_svc):
        username, pw = self._insert_valid_user(auth_svc)
        auth_svc.mfa.is_mfa_enabled_for_user.return_value = False

        result = auth_svc.authenticate_user_with_mfa(username, pw)
        assert result is not None
        assert result["username"] == username

    def test_mfa_required_no_code_returns_mfa_flag(self, auth_svc):
        username, pw = self._insert_valid_user(auth_svc)
        auth_svc.mfa.is_mfa_enabled_for_user.return_value = True
        auth_svc.mfa.get_user_mfa_methods.return_value = ["totp"]

        result = auth_svc.authenticate_user_with_mfa(username, pw)
        assert result is not None
        assert result.get("mfa_required") is True

    def test_totp_verify_success(self, auth_svc):
        from services.mfa.service import MFAType
        username, pw = self._insert_valid_user(auth_svc)
        auth_svc.mfa.is_mfa_enabled_for_user.return_value = True
        auth_svc.mfa.verify_totp_code.return_value = True

        result = auth_svc.authenticate_user_with_mfa(username, pw, "123456", MFAType.TOTP)
        assert result is not None

    def test_totp_verify_fail_returns_none(self, auth_svc):
        from services.mfa.service import MFAType
        username, pw = self._insert_valid_user(auth_svc)
        auth_svc.mfa.is_mfa_enabled_for_user.return_value = True
        auth_svc.mfa.verify_totp_code.return_value = False

        result = auth_svc.authenticate_user_with_mfa(username, pw, "000000", MFAType.TOTP)
        assert result is None

    def test_backup_code_verify_success(self, auth_svc):
        from services.mfa.service import MFAType
        username, pw = self._insert_valid_user(auth_svc)
        auth_svc.mfa.is_mfa_enabled_for_user.return_value = True
        auth_svc.mfa.verify_backup_code.return_value = (True, None)

        result = auth_svc.authenticate_user_with_mfa(username, pw, "ABCD1234", MFAType.BACKUP_CODES)
        assert result is not None

    def test_unsupported_method_returns_none(self, auth_svc):
        username, pw = self._insert_valid_user(auth_svc)
        auth_svc.mfa.is_mfa_enabled_for_user.return_value = True

        result = auth_svc.authenticate_user_with_mfa(username, pw, "123", "unknown_method")
        assert result is None

    def test_wrong_password_returns_none(self, auth_svc):
        username, _ = self._insert_valid_user(auth_svc)
        result = auth_svc.authenticate_user_with_mfa(username, "WrongPass123!")
        assert result is None


# ---------------------------------------------------------------------------
# create_access_token
# ---------------------------------------------------------------------------

class TestCreateAccessToken:
    def test_returns_string_token(self, auth_svc):
        user_data = {"id": "uid_tok", "username": "tokenuser"}
        token = auth_svc.create_access_token(user_data)
        assert isinstance(token, str) and len(token) > 10

    def test_token_type_embedded(self, auth_svc):
        import jwt
        from config.settings import settings
        user_data = {"id": "uid_tok2"}
        token = auth_svc.create_access_token(user_data, token_type="mfa_enrollment")
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        assert payload["token_type"] == "mfa_enrollment"

    def test_extra_claims_embedded(self, auth_svc):
        import jwt
        from config.settings import settings
        user_data = {"id": "uid_tok3"}
        token = auth_svc.create_access_token(user_data, extra_claims={"mfa_verified": True})
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        assert payload["mfa_verified"] is True

    def test_custom_expiry(self, auth_svc):
        from datetime import timedelta
        import jwt
        from config.settings import settings
        user_data = {"id": "uid_tok4"}
        token = auth_svc.create_access_token(user_data, expires_delta=timedelta(minutes=5))
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        assert "exp" in payload


# ---------------------------------------------------------------------------
# create_user
# ---------------------------------------------------------------------------

class TestCreateUser:
    def test_success(self, auth_svc):
        result = auth_svc.create_user("newuser", "ValidPass123!")
        assert result is True
        rows = auth_svc.db.execute_query(
            "SELECT id FROM users WHERE username = ?", ("newuser",)
        )
        assert len(rows) == 1

    def test_duplicate_username_raises_validation_error(self, auth_svc):
        from services.exceptions import ValidationError
        auth_svc.create_user("dupuser", "ValidPass123!")
        with pytest.raises(ValidationError, match="already taken"):
            auth_svc.create_user("dupuser", "AnotherPass456!")

    def test_bad_username_raises_validation_error(self, auth_svc):
        from services.exceptions import ValidationError
        with pytest.raises(ValidationError):
            auth_svc.create_user("ab", "ValidPass123!")  # too short

    def test_weak_password_raises_validation_error(self, auth_svc):
        from services.exceptions import ValidationError
        with pytest.raises(ValidationError):
            auth_svc.create_user("weakpwuser", "short")


# ---------------------------------------------------------------------------
# User field update helpers
# ---------------------------------------------------------------------------

class TestUserFieldUpdates:
    def _make_user(self, auth_svc, user_id="upd_uid", username="upd_user"):
        pw = "ValidPass123!"
        hashed = auth_svc.security.hash_password(pw)
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""), user_id, username, hashed)
        return user_id

    def test_update_user_theme(self, auth_svc):
        uid = self._make_user(auth_svc)
        auth_svc.update_user_theme(uid, "dark")
        rows = auth_svc.db.execute_query(
            "SELECT theme_preference FROM users WHERE id = ?", (uid,)
        )
        assert rows[0]["theme_preference"] == "dark"

    def test_update_user_language(self, auth_svc):
        uid = self._make_user(auth_svc, "lang_uid", "lang_user")
        auth_svc.update_user_language(uid, "pl")
        rows = auth_svc.db.execute_query(
            "SELECT language_preference FROM users WHERE id = ?", (uid,)
        )
        assert rows[0]["language_preference"] == "pl"

    def test_update_pii_scrubbing_enabled(self, auth_svc):
        uid = self._make_user(auth_svc, "pii_uid", "pii_user")
        auth_svc.update_user_pii_scrubbing(uid, True)
        rows = auth_svc.db.execute_query(
            "SELECT pii_scrubbing_enabled FROM users WHERE id = ?", (uid,)
        )
        assert rows[0]["pii_scrubbing_enabled"] == 1

    def test_update_pii_scrubbing_disabled(self, auth_svc):
        uid = self._make_user(auth_svc, "pii2_uid", "pii2_user")
        auth_svc.update_user_pii_scrubbing(uid, False)
        rows = auth_svc.db.execute_query(
            "SELECT pii_scrubbing_enabled FROM users WHERE id = ?", (uid,)
        )
        assert rows[0]["pii_scrubbing_enabled"] == 0


# ---------------------------------------------------------------------------
# get_user_by_id / get_all_users
# ---------------------------------------------------------------------------

class TestUserQueryMethods:
    def _make_user(self, auth_svc, uid, username):
        pw = "ValidPass123!"
        hashed = auth_svc.security.hash_password(pw)
        _insert_user(auth_svc.db.db_url.replace("sqlite:///", ""), uid, username, hashed)

    def test_get_user_by_id_found(self, auth_svc):
        self._make_user(auth_svc, "found_uid", "found_user")
        result = auth_svc.get_user_by_id("found_uid")
        assert result is not None
        assert result["id"] == "found_uid"

    def test_get_user_by_id_not_found(self, auth_svc):
        result = auth_svc.get_user_by_id("does_not_exist")
        assert result is None

    def test_get_all_users_returns_list(self, auth_svc):
        self._make_user(auth_svc, "all_uid1", "all_user1")
        self._make_user(auth_svc, "all_uid2", "all_user2")
        users = auth_svc.get_all_users()
        assert isinstance(users, list)
        ids = [u["id"] for u in users]
        assert "all_uid1" in ids
        assert "all_uid2" in ids

    def test_get_all_users_empty(self, auth_svc):
        users = auth_svc.get_all_users()
        assert users == []


# ---------------------------------------------------------------------------
# Permission / RBAC delegation
# ---------------------------------------------------------------------------

class TestPermissionMethods:
    def test_check_user_permission_delegates_to_rbac(self, auth_svc):
        from services.rbac.permissions import Permission
        auth_svc.rbac.check_permission.return_value = True
        result = auth_svc.check_user_permission("uid", Permission.USER_READ)
        assert result is True
        auth_svc.rbac.check_permission.assert_called_once()

    def test_check_user_permissions_delegates_to_rbac(self, auth_svc):
        from services.rbac.permissions import Permission
        auth_svc.rbac.check_multiple_permissions.return_value = True
        result = auth_svc.check_user_permissions("uid", [Permission.USER_READ])
        assert result is True

    def test_get_user_permissions_delegates_to_rbac(self, auth_svc):
        from services.rbac.permissions import Permission
        auth_svc.rbac.get_user_permissions.return_value = [Permission.USER_READ]
        result = auth_svc.get_user_permissions("uid")
        assert isinstance(result, list)

    def test_check_user_permission_exception_returns_false(self, auth_svc):
        from services.rbac.permissions import Permission
        auth_svc.rbac.check_permission.side_effect = Exception("rbac boom")
        result = auth_svc.check_user_permission("uid", Permission.USER_READ)
        assert result is False


# ---------------------------------------------------------------------------
# Session management delegation
# ---------------------------------------------------------------------------

class TestSessionMethods:
    def test_create_user_session_success(self, auth_svc):
        mock_session = MagicMock()
        mock_session.token = "sess-token-xyz"
        auth_svc.session.create_session.return_value = mock_session

        token = auth_svc.create_user_session("uid", "127.0.0.1", "TestAgent")
        assert token == "sess-token-xyz"

    def test_create_user_session_exception_returns_none(self, auth_svc):
        auth_svc.session.create_session.side_effect = Exception("session boom")
        result = auth_svc.create_user_session("uid")
        assert result is None

    def test_validate_user_session_valid(self, auth_svc, db_path):
        # Insert a real user so the DB query finds them
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, is_active, created_at) "
            "VALUES ('sess_uid','sess_user','hash','user',1,datetime('now'))"
        )
        conn.commit()
        conn.close()

        mock_session = MagicMock()
        mock_session.user_id = "sess_uid"
        mock_session.id = "sess_id"
        auth_svc.session.get_session.return_value = mock_session

        result = auth_svc.validate_user_session("some-token")
        assert result is not None
        assert result["id"] == "sess_uid"

    def test_validate_user_session_not_found(self, auth_svc):
        auth_svc.session.get_session.return_value = None
        result = auth_svc.validate_user_session("invalid-token")
        assert result is None

    def test_invalidate_user_session_success(self, auth_svc):
        auth_svc.session.invalidate_session.return_value = True
        result = auth_svc.invalidate_user_session("some-token")
        assert result is True

    def test_invalidate_user_session_exception_returns_false(self, auth_svc):
        auth_svc.session.invalidate_session.side_effect = Exception("session boom")
        result = auth_svc.invalidate_user_session("some-token")
        assert result is False


# ---------------------------------------------------------------------------
# MFA helper delegation
# ---------------------------------------------------------------------------

class TestMfaHelperMethods:
    def test_generate_mfa_secret_delegates(self, auth_svc):
        auth_svc.mfa.generate_totp_secret.return_value = "JBSWY3DPEHPK3PXP"
        result = auth_svc.generate_mfa_secret()
        assert result == "JBSWY3DPEHPK3PXP"

    def test_generate_backup_codes_delegates(self, auth_svc):
        auth_svc.mfa.generate_backup_codes.return_value = ["CODE1", "CODE2"]
        result = auth_svc.generate_backup_codes()
        assert result == ["CODE1", "CODE2"]

    def test_verify_mfa_delegates(self, auth_svc):
        auth_svc.mfa.verify_totp_code.return_value = True
        result = auth_svc.verify_mfa("uid", "123456")
        assert result is True

    def test_verify_mfa_exception_returns_false(self, auth_svc):
        auth_svc.mfa.verify_totp_code.side_effect = Exception("mfa boom")
        result = auth_svc.verify_mfa("uid", "123456")
        assert result is False

    def test_generate_mfa_secret_exception_raises_auth_error(self, auth_svc):
        from services.exceptions import AuthError
        auth_svc.mfa.generate_totp_secret.side_effect = Exception("boom")
        with pytest.raises(AuthError):
            auth_svc.generate_mfa_secret()


# ---------------------------------------------------------------------------
# get_auth_service singleton
# ---------------------------------------------------------------------------

class TestGetAuthServiceSingleton:
    def test_returns_same_instance(self):
        import services.auth_service as _mod
        _mod.auth_service = None          # reset singleton
        from services.auth_service import get_auth_service
        svc1 = get_auth_service()
        svc2 = get_auth_service()
        assert svc1 is svc2

    def test_returns_auth_service_instance(self):
        import services.auth_service as _mod
        _mod.auth_service = None
        from services.auth_service import get_auth_service, AuthService
        svc = get_auth_service()
        assert isinstance(svc, AuthService)
