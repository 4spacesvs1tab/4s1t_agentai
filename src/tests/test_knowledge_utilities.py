"""
Tests for KB utility modules (C1 coverage sprint):
  - kb.knowledge_diff.KnowledgeDiffJob
  - kb.followup_suggester (_build_prompt, _parse_suggestions, load_user_interests)
  - kb.action_item_extractor (_has_urgency_keyword, _parse_action_items, _store_action_items)

All tests use in-memory SQLite or pure-function calls — no network, no LLM.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.knowledge_diff import (
    KnowledgeDiffJob,
    _count_new_sources,
    _count_new_chunks,
    _count_narrative_shifts,
    _count_predictions_resolved,
    _top_new_entity,
    _top_active_domain,
)
from kb.followup_suggester import _build_prompt, _parse_suggestions, load_user_interests
from kb.action_item_extractor import (
    URGENCY_KEYWORDS,
    ExtractedActionItem,
    _has_urgency_keyword,
    _parse_action_items,
    _store_action_items,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _empty_db() -> str:
    """Return path to an empty temp DB."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    return path


def _diff_db(
    accounts=None,
    ingestion_log=None,
    predictions=None,
    entities=None,
    reliability=None,
) -> str:
    """Build a temp DB with the tables KnowledgeDiffJob queries."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE kb_accounts (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            domains TEXT,
            active INTEGER DEFAULT 1,
            added_at TEXT
        );
        CREATE TABLE kb_ingestion_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            account_id TEXT,
            platform TEXT,
            item_url TEXT,
            item_hash TEXT,
            chunk_count INTEGER DEFAULT 0,
            ingestion_type TEXT DEFAULT 'scheduled',
            status TEXT DEFAULT 'ok',
            ingested_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE kb_predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            verification_status TEXT DEFAULT 'pending',
            verified_at TEXT
        );
        CREATE TABLE kb_entities (
            id TEXT PRIMARY KEY,
            canonical_name TEXT,
            mention_count INTEGER DEFAULT 1,
            first_seen TEXT
        );
        CREATE TABLE kb_source_reliability (
            id TEXT PRIMARY KEY,
            account_id TEXT,
            contradiction_rate REAL DEFAULT 0.0,
            last_updated TEXT
        );
        """
    )
    # Relative to the real clock: the job looks back 7 days from now.  A fixed
    # date here made these tests start failing once that date was > 7 days old.
    _now_dt = datetime.now(timezone.utc) - timedelta(days=1)
    now = _now_dt.isoformat()                          # ISO (first_seen, verified_at)
    now_sql = _now_dt.strftime("%Y-%m-%d %H:%M:%S")    # SQLite CURRENT_TIMESTAMP style
    old = "2026-01-01T00:00:00+00:00"

    for a in (accounts or []):
        conn.execute(
            "INSERT INTO kb_accounts (id, user_id, domains, active, added_at) VALUES (?,?,?,?,?)",
            (a["id"], a["user_id"], a.get("domains", "domain_a"), 1, a.get("added_at", now_sql)),
        )
    for row in (ingestion_log or []):
        conn.execute(
            "INSERT INTO kb_ingestion_log (user_id, account_id, chunk_count, status, ingested_at) "
            "VALUES (?,?,?,?,?)",
            (row["user_id"], row["account_id"], row["chunk_count"], row.get("status", "ok"), row.get("ingested_at", now_sql)),
        )
    for row in (predictions or []):
        conn.execute(
            "INSERT INTO kb_predictions (user_id, verification_status, verified_at) VALUES (?,?,?)",
            (row["user_id"], row["status"], row.get("verified_at", now)),
        )
    for row in (entities or []):
        conn.execute(
            "INSERT INTO kb_entities (id, canonical_name, mention_count, first_seen) VALUES (?,?,?,?)",
            (row["id"], row["name"], row.get("count", 1), row.get("first_seen", now)),
        )
    for row in (reliability or []):
        conn.execute(
            "INSERT INTO kb_source_reliability (id, account_id, contradiction_rate, last_updated) "
            "VALUES (?,?,?,?)",
            (row["id"], row["account_id"], row["rate"], row.get("updated_at", now)),
        )

    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# Tests: KnowledgeDiffJob
# ---------------------------------------------------------------------------

