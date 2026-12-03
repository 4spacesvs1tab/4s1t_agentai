"""
Tests for application.discovery_service.DiscoveryService (C1 coverage sprint).

Uses FakeDiscoveryRepository and FakeAccountRepository from conftest.
No SQLite, no network — pure in-memory logic testing.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from application.discovery_service import DiscoveryService
from kb.discovery import DiscoveryCandidate


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_candidate(**kwargs) -> DiscoveryCandidate:
    defaults = dict(
        id=1,
        user_id="user1",
        candidate_name="Example Person",
        candidate_handles={"twitter": "exampleperson"},
        discovered_via="acc1",
        evidence=["http://example.com/1"],
        mention_count=3,
        discovery_source="ingestion",
        rationale="Mentioned frequently",
        status="pending",
        created_at="2026-01-01T00:00:00",
        reviewed_at=None,
    )
    defaults.update(kwargs)
    return DiscoveryCandidate(**defaults)


def _run(coro):
    """Run a coroutine synchronously (Python 3.10+ compatible)."""
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Tests: list_candidates
# ---------------------------------------------------------------------------

class TestListCandidates:
    def test_returns_candidates_from_repo(self, fake_discovery_repo, fake_account_repo):
        """Candidates in repo appear in list_candidates result."""
        fake_discovery_repo._candidates.append(_make_candidate())
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        result = _run(service.list_candidates(user_id="user1"))

        assert len(result["candidates"]) == 1
        assert result["candidates"][0]["candidate_name"] == "Example Person"

    def test_empty_repo_returns_empty_list(self, fake_discovery_repo, fake_account_repo):
        """No candidates in repo → candidates key is empty list."""
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        result = _run(service.list_candidates(user_id="user1"))

        assert result["candidates"] == []

    def test_min_mentions_filter_applied(self, fake_discovery_repo, fake_account_repo):
        """Candidates below min_mentions threshold are excluded."""
        fake_discovery_repo._candidates.append(_make_candidate(mention_count=1))
        fake_discovery_repo._candidates.append(_make_candidate(id=2, mention_count=5))
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        result = _run(service.list_candidates(user_id="user1", min_mentions=3))

        assert len(result["candidates"]) == 1
        assert result["candidates"][0]["mention_count"] == 5

    def test_result_fields_present(self, fake_discovery_repo, fake_account_repo):
        """Each result dict includes the required display fields."""
        fake_discovery_repo._candidates.append(_make_candidate())
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        result = _run(service.list_candidates(user_id="user1"))
        row = result["candidates"][0]

        required_keys = {
            "id", "candidate_name", "candidate_handles",
            "discovered_via", "evidence", "mention_count",
            "discovery_source", "status", "created_at",
        }
        assert required_keys.issubset(row.keys())

    def test_different_user_isolated(self, fake_discovery_repo, fake_account_repo):
        """Candidates belonging to user2 are not returned for user1."""
        fake_discovery_repo._candidates.append(_make_candidate(user_id="user2"))
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        result = _run(service.list_candidates(user_id="user1"))
        assert result["candidates"] == []


# ---------------------------------------------------------------------------
# Tests: approve_candidate
# ---------------------------------------------------------------------------

class TestApproveCandidate:
    def test_approve_creates_account_and_returns_id(self, fake_discovery_repo, fake_account_repo):
        """approve_candidate → new L2 account row created in repo, UUID returned."""
        fake_discovery_repo._candidates.append(_make_candidate())
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        account_id = _run(service.approve_candidate(
            candidate_id=1,
            user_id="user1",
            domains="domain_a",
            aliases={"twitter": "exampleperson"},
        ))

        assert account_id is not None
        assert len(fake_discovery_repo._accounts_created) == 1
        assert fake_discovery_repo._accounts_created[0]["domains"] == "domain_a"

    def test_approve_sets_status_approved(self, fake_discovery_repo, fake_account_repo):
        """Approved candidate has its status updated to 'approved' in the repo."""
        candidate = _make_candidate()
        fake_discovery_repo._candidates.append(candidate)
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        _run(service.approve_candidate(
            candidate_id=1,
            user_id="user1",
            domains="domain_a",
        ))

        assert candidate.status == "approved"

    def test_approve_missing_candidate_returns_none(self, fake_discovery_repo, fake_account_repo):
        """approve_candidate for a non-existent ID → returns None."""
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        result = _run(service.approve_candidate(
            candidate_id=999,
            user_id="user1",
            domains="domain_a",
        ))

        assert result is None


# ---------------------------------------------------------------------------
# Tests: reject_candidate
# ---------------------------------------------------------------------------

class TestRejectCandidate:
    def test_reject_returns_true(self, fake_discovery_repo, fake_account_repo):
        """reject_candidate → returns True on success."""
        fake_discovery_repo._candidates.append(_make_candidate())
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        result = _run(service.reject_candidate(candidate_id=1, user_id="user1"))

        assert result is True

    def test_reject_sets_status_rejected(self, fake_discovery_repo, fake_account_repo):
        """Rejected candidate has its status updated to 'rejected'."""
        candidate = _make_candidate()
        fake_discovery_repo._candidates.append(candidate)
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        _run(service.reject_candidate(candidate_id=1, user_id="user1"))

        assert candidate.status == "rejected"

    def test_reject_does_not_create_account(self, fake_discovery_repo, fake_account_repo):
        """Rejecting a candidate must not create any account row."""
        fake_discovery_repo._candidates.append(_make_candidate())
        service = DiscoveryService(
            discovery_repo=fake_discovery_repo,
            account_repo=fake_account_repo,
        )

        _run(service.reject_candidate(candidate_id=1, user_id="user1"))

        assert fake_discovery_repo._accounts_created == []
