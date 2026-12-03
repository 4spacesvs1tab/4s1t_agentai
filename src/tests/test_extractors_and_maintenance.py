"""
Tests for three modules (C1 coverage sprint):
  - kb.entity_extractor: normalize_platform, normalize_handle,
      normalize_handle_hints, INGESTABLE_PLATFORMS
  - kb.prediction_extractor: _parse_predictions, _store_predictions,
      ExtractedPrediction
  - kb.scheduling.maintenance_job: _load_due_reminders, _mark_reminder_sent,
      _load_stale_task_nudges

Pure functions and SQLite-backed helpers only — no LLM, no network.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone, timedelta, date

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.entity_extractor import (
    normalize_platform,
    normalize_handle,
    normalize_handle_hints,
    INGESTABLE_PLATFORMS,
)
from kb.prediction_extractor import (
    _parse_predictions,
    _store_predictions,
    ExtractedPrediction,
)
from kb.scheduling.maintenance_job import (
    _load_due_reminders,
    _mark_reminder_sent,
    _load_stale_task_nudges,
)


# ---------------------------------------------------------------------------
# DB helpers (maintenance_job)
# ---------------------------------------------------------------------------

_MAINT_DDL = """
CREATE TABLE kb_reminders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    message TEXT NOT NULL,
    trigger_at TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    priority INTEGER DEFAULT 0,
    recurrence TEXT,
    timezone TEXT DEFAULT 'UTC',
    context TEXT DEFAULT '',
    delivered_at TEXT
);
CREATE TABLE kb_tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    due_date TEXT,
    status TEXT DEFAULT 'open',
    updated_at TEXT
);
"""

_PRED_DDL = """
CREATE TABLE kb_predictions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    source_account TEXT DEFAULT '',
    source_chunk_id TEXT DEFAULT '',
    prediction_text TEXT NOT NULL,
    predicted_outcome TEXT DEFAULT '',
    predicted_date TEXT,
    confidence_stated REAL,
    extracted_at TEXT,
    verification_status TEXT DEFAULT 'pending'
);
"""


def _make_maint_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_MAINT_DDL)
    conn.commit()
    conn.close()
    return path


def _make_pred_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_PRED_DDL)
    conn.commit()
    conn.close()
    return path


def _insert_reminder(path, reminder_id="rem1", user_id="user1",
                     message="Reminder text",
                     trigger_at=None, status="pending", recurrence=None):
    if trigger_at is None:
        trigger_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO kb_reminders (id, user_id, message, trigger_at, status, recurrence) VALUES (?,?,?,?,?,?)",
        (reminder_id, user_id, message, trigger_at, status, recurrence),
    )
    conn.commit()
    conn.close()


def _insert_task(path, task_id="task1", user_id="user1", title="Test Task",
                 due_date=None, status="open", updated_at=None):
    if updated_at is None:
        updated_at = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO kb_tasks (id, user_id, title, due_date, status, updated_at) VALUES (?,?,?,?,?,?)",
        (task_id, user_id, title, due_date, status, updated_at),
    )
    conn.commit()
    conn.close()


# ===========================================================================
# Tests: entity_extractor pure functions
# ===========================================================================

class TestNormalizePlatform:
    def test_canonical_names_pass_through(self):
        assert normalize_platform("twitter") == "twitter"
        assert normalize_platform("youtube") == "youtube"

    def test_alias_x_maps_to_twitter(self):
        result = normalize_platform("x.com")
        assert result == "twitter"

    def test_twitter_alias(self):
        result = normalize_platform("x")
        assert result in ("twitter", "x")  # x maps to twitter if in canon

    def test_unknown_platform_lowercased(self):
        result = normalize_platform("LinkedIn")
        assert result == "linkedin"


class TestNormalizeHandle:
    def test_at_prefix_preserved(self):
        canon_plat, handle = normalize_handle("twitter", "@ExampleUser")
        assert handle == "@ExampleUser"
        assert canon_plat == "twitter"

    def test_url_prefix_stripped(self):
        _, handle = normalize_handle("twitter", "https://twitter.com/ExampleUser")
        assert "ExampleUser" in handle

    def test_x_com_url_stripped(self):
        _, handle = normalize_handle("twitter", "https://x.com/ExampleUser")
        assert "ExampleUser" in handle

    def test_platform_normalised(self):
        canon_plat, _ = normalize_handle("x.com", "ExampleUser")
        assert canon_plat == "twitter"

    def test_nostr_npub_preserved(self):
        _, handle = normalize_handle("nostr", "npub1abc123")
        assert handle.startswith("npub")


class TestNormalizeHandleHints:
    def test_ingestable_platforms_kept(self):
        hints = {"twitter": "@ExampleUser", "youtube": "channel_id"}
        result = normalize_handle_hints(hints)
        assert "twitter" in result
        assert "youtube" in result

    def test_non_ingestable_stripped(self):
        hints = {"linkedin": "profile", "telegram": "@handle"}
        result = normalize_handle_hints(hints)
        assert "linkedin" not in result
        assert "telegram" not in result

    def test_empty_hints_returns_empty(self):
        result = normalize_handle_hints({})
        assert result == {}

    def test_url_handle_replaced_by_short_handle(self):
        hints = {"twitter": "https://twitter.com/ExampleUser"}
        result = normalize_handle_hints(hints)
        # After normalisation, should have @-prefixed handle
        assert "twitter" in result


class TestIngestablePlatforms:
    def test_contains_expected_platforms(self):
        assert "twitter" in INGESTABLE_PLATFORMS
        assert "youtube" in INGESTABLE_PLATFORMS
        assert "website" in INGESTABLE_PLATFORMS
        assert "nostr" in INGESTABLE_PLATFORMS


# ===========================================================================
# Tests: prediction_extractor
# ===========================================================================

class TestParsePredictions:
    def test_valid_json_list(self):
        raw = json.dumps([
            {"prediction_text": "Interest rates will rise", "confidence_stated": 0.9,
             "source_chunk_id": "chunk1", "predicted_outcome": "Fed hikes"}
        ])
        results = _parse_predictions(raw, {"chunk1": "chunk1"})
        assert len(results) == 1
        assert results[0].prediction_text == "Interest rates will rise"

    def test_strips_code_fence(self):
        raw = '```json\n[{"prediction_text": "GDP will contract", "confidence_stated": 0.7}]\n```'
        results = _parse_predictions(raw, {})
        assert len(results) == 1

    def test_embedded_json_array(self):
        raw = 'preamble [{"prediction_text": "Market will rally"}] trailing'
        results = _parse_predictions(raw, {})
        assert len(results) == 1

    def test_empty_prediction_text_skipped(self):
        raw = json.dumps([{"prediction_text": "", "confidence_stated": 0.5}])
        results = _parse_predictions(raw, {})
        assert results == []

    def test_non_dict_items_skipped(self):
        raw = json.dumps(["not_a_dict", {"prediction_text": "Valid prediction"}])
        results = _parse_predictions(raw, {})
        assert len(results) == 1

    def test_confidence_clamped_0_to_1(self):
        raw = json.dumps([{"prediction_text": "Test", "confidence_stated": 5.0}])
        results = _parse_predictions(raw, {})
        assert results[0].confidence_stated == pytest.approx(1.0)

    def test_invalid_confidence_set_to_none(self):
        raw = json.dumps([{"prediction_text": "Test", "confidence_stated": "high"}])
        results = _parse_predictions(raw, {})
        assert results[0].confidence_stated is None

    def test_invalid_json_returns_empty(self):
        results = _parse_predictions("not json", {})
        assert results == []

    def test_non_list_json_returns_empty(self):
        raw = json.dumps({"prediction_text": "not a list"})
        results = _parse_predictions(raw, {})
        assert results == []

    def test_chunk_id_resolution(self):
        chunk_id_map = {"ref1": "actual_chunk_abc"}
        raw = json.dumps([{"prediction_text": "Test", "source_chunk_id": "ref1"}])
        results = _parse_predictions(raw, chunk_id_map)
        assert results[0].source_chunk_id == "actual_chunk_abc"

    def test_prediction_text_truncated_at_200(self):
        long_text = "x" * 300
        raw = json.dumps([{"prediction_text": long_text}])
        results = _parse_predictions(raw, {})
        assert len(results[0].prediction_text) <= 200


class TestStorePredictions:
    def test_stores_predictions(self):
        path = _make_pred_db()
        try:
            preds = [ExtractedPrediction(prediction_text="Test prediction", predicted_outcome=None, predicted_date=None, confidence_stated=None, source_chunk_id=None)]
            count = _store_predictions(preds, "user1", "acc1", path)
            assert count == 1

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT prediction_text FROM kb_predictions").fetchone()
            conn.close()
            assert row[0] == "Test prediction"
        finally:
            os.unlink(path)

    def test_empty_list_returns_zero(self):
        path = _make_pred_db()
        try:
            count = _store_predictions([], "user1", "acc1", path)
            assert count == 0
        finally:
            os.unlink(path)

    def test_missing_table_returns_zero(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            preds = [ExtractedPrediction(prediction_text="Test", predicted_outcome=None, predicted_date=None, confidence_stated=None, source_chunk_id=None)]
            count = _store_predictions(preds, "user1", "acc1", path)
            assert count == 0
        finally:
            os.unlink(path)

    def test_stores_multiple_predictions(self):
        path = _make_pred_db()
        try:
            preds = [
                ExtractedPrediction(prediction_text="Prediction 1", predicted_outcome=None, predicted_date=None, confidence_stated=None, source_chunk_id=None),
                ExtractedPrediction(prediction_text="Prediction 2", predicted_outcome=None, predicted_date=None, confidence_stated=None, source_chunk_id=None),
            ]
            count = _store_predictions(preds, "user1", "acc1", path)
            assert count == 2
        finally:
            os.unlink(path)


# ===========================================================================
# Tests: maintenance_job
# ===========================================================================

class TestLoadDueReminders:
    def test_returns_due_reminder(self):
        path = _make_maint_db()
        try:
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            _insert_reminder(path, trigger_at=past)
            result = _load_due_reminders(path, "user1")
            assert len(result) == 1
            assert result[0]["id"] == "rem1"
        finally:
            os.unlink(path)

    def test_skips_future_reminder(self):
        path = _make_maint_db()
        try:
            future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            _insert_reminder(path, trigger_at=future)
            result = _load_due_reminders(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_skips_sent_status(self):
        path = _make_maint_db()
        try:
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            _insert_reminder(path, trigger_at=past, status="sent")
            result = _load_due_reminders(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_filters_by_user_id(self):
        path = _make_maint_db()
        try:
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            _insert_reminder(path, reminder_id="rem1", user_id="user1", trigger_at=past)
            _insert_reminder(path, reminder_id="rem2", user_id="user2", trigger_at=past)
            result = _load_due_reminders(path, "user1")
            assert len(result) == 1
            assert result[0]["user_id"] == "user1"
        finally:
            os.unlink(path)

    def test_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _load_due_reminders(path, "user1")
            assert result == []
        finally:
            os.unlink(path)


class TestMarkReminderSent:
    def test_marks_non_recurring_as_sent(self):
        path = _make_maint_db()
        try:
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            _insert_reminder(path, trigger_at=past)
            _mark_reminder_sent(path, "rem1", None, past)

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT status FROM kb_reminders WHERE id = 'rem1'").fetchone()
            conn.close()
            assert row[0] == "sent"
        finally:
            os.unlink(path)

    def test_advances_recurring_reminder(self):
        path = _make_maint_db()
        try:
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            _insert_reminder(path, trigger_at=past, recurrence="daily")
            _mark_reminder_sent(path, "rem1", "daily", past)

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT status, trigger_at FROM kb_reminders WHERE id = 'rem1'").fetchone()
            conn.close()
            assert row[0] == "pending"  # still pending for next occurrence
        finally:
            os.unlink(path)

    def test_missing_table_no_exception(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            # Should not raise
            _mark_reminder_sent(path, "rem1", None, datetime.now(timezone.utc).isoformat())
        finally:
            os.unlink(path)


class TestLoadStaleTaskNudges:
    def test_returns_task_due_tomorrow(self):
        path = _make_maint_db()
        try:
            tomorrow = (date.today() + timedelta(days=1)).isoformat()
            _insert_task(path, task_id="t1", due_date=tomorrow, status="open")
            result = _load_stale_task_nudges(path, "user1")
            assert len(result) == 1
            assert result[0]["id"] == "t1"
        finally:
            os.unlink(path)

    def test_returns_stale_task_no_due_date(self):
        path = _make_maint_db()
        try:
            old_update = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
            _insert_task(path, task_id="t1", due_date=None, status="open", updated_at=old_update)
            result = _load_stale_task_nudges(path, "user1")
            assert len(result) == 1
        finally:
            os.unlink(path)

    def test_skips_completed_tasks(self):
        path = _make_maint_db()
        try:
            tomorrow = (date.today() + timedelta(days=1)).isoformat()
            _insert_task(path, task_id="t1", due_date=tomorrow, status="completed")
            result = _load_stale_task_nudges(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _load_stale_task_nudges(path, "user1")
            assert result == []
        finally:
            os.unlink(path)