class TestKnowledgeDiffJobRun:
    def test_empty_db_returns_string_with_zeros(self):
        path = _diff_db()
        try:
            job = KnowledgeDiffJob(db_path=path)
            md = job.run(user_id="user1")
            assert "New sources ingested: 0" in md
            assert "Chunks added: 0" in md
        finally:
            os.unlink(path)

    def test_contains_separator(self):
        path = _diff_db()
        try:
            md = KnowledgeDiffJob(db_path=path).run("user1")
            assert "━" in md
        finally:
            os.unlink(path)

    def test_new_source_counted(self):
        path = _diff_db(accounts=[{"id": "acc1", "user_id": "user1"}])
        try:
            md = KnowledgeDiffJob(db_path=path).run("user1")
            assert "New sources ingested: 1" in md
        finally:
            os.unlink(path)

    def test_chunks_summed(self):
        path = _diff_db(
            accounts=[{"id": "acc1", "user_id": "user1"}],
            ingestion_log=[
                {"user_id": "user1", "account_id": "acc1", "chunk_count": 5},
                {"user_id": "user1", "account_id": "acc1", "chunk_count": 8},
            ],
        )
        try:
            md = KnowledgeDiffJob(db_path=path).run("user1")
            assert "Chunks added: 13" in md
        finally:
            os.unlink(path)

    def test_predictions_resolved_shown(self):
        path = _diff_db(
            predictions=[
                {"user_id": "user1", "status": "verified"},
                {"user_id": "user1", "status": "failed"},
            ]
        )
        try:
            md = KnowledgeDiffJob(db_path=path).run("user1")
            assert "1 ✓" in md
            assert "1 ✗" in md
        finally:
            os.unlink(path)

    def test_no_predictions_shows_none(self):
        path = _diff_db()
        try:
            md = KnowledgeDiffJob(db_path=path).run("user1")
            assert "none this week" in md
        finally:
            os.unlink(path)

    def test_top_entity_shown(self):
        path = _diff_db(entities=[{"id": "e1", "name": "Tokenisation", "count": 5}])
        try:
            md = KnowledgeDiffJob(db_path=path).run("user1")
            assert "Tokenisation" in md
        finally:
            os.unlink(path)

    def test_missing_tables_returns_empty(self):
        path = _empty_db()
        try:
            md = KnowledgeDiffJob(db_path=path).run("user1")
            # Some partial output or empty — either way no exception
            assert isinstance(md, str)
        finally:
            os.unlink(path)

    def test_as_dict_keys_present(self):
        path = _diff_db()
        try:
            result = KnowledgeDiffJob(db_path=path).as_dict("user1")
            expected_keys = {
                "date", "new_sources", "new_chunks", "narrative_shifts",
                "predictions_verified", "predictions_failed", "top_new_topic",
            }
            assert expected_keys.issubset(result.keys())
        finally:
            os.unlink(path)

    def test_as_dict_counts(self):
        path = _diff_db(
            accounts=[{"id": "acc1", "user_id": "user1"}],
            ingestion_log=[{"user_id": "user1", "account_id": "acc1", "chunk_count": 3}],
        )
        try:
            result = KnowledgeDiffJob(db_path=path).as_dict("user1")
            assert result["new_sources"] == 1
            assert result["new_chunks"] == 3
        finally:
            os.unlink(path)

    def test_write_brief_section_creates_file(self, tmp_path):
        path = _diff_db()
        try:
            job = KnowledgeDiffJob(db_path=path)
            out = job.write_brief_section(
                user_id="user1",
                brief_dir=str(tmp_path),
                date_str="2026-04-17",
            )
            assert out is not None
            assert os.path.exists(out)
            with open(out) as f:
                content = f.read()
            assert "Knowledge Diff" in content
        finally:
            os.unlink(path)


