"""
Tests for kb.ingestion.ingestion_runner (C1 coverage sprint).

Uses:
  - FakeAdapter: controllable BaseIngestionAdapter — no network calls
  - MagicMock preprocessor: avoids ChromaDB / SQLite / embedding network
  - Temp-file SQLite DB: for tests that verify cursor persistence
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.ingestion.ingestion_runner import (
    AdapterRegistry,
    IngestionResult,
    ingest_account,
    ingest_all_accounts,
)
from kb.ingestion.base_adapter import BaseIngestionAdapter, RawFetchResult
from kb.social_graph import KBAccount


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------

def _make_account(**kwargs) -> KBAccount:
    defaults = dict(
        id="acc1",
        user_id="user1",
        display_name="Test Account",
        layer=1,
        domains="domain_a",
        active=True,
        added_by="manual",
        aliases={"fake": "fake_id"},
    )
    defaults.update(kwargs)
    return KBAccount(**defaults)


def _make_raw_item(text: str = "Hello world", source_url: str = "http://example.com/1") -> RawFetchResult:
    return RawFetchResult(
        text=text,
        source_url=source_url,
        platform="fake",
        published_at="2026-01-01T00:00:00+00:00",
        account_id="acc1",
        user_id="user1",
        domains="domain_a",
        layer=1,
    )


class FakeAdapter(BaseIngestionAdapter):
    """Adapter returning a fixed item list, optionally raising on call."""

    def __init__(self, items: list[RawFetchResult] | None = None, raise_on_call: bool = False) -> None:
        self._items = items or []
        self._raise = raise_on_call

    @property
    def platform(self) -> str:
        return "fake"

    def fetch(self, account_id: str, platform_id: str, max_items: int = 50, **kwargs) -> list[RawFetchResult]:
        if self._raise:
            raise RuntimeError("Adapter fetch error")
        return self._items

    def get_new_since(
        self, account_id: str, platform_id: str, since_iso: str, max_items: int = 50, **kwargs
    ) -> list[RawFetchResult]:
        if self._raise:
            raise RuntimeError("Adapter get_new_since error")
        return self._items


def _make_cursor_db() -> tuple[str, sqlite3.Connection]:
    """Return (path, conn) for a temp DB with kb_ingestion_cursors table."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE kb_ingestion_cursors (
            user_id TEXT NOT NULL DEFAULT 'default',
            account_id TEXT NOT NULL,
            platform TEXT NOT NULL,
            last_ingested_at TEXT NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, account_id, platform)
        )
        """
    )
    conn.commit()
    return path, conn


# ---------------------------------------------------------------------------
# Tests: ingest_account
# ---------------------------------------------------------------------------

class TestIngestAccount:
    def test_two_items_chunks_stored(self):
        """FakeAdapter returning 2 items → chunks_stored accumulates preprocessor result."""
        items = [
            _make_raw_item("Item one", "http://ex.com/1"),
            _make_raw_item("Item two", "http://ex.com/2"),
        ]
        registry = AdapterRegistry({"fake": FakeAdapter(items=items)})
        preprocessor = MagicMock()
        preprocessor.process.return_value = {"status": "ok", "stored_chunks": 3}

        result = ingest_account(
            account=_make_account(),
            platform="fake",
            platform_id="fake_id",
            preprocessor=preprocessor,
            db_path=":memory:",
            ingestion_type="manual",
            registry=registry,
        )

        assert result.items_fetched == 2
        assert result.chunks_stored == 6  # 3 chunks × 2 items
        assert result.errors == 0
        assert result.ingestion_type == "manual"

    def test_adapter_exception_returns_error(self):
        """Adapter raising an exception → IngestionResult.errors == 1, items_fetched == 0."""
        registry = AdapterRegistry({"fake": FakeAdapter(raise_on_call=True)})
        preprocessor = MagicMock()

        result = ingest_account(
            account=_make_account(),
            platform="fake",
            platform_id="fake_id",
            preprocessor=preprocessor,
            db_path=":memory:",
            ingestion_type="scheduled",
            registry=registry,
        )

        assert result.errors == 1
        assert result.items_fetched == 0
        preprocessor.process.assert_not_called()

    def test_zero_items_writes_cursor_scheduled(self):
        """0-item scheduled run → cursor row is written so the scheduler respects frequency."""
        db_path, conn = _make_cursor_db()
        try:
            registry = AdapterRegistry({"fake": FakeAdapter(items=[])})
            preprocessor = MagicMock()

            result = ingest_account(
                account=_make_account(),
                platform="fake",
                platform_id="fake_id",
                preprocessor=preprocessor,
                db_path=db_path,
                ingestion_type="scheduled",
                registry=registry,
            )

            assert result.items_fetched == 0
            assert result.errors == 0

            row = conn.execute(
                "SELECT last_ingested_at FROM kb_ingestion_cursors "
                "WHERE user_id='user1' AND account_id='acc1' AND platform='fake'"
            ).fetchone()
            assert row is not None, "Cursor must be written after a 0-item scheduled run"
        finally:
            conn.close()
            os.unlink(db_path)

    def test_unknown_platform_returns_error(self):
        """Platform not in registry → errors == 1 without calling preprocessor."""
        registry = AdapterRegistry({})  # empty
        preprocessor = MagicMock()

        result = ingest_account(
            account=_make_account(),
            platform="unknown_platform",
            platform_id="x",
            preprocessor=preprocessor,
            db_path=":memory:",
            registry=registry,
        )

        assert result.errors == 1
        assert result.items_fetched == 0
        preprocessor.process.assert_not_called()

    def test_dedup_skipped_counted(self):
        """Preprocessor returning dedup_skipped → increments skipped counter."""
        items = [_make_raw_item()]
        registry = AdapterRegistry({"fake": FakeAdapter(items=items)})
        preprocessor = MagicMock()
        preprocessor.process.return_value = {"status": "dedup_skipped", "stored_chunks": 0}

        result = ingest_account(
            account=_make_account(),
            platform="fake",
            platform_id="fake_id",
            preprocessor=preprocessor,
            db_path=":memory:",
            ingestion_type="manual",
            registry=registry,
        )

        assert result.skipped == 1
        assert result.chunks_stored == 0
        assert result.errors == 0


# ---------------------------------------------------------------------------
# Tests: ingest_all_accounts
# ---------------------------------------------------------------------------

class TestIngestAllAccounts:
    def test_empty_account_list_returns_empty(self):
        """No accounts registered for user → returns empty list without error."""
        with (
            patch("kb.ingestion.ingestion_runner.get_social_graph") as mock_graph_fn,
            patch("kb.ingestion.ingestion_runner.KBPreprocessor"),
        ):
            mock_graph_fn.return_value.all_accounts.return_value = []

            results = ingest_all_accounts(
                user_id="user1",
                db_path=":memory:",
                api_key=None,
            )

        assert results == []
