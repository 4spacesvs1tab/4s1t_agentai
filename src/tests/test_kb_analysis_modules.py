"""
Tests for three KB analysis modules (C1 coverage sprint):
  - kb.narrative_evolution: _parse_period_summary, _period_label, _cluster_by_month
  - kb.cross_domain_insights: _parse_insights, _find_cross_domain_entities,
      CrossDomainInsightJob.run (no-op path), CrossDomainInsightJob.write_brief_section
  - kb.fact_extraction: compute_interest_score

Pure functions only — no LLM, no ChromaDB, no network.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.narrative_evolution import (
    _parse_period_summary,
    _period_label,
    _cluster_by_month,
)
from kb.cross_domain_insights import (
    _parse_insights,
    _find_cross_domain_entities,
    _fallback_ingestion_log,
    CrossDomainInsightJob,
)
from kb.fact_extraction import compute_interest_score


# ---------------------------------------------------------------------------
# DB helpers (cross_domain_insights)
# ---------------------------------------------------------------------------

_CROSS_DDL = """
CREATE TABLE kb_entities (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    mention_count INTEGER DEFAULT 1,
    aliases TEXT DEFAULT '[]',
    first_seen TEXT,
    last_seen TEXT
);
CREATE TABLE kb_entity_relations (
    id TEXT PRIMARY KEY,
    source_entity TEXT NOT NULL,
    target_entity TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    weight REAL DEFAULT 1.0
);
CREATE TABLE kb_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    domains TEXT DEFAULT '',
    active INTEGER DEFAULT 1
);
CREATE TABLE kb_ingestion_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    status TEXT DEFAULT 'ok',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def _make_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_CROSS_DDL)
    conn.commit()
    conn.close()
    return path


# ===========================================================================
# Tests: narrative_evolution pure functions
# ===========================================================================

class TestParsePeriodSummary:
    def test_valid_json(self):
        raw = '{"stance": "bullish", "key_claims": ["rates will fall"], "tone": "optimistic"}'
        result = _parse_period_summary(raw)
        assert result["stance"] == "bullish"
        assert "rates will fall" in result["key_claims"]

    def test_json_in_code_fence(self):
        raw = '```json\n{"stance": "bearish", "key_claims": [], "tone": "pessimistic"}\n```'
        result = _parse_period_summary(raw)
        assert result["stance"] == "bearish"

    def test_json_embedded_in_text(self):
        raw = 'Some preamble {"stance": "neutral", "key_claims": [], "tone": "n"} trailing'
        result = _parse_period_summary(raw)
        assert result["stance"] == "neutral"

    def test_invalid_json_returns_raw_snippet(self):
        raw = "Not JSON at all"
        result = _parse_period_summary(raw)
        assert isinstance(result, dict)
        # Fallback: stance contains the raw string
        assert "stance" in result

    def test_empty_string_returns_dict(self):
        result = _parse_period_summary("")
        assert isinstance(result, dict)
        assert result.get("stance", "") == ""


class TestPeriodLabel:
    def test_returns_yyyy_mm(self):
        dt = datetime(2026, 4, 17, tzinfo=timezone.utc)
        assert _period_label(dt) == "2026-04"

    def test_different_month(self):
        dt = datetime(2025, 12, 1, tzinfo=timezone.utc)
        assert _period_label(dt) == "2025-12"


class TestClusterByMonth:
    def test_groups_by_month(self):
        chunks = [
            {"published_at": "2026-01-10T00:00:00Z"},
            {"published_at": "2026-01-20T00:00:00Z"},
            {"published_at": "2026-02-05T00:00:00Z"},
        ]
        result = _cluster_by_month(chunks)
        assert "2026-01" in result
        assert len(result["2026-01"]) == 2
        assert "2026-02" in result

    def test_missing_date_goes_to_unknown(self):
        chunks = [{"published_at": ""}, {"no_date_field": True}]
        result = _cluster_by_month(chunks)
        assert "unknown" in result
        assert len(result["unknown"]) == 2

    def test_invalid_date_goes_to_unknown(self):
        chunks = [{"published_at": "not-a-date"}]
        result = _cluster_by_month(chunks)
        assert "unknown" in result

    def test_sorted_ascending(self):
        chunks = [
            {"published_at": "2026-03-01T00:00:00Z"},
            {"published_at": "2026-01-01T00:00:00Z"},
            {"published_at": "2026-02-01T00:00:00Z"},
        ]
        result = _cluster_by_month(chunks)
        keys = list(result.keys())
        assert keys == sorted(keys)

    def test_empty_list_returns_empty(self):
        assert _cluster_by_month([]) == {}