class TestCountHelpers:
    """Unit tests for the module-level helper functions."""

    def test_count_new_sources_no_rows(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE kb_accounts (id TEXT, user_id TEXT, domains TEXT, active INTEGER, added_at TEXT)"
        )
        assert _count_new_sources(conn, "user1", "2026-01-01") == 0
        conn.close()

    def test_count_new_sources_with_row(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE kb_accounts (id TEXT, user_id TEXT, domains TEXT, active INTEGER, added_at TEXT)"
        )
        conn.execute("INSERT INTO kb_accounts VALUES ('a1', 'user1', 'd', 1, '2026-04-16T00:00:00')")
        conn.commit()
        assert _count_new_sources(conn, "user1", "2026-01-01") == 1
        conn.close()

    def test_count_new_chunks_missing_table(self):
        conn = sqlite3.connect(":memory:")
        assert _count_new_chunks(conn, "user1", "2026-01-01") == 0
        conn.close()

    def test_count_narrative_shifts_missing_table(self):
        conn = sqlite3.connect(":memory:")
        assert _count_narrative_shifts(conn, "user1", "2026-01-01") == 0
        conn.close()

    def test_count_predictions_resolved_missing_table(self):
        conn = sqlite3.connect(":memory:")
        v, f = _count_predictions_resolved(conn, "user1", "2026-01-01")
        assert v == 0
        assert f == 0
        conn.close()

    def test_top_new_entity_missing_table(self):
        conn = sqlite3.connect(":memory:")
        assert _top_new_entity(conn, "2026-01-01") is None
        conn.close()

    def test_top_active_domain_missing_table(self):
        conn = sqlite3.connect(":memory:")
        assert _top_active_domain(conn, "user1", "2026-01-01") is None
        conn.close()


# ---------------------------------------------------------------------------
# Tests: followup_suggester — pure functions
# ---------------------------------------------------------------------------

class TestBuildPrompt:
    def test_contains_question(self):
        prompt = _build_prompt("What is X?", "X is important.", ["finance"])
        assert "What is X?" in prompt

    def test_truncates_long_answer(self):
        long_answer = "A" * 500
        prompt = _build_prompt("Q?", long_answer, [])
        # Only first 200 chars + ellipsis should appear
        assert "…" in prompt

    def test_short_answer_no_ellipsis(self):
        prompt = _build_prompt("Q?", "Short answer.", [])
        assert "…" not in prompt

    def test_interests_included(self):
        prompt = _build_prompt("Q?", "A.", ["finance", "tech"])
        assert "finance" in prompt
        assert "tech" in prompt

    def test_empty_interests_uses_general(self):
        prompt = _build_prompt("Q?", "A.", [])
        assert "general" in prompt

    def test_interests_capped_at_5(self):
        interests = [f"topic_{i}" for i in range(10)]
        prompt = _build_prompt("Q?", "A.", interests)
        # Only first 5 in the joined string
        assert "topic_5" not in prompt


class TestParseSuggestions:
    def test_valid_json_array(self):
        raw = '["Question 1?", "Question 2?", "[Set alert] for topic X"]'
        result = _parse_suggestions(raw)
        assert len(result) == 3
        assert result[0] == "Question 1?"

    def test_strips_markdown_fence(self):
        raw = '```json\n["Q1?", "Q2?", "Q3?"]\n```'
        result = _parse_suggestions(raw)
        assert len(result) == 3

    def test_max_3_results(self):
        raw = '["Q1?", "Q2?", "Q3?", "Q4?", "Q5?"]'
        result = _parse_suggestions(raw)
        assert len(result) <= 3

    def test_invalid_json_fallback_to_regex(self):
        raw = 'not json but has "quoted string one" and "quoted string two"'
        result = _parse_suggestions(raw)
        assert len(result) >= 1

    def test_empty_string_returns_empty(self):
        assert _parse_suggestions("") == []

    def test_strips_empty_items(self):
        raw = '["Q1?", "", "Q3?"]'
        result = _parse_suggestions(raw)
        assert "" not in result


class TestLoadUserInterests:
    def test_missing_table_returns_empty(self):
        path = _empty_db()
        try:
            result = load_user_interests("user1", path)
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_topics(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE kb_user_interests (user_id TEXT, topic TEXT, last_mentioned TEXT)"
        )
        conn.execute("INSERT INTO kb_user_interests VALUES ('user1', 'finance', '2026-04-01')")
        conn.execute("INSERT INTO kb_user_interests VALUES ('user1', 'tech', '2026-04-02')")
        conn.commit()
        conn.close()
        try:
            result = load_user_interests("user1", path)
            assert "finance" in result or "tech" in result
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: action_item_extractor — pure functions
# ---------------------------------------------------------------------------

