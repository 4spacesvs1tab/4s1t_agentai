"""
Tests for SQLite infrastructure + domain services (C1 coverage sprint):
  - infrastructure.sqlite.sqlite_alert_repository.SqliteAlertRepository
  - kb.snapshot_service.SnapshotService
  - kb.brief_config.BriefConfigService

All tests use temporary SQLite file DBs (UPSERT needs a real file, not :memory:).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from infrastructure.sqlite.sqlite_alert_repository import SqliteAlertRepository
from kb.alert_engine import KBAlert, AlertMatch
from kb.snapshot_service import SnapshotService
from kb.brief_config import BriefConfig, BriefConfigService


# ---------------------------------------------------------------------------
# DB setup helpers
# ---------------------------------------------------------------------------

_ALERT_DDL = """
CREATE TABLE kb_alerts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    query TEXT NOT NULL,
    query_embedding TEXT,
    domain_filter TEXT,
    account_filter TEXT,
    similarity_threshold REAL DEFAULT 0.85,
    active INTEGER DEFAULT 1,
    created_at TEXT,
    last_triggered_at TEXT
);
CREATE TABLE kb_alert_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    source_url TEXT DEFAULT '',
    account_id TEXT DEFAULT '',
    domain TEXT DEFAULT '',
    similarity REAL NOT NULL,
    matched_at TEXT,
    delivered INTEGER DEFAULT 0,
    delivered_at TEXT
);
"""

_SNAPSHOT_DDL = """
CREATE TABLE kb_snapshots (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    topic_query TEXT NOT NULL,
    summary TEXT NOT NULL,
    source_ids TEXT,
    snapshot_at TEXT NOT NULL,
    session_id TEXT
);
"""

_BRIEF_CONFIG_DDL = """
CREATE TABLE kb_user_config (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    brief_enabled INTEGER DEFAULT 1,
    brief_frequency TEXT DEFAULT 'daily',
    brief_time TEXT DEFAULT '08:00',
    brief_min_items INTEGER DEFAULT 3,
    brief_extend_factor INTEGER DEFAULT 2,
    brief_days TEXT,
    UNIQUE(user_id, domain)
);
"""


def _make_temp_db(ddl: str) -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(ddl)
    conn.commit()
    conn.close()
    return path


def _make_alert(alert_id: str = "alert1") -> KBAlert:
    return KBAlert(
        id=alert_id,
        user_id="user1",
        query="test query",
        query_embedding=[1.0, 0.0, 0.0],
        domain_filter=None,
        account_filter=None,
        similarity_threshold=0.8,
        active=True,
    )


def _make_match(alert_id: str = "alert1") -> AlertMatch:
    return AlertMatch(
        alert_id=alert_id,
        user_id="user1",
        chunk_id="chunk1",
        source_url="http://example.com",
        account_id="acc1",
        domain="domain_a",
        similarity=0.95,
    )


# ---------------------------------------------------------------------------
# Tests: SqliteAlertRepository
# ---------------------------------------------------------------------------

class TestSqliteAlertRepository:
    def test_save_and_find_active_by_user(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            alert = _make_alert()
            repo.save(alert, created_at="2026-04-17T00:00:00")

            alerts = repo.find_active_by_user("user1")
            assert len(alerts) == 1
            assert alerts[0].id == "alert1"
            assert alerts[0].query == "test query"
        finally:
            os.unlink(path)

    def test_find_active_by_user_returns_empty_for_unknown_user(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            alerts = repo.find_active_by_user("unknown_user")
            assert alerts == []
        finally:
            os.unlink(path)

    def test_delete_deactivates_alert(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            alert = _make_alert()
            repo.save(alert, created_at="2026-04-17T00:00:00")
            repo.delete("alert1")

            alerts = repo.find_active_by_user("user1")
            assert alerts == []  # deactivated
        finally:
            os.unlink(path)

    def test_record_match_inserts_row(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            alert = _make_alert()
            repo.save(alert, created_at="2026-04-17T00:00:00")
            match = _make_match()
            repo.record_match(match)

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT * FROM kb_alert_matches").fetchone()
            conn.close()
            assert row is not None
        finally:
            os.unlink(path)

    def test_find_pending_matches_returns_rows(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            alert = _make_alert()
            repo.save(alert, created_at="2026-04-17T00:00:00")
            repo.record_match(_make_match())

            pending = repo.find_pending_matches("user1")
            assert len(pending) == 1
            assert pending[0]["chunk_id"] == "chunk1"
        finally:
            os.unlink(path)

    def test_mark_matches_delivered(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            alert = _make_alert()
            repo.save(alert, created_at="2026-04-17T00:00:00")
            repo.record_match(_make_match())

            # Get the match id
            conn = sqlite3.connect(path)
            row_id = conn.execute("SELECT id FROM kb_alert_matches").fetchone()[0]
            conn.close()

            repo.mark_matches_delivered([row_id])

            # Should no longer be pending
            pending = repo.find_pending_matches("user1")
            assert pending == []
        finally:
            os.unlink(path)

    def test_mark_matches_delivered_empty_list_no_error(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            repo.mark_matches_delivered([])  # should not raise
        finally:
            os.unlink(path)

    def test_find_active_by_user_with_domain_filter(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            alert = KBAlert(
                id="alert2",
                user_id="user1",
                query="filtered query",
                query_embedding=[0.5, 0.5, 0.0],
                domain_filter=["finance"],
                account_filter=["acc1"],
                similarity_threshold=0.85,
                active=True,
            )
            repo.save(alert, created_at="2026-04-17T00:00:00")

            alerts = repo.find_active_by_user("user1")
            assert len(alerts) == 1
            assert alerts[0].domain_filter == ["finance"]
            assert alerts[0].account_filter == ["acc1"]
        finally:
            os.unlink(path)

    def test_find_active_by_user_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            repo = SqliteAlertRepository(path)
            result = repo.find_active_by_user("user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_find_pending_matches_empty_table(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            repo = SqliteAlertRepository(path)
            result = repo.find_pending_matches("user1")
            assert result == []
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: SnapshotService
# ---------------------------------------------------------------------------

class TestSnapshotService:
    def test_save_and_get_by_topic(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic about X", "Summary of X")
            assert snap_id is not None

            rows = svc.get_by_topic("user1", "topic about X")
            assert len(rows) == 1
            assert rows[0]["summary"] == "Summary of X"
        finally:
            os.unlink(path)

    def test_get_by_topic_case_insensitive(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "Topic About X", "Summary")

            rows = svc.get_by_topic("user1", "topic about x")
            assert len(rows) == 1
        finally:
            os.unlink(path)

    def test_get_by_topic_empty(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            svc = SnapshotService(db_path=path)
            rows = svc.get_by_topic("user1", "nonexistent topic")
            assert rows == []
        finally:
            os.unlink(path)

    def test_get_all_returns_index(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "topic A", "Summary A")
            svc.save("user1", "topic B", "Summary B")

            rows = svc.get_all("user1")
            assert len(rows) == 2
        finally:
            os.unlink(path)

    def test_get_all_different_user_isolated(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user2", "topic X", "Summary")

            rows = svc.get_all("user1")
            assert rows == []
        finally:
            os.unlink(path)

    def test_get_by_topic_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            svc = SnapshotService(db_path=path)
            result = svc.get_by_topic("user1", "topic")
            assert result == []
        finally:
            os.unlink(path)

    def test_compare_with_one_snapshot_returns_none(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "topic Z", "Only snapshot.")
            result = svc.compare("user1", "topic Z", api_key="test_key")
            # Only one snapshot — returns None (needs 2 to diff)
            assert result is None
        finally:
            os.unlink(path)

    def test_compare_no_snapshots_returns_none(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            svc = SnapshotService(db_path=path)
            result = svc.compare("user1", "nonexistent topic", api_key="test_key")
            assert result is None
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: BriefConfigService
# ---------------------------------------------------------------------------

class TestBriefConfigService:
    def test_get_returns_defaults_when_no_row(self):
        path = _make_temp_db(_BRIEF_CONFIG_DDL)
        try:
            svc = BriefConfigService(db_path=path)
            cfg = svc.get("user1", "domain_a")
            assert isinstance(cfg, BriefConfig)
            assert cfg.brief_frequency == "daily"
            assert cfg.brief_enabled is True
        finally:
            os.unlink(path)

    def test_update_creates_row_and_update_reads_it(self):
        path = _make_temp_db(_BRIEF_CONFIG_DDL)
        try:
            svc = BriefConfigService(db_path=path)
            svc.update("user1", "domain_a", brief_frequency="weekly")
            cfg = svc.get("user1", "domain_a")
            assert cfg.brief_frequency == "weekly"
        finally:
            os.unlink(path)

    def test_update_no_valid_kwargs_no_error(self):
        path = _make_temp_db(_BRIEF_CONFIG_DDL)
        try:
            svc = BriefConfigService(db_path=path)
            svc.update("user1", "domain_a", unknown_field="value")  # should silently skip
        finally:
            os.unlink(path)

    def test_get_window_extension_returns_tuple(self):
        path = _make_temp_db(_BRIEF_CONFIG_DDL)
        try:
            svc = BriefConfigService(db_path=path)
            min_items, factor = svc.get_window_extension("user1", "domain_a")
            assert isinstance(min_items, int)
            assert isinstance(factor, int)
        finally:
            os.unlink(path)

    def test_brief_config_post_init_defaults_days(self):
        cfg = BriefConfig(
            user_id="user1",
            domain="domain_a",
            brief_enabled=True,
            brief_frequency="daily",
            brief_time="08:00",
            brief_min_items=3,
            brief_extend_factor=2,
            brief_days=None,
        )
        assert cfg.brief_days == []

    def test_get_missing_table_returns_defaults(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            svc = BriefConfigService(db_path=path)
            cfg = svc.get("user1", "domain_a")
            assert cfg.brief_frequency == "daily"  # fallback default
        finally:
            os.unlink(path)

    def test_update_then_get_brief_enabled(self):
        path = _make_temp_db(_BRIEF_CONFIG_DDL)
        try:
            svc = BriefConfigService(db_path=path)
            svc.update("user1", "domain_a", brief_enabled=0)
            cfg = svc.get("user1", "domain_a")
            assert cfg.brief_enabled is False
        finally:
            os.unlink(path)
