"""
Tests for SQLite infrastructure repositories (C1 coverage sprint):
  - infrastructure.sqlite.sqlite_discovery_repository.SqliteDiscoveryRepository
  - infrastructure.sqlite.sqlite_account_repository.SqliteAccountRepository

Uses temporary SQLite DBs — no mocking, no network.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from infrastructure.sqlite.sqlite_discovery_repository import SqliteDiscoveryRepository
from infrastructure.sqlite.sqlite_account_repository import SqliteAccountRepository
from kb.discovery import DiscoveryCandidate
from kb.social_graph import KBAccount


# ---------------------------------------------------------------------------
# DDL helpers
# ---------------------------------------------------------------------------

_DISCOVERY_DDL = """
CREATE TABLE kb_discovery_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    candidate_name TEXT NOT NULL,
    candidate_handles TEXT DEFAULT '{}',
    discovered_via TEXT,
    evidence TEXT DEFAULT '[]',
    mention_count INTEGER DEFAULT 1,
    discovery_source TEXT DEFAULT 'ingestion',
    rationale TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT
);
CREATE TABLE kb_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    layer INTEGER DEFAULT 1,
    domains TEXT DEFAULT '',
    added_by TEXT DEFAULT 'manual',
    active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    aliases TEXT DEFAULT '{}'
);
CREATE TABLE kb_account_aliases (
    account_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_id TEXT NOT NULL,
    confidence REAL DEFAULT 0.8,
    verified INTEGER DEFAULT 0,
    PRIMARY KEY (account_id, platform)
);
CREATE TABLE kb_relations (
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    relation_type TEXT DEFAULT 'discovery',
    weight REAL DEFAULT 1.0,
    PRIMARY KEY (from_id, to_id)
);
"""


def _make_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_DISCOVERY_DDL)
    conn.commit()
    conn.close()
    return path


def _insert_candidate(path: str, *, user_id="user1", name="TestPerson",
                      status="pending", mention_count=1) -> int:
    conn = sqlite3.connect(path)
    cur = conn.execute(
        "INSERT INTO kb_discovery_queue (user_id, candidate_name, status, mention_count) VALUES (?,?,?,?)",
        (user_id, name, status, mention_count),
    )
    row_id = cur.lastrowid
    conn.commit()
    conn.close()
    return row_id


# ---------------------------------------------------------------------------
# Tests: SqliteDiscoveryRepository
# ---------------------------------------------------------------------------

class TestSqliteDiscoveryRepository:
    def test_find_pending_returns_candidates(self):
        path = _make_db()
        try:
            _insert_candidate(path, mention_count=3)
            repo = SqliteDiscoveryRepository(path)
            results = repo.find_pending("user1", min_mentions=1)
            assert len(results) == 1
            assert results[0].candidate_name == "TestPerson"
        finally:
            os.unlink(path)

    def test_find_pending_respects_min_mentions(self):
        path = _make_db()
        try:
            _insert_candidate(path, mention_count=1)
            repo = SqliteDiscoveryRepository(path)
            results = repo.find_pending("user1", min_mentions=3)
            assert results == []
        finally:
            os.unlink(path)

    def test_find_pending_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            repo = SqliteDiscoveryRepository(path)
            assert repo.find_pending("user1") == []
        finally:
            os.unlink(path)

    def test_find_all_returns_all_statuses(self):
        path = _make_db()
        try:
            _insert_candidate(path, name="PendingPerson", status="pending")
            _insert_candidate(path, name="ApprovedPerson", status="approved")
            repo = SqliteDiscoveryRepository(path)
            results = repo.find_all("user1")
            assert len(results) == 2
        finally:
            os.unlink(path)

    def test_find_all_with_status_filter(self):
        path = _make_db()
        try:
            _insert_candidate(path, name="P1", status="pending")
            _insert_candidate(path, name="A1", status="approved")
            repo = SqliteDiscoveryRepository(path)
            results = repo.find_all("user1", status="pending")
            assert len(results) == 1
            assert results[0].candidate_name == "P1"
        finally:
            os.unlink(path)

    def test_find_by_id_returns_candidate(self):
        path = _make_db()
        try:
            row_id = _insert_candidate(path)
            repo = SqliteDiscoveryRepository(path)
            result = repo.find_by_id(row_id, "user1")
            assert result is not None
            assert result.id == row_id
        finally:
            os.unlink(path)

    def test_find_by_id_wrong_user_returns_none(self):
        path = _make_db()
        try:
            row_id = _insert_candidate(path, user_id="user1")
            repo = SqliteDiscoveryRepository(path)
            result = repo.find_by_id(row_id, "user2")
            assert result is None
        finally:
            os.unlink(path)

    def test_set_status_updates_row(self):
        path = _make_db()
        try:
            row_id = _insert_candidate(path)
            repo = SqliteDiscoveryRepository(path)
            repo.set_status(row_id, "user1", "approved", "2026-04-17T00:00:00")

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT status FROM kb_discovery_queue WHERE id = ?", (row_id,)).fetchone()
            conn.close()
            assert row[0] == "approved"
        finally:
            os.unlink(path)

    def test_insert_candidate_adds_row(self):
        path = _make_db()
        try:
            repo = SqliteDiscoveryRepository(path)
            repo.insert_candidate(
                user_id="user1",
                name="NewPerson",
                handles={"twitter": "@newperson"},
                discovered_via="acc1",
                evidence=["http://example.com"],
                rationale="Frequent mention",
            )
            conn = sqlite3.connect(path)
            row = conn.execute("SELECT candidate_name FROM kb_discovery_queue").fetchone()
            conn.close()
            assert row is not None
            assert row[0] == "NewPerson"
        finally:
            os.unlink(path)

    def test_update_candidate_updates_mention_count(self):
        path = _make_db()
        try:
            row_id = _insert_candidate(path, mention_count=1)
            repo = SqliteDiscoveryRepository(path)
            repo.update_candidate(row_id, mention_count=3, evidence=[], handles={}, rationale=None)

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT mention_count FROM kb_discovery_queue WHERE id = ?", (row_id,)).fetchone()
            conn.close()
            assert row[0] == 3
        finally:
            os.unlink(path)

    def test_create_account_with_aliases(self):
        path = _make_db()
        try:
            repo = SqliteDiscoveryRepository(path)
            repo.create_account_with_aliases(
                account_id="acc_new",
                user_id="user1",
                display_name="New Source",
                domains="domain_a",
                aliases={"twitter": "newsource"},
            )
            conn = sqlite3.connect(path)
            row = conn.execute("SELECT display_name FROM kb_accounts WHERE id = 'acc_new'").fetchone()
            conn.close()
            assert row is not None
            assert row[0] == "New Source"
        finally:
            os.unlink(path)

    def test_find_active_account_by_handle_returns_none_when_missing(self):
        path = _make_db()
        try:
            repo = SqliteDiscoveryRepository(path)
            result = repo.find_active_account_by_handle("user1", "twitter", "nonexistent")
            assert result is None
        finally:
            os.unlink(path)

    def test_find_candidate_by_name_returns_none_when_missing(self):
        path = _make_db()
        try:
            repo = SqliteDiscoveryRepository(path)
            result = repo.find_candidate_by_name("user1", "nonexistent_xyz")
            assert result is None
        finally:
            os.unlink(path)

    def test_insert_discovered_via_relation(self):
        path = _make_db()
        try:
            repo = SqliteDiscoveryRepository(path)
            # Just verify it doesn't raise
            repo.insert_discovered_via_relation("acc1", "acc2")
        finally:
            os.unlink(path)

    def test_merge_aliases_into_account(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_accounts (id, user_id, display_name) VALUES ('acc1', 'user1', 'Source')"
            )
            conn.commit()
            conn.close()

            repo = SqliteDiscoveryRepository(path)
            # Should not raise
            repo.merge_aliases_into_account("acc1", {"twitter": "source_handle"})
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: SqliteAccountRepository
# ---------------------------------------------------------------------------

class TestSqliteAccountRepository:
    def test_find_active_by_user_returns_accounts(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_accounts (id, user_id, display_name, active) VALUES ('acc1', 'user1', 'Source A', 1)"
            )
            conn.commit()
            conn.close()

            repo = SqliteAccountRepository(path)
            accounts = repo.find_active_by_user("user1")
            assert len(accounts) == 1
            assert accounts[0].id == "acc1"
        finally:
            os.unlink(path)

    def test_find_active_by_user_excludes_inactive(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_accounts (id, user_id, display_name, active) VALUES ('acc2', 'user1', 'Source B', 0)"
            )
            conn.commit()
            conn.close()

            repo = SqliteAccountRepository(path)
            accounts = repo.find_active_by_user("user1")
            assert accounts == []
        finally:
            os.unlink(path)

    def test_find_active_by_user_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            repo = SqliteAccountRepository(path)
            assert repo.find_active_by_user("user1") == []
        finally:
            os.unlink(path)

    def test_deactivate_account(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_accounts (id, user_id, display_name, active) VALUES ('acc1', 'user1', 'Source', 1)"
            )
            conn.commit()
            conn.close()

            repo = SqliteAccountRepository(path)
            result = repo.deactivate("acc1", "user1")
            assert result is True

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT active FROM kb_accounts WHERE id = 'acc1'").fetchone()
            conn.close()
            assert row[0] == 0
        finally:
            os.unlink(path)

    def test_update_fields(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_accounts (id, user_id, display_name, active) VALUES ('acc1', 'user1', 'Old Name', 1)"
            )
            conn.commit()
            conn.close()

            repo = SqliteAccountRepository(path)
            result = repo.update_fields("acc1", "user1", {"display_name": "New Name"})
            assert result is True

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT display_name FROM kb_accounts WHERE id = 'acc1'").fetchone()
            conn.close()
            assert row[0] == "New Name"
        finally:
            os.unlink(path)

    def test_find_filtered_returns_list(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_accounts (id, user_id, display_name, layer, active) VALUES ('acc1', 'user1', 'S', 1, 1)"
            )
            conn.commit()
            conn.close()

            repo = SqliteAccountRepository(path)
            rows = repo.find_filtered("user1")
            assert isinstance(rows, list)
        finally:
            os.unlink(path)

    def test_find_relations_by_account_ids(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute("INSERT INTO kb_relations (from_id, to_id) VALUES ('acc1', 'acc2')")
            conn.commit()
            conn.close()

            repo = SqliteAccountRepository(path)
            rels = repo.find_relations_by_account_ids(["acc1"])
            assert isinstance(rels, list)
        finally:
            os.unlink(path)