class TestHasUrgencyKeyword:
    def test_keyword_present_returns_true(self):
        assert _has_urgency_keyword("you should review this document") is True
        assert _has_urgency_keyword("deadline approaching") is True
        assert _has_urgency_keyword("consider the risk") is True

    def test_no_keyword_returns_false(self):
        assert _has_urgency_keyword("a neutral background description") is False

    def test_case_insensitive(self):
        assert _has_urgency_keyword("MUST complete before Friday") is True

    def test_empty_text_returns_false(self):
        assert _has_urgency_keyword("") is False


class TestParseActionItems:
    def test_valid_json_returns_items(self):
        raw = json.dumps([
            {
                "action_text": "Review the quarterly report",
                "urgency": "high",
                "context_snippet": "Q4 results released",
                "source_chunk_id": "abc123",
            }
        ])
        meta = {"abc123": {"account_id": "acc1", "domain": "finance"}}
        items = _parse_action_items(raw, meta)
        assert len(items) == 1
        assert items[0].action_text == "Review the quarterly report"
        assert items[0].urgency == "high"
        assert items[0].source_account == "acc1"

    def test_invalid_urgency_normalised(self):
        raw = json.dumps([{"action_text": "Do something", "urgency": "extreme", "source_chunk_id": "c1"}])
        items = _parse_action_items(raw, {})
        assert items[0].urgency == "normal"

    def test_missing_action_text_skipped(self):
        raw = json.dumps([{"urgency": "high", "source_chunk_id": "c1"}])
        items = _parse_action_items(raw, {})
        assert items == []

    def test_empty_list_returns_empty(self):
        assert _parse_action_items("[]", {}) == []

    def test_strips_markdown_fence(self):
        raw = '```json\n[{"action_text": "Check report", "urgency": "low", "source_chunk_id": "x"}]\n```'
        items = _parse_action_items(raw, {})
        assert len(items) == 1

    def test_json_decode_error_fallback(self):
        # JSON array buried in prose — should still parse via fallback
        raw = 'Some text [{"action_text": "Monitor alert", "urgency": "high", "source_chunk_id": "c1"}] end'
        items = _parse_action_items(raw, {})
        assert len(items) == 1

    def test_action_text_truncated_at_150(self):
        long_text = "A" * 200
        raw = json.dumps([{"action_text": long_text, "urgency": "normal", "source_chunk_id": "c1"}])
        items = _parse_action_items(raw, {})
        assert len(items[0].action_text) == 150

    def test_non_dict_items_skipped(self):
        raw = json.dumps(["not a dict", {"action_text": "Do X", "urgency": "low", "source_chunk_id": "c1"}])
        items = _parse_action_items(raw, {})
        assert len(items) == 1


class TestStoreActionItems:
    def _make_db(self) -> str:
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.execute(
            """
            CREATE TABLE kb_action_items (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                source_chunk_id TEXT,
                source_account TEXT,
                domain TEXT,
                action_text TEXT,
                urgency TEXT,
                context_snippet TEXT,
                extracted_at TEXT,
                status TEXT DEFAULT 'pending',
                updated_at TEXT
            )
            """
        )
        conn.commit()
        conn.close()
        return path

    def test_stores_item_and_returns_count(self):
        path = self._make_db()
        try:
            items = [
                ExtractedActionItem(
                    action_text="Review the report",
                    urgency="high",
                    context_snippet="Q4 released",
                    source_chunk_id="c1",
                    source_account="acc1",
                    domain="finance",
                )
            ]
            count = _store_action_items(items, "user1", path)
            assert count == 1
            conn = sqlite3.connect(path)
            row = conn.execute("SELECT action_text FROM kb_action_items").fetchone()
            conn.close()
            assert row[0] == "Review the report"
        finally:
            os.unlink(path)

    def test_empty_items_returns_zero(self):
        path = self._make_db()
        try:
            count = _store_action_items([], "user1", path)
            assert count == 0
        finally:
            os.unlink(path)

    def test_missing_table_returns_zero(self):
        path = _empty_db()
        try:
            items = [ExtractedActionItem("Do X", "normal", None, None, None, None)]
            count = _store_action_items(items, "user1", path)
            assert count == 0
        finally:
            os.unlink(path)
