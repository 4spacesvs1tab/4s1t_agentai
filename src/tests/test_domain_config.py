"""
Tests for kb.scheduling.domain_config (C1 coverage sprint).

Uses in-memory SQLite databases — no fakes or mocks needed because
all functions in domain_config accept an explicit db_path argument.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from datetime import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.scheduling.domain_config import _load_user_domains, _get_last_run


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _db_with_config(rows: list[tuple]) -> str:
    """Return path to a temp DB with kb_user_config populated."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE kb_user_config (
            user_id TEXT NOT NULL,
            domain TEXT NOT NULL,
            brief_frequency TEXT DEFAULT 'daily',
            brief_enabled INTEGER DEFAULT 1
        )
        """
    )
    conn.executemany(
        "INSERT INTO kb_user_config (user_id, domain, brief_frequency, brief_enabled) VALUES (?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()
    return path


def _db_with_cursors_and_accounts(
    cursors: list[tuple],
    accounts: list[tuple],
) -> str:
    """Return path to a temp DB with kb_ingestion_cursors and kb_accounts."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE kb_ingestion_cursors (
            user_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            platform TEXT NOT NULL,
            last_ingested_at TEXT NOT NULL,
            PRIMARY KEY (user_id, account_id, platform)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE kb_accounts (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            domains TEXT,
            active INTEGER DEFAULT 1
        )
        """
    )
    conn.executemany(
        "INSERT INTO kb_ingestion_cursors (user_id, account_id, platform, last_ingested_at) VALUES (?, ?, ?, ?)",
        cursors,
    )
    conn.executemany(
        "INSERT INTO kb_accounts (id, user_id, domains, active) VALUES (?, ?, ?, ?)",
        accounts,
    )
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# Tests: _load_user_domains
# ---------------------------------------------------------------------------

class TestLoadUserDomains:
    def test_returns_enabled_rows(self):
        """Returns rows where brief_enabled=1."""
        path = _db_with_config([
            ("user1", "domain_a", "daily", 1),
            ("user1", "domain_b", "weekly", 1),
        ])
        try:
            rows = _load_user_domains(path)
            assert len(rows) == 2
            domains = {r["domain"] for r in rows}
            assert domains == {"domain_a", "domain_b"}
        finally:
            os.unlink(path)

    def test_missing_table_returns_empty(self):
        """When kb_user_config does not exist, returns [] without raising."""
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _load_user_domains(path)
            assert result == []
        finally:
            os.unlink(path)

    def test_disabled_rows_excluded(self):
        """Only brief_enabled=1 rows are returned; disabled rows are filtered out."""
        path = _db_with_config([
            ("user1", "domain_a", "daily", 1),
            ("user1", "domain_b", "daily", 0),  # disabled
        ])
        try:
            rows = _load_user_domains(path)
            assert len(rows) == 1
            assert rows[0]["domain"] == "domain_a"
        finally:
            os.unlink(path)

    def test_row_keys_present(self):
        """Each returned row includes user_id, domain, brief_frequency, brief_enabled."""
        path = _db_with_config([("user1", "domain_a", "daily", 1)])
        try:
            rows = _load_user_domains(path)
            assert len(rows) == 1
            row = rows[0]
            assert "user_id" in row
            assert "domain" in row
            assert "brief_frequency" in row
            assert "brief_enabled" in row
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: _get_last_run
# ---------------------------------------------------------------------------

class TestGetLastRun:
    def test_no_cursor_returns_none(self):
        """No cursor entry for user/domain → returns None."""
        path = _db_with_cursors_and_accounts(cursors=[], accounts=[])
        try:
            result = _get_last_run(path, "user1", "domain_a")
            assert result is None
        finally:
            os.unlink(path)

    def test_cursor_row_returns_datetime(self):
        """Matching cursor row → returns a datetime with the correct date."""
        ts = "2026-01-15T12:00:00+00:00"
        path = _db_with_cursors_and_accounts(
            cursors=[("user1", "acc1", "fake", ts)],
            accounts=[("acc1", "user1", "domain_a", 1)],
        )
        try:
            result = _get_last_run(path, "user1", "domain_a")
            assert isinstance(result, datetime)
            assert result.year == 2026
            assert result.month == 1
            assert result.day == 15
        finally:
            os.unlink(path)

    def test_cross_domain_account_excluded(self):
        """Account spanning multiple domains (domain_a|domain_b) is excluded to prevent
        false 'just ran' signals for domain_b when domain_a was ingested."""
        ts = "2026-03-01T08:00:00+00:00"
        path = _db_with_cursors_and_accounts(
            cursors=[("user1", "acc1", "fake", ts)],
            # Account spans two domains — should be excluded from domain_a query
            accounts=[("acc1", "user1", "domain_a|domain_b", 1)],
        )
        try:
            result = _get_last_run(path, "user1", "domain_a")
            # Cross-domain account is excluded: domains column != 'domain_a' exactly
            assert result is None
        finally:
            os.unlink(path)

    def test_missing_tables_returns_none(self):
        """Missing tables → returns None without raising."""
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _get_last_run(path, "user1", "domain_a")
            assert result is None
        finally:
            os.unlink(path)
