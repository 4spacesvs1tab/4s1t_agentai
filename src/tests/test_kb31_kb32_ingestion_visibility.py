"""
Tests for issue KB-31 (silent embedding outage) and issue KB-32 (brief file
re-import flood).  Covers knowledge-base domain invariants 7-10 (the domain
spec and issue log are kept in the private development repository).
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.brief_dispatcher import _parse_brief_filename, ingest_brief_files
from kb.ingestion.ingestion_runner import AdapterRegistry, ingest_account
from kb.preprocessor import _hash_exists_in_db
from kb.scheduling.maintenance_job import (
    _ingestion_health_problem,
    run_ingestion_health_check,
)

from tests.test_ingestion_runner import FakeAdapter, _make_account, _make_cursor_db, _make_raw_item


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_LOG_DDL = """
CREATE TABLE kb_ingestion_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT, account_id TEXT, platform TEXT, item_url TEXT,
    item_hash TEXT, ingested_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    chunk_count INTEGER, ingestion_type TEXT, status TEXT DEFAULT 'ok'
);
"""

_BRIEFS_DDL = """
CREATE TABLE kb_briefs (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, domain TEXT NOT NULL,
    frequency TEXT DEFAULT 'daily', content TEXT DEFAULT '',
    window_start TEXT, window_end TEXT, generated_at TEXT,
    delivered INTEGER DEFAULT 0, extended_window INTEGER DEFAULT 0
);
"""


@pytest.fixture
def db_path():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_LOG_DDL + _BRIEFS_DDL)
    conn.commit()
    conn.close()
    yield path
    os.unlink(path)


def _log(path: str, status: str, item_hash: str = "h1", age: str = "-1 hours", user: str = "u1") -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO kb_ingestion_log (user_id, item_hash, status, chunk_count, ingested_at) "
            "VALUES (?, ?, ?, 0, datetime('now', ?))",
            (user, item_hash, status, age),
        )


# ---------------------------------------------------------------------------
# Issue KB-32: brief filename parsing + idempotent import
# ---------------------------------------------------------------------------

class TestParseBriefFilenameKB32:
    def test_knowledge_diff_date_is_parsed(self):
        assert _parse_brief_filename("knowledge_diff_2026-07-20.md") == ("knowledge", "2026-07-20", "daily")

    def test_cross_domain_date_is_parsed(self):
        domain, date_str, _ = _parse_brief_filename("cross_domain_2026-07-20.md")
        assert (domain, date_str) == ("cross", "2026-07-20")

    def test_standard_filename_unchanged(self):
        assert _parse_brief_filename("domain_a_2026-04-17.md")[1] == "2026-04-17"
        assert _parse_brief_filename("finance_2026-04-17.md") == ("finance", "2026-04-17", "daily")

    def test_weekly_detected(self):
        assert _parse_brief_filename("finance_weekly_2026-04-17.md") == ("finance", "2026-04-17", "weekly")


class TestIngestBriefFilesIdempotent:
    def test_knowledge_diff_file_recorded_once(self, db_path, tmp_path):
        (tmp_path / "knowledge_diff_2026-07-20.md").write_text("Knowledge Diff", encoding="utf-8")
        first = asyncio.run(ingest_brief_files("u1", briefs_dir=str(tmp_path), db_path=db_path))
        second = asyncio.run(ingest_brief_files("u1", briefs_dir=str(tmp_path), db_path=db_path))
        third = asyncio.run(ingest_brief_files("u1", briefs_dir=str(tmp_path), db_path=db_path))
        assert (first, second, third) == (1, 0, 0)
        with sqlite3.connect(db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM kb_briefs").fetchone()[0] == 1


# ---------------------------------------------------------------------------
# Issue KB-31: failed items stay retryable
# ---------------------------------------------------------------------------

class TestDedupIgnoresFailedRows:
    def test_embedding_failed_row_does_not_block(self, db_path):
        _log(db_path, "embedding_failed")
        assert _hash_exists_in_db("h1", db_path) is False

    def test_error_row_does_not_block(self, db_path):
        _log(db_path, "error")
        assert _hash_exists_in_db("h1", db_path) is False

    @pytest.mark.parametrize("status", ["ok", "dedup_skipped"])
    def test_processed_row_blocks(self, db_path, status):
        _log(db_path, status)
        assert _hash_exists_in_db("h1", db_path) is True

    def test_sqlite_repository_matches(self, db_path):
        from infrastructure.sqlite.sqlite_chunk_repository import SqliteChunkRepository
        repo = SqliteChunkRepository(db_path)
        _log(db_path, "embedding_failed", item_hash="hf")
        _log(db_path, "ok", item_hash="hk")
        assert repo.hash_exists("hf") is False
        assert repo.hash_exists("hk") is True


# ---------------------------------------------------------------------------
# Issue KB-31: cursor hold + error counting
# ---------------------------------------------------------------------------

def _run_scheduled(statuses: list[str]):
    path, conn = _make_cursor_db()
    items = [_make_raw_item(text=f"t{i}", source_url=f"http://example.com/{i}") for i in range(len(statuses))]
    preprocessor = MagicMock()
    preprocessor.process.side_effect = [
        {"status": s, "stored_chunks": 2 if s == "ok" else 0} for s in statuses
    ]
    result = ingest_account(
        account=_make_account(),
        platform="fake",
        platform_id="fake_id",
        preprocessor=preprocessor,
        db_path=path,
        ingestion_type="scheduled",
        registry=AdapterRegistry({"fake": FakeAdapter(items=items)}),
    )
    cursor = conn.execute("SELECT last_ingested_at FROM kb_ingestion_cursors").fetchone()
    conn.close()
    os.unlink(path)
    return result, cursor


class TestCursorHold:
    def test_all_failed_counts_errors_and_holds_cursor(self):
        result, cursor = _run_scheduled(["embedding_failed", "embedding_failed"])
        assert result.errors == 2
        assert cursor is None, "cursor must not advance when the whole batch failed embedding"

    def test_isolated_failure_advances_cursor(self):
        result, cursor = _run_scheduled(["ok", "embedding_failed"])
        assert result.errors == 1
        assert result.chunks_stored == 2
        assert cursor is not None

    def test_all_ok_advances_cursor(self):
        result, cursor = _run_scheduled(["ok", "dedup_skipped"])
        assert result.errors == 0
        assert cursor is not None


# ---------------------------------------------------------------------------
# Issue KB-31: daily ingestion health check
# ---------------------------------------------------------------------------

class TestIngestionHealthCheck:
    def test_healthy(self, db_path):
        _log(db_path, "ok")
        _log(db_path, "embedding_failed", item_hash="h2")
        assert _ingestion_health_problem(db_path, "u1") is None

    def test_embedding_outage(self, db_path):
        _log(db_path, "embedding_failed")
        _log(db_path, "dedup_skipped", item_hash="h2")
        problem = _ingestion_health_problem(db_path, "u1")
        assert problem and "failed embedding" in problem

    def test_stalled(self, db_path):
        _log(db_path, "ok", age="-3 days")
        problem = _ingestion_health_problem(db_path, "u1")
        assert problem and "48 h" in problem

    def test_other_user_ignored(self, db_path):
        _log(db_path, "embedding_failed", user="someone_else")
        _log(db_path, "ok")
        assert _ingestion_health_problem(db_path, "u1") is None

    def test_sends_dm_only_on_problem(self, db_path):
        port = MagicMock()
        port.send = AsyncMock(return_value=True)
        with patch(
            "communication.nostr_nip17.delivery_adapter.get_delivery_port", return_value=port
        ):
            _log(db_path, "embedding_failed")
            asyncio.run(run_ingestion_health_check("u1", db_path, None))
            assert port.send.await_count == 1
            _log(db_path, "ok", item_hash="h2")
            asyncio.run(run_ingestion_health_check("u1", db_path, None))
            assert port.send.await_count == 1
