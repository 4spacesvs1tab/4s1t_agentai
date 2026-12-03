"""
Tests for kb.wiki_service (C1 coverage sprint).

Covers: _slugify, _extract_title, WikiPageService CRUD operations (list, get,
delete, _load_page, _upsert_page, _error), plus the generate empty-topic path.
No ChromaDB, no LLM, no network.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import uuid

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.wiki_service import _slugify, _extract_title, WikiPageService
from kb.ports.embedding_port import EmbeddingPort


# ---------------------------------------------------------------------------
# Fake embedding port
# ---------------------------------------------------------------------------

class _FakeEmbeddingPort(EmbeddingPort):
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE kb_wiki_pages (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT DEFAULT '',
    source_chunks TEXT DEFAULT '[]',
    version INTEGER DEFAULT 1,
    created_at TEXT,
    updated_at TEXT,
    UNIQUE(user_id, topic)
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


def _make_svc(path: str) -> WikiPageService:
    return WikiPageService(api_key="", db_path=path, embedding_port=_FakeEmbeddingPort())


def _insert_page(path: str, user_id: str = "user1", topic: str = "test-topic",
                 title: str = "Test Topic", content: str = "Page content") -> str:
    page_id = str(uuid.uuid4())
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO kb_wiki_pages (id, user_id, topic, title, content, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (page_id, user_id, topic, title, content, "2026-04-17T00:00:00", "2026-04-17T00:00:00"),
    )
    conn.commit()
    conn.close()
    return page_id


# ---------------------------------------------------------------------------
# Tests: _slugify
# ---------------------------------------------------------------------------

class TestSlugify:
    def test_lowercase(self):
        assert _slugify("Central Bank") == "central-bank"

    def test_special_chars_removed(self):
        assert _slugify("Hello, World!") == "hello-world"

    def test_underscores_become_dashes(self):
        assert _slugify("some_topic_here") == "some-topic-here"

    def test_multiple_spaces_single_dash(self):
        assert _slugify("  multiple   spaces  ") == "multiple-spaces"

    def test_multiple_dashes_collapsed(self):
        slug = _slugify("a--b")
        assert "--" not in slug

    def test_truncates_at_120(self):
        long_text = "a " * 100
        slug = _slugify(long_text)
        assert len(slug) <= 120

    def test_empty_string(self):
        assert _slugify("") == ""


# ---------------------------------------------------------------------------
# Tests: _extract_title
# ---------------------------------------------------------------------------

class TestExtractTitle:
    def test_extracts_h1(self):
        content = "# Central Bank Policy\nSome content here."
        assert _extract_title(content, "fallback") == "Central Bank Policy"

    def test_uses_fallback_when_no_h1(self):
        content = "## Section\nNo H1 here."
        assert _extract_title(content, "My Fallback") == "My Fallback"

    def test_empty_content_uses_fallback(self):
        assert _extract_title("", "Fallback Title") == "Fallback Title"

    def test_h1_at_second_line(self):
        content = "Some intro\n# Real Title\nContent."
        assert _extract_title(content, "fb") == "Real Title"


# ---------------------------------------------------------------------------
# Tests: WikiPageService.list
# ---------------------------------------------------------------------------

class TestWikiList:
    def test_empty_db_returns_empty(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            result = svc.list("user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_pages_for_user(self):
        path = _make_db()
        try:
            _insert_page(path, user_id="user1", topic="topic-a")
            _insert_page(path, user_id="user1", topic="topic-b")
            svc = _make_svc(path)
            result = svc.list("user1")
            assert len(result) == 2
        finally:
            os.unlink(path)

    def test_isolates_by_user(self):
        path = _make_db()
        try:
            _insert_page(path, user_id="user1", topic="topic-a")
            _insert_page(path, user_id="user2", topic="topic-b")
            svc = _make_svc(path)
            result = svc.list("user1")
            assert len(result) == 1
        finally:
            os.unlink(path)

    def test_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            svc = _make_svc(path)
            assert svc.list("user1") == []
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: WikiPageService.get
# ---------------------------------------------------------------------------

class TestWikiGet:
    def test_get_existing_page(self):
        path = _make_db()
        try:
            _insert_page(path, topic="test-topic", title="Test Topic")
            svc = _make_svc(path)
            result = svc.get("user1", "test-topic")
            assert result is not None
            assert result["title"] == "Test Topic"
        finally:
            os.unlink(path)

    def test_get_nonexistent_returns_none(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            result = svc.get("user1", "nonexistent-topic")
            assert result is None
        finally:
            os.unlink(path)

    def test_get_slugifies_topic(self):
        path = _make_db()
        try:
            _insert_page(path, topic="central-bank", title="Central Bank")
            svc = _make_svc(path)
            # Passing display name — should slugify
            result = svc.get("user1", "Central Bank")
            assert result is not None
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: WikiPageService.delete
# ---------------------------------------------------------------------------

class TestWikiDelete:
    def test_delete_existing_page(self):
        path = _make_db()
        try:
            page_id = _insert_page(path)
            svc = _make_svc(path)
            result = svc.delete(page_id, "user1")
            assert result is True

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT COUNT(*) FROM kb_wiki_pages").fetchone()
            conn.close()
            assert row[0] == 0
        finally:
            os.unlink(path)

    def test_delete_wrong_user_no_op(self):
        path = _make_db()
        try:
            page_id = _insert_page(path, user_id="user1")
            svc = _make_svc(path)
            svc.delete(page_id, "user2")

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT COUNT(*) FROM kb_wiki_pages").fetchone()
            conn.close()
            assert row[0] == 1  # not deleted
        finally:
            os.unlink(path)

    def test_delete_missing_table_returns_false(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            svc = _make_svc(path)
            result = svc.delete("nonexistent_id", "user1")
            assert result is False
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: WikiPageService._upsert_page / _load_page
# ---------------------------------------------------------------------------

class TestWikiUpsert:
    def test_upsert_inserts_new_page(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            page_id = svc._upsert_page("user1", "test-slug", "Test Title", "Content", ["chunk1"])

            result = svc._load_page("user1", "test-slug")
            assert result is not None
            assert result["title"] == "Test Title"
        finally:
            os.unlink(path)

    def test_upsert_updates_existing_page(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            svc._upsert_page("user1", "test-slug", "Old Title", "Old content", [])
            svc._upsert_page("user1", "test-slug", "New Title", "New content", [])

            result = svc._load_page("user1", "test-slug")
            assert result["title"] == "New Title"
        finally:
            os.unlink(path)

    def test_upsert_increments_version(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            svc._upsert_page("user1", "test-slug", "Title", "v1", [])
            svc._upsert_page("user1", "test-slug", "Title", "v2", [])

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT version FROM kb_wiki_pages").fetchone()
            conn.close()
            assert row[0] == 2
        finally:
            os.unlink(path)

    def test_load_page_missing_returns_none(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            result = svc._load_page("user1", "nonexistent")
            assert result is None
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: WikiPageService._error
# ---------------------------------------------------------------------------

class TestWikiError:
    def test_error_dict_has_error_key(self):
        result = WikiPageService._error("Test error message")
        assert result["error"] == "Test error message"
        assert result["page_id"] is None
        assert result["content"] is None

    def test_error_dict_has_all_keys(self):
        result = WikiPageService._error("msg")
        expected_keys = {"page_id", "user_id", "topic", "title", "content",
                         "version", "created_at", "updated_at", "source_chunk_count",
                         "cached", "error"}
        assert expected_keys.issubset(result.keys())


# ---------------------------------------------------------------------------
# Tests: WikiPageService.generate — empty topic guard
# ---------------------------------------------------------------------------

class TestWikiGenerate:
    def test_empty_topic_returns_error(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            result = svc.generate("user1", "")
            assert result["error"] is not None
        finally:
            os.unlink(path)

    def test_whitespace_topic_returns_error(self):
        path = _make_db()
        try:
            svc = _make_svc(path)
            result = svc.generate("user1", "   ")
            assert result["error"] is not None
        finally:
            os.unlink(path)

    def test_cached_page_returned_without_llm(self):
        path = _make_db()
        try:
            _insert_page(path, topic="some-topic", title="Some Topic", content="Cached content")
            svc = _make_svc(path)
            result = svc.generate("user1", "some-topic", force_refresh=False)
            assert result["error"] is None
            assert result["cached"] is True
            assert result["content"] == "Cached content"
        finally:
            os.unlink(path)
