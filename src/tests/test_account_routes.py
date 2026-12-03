"""
Tests for api/kb/account_routes.py (C1 coverage sprint).

Uses FastAPI TestClient with fake AccountService dependency overrides.
Direct-DB routes are tested with a patched get_db_path pointing at a temp file.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch, AsyncMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.kb._deps import require_2fa, get_account_service

FAKE_USER = {
    "id": "user1",
    "username": "testuser",
    "role": "user",
    "mfa_verified": True,
}


async def _fake_require_2fa():
    return FAKE_USER


# ---------------------------------------------------------------------------
# Fake AccountService
# ---------------------------------------------------------------------------

class FakeAccountService:
    """Minimal stub for AccountService."""

    def __init__(self):
        self._accounts = {}

    async def list_accounts(self, user_id, layer=None, domain=None):
        return list(self._accounts.values())

    async def add_account(self, user_id, display_name, layer, domains, aliases=None):
        account_id = f"acc-{len(self._accounts)+1}"
        self._accounts[account_id] = {
            "id": account_id,
            "user_id": user_id,
            "display_name": display_name,
            "layer": layer,
            "domains": domains,
        }
        return account_id

    async def remove_account(self, account_id, user_id):
        if account_id in self._accounts:
            del self._accounts[account_id]
            return True
        return False

    async def update_account(self, account_id, user_id, display_name=None, domains=None, layer=None):
        if account_id not in self._accounts:
            return False
        acc = self._accounts[account_id]
        if display_name is not None:
            acc["display_name"] = display_name
        if domains is not None:
            acc["domains"] = domains
        if layer is not None:
            acc["layer"] = layer
        return True


# ---------------------------------------------------------------------------
# Fixture: TestClient with overridden dependencies
# ---------------------------------------------------------------------------

_ACCOUNT_DDL = """
CREATE TABLE IF NOT EXISTS kb_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    layer INTEGER DEFAULT 1,
    domains TEXT,
    active INTEGER DEFAULT 1,
    added_by TEXT DEFAULT 'user',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS kb_account_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_id TEXT NOT NULL,
    confidence REAL DEFAULT 1.0,
    verified INTEGER DEFAULT 0,
    UNIQUE(account_id, platform)
);

