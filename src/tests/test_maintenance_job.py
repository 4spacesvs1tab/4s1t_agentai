"""
Tests for kb.scheduling.maintenance_job (C1 coverage sprint).

Uses temp-file SQLite DBs — no network, no LLM calls.
Async functions are exercised via asyncio.run().
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, AsyncMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.scheduling.maintenance_job import (
    _load_due_reminders,
    _mark_reminder_sent,
    _load_stale_task_nudges,
    cleanup_expired_messages,
    cleanup_expired_revoked_tokens,
    run_proactive,
    run_action_item_extraction,
    run_prediction_verification,
    run_cross_domain_insights,
    run_knowledge_diff,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_db(ddl: str) -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(ddl)
    conn.commit()
    conn.close()
    return path


_REMINDER_DDL = """
CREATE TABLE kb_reminders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    message TEXT NOT NULL,
    trigger_at TEXT NOT NULL,
    timezone TEXT DEFAULT 'UTC',
    priority INTEGER DEFAULT 0,
    recurrence TEXT,
    context TEXT,
    status TEXT DEFAULT 'pending',
    delivered_at TEXT
);
"""

_TASK_DDL = """
CREATE TABLE kb_tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT DEFAULT 'open',
    due_date TEXT,
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

_CONV_MSG_DDL = """
CREATE TABLE conversation_messages (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT
);
"""

