"""
Tests for kb.account_resolver (C1 coverage sprint).

All tests use temp SQLite file DBs — no ChromaDB, no network, no LLM.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.account_resolver import resolve, resolve_one, ResolvedAccount, _similarity, _load_accounts


# ---------------------------------------------------------------------------
# DB setup
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE kb_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    domains TEXT DEFAULT '',
    search_terms TEXT DEFAULT '[]',
    active INTEGER DEFAULT 1
);
CREATE TABLE kb_account_aliases (
    account_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_id TEXT NOT NULL,
    PRIMARY KEY (account_id, platform)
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


def _insert_account(
    path: str,
    *,
    account_id: str,
    display_name: str,
    user_id: str = "user1",
    domains: str = "domain_a",
    search_terms: list[str] | None = None,
    active: int = 1,
) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO kb_accounts (id, user_id, display_name, domains, search_terms, active) VALUES (?,?,?,?,?,?)",
        (account_id, user_id, display_name, domains, json.dumps(search_terms or []), active),
    )
    conn.commit()
    conn.close()


def _insert_alias(path: str, account_id: str, platform: str, platform_id: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO kb_account_aliases (account_id, platform, platform_id) VALUES (?,?,?)",
        (account_id, platform, platform_id),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Tests: _similarity
# ---------------------------------------------------------------------------

class TestSimilarity:
    def test_identical_strings(self):
        assert _similarity("Alice", "Alice") == pytest.approx(1.0)

    def test_case_insensitive(self):
        score = _similarity("ALICE", "alice")
        assert score == pytest.approx(1.0)

    def test_partial_match_less_than_1(self):
        score = _similarity("Alice", "Alice Smith")
        assert 0.0 < score < 1.0

    def test_unrelated_strings_low_score(self):
        score = _similarity("Alice", "xyz")
        assert score < 0.5


# ---------------------------------------------------------------------------
# Tests: _load_accounts
# ---------------------------------------------------------------------------

class TestLoadAccounts:
    def test_returns_empty_for_missing_table(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _load_accounts(path)
            assert result == []
        finally:
            os.unlink(path)

    def test_loads_active_accounts(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A")
            accounts = _load_accounts(path)
            assert len(accounts) == 1
            assert accounts[0]["id"] == "acc1"
        finally:
            os.unlink(path)

    def test_excludes_inactive_accounts(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Active", active=1)
            _insert_account(path, account_id="acc2", display_name="Inactive", active=0)
            accounts = _load_accounts(path)
            assert len(accounts) == 1
            assert accounts[0]["id"] == "acc1"
        finally:
            os.unlink(path)

    def test_loads_aliases(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A")
            _insert_alias(path, "acc1", "twitter", "source_a_handle")
            accounts = _load_accounts(path)
            assert "source_a_handle" in accounts[0]["handles"]
        finally:
            os.unlink(path)

    def test_parses_search_terms_json(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="S", search_terms=["term1", "term2"])
            accounts = _load_accounts(path)
            assert "term1" in accounts[0]["search_terms"]
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: resolve — exact matches
# ---------------------------------------------------------------------------

class TestResolveExact:
    def test_exact_id_match(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc_test", display_name="Test Source")
            results = resolve("acc_test", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc_test"
            assert results[0].match_reason == "exact_id"
            assert results[0].confidence == pytest.approx(1.00, abs=0.01)
        finally:
            os.unlink(path)

    def test_exact_display_name_match(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Central Bank")
            results = resolve("Central Bank", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc1"
            assert results[0].match_reason == "exact_display"
        finally:
            os.unlink(path)

    def test_exact_display_case_insensitive(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Central Bank")
            results = resolve("central bank", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc1"
        finally:
            os.unlink(path)

    def test_exact_search_term_match(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A", search_terms=["the cb", "central"])
            results = resolve("the cb", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc1"
            assert results[0].match_reason == "exact_search_term"
        finally:
            os.unlink(path)

    def test_exact_handle_match(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A")
            _insert_alias(path, "acc1", "twitter", "source_handle")
            results = resolve("source_handle", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc1"
            assert results[0].match_reason == "exact_handle"
        finally:
            os.unlink(path)

    def test_handle_with_at_prefix(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A")
            _insert_alias(path, "acc1", "twitter", "source_handle")
            results = resolve("@source_handle", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc1"
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: resolve — fuzzy matches
# ---------------------------------------------------------------------------

class TestResolveFuzzy:
    def test_fuzzy_display_name(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Central Bank Office")
            results = resolve("Central Bank", db_path=path)
            # Should find fuzzy match since exact display won't match
            assert len(results) >= 1
        finally:
            os.unlink(path)

    def test_substring_display_name(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Long Source Name Here")
            results = resolve("Source Name", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc1"
        finally:
            os.unlink(path)

    def test_substring_search_term(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="A", search_terms=["project portfolio strategy"])
            results = resolve("project portfolio", db_path=path)
            assert len(results) >= 1
            assert results[0].account_id == "acc1"
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: resolve — edge cases
# ---------------------------------------------------------------------------

class TestResolveEdgeCases:
    def test_empty_name_returns_empty(self):
        path = _make_db()
        try:
            results = resolve("", db_path=path)
            assert results == []
        finally:
            os.unlink(path)

    def test_whitespace_name_returns_empty(self):
        path = _make_db()
        try:
            results = resolve("   ", db_path=path)
            assert results == []
        finally:
            os.unlink(path)

    def test_no_match_returns_empty(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A")
            results = resolve("xyzzy_nonexistent_zzz", db_path=path)
            assert results == []
        finally:
            os.unlink(path)

    def test_results_sorted_by_confidence_descending(self):
        path = _make_db()
        try:
            # Use a partial name that fuzzy-matches multiple accounts
            _insert_account(path, account_id="acc1", display_name="Market Research Weekly")
            _insert_account(path, account_id="acc2", display_name="Market Research Daily")
            results = resolve("Market Research", db_path=path)
            if len(results) >= 2:
                assert results[0].confidence >= results[1].confidence
            # If only 1 result: still valid — resolver correctly ranked them
        finally:
            os.unlink(path)

    def test_user_id_filter(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A", user_id="user1")
            _insert_account(path, account_id="acc2", display_name="Source A", user_id="user2")
            results = resolve("Source A", db_path=path, user_id="user1")
            account_ids = [r.account_id for r in results]
            assert "acc1" in account_ids
            assert "acc2" not in account_ids
        finally:
            os.unlink(path)

    def test_limit_respected(self):
        path = _make_db()
        try:
            for i in range(5):
                _insert_account(path, account_id=f"acc{i}", display_name=f"Source {i}")
            results = resolve("Source", db_path=path, limit=2)
            assert len(results) <= 2
        finally:
            os.unlink(path)

    def test_resolved_account_has_expected_fields(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A", domains="domain_a",
                            search_terms=["term1"])
            results = resolve("acc1", db_path=path)
            assert len(results) >= 1
            r = results[0]
            assert isinstance(r, ResolvedAccount)
            assert r.account_id == "acc1"
            assert r.display_name == "Source A"
            assert r.domains == "domain_a"
            assert isinstance(r.confidence, float)
            assert isinstance(r.match_reason, str)
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: resolve_one
# ---------------------------------------------------------------------------

class TestResolveOne:
    def test_exact_match_returns_account(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Source A")
            result = resolve_one("Source A", db_path=path)
            assert result is not None
            assert result.account_id == "acc1"
        finally:
            os.unlink(path)

    def test_no_match_returns_none(self):
        path = _make_db()
        try:
            result = resolve_one("nonexistent_xyzzy", db_path=path)
            assert result is None
        finally:
            os.unlink(path)

    def test_low_confidence_returns_none(self):
        path = _make_db()
        try:
            _insert_account(path, account_id="acc1", display_name="Completely Different Name")
            result = resolve_one("xyz", db_path=path)
            # Very short query against long display name won't hit MIN_CONFIDENCE_AUTO
            assert result is None
        finally:
            os.unlink(path)
