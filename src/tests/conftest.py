"""
Test configuration and fixtures for 4S1T Agent AI.
Sets up environment variables and test configurations.
"""
import os
import sys
import tempfile
import pytest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Set up test environment variables before importing any modules
# DEBUG must be set before any module import that loads config.settings
os.environ["DEBUG"] = "true"
os.environ["SECRET_KEY"] = "test_secret_key_12345678901234567890123456789012"
os.environ["DATABASE_URL"] = "sqlite:///test.db"
os.environ["ALLOWED_ORIGINS"] = '["http://localhost:3000"]'


def pytest_configure(config):
    """Configure pytest with environment variables."""
    os.environ["SECRET_KEY"] = "test_secret_key_12345678901234567890123456789012"
    os.environ["DATABASE_URL"] = "sqlite:///test.db"
    os.environ["ALLOWED_ORIGINS"] = '["http://localhost:3000"]'


@pytest.fixture(autouse=True)
def setup_test_env():
    """
    Automatically set up test environment for all tests.
    This fixture runs before each test.
    """
    with patch.dict(os.environ, {
        "SECRET_KEY": "test_secret_key_12345678901234567890123456789012",
        "DATABASE_URL": "sqlite:///test.db",
        "ALLOWED_ORIGINS": '["http://localhost:3000"]',
        "DEBUG": "true"
    }):
        yield


@pytest.fixture
def temp_db():
    """Create a temporary database for testing."""
    temp_fd, temp_path = tempfile.mkstemp(suffix='.db')
    os.close(temp_fd)

    # Clean up any existing database file
    if os.path.exists(temp_path):
        os.unlink(temp_path)

    with patch('config.settings.settings.DATABASE_URL', f"sqlite:///{temp_path}"):
        yield temp_path

    # Clean up after test
    if os.path.exists(temp_path):
        try:
            os.unlink(temp_path)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Shared port/repository fakes for C1 coverage tests
# ---------------------------------------------------------------------------

from kb.ports.embedding_port import EmbeddingPort
from kb.ports.alert_repository import AlertRepository
from kb.ports.discovery_repository import DiscoveryRepository
from kb.ports.account_repository import AccountRepository
from kb.alert_engine import KBAlert, AlertMatch
from kb.discovery import DiscoveryCandidate
from kb.social_graph import KBAccount


class InMemoryEmbeddingPort(EmbeddingPort):
    """Zero-vector embedding stub — no network, deterministic output."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 1024 for _ in texts]


class FakeAlertRepository(AlertRepository):
    """In-memory AlertRepository for unit tests."""

    def __init__(self) -> None:
        self._alerts: list[KBAlert] = []
        self._matches: list[AlertMatch] = []

    def find_active_by_user(self, user_id: str) -> list[KBAlert]:
        return [a for a in self._alerts if a.user_id == user_id and a.active]

    def record_match(self, match: AlertMatch) -> None:
        self._matches.append(match)

    def save(self, alert: KBAlert, created_at: str = "") -> None:
        self._alerts.append(alert)

    def delete(self, alert_id: str) -> None:
        self._alerts = [a for a in self._alerts if a.id != alert_id]

    def find_pending_matches(self, user_id: str) -> list[dict]:
        return [
            {
                "id": i,
                "alert_id": m.alert_id,
                "chunk_id": m.chunk_id,
                "source_url": m.source_url,
                "account_id": m.account_id,
                "domain": m.domain,
                "similarity": m.similarity,
            }
            for i, m in enumerate(self._matches)
            if m.user_id == user_id
        ]

    def mark_matches_delivered(self, match_ids: list[int]) -> None:
        pass


class FakeDiscoveryRepository(DiscoveryRepository):
    """In-memory DiscoveryRepository for unit tests."""

    def __init__(self) -> None:
        self._candidates: list[DiscoveryCandidate] = []
        self._accounts_created: list[dict] = []
        self._status_calls: list[tuple] = []

    def find_pending(self, user_id: str, min_mentions: int = 3) -> list[DiscoveryCandidate]:
        return [
            c for c in self._candidates
            if c.user_id == user_id and c.status == "pending" and c.mention_count >= min_mentions
        ]

    def find_all(self, user_id: str, status: str | None = None) -> list[DiscoveryCandidate]:
        candidates = [c for c in self._candidates if c.user_id == user_id]
        if status:
            candidates = [c for c in candidates if c.status == status]
        return candidates

    def find_by_id(self, candidate_id: int, user_id: str) -> DiscoveryCandidate | None:
        for c in self._candidates:
            if c.id == candidate_id and c.user_id == user_id:
                return c
        return None

    def find_active_account_by_handle(self, user_id: str, platform: str, handle: str) -> str | None:
        return None

    def find_active_account_by_name(self, user_id: str, name: str) -> str | None:
        return None

    def find_candidate_by_handle(self, user_id: str, handle_fragment: str) -> DiscoveryCandidate | None:
        return None

    def find_candidate_by_name(self, user_id: str, name: str) -> DiscoveryCandidate | None:
        return None

    def insert_candidate(
        self, user_id: str, name: str, handles: dict,
        discovered_via: str | None, evidence: list[str], rationale: str,
    ) -> None:
        pass

    def update_candidate(
        self, candidate_id: int, mention_count: int,
        evidence: list[str], handles: dict, rationale: str | None,
    ) -> None:
        for c in self._candidates:
            if c.id == candidate_id:
                c.mention_count = mention_count

    def set_status(self, candidate_id: int, user_id: str, status: str, reviewed_at: str) -> None:
        for c in self._candidates:
            if c.id == candidate_id:
                c.status = status
        self._status_calls.append((candidate_id, status))

    def merge_aliases_into_account(self, account_id: str, aliases: dict) -> None:
        pass

    def create_account_with_aliases(
        self, account_id: str, user_id: str, display_name: str,
        domains: str, aliases: dict,
    ) -> None:
        self._accounts_created.append({
            "account_id": account_id,
            "user_id": user_id,
            "display_name": display_name,
            "domains": domains,
            "aliases": aliases,
        })

    def insert_discovered_via_relation(self, from_id: str, to_id: str) -> None:
        pass


class FakeAccountRepository(AccountRepository):
    """In-memory AccountRepository for unit tests."""

    def __init__(self, accounts: list[KBAccount] | None = None) -> None:
        self._accounts: list[KBAccount] = list(accounts or [])

    def find_active_by_user(self, user_id: str) -> list[KBAccount]:
        return [a for a in self._accounts if a.user_id == user_id and a.active]

    def find_relations_by_account_ids(self, account_ids: list[str]) -> list[tuple]:
        return []

    def save(self, account: KBAccount) -> None:
        self._accounts.append(account)

    def upsert_relation(self, from_id: str, to_id: str, relation_type: str, weight: float) -> None:
        pass

    def find_filtered(self, user_id: str, layer=None, domain=None) -> list[dict]:
        return []

    def deactivate(self, account_id: str, user_id: str) -> bool:
        return False

    def update_fields(self, account_id: str, user_id: str, fields: dict) -> bool:
        return False


# ---------------------------------------------------------------------------
# Pytest fixtures wrapping the fakes
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_alert_repo() -> FakeAlertRepository:
    return FakeAlertRepository()


@pytest.fixture
def fake_discovery_repo() -> FakeDiscoveryRepository:
    return FakeDiscoveryRepository()


@pytest.fixture
def fake_account_repo() -> FakeAccountRepository:
    return FakeAccountRepository()