CREATE TABLE IF NOT EXISTS kb_discovery_queue (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    discovered_via TEXT,
    status TEXT DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS kb_relations (
    id TEXT PRIMARY KEY,
    from_account_id TEXT,
    to_account_id TEXT
);

CREATE TABLE IF NOT EXISTS kb_ingestion_cursors (
    id TEXT PRIMARY KEY,
    account_id TEXT,
    user_id TEXT
);
"""


@pytest.fixture
def app_and_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_ACCOUNT_DDL)
    conn.commit()
    conn.close()

    fake_svc = FakeAccountService()

    from api.kb.account_routes import router
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_2fa] = _fake_require_2fa
    app.dependency_overrides[get_account_service] = lambda: fake_svc

    yield app, path, fake_svc

    try:
        os.unlink(path)
    except OSError:
        pass


@pytest.fixture
def client(app_and_db):
    app, path, fake_svc = app_and_db
    with patch("api.kb.account_routes.get_db_path", return_value=path):
        with TestClient(app) as c:
            yield c


@pytest.fixture
def db_path(app_and_db):
    return app_and_db[1]


@pytest.fixture
def svc(app_and_db):
    return app_and_db[2]


# ===========================================================================
# Tests: GET /accounts
# ===========================================================================

class TestListAccounts:
    def test_empty_list(self, client):
        resp = client.get("/accounts")
        assert resp.status_code == 200
        assert resp.json() == {"accounts": []}

    def test_returns_accounts_after_create(self, client, svc):
        # Pre-populate fake service
        import asyncio
        asyncio.run(svc.add_account("user1", "TestAccount", 1, "domain_a"))
        resp = client.get("/accounts")
        assert resp.status_code == 200
        assert len(resp.json()["accounts"]) == 1

    def test_accepts_layer_filter(self, client):
        resp = client.get("/accounts?layer=1")
        assert resp.status_code == 200

    def test_accepts_domain_filter(self, client):
        resp = client.get("/accounts?domain=domain_a")
        assert resp.status_code == 200


# ===========================================================================
# Tests: POST /accounts
# ===========================================================================

class TestCreateAccount:
    def test_create_returns_201(self, client):
        resp = client.post("/accounts", json={
            "display_name": "TestAccount",
            "layer": 1,
            "domains": "domain_a",
        })
        assert resp.status_code == 201
        assert "account_id" in resp.json()

    def test_create_with_aliases(self, client):
        resp = client.post("/accounts", json={
            "display_name": "Account With Alias",
            "layer": 1,
            "domains": "domain_a",
            "aliases": {"twitter": "@testhandle"},
        })
        assert resp.status_code == 201

    def test_create_missing_required_field_returns_422(self, client):
        # display_name is required
        resp = client.post("/accounts", json={"layer": 1, "domains": "domain_a"})
        assert resp.status_code == 422


# ===========================================================================
# Tests: DELETE /accounts/{account_id}
# ===========================================================================

class TestDeactivateAccount:
    def test_deactivate_existing_returns_204(self, client, svc):
        import asyncio
        account_id = asyncio.run(svc.add_account("user1", "ToDeactivate", 1, "domain_a"))
        resp = client.delete(f"/accounts/{account_id}")
        assert resp.status_code == 204

    def test_deactivate_nonexistent_returns_404(self, client):
        resp = client.delete("/accounts/nonexistent-id")
        assert resp.status_code == 404


# ===========================================================================
# Tests: PATCH /accounts/{account_id}
# ===========================================================================

class TestUpdateAccount:
    def test_update_display_name(self, client, svc):
        import asyncio
        account_id = asyncio.run(svc.add_account("user1", "OldName", 1, "domain_a"))
        resp = client.patch(f"/accounts/{account_id}", json={"display_name": "NewName"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "updated"

    def test_update_no_fields_returns_no_change(self, client, svc):
        import asyncio
        account_id = asyncio.run(svc.add_account("user1", "SomeName", 1, "domain_a"))
        resp = client.patch(f"/accounts/{account_id}", json={})
        assert resp.status_code == 200
        assert resp.json()["status"] == "no_change"

    def test_update_nonexistent_returns_404(self, client):
        resp = client.patch("/accounts/nonexistent-id", json={"display_name": "X"})
        assert resp.status_code == 404


# ===========================================================================
# Tests: POST /accounts/{account_id}/backfill
# ===========================================================================

class TestBackfillAccount:
    def test_backfill_returns_202(self, client):
        # backfill is fire-and-forget, always returns 202
        with patch("api.kb.account_routes.get_db_path", return_value="/tmp/test.db"):
            resp = client.post("/accounts/acc-1/backfill", json={})
            assert resp.status_code == 202
            assert resp.json()["status"] == "accepted"


# ===========================================================================
# Tests: PUT /accounts/{account_id}/aliases/{platform}
# ===========================================================================

class TestUpsertAlias:
    def test_alias_for_nonexistent_account_returns_404(self, client, db_path):
        with patch("api.kb.account_routes.get_db_path", return_value=db_path):
            resp = client.put(
                "/accounts/nonexistent/aliases/twitter",
                json={"platform_id": "@handle"}
            )
            assert resp.status_code == 404

    def test_alias_upsert_for_existing_account(self, client, db_path):
        # Insert account directly in DB
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO kb_accounts (id, user_id, display_name, layer, domains) "
            "VALUES ('acc-1', 'user1', 'TestAccount', 1, 'domain_a')"
        )
        conn.commit()
        conn.close()
        with patch("api.kb.account_routes.get_db_path", return_value=db_path):
            resp = client.put(
                "/accounts/acc-1/aliases/twitter",
                json={"platform_id": "@handle"}
            )
            assert resp.status_code == 200
            assert resp.json()["platform"] == "twitter"


# ===========================================================================
# Tests: DELETE /accounts/{account_id}/aliases/{platform}
# ===========================================================================

class TestDeleteAlias:
    def test_delete_alias_for_nonexistent_account_returns_404(self, client, db_path):
        with patch("api.kb.account_routes.get_db_path", return_value=db_path):
            resp = client.delete("/accounts/nonexistent/aliases/twitter")
            assert resp.status_code == 404

    def test_delete_alias_for_existing_account(self, client, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO kb_accounts (id, user_id, display_name, layer, domains) "
            "VALUES ('acc-1', 'user1', 'TestAccount', 1, 'domain_a')"
        )
        conn.execute(
            "INSERT INTO kb_account_aliases (account_id, platform, platform_id) "
            "VALUES ('acc-1', 'twitter', '@handle')"
        )
        conn.commit()
        conn.close()
        with patch("api.kb.account_routes.get_db_path", return_value=db_path):
            resp = client.delete("/accounts/acc-1/aliases/twitter")
            assert resp.status_code == 204


# ===========================================================================
# Tests: POST /accounts/{account_id}/blacklist
# ===========================================================================

class TestBlacklistAccount:
    def test_blacklist_nonexistent_returns_404(self, client, db_path):
        with patch("api.kb.account_routes.get_db_path", return_value=db_path):
            resp = client.post("/accounts/nonexistent/blacklist")
            assert resp.status_code == 404

    def test_blacklist_existing_returns_204(self, client, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO kb_accounts (id, user_id, display_name, layer, domains) "
            "VALUES ('acc-1', 'user1', 'TestAccount', 1, 'domain_a')"
        )
        conn.commit()
        conn.close()
        with patch("api.kb.account_routes.get_db_path", return_value=db_path):
            resp = client.post("/accounts/acc-1/blacklist")
            assert resp.status_code == 204
