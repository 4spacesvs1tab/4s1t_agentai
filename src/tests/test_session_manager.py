"""
Tests for services.session.manager.SessionManager (C1 coverage sprint).

Uses temp-file SQLite DB to avoid :memory: isolation issues.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.session.manager import SessionManager, Session, get_session_manager


_USERS_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
"""


@pytest.fixture
def session_mgr():
    from database.connection import DatabaseConnection
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    # Pre-create users table + seed test user (FK constraint on user_sessions)
    conn = sqlite3.connect(path)
    conn.executescript(_USERS_DDL)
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
    with patch("services.session.manager.get_database_connection", return_value=db):
        mgr = SessionManager(session_timeout_minutes=30)
    yield mgr
    try:
        os.unlink(path)
    except OSError:
        pass


# ===========================================================================
# Tests: Session dataclass
# ===========================================================================

class TestSessionDataclass:
    def test_session_has_required_fields(self, session_mgr):
        s = session_mgr.create_session("user1")
        assert isinstance(s, Session)
        assert s.id is not None
        assert s.user_id == "user1"
        assert s.token is not None

    def test_session_token_not_empty(self, session_mgr):
        s = session_mgr.create_session("user1")
        assert len(s.token) > 10

    def test_session_metadata_defaults_empty(self, session_mgr):
        s = session_mgr.create_session("user1")
        assert s.metadata == {}


# ===========================================================================
# Tests: create_session
# ===========================================================================

class TestCreateSession:
    def test_returns_session_object(self, session_mgr):
        s = session_mgr.create_session("user1")
        assert isinstance(s, Session)

    def test_session_has_expiry(self, session_mgr):
        s = session_mgr.create_session("user1")
        assert s.expires_at > s.created_at

    def test_session_with_ip_and_ua(self, session_mgr):
        s = session_mgr.create_session("user1", ip_address="1.2.3.4", user_agent="TestAgent/1.0")
        assert s.ip_address == "1.2.3.4"
        assert s.user_agent == "TestAgent/1.0"

    def test_session_with_metadata(self, session_mgr):
        s = session_mgr.create_session("user1", metadata={"device": "mobile"})
        assert s.metadata["device"] == "mobile"

    def test_two_sessions_have_different_tokens(self, session_mgr):
        s1 = session_mgr.create_session("user1")
        s2 = session_mgr.create_session("user1")
        assert s1.token != s2.token


# ===========================================================================
# Tests: get_session
# ===========================================================================

class TestGetSession:
    def test_get_existing_session(self, session_mgr):
        s = session_mgr.create_session("user1")
        retrieved = session_mgr.get_session(s.token)
        assert retrieved is not None
        assert retrieved.user_id == "user1"

    def test_get_nonexistent_returns_none(self, session_mgr):
        result = session_mgr.get_session("nonexistent-token-xyz")
        assert result is None

    def test_get_session_preserves_metadata(self, session_mgr):
        s = session_mgr.create_session("user1", metadata={"role": "tester"})
        retrieved = session_mgr.get_session(s.token)
        assert retrieved.metadata["role"] == "tester"

    def test_get_session_preserves_ip(self, session_mgr):
        s = session_mgr.create_session("user1", ip_address="10.0.0.1")
        retrieved = session_mgr.get_session(s.token)
        assert retrieved.ip_address == "10.0.0.1"


# ===========================================================================
# Tests: refresh_session
# ===========================================================================

class TestRefreshSession:
    def test_refresh_existing_returns_session(self, session_mgr):
        s = session_mgr.create_session("user1")
        refreshed = session_mgr.refresh_session(s.token)
        assert refreshed is not None

    def test_refresh_nonexistent_returns_none(self, session_mgr):
        result = session_mgr.refresh_session("no-such-token")
        assert result is None

    def test_refresh_updates_expiry(self, session_mgr):
        s = session_mgr.create_session("user1")
        original_expiry = s.expires_at
        refreshed = session_mgr.refresh_session(s.token)
        assert refreshed.expires_at >= original_expiry


# ===========================================================================
# Tests: invalidate_session
# ===========================================================================

