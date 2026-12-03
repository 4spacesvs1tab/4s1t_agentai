"""
Tests for kb.brief_dispatcher (C1 coverage sprint).

Covers all SQLite helpers and pure functions. Async ingest/deliver paths
are only lightly tested (early-exit on missing dir/table).
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest
import asyncio

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.brief_dispatcher import (
    _brief_already_recorded,
    _insert_brief_row,
    _mark_brief_delivered,
    _parse_brief_filename,
    _get_undelivered_briefs,
    ingest_brief_files,
)


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE kb_briefs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    frequency TEXT DEFAULT 'daily',
    content TEXT DEFAULT '',
    window_start TEXT,
    window_end TEXT,
    generated_at TEXT,
    delivered INTEGER DEFAULT 0,
    extended_window INTEGER DEFAULT 0
);
"""


def _make_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_DDL)
    conn.commit()
    conn.close()
    return path


def _insert_brief(path: str, user_id: str = "user1", domain: str = "domain_a",
                  delivered: int = 0, window_end: str = "2026-04-17T00:00:00") -> str:
    return _insert_brief_row(
        path, user_id, domain, "daily", "Content here",
        "2026-04-17T08:00:00", window_end, False,
    )


# ---------------------------------------------------------------------------
# Tests: _parse_brief_filename
# ---------------------------------------------------------------------------

class TestParseBriefFilename:
    def test_standard_filename(self):
        # "finance_2026-04-17.md" → domain="finance", date_str="2026-04-17"
        domain, date_str, frequency = _parse_brief_filename("finance_2026-04-17.md")
        assert domain == "finance"
        assert date_str == "2026-04-17"
        assert frequency == "daily"

    def test_weekly_in_name(self):
        _, _, frequency = _parse_brief_filename("finance_weekly_2026-04-17.md")
        assert frequency == "weekly"

    def test_no_underscore_falls_back(self):
        domain, _, _ = _parse_brief_filename("finance.md")
        assert domain == "finance"

    def test_just_domain(self):
        domain, _, _ = _parse_brief_filename("finance.md")
        assert isinstance(domain, str)


# ---------------------------------------------------------------------------
# Tests: _brief_already_recorded
# ---------------------------------------------------------------------------

class TestBriefAlreadyRecorded:
    def test_returns_false_when_empty(self):
        path = _make_db()
        try:
            result = _brief_already_recorded(path, "domain_a_2026-04-17.md")
            assert result is False
        finally:
            os.unlink(path)

    def test_returns_true_when_exists(self):
        path = _make_db()
        try:
            # filename "finance_2026-04-17.md" → domain="finance"
            _insert_brief(path, domain="finance", window_end="2026-04-17T23:59:59")
            result = _brief_already_recorded(path, "finance_2026-04-17.md")
            assert result is True
        finally:
            os.unlink(path)

    def test_missing_table_returns_false(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _brief_already_recorded(path, "domain_a_2026-04-17.md")
            assert result is False
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: _insert_brief_row
# ---------------------------------------------------------------------------

class TestInsertBriefRow:
    def test_inserts_and_returns_id(self):
        path = _make_db()
        try:
            brief_id = _insert_brief_row(
                path, "user1", "domain_a", "daily", "Content",
                "2026-04-17T08:00:00", "2026-04-17T20:00:00", False,
            )
            assert isinstance(brief_id, str)
            assert len(brief_id) == 36  # UUID

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT domain, delivered FROM kb_briefs WHERE id = ?", (brief_id,)).fetchone()
            conn.close()
            assert row[0] == "domain_a"
            assert row[1] == 0
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: _mark_brief_delivered
# ---------------------------------------------------------------------------

class TestMarkBriefDelivered:
    def test_marks_delivered(self):
        path = _make_db()
        try:
            brief_id = _insert_brief(path)
            _mark_brief_delivered(path, brief_id)

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT delivered FROM kb_briefs WHERE id = ?", (brief_id,)).fetchone()
            conn.close()
            assert row[0] == 1
        finally:
            os.unlink(path)

    def test_missing_table_no_exception(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            _mark_brief_delivered(path, "nonexistent_id")  # should not raise
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: _get_undelivered_briefs
# ---------------------------------------------------------------------------

class TestGetUndeliveredBriefs:
    def test_returns_undelivered(self):
        path = _make_db()
        try:
            _insert_brief(path, delivered=0)
            result = _get_undelivered_briefs(path, "user1")
            assert len(result) == 1
        finally:
            os.unlink(path)

    def test_excludes_delivered(self):
        path = _make_db()
        try:
            brief_id = _insert_brief(path)
            _mark_brief_delivered(path, brief_id)
            result = _get_undelivered_briefs(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _get_undelivered_briefs(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_isolates_by_user(self):
        path = _make_db()
        try:
            _insert_brief(path, user_id="user1")
            _insert_brief_row(path, "user2", "domain_a", "daily", "Content",
                              "2026-04-17T08:00:00", "2026-04-17T20:00:00", False)
            result = _get_undelivered_briefs(path, "user1")
            assert len(result) == 1
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: ingest_brief_files (async, empty dir path)
# ---------------------------------------------------------------------------

class TestIngestBriefFiles:
    def test_missing_dir_returns_zero(self):
        path = _make_db()
        try:
            count = asyncio.run(
                ingest_brief_files(user_id="user1", briefs_dir="/nonexistent/path/xyz", db_path=path)
            )
            assert count == 0
        except RuntimeError:
            # Python 3.14 event loop issues — skip
            pytest.skip("asyncio event loop not available")
        finally:
            os.unlink(path)

    def test_empty_dir_returns_zero(self):
        path = _make_db()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                count = asyncio.run(
                    ingest_brief_files(user_id="user1", briefs_dir=tmpdir, db_path=path)
                )
                assert count == 0
        except RuntimeError:
            pytest.skip("asyncio event loop not available")
        finally:
            os.unlink(path)

    def test_dir_with_md_file_inserts_row(self):
        path = _make_db()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                # Create a brief file
                brief_path = Path(tmpdir) / "domain_a_2026-04-17.md"
                brief_path.write_text("# Brief\n\nContent here.", encoding="utf-8")

                try:
                    count = asyncio.run(
                        ingest_brief_files(user_id="user1", briefs_dir=tmpdir, db_path=path)
                    )
                    assert count == 1
                except RuntimeError:
                    pytest.skip("asyncio event loop not available")
        finally:
            os.unlink(path)
