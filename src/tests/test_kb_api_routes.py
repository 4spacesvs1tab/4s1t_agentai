"""
Tests for KB API routes (C1 coverage sprint).

Uses FastAPI TestClient with dependency overrides to bypass authentication.
Covers: alert_routes, discovery_routes, snapshot_routes, kb/_deps.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.kb._deps import require_2fa


# ---------------------------------------------------------------------------
# Fake user returned by overridden require_2fa
# ---------------------------------------------------------------------------

FAKE_USER = {
    "id": "user1",
    "username": "testuser",
    "role": "user",
    "mfa_verified": True,
}


async def _fake_require_2fa():
    return FAKE_USER


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

_ALERT_DDL = """
CREATE TABLE kb_alerts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    query TEXT NOT NULL,
    query_embedding TEXT,
    domain_filter TEXT,
    account_filter TEXT,
    similarity_threshold REAL DEFAULT 0.85,
    active INTEGER DEFAULT 1,
    created_at TEXT,
    last_triggered_at TEXT
);
CREATE TABLE kb_alert_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    source_url TEXT DEFAULT '',
    account_id TEXT DEFAULT '',
    domain TEXT DEFAULT '',
    similarity REAL NOT NULL,
    matched_at TEXT,
    delivered INTEGER DEFAULT 0,
    delivered_at TEXT
);
"""

_DISCOVERY_DDL = """
CREATE TABLE kb_discovery_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    candidate_name TEXT NOT NULL,
    candidate_handles TEXT DEFAULT '{}',
    discovered_via TEXT,
    evidence TEXT DEFAULT '[]',
    mention_count INTEGER DEFAULT 1,
    discovery_source TEXT DEFAULT 'ingestion',
    rationale TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    reviewed_at TEXT
);
CREATE TABLE kb_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    layer INTEGER DEFAULT 1,
    domains TEXT DEFAULT '',
    added_by TEXT DEFAULT 'manual',
    active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    aliases TEXT DEFAULT '{}'
);
CREATE TABLE kb_account_aliases (
    account_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_id TEXT NOT NULL,
    confidence REAL DEFAULT 0.8,
    verified INTEGER DEFAULT 0,
    PRIMARY KEY (account_id, platform)
);
CREATE TABLE kb_relations (
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    relation_type TEXT DEFAULT 'discovery',
    weight REAL DEFAULT 1.0,
    PRIMARY KEY (from_id, to_id)
);
"""

_SNAPSHOT_DDL = """
CREATE TABLE kb_snapshots (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    topic_query TEXT NOT NULL,
    summary TEXT NOT NULL,
    source_ids TEXT,
    snapshot_at TEXT NOT NULL,
    session_id TEXT
);
"""


def _make_temp_db(ddl: str) -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(ddl)
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# Test clients
# ---------------------------------------------------------------------------

def _set_db(db_path: str):
    """Override both DATABASE_URL and AGENT_DB_PATH to point to the test DB."""
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["AGENT_DB_PATH"] = db_path
    # Reset the cached db_path if any module caches it
    import core.db_path  # noqa: just force re-import awareness


def _make_alert_client(db_path: str) -> TestClient:
    _set_db(db_path)
    from api.kb.alert_routes import router
    app = FastAPI()
    app.dependency_overrides[require_2fa] = _fake_require_2fa
    app.include_router(router)
    return TestClient(app)


def _make_discovery_client(db_path: str) -> TestClient:
    _set_db(db_path)
    from api.kb.discovery_routes import router
    app = FastAPI()
    app.dependency_overrides[require_2fa] = _fake_require_2fa
    app.include_router(router)
    return TestClient(app)


def _make_snapshot_client(db_path: str) -> TestClient:
    _set_db(db_path)
    from api.kb.snapshot_routes import router
    app = FastAPI()
    app.dependency_overrides[require_2fa] = _fake_require_2fa
    app.include_router(router)
    return TestClient(app)


# ===========================================================================
# Tests: alert_routes
# ===========================================================================

class TestAlertRoutes:
    def test_list_alerts_returns_200(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            client = _make_alert_client(path)
            resp = client.get("/alerts")
            assert resp.status_code == 200
            data = resp.json()
            assert isinstance(data, dict)
            assert "alerts" in data
        finally:
            os.unlink(path)

    def test_create_alert_missing_embedding_returns_error(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            client = _make_alert_client(path)
            # No embedding port configured — should fail with 500 or 400
            resp = client.post("/alerts", json={
                "query": "Test alert query",
                "similarity_threshold": 0.85,
            })
            # Should fail because embedding service not available in test env
            assert resp.status_code in (400, 422, 500, 503)
        finally:
            os.unlink(path)

    def test_delete_nonexistent_alert_returns_404(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            client = _make_alert_client(path)
            resp = client.delete("/alerts/nonexistent_id")
            assert resp.status_code == 404
        finally:
            os.unlink(path)

    def test_list_alerts_empty_result(self):
        path = _make_temp_db(_ALERT_DDL)
        try:
            client = _make_alert_client(path)
            resp = client.get("/alerts")
            assert resp.status_code == 200
            data = resp.json()
            assert data.get("alerts") == []
        finally:
            os.unlink(path)


# ===========================================================================
# Tests: discovery_routes
# ===========================================================================

class TestDiscoveryRoutes:
    def test_list_candidates_returns_200(self):
        path = _make_temp_db(_DISCOVERY_DDL)
        try:
            client = _make_discovery_client(path)
            resp = client.get("/discovery")
            assert resp.status_code == 200
        finally:
            os.unlink(path)

    def test_approve_nonexistent_returns_404(self):
        path = _make_temp_db(_DISCOVERY_DDL)
        try:
            client = _make_discovery_client(path)
            resp = client.post("/discovery/9999/approve",
                               json={"domains": "domain_a"})
            assert resp.status_code == 404
        finally:
            os.unlink(path)

    def test_reject_nonexistent_returns_204(self):
        # reject_candidate does UPDATE without checking row count — returns 204
        # even for nonexistent IDs (no exception raised by SQLite on 0-row UPDATE)
        path = _make_temp_db(_DISCOVERY_DDL)
        try:
            client = _make_discovery_client(path)
            resp = client.post("/discovery/9999/reject")
            assert resp.status_code == 204
        finally:
            os.unlink(path)


# ===========================================================================
# Tests: snapshot_routes
# ===========================================================================

class TestSnapshotRoutes:
    def test_list_snapshots_returns_200(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            client = _make_snapshot_client(path)
            resp = client.get("/snapshots")
            assert resp.status_code == 200
        finally:
            os.unlink(path)

    def test_get_snapshot_topic_empty(self):
        path = _make_temp_db(_SNAPSHOT_DDL)
        try:
            client = _make_snapshot_client(path)
            resp = client.get("/snapshots", params={"topic": "nonexistent"})
            assert resp.status_code == 200
        finally:
            os.unlink(path)