class TestInvalidateSession:
    def test_invalidate_existing_returns_true(self, session_mgr):
        s = session_mgr.create_session("user1")
        result = session_mgr.invalidate_session(s.token)
        assert result is True

    def test_invalidated_session_not_found(self, session_mgr):
        s = session_mgr.create_session("user1")
        session_mgr.invalidate_session(s.token)
        result = session_mgr.get_session(s.token)
        assert result is None

    def test_invalidate_nonexistent_returns_true(self, session_mgr):
        # UPDATE on 0 rows still succeeds
        result = session_mgr.invalidate_session("ghost-token")
        assert result is True


# ===========================================================================
# Tests: invalidate_user_sessions
# ===========================================================================

class TestInvalidateUserSessions:
    def test_invalidates_all_user_sessions(self, session_mgr):
        session_mgr.create_session("user1")
        session_mgr.create_session("user1")
        count = session_mgr.invalidate_user_sessions("user1")
        assert count >= 2

    def test_does_not_affect_other_user(self, session_mgr):
        session_mgr.create_session("user1")
        s2 = session_mgr.create_session("user2")
        session_mgr.invalidate_user_sessions("user1")
        # user2's session should still be valid
        result = session_mgr.get_session(s2.token)
        assert result is not None

    def test_no_sessions_returns_zero(self, session_mgr):
        count = session_mgr.invalidate_user_sessions("nobody")
        assert count == 0


# ===========================================================================
# Tests: get_user_sessions
# ===========================================================================

class TestGetUserSessions:
    def test_returns_active_sessions(self, session_mgr):
        session_mgr.create_session("user1")
        session_mgr.create_session("user1")
        sessions = session_mgr.get_user_sessions("user1")
        assert len(sessions) == 2

    def test_empty_for_new_user(self, session_mgr):
        sessions = session_mgr.get_user_sessions("nobody")
        assert sessions == []

    def test_does_not_include_other_users(self, session_mgr):
        session_mgr.create_session("user1")
        session_mgr.create_session("user2")
        sessions = session_mgr.get_user_sessions("user1")
        assert all(s.user_id == "user1" for s in sessions)

    def test_active_only_excludes_invalidated(self, session_mgr):
        s = session_mgr.create_session("user1")
        session_mgr.invalidate_session(s.token)
        sessions = session_mgr.get_user_sessions("user1", active_only=True)
        assert len(sessions) == 0

    def test_all_sessions_includes_inactive(self, session_mgr):
        s = session_mgr.create_session("user1")
        session_mgr.invalidate_session(s.token)
        sessions = session_mgr.get_user_sessions("user1", active_only=False)
        assert len(sessions) >= 1


# ===========================================================================
# Tests: cleanup_expired_sessions
# ===========================================================================

class TestCleanupExpiredSessions:
    def test_cleanup_fresh_sessions_returns_zero(self, session_mgr):
        session_mgr.create_session("user1")
        count = session_mgr.cleanup_expired_sessions()
        assert count == 0


# ===========================================================================
# Tests: get_session_logs
# ===========================================================================

class TestGetSessionLogs:
    def test_logs_created_on_session_create(self, session_mgr):
        s = session_mgr.create_session("user1")
        logs = session_mgr.get_session_logs(s.id)
        assert len(logs) >= 1

    def test_logs_created_on_refresh(self, session_mgr):
        s = session_mgr.create_session("user1")
        session_mgr.refresh_session(s.token)
        logs = session_mgr.get_session_logs(s.id)
        assert len(logs) >= 2

    def test_no_logs_for_unknown_session(self, session_mgr):
        logs = session_mgr.get_session_logs("nonexistent-id")
        assert logs == []

    def test_limit_applied(self, session_mgr):
        s = session_mgr.create_session("user1")
        # Create more log entries via refresh
        for _ in range(5):
            session_mgr.refresh_session(s.token)
        logs = session_mgr.get_session_logs(s.id, limit=3)
        assert len(logs) <= 3


# ===========================================================================
# Tests: get_session_manager singleton
# ===========================================================================

class TestGetSessionManagerSingleton:
    def test_returns_session_manager_instance(self):
        import services.session.manager as mod
        from database.connection import DatabaseConnection
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.executescript(_USERS_DDL)
        conn.commit()
        conn.close()
        db = DatabaseConnection(db_url=f"sqlite:///{path}")
        try:
            with patch("services.session.manager.get_database_connection", return_value=db):
                mod.session_manager = None
                mgr = get_session_manager()
                assert isinstance(mgr, SessionManager)
                mod.session_manager = None
        finally:
            os.unlink(path)
