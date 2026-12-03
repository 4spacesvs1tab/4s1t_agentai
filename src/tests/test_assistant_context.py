"""
Tests for kb.assistant_context (C1 coverage sprint).

Covers: _decay_score, UserProfile.to_system_prompt_snippet, UserProfile.load,
LanguagePolicy._detect_inline_override, LanguagePolicy.resolve,
LanguagePolicy._get_stored_preference.

All SQLite tests use temp file DBs.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.assistant_context import (
    _decay_score,
    UserProfile,
    LanguagePolicy,
)


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    default_language TEXT DEFAULT 'en',
    role_description TEXT DEFAULT '',
    memory_scope TEXT DEFAULT 'off',
    user_timezone TEXT DEFAULT 'Europe/Warsaw'
);
CREATE TABLE kb_user_interests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    mention_timestamps TEXT DEFAULT '[]',
    last_mentioned TEXT
);
CREATE TABLE kb_tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    due_date TEXT,
    priority INTEGER DEFAULT 0,
    status TEXT DEFAULT 'open'
);
CREATE TABLE kb_reminders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    message TEXT NOT NULL,
    trigger_at TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    priority INTEGER DEFAULT 0
);
CREATE TABLE kb_user_facts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    fact_value TEXT NOT NULL,
    source TEXT DEFAULT 'inferred',
    updated_at TEXT,
    expires_at TEXT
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


def _insert_user(path: str, user_id: str = "user1", username: str = "Test User",
                 language: str = "en", role: str = "") -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO users (id, username, default_language, role_description) VALUES (?,?,?,?)",
        (user_id, username, language, role),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Tests: _decay_score
# ---------------------------------------------------------------------------

class TestDecayScore:
    def test_empty_timestamps_returns_zero(self):
        assert _decay_score("[]") == pytest.approx(0.0)

    def test_empty_string_returns_zero(self):
        assert _decay_score("") == pytest.approx(0.0)

    def test_invalid_json_returns_zero(self):
        assert _decay_score("not_json") == pytest.approx(0.0)

    def test_recent_timestamp_high_score(self):
        now = datetime.now(timezone.utc).isoformat()
        score = _decay_score(json.dumps([now]))
        assert score > 0.9  # Very recent = close to 1.0

    def test_old_timestamp_low_score(self):
        old = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        score = _decay_score(json.dumps([old]))
        assert score < 0.1  # 90 days old decays significantly

    def test_multiple_recent_timestamps_additive(self):
        now = datetime.now(timezone.utc).isoformat()
        score_one = _decay_score(json.dumps([now]))
        score_two = _decay_score(json.dumps([now, now]))
        assert score_two > score_one

    def test_invalid_timestamp_skipped(self):
        score = _decay_score(json.dumps(["not-a-date", "also-invalid"]))
        assert score == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Tests: UserProfile.to_system_prompt_snippet
# ---------------------------------------------------------------------------

class TestUserProfileSnippet:
    def test_includes_name_and_timezone(self):
        profile = UserProfile(
            user_id="user1",
            display_name="Example User",
            default_language="en",
            role_description="",
            user_timezone="Europe/Warsaw",
        )
        snippet = profile.to_system_prompt_snippet()
        assert "Example User" in snippet
        assert "Europe/Warsaw" in snippet

    def test_includes_role_when_present(self):
        profile = UserProfile(
            user_id="user1",
            display_name="Example User",
            default_language="en",
            role_description="Data Analyst",
            user_timezone="UTC",
        )
        snippet = profile.to_system_prompt_snippet()
        assert "Data Analyst" in snippet

    def test_includes_interests_when_present(self):
        profile = UserProfile(
            user_id="user1",
            display_name="User",
            default_language="en",
            role_description="",
            active_interests=["economics", "technology"],
        )
        snippet = profile.to_system_prompt_snippet()
        assert "economics" in snippet

    def test_includes_tasks_when_present(self):
        profile = UserProfile(
            user_id="user1",
            display_name="User",
            default_language="en",
            role_description="",
            active_tasks=[{"title": "Write report", "due_date": "2026-04-20"}],
        )
        snippet = profile.to_system_prompt_snippet()
        assert "Write report" in snippet

    def test_includes_reminders_when_present(self):
        profile = UserProfile(
            user_id="user1",
            display_name="User",
            default_language="en",
            role_description="",
            upcoming_reminders=[{"message": "Call back"}],
        )
        snippet = profile.to_system_prompt_snippet()
        assert "Call back" in snippet

    def test_language_in_snippet(self):
        profile = UserProfile(
            user_id="user1",
            display_name="User",
            default_language="pl",
            role_description="",
        )
        snippet = profile.to_system_prompt_snippet()
        assert "pl" in snippet

    def test_snippet_is_string(self):
        profile = UserProfile(
            user_id="user1",
            display_name="User",
            default_language="en",
            role_description="",
        )
        assert isinstance(profile.to_system_prompt_snippet(), str)


# ---------------------------------------------------------------------------
# Tests: UserProfile.load
# ---------------------------------------------------------------------------

class TestUserProfileLoad:
    def test_load_existing_user(self):
        path = _make_db()
        try:
            _insert_user(path, "user1", "Example User")
            profile = UserProfile.load("user1", db_path=path)
            assert profile.user_id == "user1"
            assert profile.display_name == "Example User"
        finally:
            os.unlink(path)

    def test_load_missing_user_returns_fallback(self):
        path = _make_db()
        try:
            # No user inserted — should return a fallback profile
            profile = UserProfile.load("nonexistent_user", db_path=path)
            assert profile.user_id == "nonexistent_user"
            assert profile.display_name == "User"  # fallback
        finally:
            os.unlink(path)

    def test_load_missing_table_returns_fallback(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            profile = UserProfile.load("user1", db_path=path)
            assert profile.user_id == "user1"
        finally:
            os.unlink(path)

    def test_load_includes_interests(self):
        path = _make_db()
        try:
            _insert_user(path, "user1", "User")
            now = datetime.now(timezone.utc).isoformat()
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_user_interests (user_id, topic, mention_timestamps, last_mentioned) VALUES (?,?,?,?)",
                ("user1", "economics", json.dumps([now]), now),
            )
            conn.commit()
            conn.close()
            profile = UserProfile.load("user1", db_path=path)
            assert "economics" in profile.active_interests
        finally:
            os.unlink(path)

    def test_load_includes_tasks(self):
        path = _make_db()
        try:
            _insert_user(path, "user1", "User")
            soon = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_tasks (id, user_id, title, due_date, status) VALUES (?,?,?,?,?)",
                ("task1", "user1", "Test Task", soon, "open"),
            )
            conn.commit()
            conn.close()
            profile = UserProfile.load("user1", db_path=path)
            assert len(profile.active_tasks) == 1
            assert profile.active_tasks[0]["title"] == "Test Task"
        finally:
            os.unlink(path)

    def test_load_language(self):
        path = _make_db()
        try:
            _insert_user(path, "user1", "User", language="pl")
            profile = UserProfile.load("user1", db_path=path)
            assert profile.default_language == "pl"
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: LanguagePolicy._detect_inline_override
# ---------------------------------------------------------------------------

class TestDetectInlineOverride:
    def test_english_inline(self):
        result = LanguagePolicy._detect_inline_override("Please reply in English")
        assert result == "en"

    def test_english_inline_respond(self):
        result = LanguagePolicy._detect_inline_override("respond in english please")
        assert result == "en"

    def test_polish_inline(self):
        result = LanguagePolicy._detect_inline_override("odpisz po polsku")
        assert result == "pl"

    def test_no_override_returns_none(self):
        result = LanguagePolicy._detect_inline_override("What is the weather today?")
        assert result is None

    def test_empty_message_returns_none(self):
        result = LanguagePolicy._detect_inline_override("")
        assert result is None


# ---------------------------------------------------------------------------
# Tests: LanguagePolicy._get_stored_preference
# ---------------------------------------------------------------------------

class TestGetStoredPreference:
    def test_returns_stored_language(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_user_facts (id, user_id, fact_key, fact_value, source, updated_at) VALUES (?,?,?,?,?,?)",
                ("f1", "user1", "response_language", "pl", "explicit", datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
            conn.close()
            result = LanguagePolicy._get_stored_preference("user1", path)
            assert result == "pl"
        finally:
            os.unlink(path)

    def test_returns_none_when_no_row(self):
        path = _make_db()
        try:
            result = LanguagePolicy._get_stored_preference("user1", path)
            assert result is None
        finally:
            os.unlink(path)

    def test_returns_none_for_missing_table(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = LanguagePolicy._get_stored_preference("user1", path)
            assert result is None
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: LanguagePolicy.resolve
# ---------------------------------------------------------------------------

class TestLanguagePolicyResolve:
    def test_inline_override_takes_priority(self):
        path = _make_db()
        try:
            policy = LanguagePolicy()
            result = policy.resolve("user1", "reply in english", db_path=path, default_language="pl")
            assert result == "en"
        finally:
            os.unlink(path)

    def test_default_language_used_for_short_message(self):
        path = _make_db()
        try:
            policy = LanguagePolicy()
            result = policy.resolve("user1", "hi", db_path=path, default_language="pl")
            assert result == "pl"
        finally:
            os.unlink(path)

    def test_stored_preference_used(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO kb_user_facts (id, user_id, fact_key, fact_value, source, updated_at) VALUES (?,?,?,?,?,?)",
                ("f1", "user1", "response_language", "en", "explicit", datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
            conn.close()
            policy = LanguagePolicy()
            result = policy.resolve("user1", "hello", db_path=path, default_language="pl")
            assert result == "en"
        finally:
            os.unlink(path)