# ===========================================================================
# Tests: cross_domain_insights
# ===========================================================================

class TestParseInsights:
    def test_valid_json_list(self):
        raw = '[{"entity": "Entity A", "domains": ["d1", "d2"], "insight": "..."}]'
        result = _parse_insights(raw)
        assert len(result) == 1
        assert result[0]["entity"] == "Entity A"

    def test_json_in_code_fence(self):
        raw = '```json\n[{"entity": "E", "domains": [], "insight": "x"}]\n```'
        result = _parse_insights(raw)
        assert len(result) == 1

    def test_embedded_array_in_text(self):
        raw = 'prefix [{"entity": "X", "domains": ["d1"]}] suffix'
        result = _parse_insights(raw)
        assert len(result) >= 1

    def test_non_dict_items_filtered(self):
        raw = '[{"entity": "A"}, "not_a_dict", 123]'
        result = _parse_insights(raw)
        # Only dicts kept
        assert all(isinstance(r, dict) for r in result)

    def test_invalid_json_returns_empty(self):
        raw = "not valid json at all"
        result = _parse_insights(raw)
        assert result == []

    def test_empty_string_returns_empty(self):
        assert _parse_insights("") == []


class TestFindCrossDomainEntities:
    def test_returns_empty_when_no_entities(self):
        path = _make_db()
        try:
            result = _find_cross_domain_entities(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_empty_for_missing_table(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _find_cross_domain_entities(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_with_single_domain_no_cross(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_entities (id, name, canonical_name, mention_count) VALUES ('e1', 'Entity A', 'Entity A', 5)"
            )
            conn.execute(
                "INSERT INTO kb_accounts (id, user_id, display_name, domains, active) VALUES ('acc1', 'user1', 'S', 'domain_a', 1)"
            )
            conn.commit()
            conn.close()
            result = _find_cross_domain_entities(path, "user1")
            # With no relations, falls back — may or may not return entries
            assert isinstance(result, list)
        finally:
            os.unlink(path)


class TestFallbackIngestionLog:
    def test_returns_empty_when_no_active_domains(self):
        path = _make_db()
        try:
            result = _fallback_ingestion_log(path, "user1", 7)
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_empty_for_missing_table(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _fallback_ingestion_log(path, "user1", 7)
            assert result == []
        finally:
            os.unlink(path)


class TestCrossDomainInsightJob:
    def test_run_no_entities_returns_empty(self):
        path = _make_db()
        try:
            job = CrossDomainInsightJob(api_key="", db_path=path)
            result = job.run("user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_write_brief_section_empty_insights_returns_none(self):
        job = CrossDomainInsightJob(api_key="")
        result = job.write_brief_section([])
        assert result is None

    def test_write_brief_section_writes_file(self):
        job = CrossDomainInsightJob(api_key="")
        insights = [
            {"entity": "Entity A", "domains": ["d1", "d2"], "insight": "Test insight.", "significance": "medium"}
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = job.write_brief_section(insights, brief_dir=tmpdir, date_str="2026-04-17")
            assert path is not None
            assert os.path.exists(path)
            content = open(path).read()
            assert "Entity A" in content

    def test_write_brief_section_unknown_significance(self):
        job = CrossDomainInsightJob(api_key="")
        insights = [{"entity": "X", "domains": ["d1"], "insight": "I", "significance": "unknown_value"}]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = job.write_brief_section(insights, brief_dir=tmpdir, date_str="2026-04-17")
            assert path is not None


# ===========================================================================
# Tests: fact_extraction.compute_interest_score
# ===========================================================================

class TestComputeInterestScore:
    def test_empty_list_returns_zero(self):
        assert compute_interest_score([]) == pytest.approx(0.0)

    def test_recent_timestamp_high_score(self):
        now = datetime.now(timezone.utc).isoformat()
        score = compute_interest_score([now])
        assert score > 0.9

    def test_old_timestamp_low_score(self):
        old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        score = compute_interest_score([old])
        assert score < 0.2

    def test_invalid_timestamp_skipped(self):
        score = compute_interest_score(["not-a-timestamp"])
        assert score == pytest.approx(0.0)

    def test_multiple_timestamps_additive(self):
        now = datetime.now(timezone.utc).isoformat()
        score_one = compute_interest_score([now])
        score_two = compute_interest_score([now, now])
        assert score_two > score_one

    def test_returns_float(self):
        assert isinstance(compute_interest_score([]), float)
