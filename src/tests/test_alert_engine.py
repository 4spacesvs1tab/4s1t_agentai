"""
Tests for kb.alert_engine.AlertEngine (C1 coverage sprint).

Uses FakeAlertRepository from conftest — no SQLite, no network.
All cosine similarity assertions use unit vectors for deterministic results.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.alert_engine import AlertEngine, KBAlert, _cosine_similarity
from kb.domain.events import ContentIngested


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DIM = 1024  # BAAI/bge-m3 vector dimension


def _unit_vec(idx: int = 0) -> list[float]:
    """Return a unit vector with a 1.0 at position *idx*, 0.0 elsewhere."""
    v = [0.0] * _DIM
    v[idx] = 1.0
    return v


def _make_alert(
    alert_id: str = "alert1",
    user_id: str = "user1",
    threshold: float = 0.8,
    domain_filter: list[str] | None = None,
    account_filter: list[str] | None = None,
    query_embedding: list[float] | None = None,
) -> KBAlert:
    return KBAlert(
        id=alert_id,
        user_id=user_id,
        query="test alert query",
        query_embedding=query_embedding or _unit_vec(0),
        domain_filter=domain_filter,
        account_filter=account_filter,
        similarity_threshold=threshold,
        active=True,
    )


# ---------------------------------------------------------------------------
# Tests: _cosine_similarity (vector math)
# ---------------------------------------------------------------------------

class TestCosineSimilarity:
    def test_identical_vectors(self):
        a = [1.0, 0.0, 0.0]
        assert _cosine_similarity(a, a) == pytest.approx(1.0)

    def test_orthogonal_vectors(self):
        a = [1.0, 0.0]
        b = [0.0, 1.0]
        assert _cosine_similarity(a, b) == pytest.approx(0.0)

    def test_zero_vector_returns_zero(self):
        a = [0.0, 0.0, 0.0]
        b = [1.0, 0.0, 0.0]
        assert _cosine_similarity(a, b) == 0.0

    def test_length_mismatch_returns_zero(self):
        assert _cosine_similarity([1.0], [1.0, 0.0]) == 0.0


# ---------------------------------------------------------------------------
# Tests: AlertEngine.check_chunk
# ---------------------------------------------------------------------------

class TestAlertEngineCheckChunk:
    def test_matching_chunk_records_match(self, fake_alert_repo):
        """Chunk identical to alert embedding → match recorded in repo."""
        alert = _make_alert(threshold=0.8)
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        matches = engine.check_chunk(
            chunk_id="chunk1",
            embedding=_unit_vec(0),
            user_id="user1",
            source_url="http://example.com/1",
            account_id="acc1",
            domains="domain_a",
        )

        assert len(matches) == 1
        assert matches[0].alert_id == "alert1"
        assert len(fake_alert_repo._matches) == 1
        assert fake_alert_repo._matches[0].chunk_id == "chunk1"

    def test_below_threshold_no_match(self, fake_alert_repo):
        """Orthogonal chunk (sim=0.0) below threshold → no match recorded."""
        alert = _make_alert(threshold=0.5)  # threshold well above 0.0
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        matches = engine.check_chunk(
            chunk_id="chunk1",
            embedding=_unit_vec(1),   # orthogonal to alert's _unit_vec(0)
            user_id="user1",
        )

        assert matches == []
        assert len(fake_alert_repo._matches) == 0

    def test_no_alerts_returns_empty(self, fake_alert_repo):
        """User has no alerts → check_chunk returns [] without error."""
        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        matches = engine.check_chunk(
            chunk_id="chunk1",
            embedding=_unit_vec(0),
            user_id="user_with_no_alerts",
        )
        assert matches == []

    def test_zero_embedding_skipped(self, fake_alert_repo):
        """Zero embedding vector → silently returns [], no alert checked."""
        alert = _make_alert(threshold=0.0)  # would match anything non-zero
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        matches = engine.check_chunk(
            chunk_id="chunk1",
            embedding=[0.0] * _DIM,
            user_id="user1",
        )
        assert matches == []

    def test_domain_filter_excludes_non_matching_domain(self, fake_alert_repo):
        """Alert with domain_filter that doesn't include chunk domain → skipped."""
        alert = _make_alert(threshold=0.5, domain_filter=["finance"])
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        matches = engine.check_chunk(
            chunk_id="chunk1",
            embedding=_unit_vec(0),
            user_id="user1",
            domains="geopolitics",  # not in alert's domain_filter
        )
        assert matches == []

    def test_alert_cache_populated_on_first_call(self, fake_alert_repo):
        """After check_chunk, alerts for user_id are cached."""
        alert = _make_alert()
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        assert "user1" not in engine._alert_cache

        engine.check_chunk(chunk_id="c1", embedding=_unit_vec(0), user_id="user1")
        assert "user1" in engine._alert_cache

    def test_clear_cache_empties_dict(self, fake_alert_repo):
        """clear_cache() resets the internal alert cache."""
        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        engine._alert_cache["user1"] = []
        engine.clear_cache()
        assert engine._alert_cache == {}


# ---------------------------------------------------------------------------
# Tests: AlertEngine.handle_content_ingested
# ---------------------------------------------------------------------------

class TestHandleContentIngested:
    def _make_event(self, ingestion_type: str = "scheduled", embedding: tuple | None = None) -> ContentIngested:
        # Use explicit None check — empty tuple () is falsy so `or` would replace it
        emb = embedding if embedding is not None else tuple(_unit_vec(0))
        return ContentIngested(
            chunk_id="chunk1",
            account_id="acc1",
            domains="domain_a",
            user_id="user1",
            published_at=None,
            ingestion_type=ingestion_type,
            text="some article text",
            source_url="http://example.com/article",
            layer=1,
            embedding=emb,
        )

    def test_backfill_event_skipped(self, fake_alert_repo):
        """Backfill events are silently ignored — no alert check performed."""
        alert = _make_alert(threshold=0.5)
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        engine.handle_content_ingested(self._make_event(ingestion_type="backfill"))

        assert len(fake_alert_repo._matches) == 0

    def test_empty_embedding_skipped(self, fake_alert_repo):
        """Event with empty embedding tuple → no alert check."""
        alert = _make_alert(threshold=0.0)
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        engine.handle_content_ingested(self._make_event(embedding=()))

        assert len(fake_alert_repo._matches) == 0

    def test_scheduled_event_triggers_check(self, fake_alert_repo):
        """Scheduled event with high-similarity embedding → match recorded."""
        alert = _make_alert(threshold=0.8)
        fake_alert_repo.save(alert)

        engine = AlertEngine(db_path=":memory:", alert_repo=fake_alert_repo)
        engine.handle_content_ingested(self._make_event(ingestion_type="scheduled"))

        assert len(fake_alert_repo._matches) == 1
        assert fake_alert_repo._matches[0].user_id == "user1"