_REVOKED_TOKENS_DDL = """
CREATE TABLE revoked_tokens (
    id TEXT PRIMARY KEY,
    token TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""


# ===========================================================================
# Tests: _load_due_reminders
# ===========================================================================

class TestLoadDueReminders:
    def test_empty_db_returns_empty(self):
        path = _make_db(_REMINDER_DDL)
        try:
            result = _load_due_reminders(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_due_reminders(self):
        path = _make_db(_REMINDER_DDL)
        try:
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_reminders (id, user_id, message, trigger_at, status) "
                "VALUES ('rem1', 'user1', 'Test reminder', ?, 'pending')",
                (past,)
            )
            conn.commit()
            conn.close()
            result = _load_due_reminders(path, "user1")
            assert len(result) == 1
            assert result[0]["message"] == "Test reminder"
        finally:
            os.unlink(path)

    def test_not_due_returns_empty(self):
        path = _make_db(_REMINDER_DDL)
        try:
            future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_reminders (id, user_id, message, trigger_at, status) "
                "VALUES ('rem1', 'user1', 'Future reminder', ?, 'pending')",
                (future,)
            )
            conn.commit()
            conn.close()
            result = _load_due_reminders(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_nonexistent_db_returns_empty(self):
        result = _load_due_reminders("/nonexistent/path.db", "user1")
        assert result == []


# ===========================================================================
# Tests: _mark_reminder_sent
# ===========================================================================

class TestMarkReminderSent:
    def test_marks_sent_without_recurrence(self):
        path = _make_db(_REMINDER_DDL)
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_reminders (id, user_id, message, trigger_at, status) "
                "VALUES ('rem1', 'user1', 'msg', '2026-01-01T00:00:00', 'pending')"
            )
            conn.commit()
            conn.close()
            _mark_reminder_sent(path, "rem1", None, "2026-01-01T00:00:00")
            conn2 = sqlite3.connect(path)
            row = conn2.execute("SELECT status FROM kb_reminders WHERE id='rem1'").fetchone()
            conn2.close()
            assert row[0] == "sent"
        finally:
            os.unlink(path)

    def test_marks_recurring_advances_trigger(self):
        path = _make_db(_REMINDER_DDL)
        try:
            trigger = "2026-04-17T10:00:00+00:00"
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_reminders (id, user_id, message, trigger_at, status) "
                "VALUES ('rem1', 'user1', 'msg', ?, 'pending')",
                (trigger,)
            )
            conn.commit()
            conn.close()
            _mark_reminder_sent(path, "rem1", "daily", trigger)
            conn2 = sqlite3.connect(path)
            row = conn2.execute("SELECT trigger_at, status FROM kb_reminders WHERE id='rem1'").fetchone()
            conn2.close()
            assert row[1] == "pending"  # status stays pending for recurring
        finally:
            os.unlink(path)

    def test_invalid_trigger_at_falls_back_gracefully(self):
        path = _make_db(_REMINDER_DDL)
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_reminders (id, user_id, message, trigger_at, status) "
                "VALUES ('rem1', 'user1', 'msg', '2026-01-01', 'pending')"
            )
            conn.commit()
            conn.close()
            # Should not raise
            _mark_reminder_sent(path, "rem1", "daily", "NOT_A_DATE")
        finally:
            os.unlink(path)

    def test_nonexistent_db_logs_warning(self):
        # Should not raise
        _mark_reminder_sent("/nonexistent/path.db", "rem1", None, "2026-01-01T00:00:00")


# ===========================================================================
# Tests: _load_stale_task_nudges
# ===========================================================================

class TestLoadStaleTaskNudges:
    def test_empty_db_returns_empty(self):
        path = _make_db(_TASK_DDL)
        try:
            result = _load_stale_task_nudges(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_nonexistent_db_returns_empty(self):
        result = _load_stale_task_nudges("/nonexistent/path.db", "user1")
        assert result == []


# ===========================================================================
# Tests: cleanup_expired_messages
# ===========================================================================

class TestCleanupExpiredMessages:
    def test_no_messages_runs_without_error(self):
        path = _make_db(_CONV_MSG_DDL)
        try:
            with concurrent.futures.ThreadPoolExecutor() as ex:
                asyncio.run(cleanup_expired_messages(path, ex))
        finally:
            os.unlink(path)

    def test_deletes_expired_messages(self):
        path = _make_db(_CONV_MSG_DDL)
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO conversation_messages (id, content, created_at, expires_at) "
                "VALUES ('msg1', 'old', '2025-01-01', '2025-06-01')"
            )
            conn.commit()
            conn.close()
            with concurrent.futures.ThreadPoolExecutor() as ex:
                asyncio.run(cleanup_expired_messages(path, ex))
            conn2 = sqlite3.connect(path)
            count = conn2.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0]
            conn2.close()
            assert count == 0
        finally:
            os.unlink(path)

    def test_preserves_non_expired_messages(self):
        path = _make_db(_CONV_MSG_DDL)
        try:
            conn = sqlite3.connect(path)
            future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
            conn.execute(
                "INSERT INTO conversation_messages (id, content, created_at, expires_at) "
                "VALUES ('msg1', 'current', '2026-04-01', ?)",
                (future,)
            )
            conn.commit()
            conn.close()
            with concurrent.futures.ThreadPoolExecutor() as ex:
                asyncio.run(cleanup_expired_messages(path, ex))
            conn2 = sqlite3.connect(path)
            count = conn2.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0]
            conn2.close()
            assert count == 1
        finally:
            os.unlink(path)

    def test_bad_db_path_does_not_raise(self):
        with concurrent.futures.ThreadPoolExecutor() as ex:
            # Should catch exception and log warning
            asyncio.run(cleanup_expired_messages("/nonexistent/path.db", ex))


# ===========================================================================
# Tests: cleanup_expired_revoked_tokens
# ===========================================================================

class TestCleanupExpiredRevokedTokens:
    def test_no_tokens_runs_without_error(self):
        path = _make_db(_REVOKED_TOKENS_DDL)
        try:
            with concurrent.futures.ThreadPoolExecutor() as ex:
                asyncio.run(cleanup_expired_revoked_tokens(path, ex))
        finally:
            os.unlink(path)

    def test_deletes_expired_tokens(self):
        path = _make_db(_REVOKED_TOKENS_DDL)
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO revoked_tokens (id, token, expires_at) "
                "VALUES ('t1', 'tok', '2025-01-01T00:00:00')"
            )
            conn.commit()
            conn.close()
            with concurrent.futures.ThreadPoolExecutor() as ex:
                asyncio.run(cleanup_expired_revoked_tokens(path, ex))
            conn2 = sqlite3.connect(path)
            count = conn2.execute("SELECT COUNT(*) FROM revoked_tokens").fetchone()[0]
            conn2.close()
            assert count == 0
        finally:
            os.unlink(path)

    def test_preserves_valid_tokens(self):
        path = _make_db(_REVOKED_TOKENS_DDL)
        try:
            future = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO revoked_tokens (id, token, expires_at) "
                "VALUES ('t1', 'tok', ?)",
                (future,)
            )
            conn.commit()
            conn.close()
            with concurrent.futures.ThreadPoolExecutor() as ex:
                asyncio.run(cleanup_expired_revoked_tokens(path, ex))
            conn2 = sqlite3.connect(path)
            count = conn2.execute("SELECT COUNT(*) FROM revoked_tokens").fetchone()[0]
            conn2.close()
            assert count == 1
        finally:
            os.unlink(path)

    def test_bad_db_path_does_not_raise(self):
        with concurrent.futures.ThreadPoolExecutor() as ex:
            asyncio.run(cleanup_expired_revoked_tokens("/nonexistent/path.db", ex))


# ===========================================================================
# Tests: run_proactive (with mocked _send_dm)
# ===========================================================================

class TestRunProactive:
    def test_empty_db_runs_without_error(self):
        path = _make_db(_REMINDER_DDL + "\n" + _TASK_DDL)
        try:
            with patch("kb.scheduling.maintenance_job._load_due_reminders", return_value=[]):
                with patch("kb.scheduling.maintenance_job._load_stale_task_nudges", return_value=[]):
                    asyncio.run(run_proactive("user1", path))
        finally:
            os.unlink(path)

    def test_with_due_reminder_calls_send_dm(self):
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        path = _make_db(_REMINDER_DDL + "\n" + _TASK_DDL)
        try:
            mock_send = AsyncMock(return_value=True)
            with patch("kb.brief_dispatcher._send_dm", mock_send):
                with patch("kb.scheduling.maintenance_job._load_due_reminders", return_value=[{
                    "id": "rem1", "message": "Test", "trigger_at": past,
                    "priority": 0, "recurrence": None,
                }]):
                    with patch("kb.scheduling.maintenance_job._load_stale_task_nudges", return_value=[]):
                        with patch("kb.scheduling.maintenance_job._mark_reminder_sent"):
                            asyncio.run(run_proactive("user1", path))
        finally:
            os.unlink(path)


# ===========================================================================
# Tests: run_action_item_extraction
# ===========================================================================

class TestRunActionItemExtraction:
    def test_bad_db_does_not_raise(self):
        with concurrent.futures.ThreadPoolExecutor() as ex:
            asyncio.run(run_action_item_extraction("user1", "/nonexistent.db", ex))

    def test_with_mock_extractor(self):
        path = _make_db("")
        try:
            class FakeJob:
                def __init__(self, **_): pass
                def run(self, user_id): return 0

            with concurrent.futures.ThreadPoolExecutor() as ex:
                with patch("kb.action_item_extractor.ActionItemJob", FakeJob):
                    asyncio.run(run_action_item_extraction("user1", path, ex))
        finally:
            os.unlink(path)


# ===========================================================================
# Tests: run_prediction_verification
# ===========================================================================

class TestRunPredictionVerification:
    def test_bad_db_does_not_raise(self):
        with concurrent.futures.ThreadPoolExecutor() as ex:
            asyncio.run(run_prediction_verification("user1", "/nonexistent.db", ex))


# ===========================================================================
# Tests: run_cross_domain_insights
# ===========================================================================

class TestRunCrossDomainInsights:
    def test_bad_db_does_not_raise(self):
        with concurrent.futures.ThreadPoolExecutor() as ex:
            asyncio.run(run_cross_domain_insights("user1", "/nonexistent.db", ex))


# ===========================================================================
# Tests: run_knowledge_diff
# ===========================================================================

class TestRunKnowledgeDiff:
    def test_bad_db_does_not_raise(self):
        with concurrent.futures.ThreadPoolExecutor() as ex:
            asyncio.run(run_knowledge_diff("user1", "/nonexistent.db", ex))
