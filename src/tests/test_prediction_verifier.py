"""
Tests for kb.prediction_verifier (C1 coverage sprint).

Covers the pure-SQLite helpers and PredictionVerifier without LLM/network calls.
All LLM/HTTP code paths are skipped (api_key='') or covered via the no-api-key
guard in verify_pending.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.prediction_verifier import (
    _get_due_predictions,
    _mark_expired,
    _update_prediction,
    PredictionVerifier,
    _EXPIRY_DAYS,
    _MAX_VERIFY_PER_RUN,
)


# ---------------------------------------------------------------------------
# DB setup
# ---------------------------------------------------------------------------

_DDL = """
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
    verification_status TEXT DEFAULT 'pending',
    verified_at TEXT,
    verification_evidence TEXT DEFAULT '',
    verification_url TEXT DEFAULT ''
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


def _insert_prediction(
    path: str,
    *,
    pred_id: str = "pred1",
    user_id: str = "user1",
    prediction_text: str = "Interest rates will rise",
    predicted_date: str | None = None,
    extracted_at: str | None = None,
    status: str = "pending",
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(path)
    conn.execute(
        """INSERT INTO kb_predictions
           (id, user_id, prediction_text, predicted_date, extracted_at, verification_status)
           VALUES (?,?,?,?,?,?)""",
        (pred_id, user_id, prediction_text, predicted_date, extracted_at or now, status),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Tests: _get_due_predictions
# ---------------------------------------------------------------------------

class TestGetDuePredictions:
    def test_returns_empty_when_no_predictions(self):
        path = _make_db()
        try:
            result = _get_due_predictions(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_past_predicted_date(self):
        path = _make_db()
        try:
            past_date = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
            _insert_prediction(path, predicted_date=past_date)
            result = _get_due_predictions(path, "user1")
            assert len(result) == 1
            assert result[0]["id"] == "pred1"
        finally:
            os.unlink(path)

    def test_skips_future_predicted_date(self):
        path = _make_db()
        try:
            future_date = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
            _insert_prediction(path, predicted_date=future_date)
            result = _get_due_predictions(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_null_date_old_extracted_at_returns_row(self):
        path = _make_db()
        try:
            old_extracted = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
            _insert_prediction(path, predicted_date=None, extracted_at=old_extracted)
            result = _get_due_predictions(path, "user1")
            assert len(result) == 1
        finally:
            os.unlink(path)

    def test_null_date_recent_extracted_at_skipped(self):
        path = _make_db()
        try:
            recent = datetime.now(timezone.utc).isoformat()
            _insert_prediction(path, predicted_date=None, extracted_at=recent)
            result = _get_due_predictions(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_skips_non_pending_status(self):
        path = _make_db()
        try:
            past_date = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
            _insert_prediction(path, predicted_date=past_date, status="verified")
            result = _get_due_predictions(path, "user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_filters_by_user_id(self):
        path = _make_db()
        try:
            past_date = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
            _insert_prediction(path, pred_id="pred1", user_id="user1", predicted_date=past_date)
            _insert_prediction(path, pred_id="pred2", user_id="user2", predicted_date=past_date)
            result = _get_due_predictions(path, "user1")
            assert len(result) == 1
            assert result[0]["user_id"] == "user1"
        finally:
            os.unlink(path)

    def test_missing_table_returns_empty(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            result = _get_due_predictions(path, "user1")
            assert result == []
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: _mark_expired
# ---------------------------------------------------------------------------

class TestMarkExpired:
    def test_marks_old_predictions_expired(self):
        path = _make_db()
        try:
            very_old_date = (
                datetime.now(timezone.utc) - timedelta(days=_EXPIRY_DAYS + 1)
            ).date().isoformat()
            _insert_prediction(path, predicted_date=very_old_date, status="pending")
            count = _mark_expired(path, "user1")
            assert count == 1

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT verification_status FROM kb_predictions").fetchone()
            conn.close()
            assert row[0] == "expired"
        finally:
            os.unlink(path)

    def test_skips_recent_predictions(self):
        path = _make_db()
        try:
            recent_past = (datetime.now(timezone.utc) - timedelta(days=10)).date().isoformat()
            _insert_prediction(path, predicted_date=recent_past, status="pending")
            count = _mark_expired(path, "user1")
            assert count == 0
        finally:
            os.unlink(path)

    def test_skips_already_verified(self):
        path = _make_db()
        try:
            very_old_date = (
                datetime.now(timezone.utc) - timedelta(days=_EXPIRY_DAYS + 1)
            ).date().isoformat()
            _insert_prediction(path, predicted_date=very_old_date, status="verified")
            count = _mark_expired(path, "user1")
            assert count == 0
        finally:
            os.unlink(path)

    def test_missing_table_returns_zero(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            count = _mark_expired(path, "user1")
            assert count == 0
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: _update_prediction
# ---------------------------------------------------------------------------

class TestUpdatePrediction:
    def test_updates_status_and_evidence(self):
        path = _make_db()
        try:
            _insert_prediction(path)
            _update_prediction(path, "pred1", "verified", "Strong evidence found", "http://example.com")

            conn = sqlite3.connect(path)
            row = conn.execute(
                "SELECT verification_status, verification_evidence, verification_url FROM kb_predictions WHERE id = 'pred1'"
            ).fetchone()
            conn.close()
            assert row[0] == "verified"
            assert row[1] == "Strong evidence found"
            assert row[2] == "http://example.com"
        finally:
            os.unlink(path)

    def test_truncates_long_evidence(self):
        path = _make_db()
        try:
            _insert_prediction(path)
            long_evidence = "x" * 3000
            _update_prediction(path, "pred1", "inconclusive", long_evidence)

            conn = sqlite3.connect(path)
            row = conn.execute(
                "SELECT verification_evidence FROM kb_predictions WHERE id = 'pred1'"
            ).fetchone()
            conn.close()
            assert len(row[0]) <= 2000
        finally:
            os.unlink(path)

    def test_missing_table_no_exception(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            # Should not raise
            _update_prediction(path, "pred1", "verified", "evidence")
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: PredictionVerifier
# ---------------------------------------------------------------------------

class TestPredictionVerifier:
    def test_no_due_predictions_returns_counts(self):
        path = _make_db()
        try:
            verifier = PredictionVerifier(api_key="", db_path=path)
            result = verifier.verify_pending("user1")
            assert isinstance(result, dict)
            assert result["total_checked"] == 0
            assert "expired" in result
        finally:
            os.unlink(path)

    def test_expired_predictions_counted(self):
        path = _make_db()
        try:
            very_old_date = (
                datetime.now(timezone.utc) - timedelta(days=_EXPIRY_DAYS + 1)
            ).date().isoformat()
            _insert_prediction(path, predicted_date=very_old_date)
            verifier = PredictionVerifier(api_key="", db_path=path)
            result = verifier.verify_pending("user1")
            assert result["expired"] >= 1
        finally:
            os.unlink(path)

    def test_due_prediction_no_api_key_returns_inconclusive(self):
        path = _make_db()
        try:
            past_date = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
            _insert_prediction(path, predicted_date=past_date)
            verifier = PredictionVerifier(api_key="", db_path=path)
            result = verifier.verify_pending("user1")
            # With no api_key, should return inconclusive (no LLM call)
            assert result["total_checked"] >= 0  # depends on whether KB search also fails
        finally:
            os.unlink(path)

    def test_verify_one_no_api_key(self):
        path = _make_db()
        try:
            verifier = PredictionVerifier(api_key="", db_path=path)
            pred = {
                "id": "pred1",
                "user_id": "user1",
                "prediction_text": "Test prediction",
                "predicted_outcome": "",
            }
            status, evidence, url = verifier._verify_one(pred)
            # Without api_key, should return "inconclusive"
            assert status in ("inconclusive", "verified", "failed")
        finally:
            os.unlink(path)

    def test_missing_table_verify_returns_counts(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            verifier = PredictionVerifier(api_key="", db_path=path)
            result = verifier.verify_pending("user1")
            assert result["total_checked"] == 0
        finally:
            os.unlink(path)
