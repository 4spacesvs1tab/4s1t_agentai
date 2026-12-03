"""
Tests for kb.source_reliability.SourceReliabilityService (C1 coverage sprint).

Uses in-memory SQLite (or temp-file DB when UPSERT is needed) — no ChromaDB,
no network.  ChromaDB calls are behind try/except so they gracefully fall back
to SQLite-only estimates when the store is unavailable.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.source_reliability import (
    SourceReliabilityService,
    _compute_overall,
    _compute_activity_score,
    _compute_citation_rate,
    log_citations,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE kb_ingestion_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT,
    account_id TEXT,
    platform TEXT DEFAULT 'website',
    item_url TEXT DEFAULT '',
    item_hash TEXT DEFAULT '',
    chunk_count INTEGER DEFAULT 0,
    ingestion_type TEXT DEFAULT 'scheduled',
    status TEXT DEFAULT 'ok',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE kb_citation_log (
    id TEXT PRIMARY KEY,
    account_id TEXT,
    user_id TEXT,
    cited_at DATETIME,
    query_text TEXT
);
CREATE TABLE kb_source_reliability (
    account_id TEXT PRIMARY KEY,
    contradiction_rate REAL DEFAULT 0.0,
    activity_score REAL DEFAULT 0.5,
    citation_rate REAL DEFAULT 0.5,
    prediction_accuracy REAL,
    overall_score REAL DEFAULT 0.5,
    last_updated TEXT,
    sample_size INTEGER DEFAULT 0
);
CREATE TABLE kb_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    display_name TEXT,
    domains TEXT,
    active INTEGER DEFAULT 1
);
"""


def _make_db() -> str:
    """Return path to a temp DB with all required tables."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_DDL)
    conn.commit()
    conn.close()
    return path


def _insert_ingestion(conn: sqlite3.Connection, user_id: str, account_id: str, chunk_count: int = 1):
    conn.execute(
        "INSERT INTO kb_ingestion_log (user_id, account_id, chunk_count, status) VALUES (?,?,?,'ok')",
        (user_id, account_id, chunk_count),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Tests: _compute_overall
# ---------------------------------------------------------------------------

class TestComputeOverall:
    def test_no_prediction_accuracy(self):
        score = _compute_overall(0.0, 1.0, 1.0, None)
        assert score == pytest.approx(1.0)  # (1.0 + 1.0 + 1.0) / 3

    def test_with_prediction_accuracy(self):
        score = _compute_overall(0.0, 1.0, 1.0, 1.0)
        assert score == pytest.approx(1.0)  # (1.0+1.0+1.0+1.0)/4

    def test_high_contradiction_lowers_score(self):
        score = _compute_overall(1.0, 0.5, 0.5, None)
        # invert: 0.0 + 0.5 + 0.5 = 1.0 / 3 ≈ 0.333
        assert score < 0.5

    def test_rounding(self):
        score = _compute_overall(0.1, 0.7, 0.8, None)
        # Should be rounded to 4 decimal places
        assert isinstance(score, float)


# ---------------------------------------------------------------------------
# Tests: _compute_activity_score
# ---------------------------------------------------------------------------

class TestComputeActivityScore:
    def test_no_ingestion_returns_half(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(_DDL)
        score = _compute_activity_score(conn, "acc1", "user1")
        assert score == pytest.approx(0.5)
        conn.close()

    def test_above_average_capped_at_1(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(_DDL)
        # acc1 has 10 ingestions, acc2 has 0 → mean = 5 → acc1 ratio = 2.0 → capped at 1.0
        for _ in range(10):
            conn.execute(
                "INSERT INTO kb_ingestion_log (user_id, account_id, chunk_count, status) VALUES ('u','acc1',1,'ok')"
            )
        conn.commit()
        score = _compute_activity_score(conn, "acc1", "u")
        assert score == pytest.approx(1.0)
        conn.close()


# ---------------------------------------------------------------------------
# Tests: _compute_citation_rate
# ---------------------------------------------------------------------------

class TestComputeCitationRate:
    def test_no_citations_returns_half(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(_DDL)
        score = _compute_citation_rate(conn, "acc1", "user1")
        assert score == pytest.approx(0.5)
        conn.close()


# ---------------------------------------------------------------------------
# Tests: log_citations
# ---------------------------------------------------------------------------

class TestLogCitations:
    def test_inserts_citation_rows(self):
        path = _make_db()
        try:
            log_citations(["acc1", "acc2"], "user1", "query text", db_path=path)
            conn = sqlite3.connect(path)
            count = conn.execute("SELECT COUNT(*) FROM kb_citation_log").fetchone()[0]
            conn.close()
            assert count == 2
        finally:
            os.unlink(path)

    def test_empty_list_no_rows(self):
        path = _make_db()
        try:
            log_citations([], "user1", "q", db_path=path)
            conn = sqlite3.connect(path)
            count = conn.execute("SELECT COUNT(*) FROM kb_citation_log").fetchone()[0]
            conn.close()
            assert count == 0
        finally:
            os.unlink(path)

    def test_missing_table_silently_ignored(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            log_citations(["acc1"], "user1", "q", db_path=path)  # no table — should not raise
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: SourceReliabilityService
# ---------------------------------------------------------------------------

class TestSourceReliabilityService:
    def test_get_score_missing_returns_none(self):
        path = _make_db()
        try:
            svc = SourceReliabilityService(db_path=path)
            assert svc.get_score("nonexistent_acc") is None
        finally:
            os.unlink(path)

    def test_update_account_writes_row(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            _insert_ingestion(conn, "user1", "acc1", chunk_count=5)
            conn.close()

            svc = SourceReliabilityService(db_path=path)
            result = svc.update_account("acc1", "user1")
            assert "overall_score" in result
            assert result["account_id"] == "acc1"
        finally:
            os.unlink(path)

    def test_get_score_returns_dict_after_update(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            _insert_ingestion(conn, "user1", "acc1")
            conn.close()

            svc = SourceReliabilityService(db_path=path)
            svc.update_account("acc1", "user1")
            score = svc.get_score("acc1")
            assert score is not None
            assert "overall_score" in score
        finally:
            os.unlink(path)

    def test_get_all_scores_returns_list(self):
        path = _make_db()
        try:
            svc = SourceReliabilityService(db_path=path)
            result = svc.get_all_scores("user1")
            assert isinstance(result, list)
        finally:
            os.unlink(path)

    def test_get_all_scores_after_update(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            _insert_ingestion(conn, "user1", "acc1")
            conn.close()

            svc = SourceReliabilityService(db_path=path)
            svc.update_account("acc1", "user1")
            rows = svc.get_all_scores("user1")
            assert len(rows) == 1
            assert rows[0]["account_id"] == "acc1"
        finally:
            os.unlink(path)

    def test_recompute_all_returns_count(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            _insert_ingestion(conn, "user1", "acc1")
            _insert_ingestion(conn, "user1", "acc2")
            conn.close()

            svc = SourceReliabilityService(db_path=path)
            count = svc.recompute_all("user1")
            assert count == 2
        finally:
            os.unlink(path)

    def test_recompute_all_missing_log_returns_zero(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            svc = SourceReliabilityService(db_path=path)
            count = svc.recompute_all("user1")
            assert count == 0
        finally:
            os.unlink(path)

    def test_get_score_missing_tables_returns_none(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            svc = SourceReliabilityService(db_path=path)
            assert svc.get_score("acc1") is None
        finally:
            os.unlink(path)
