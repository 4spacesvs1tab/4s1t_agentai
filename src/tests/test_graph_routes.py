"""
Tests for api/kb/graph_routes.py (C1 coverage sprint).

Uses FastAPI TestClient with temp-file SQLite DB and patched get_db_path.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.kb._deps import require_2fa

FAKE_USER = {
    "id": "user1",
    "username": "testuser",
    "role": "user",
    "mfa_verified": True,
    "is_admin": True,  # needed for deployment-config PUT
}


async def _fake_require_2fa():
    return FAKE_USER


_DDL = """
CREATE TABLE IF NOT EXISTS teams (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    settings TEXT
);

CREATE TABLE IF NOT EXISTS team_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    team_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(team_id, user_id)
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT DEFAULT 'user',
    is_active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS kb_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    layer INTEGER DEFAULT 1,
    domains TEXT,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS kb_account_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_relations (
    id TEXT PRIMARY KEY,
    from_account_id TEXT,
    to_account_id TEXT,
    relation_type TEXT DEFAULT 'mentions',
    weight REAL DEFAULT 1.0,
    evidence_count INTEGER DEFAULT 1,
    last_seen TEXT
);

CREATE TABLE IF NOT EXISTS system_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS deployment_config (
    id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'solo',
    max_users INTEGER NOT NULL DEFAULT 1,
    allow_registration INTEGER NOT NULL DEFAULT 0,
    require_invite INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO deployment_config (id, mode, max_users, allow_registration, require_invite)
VALUES (1, 'solo', 1, 0, 1);
"""


@pytest.fixture
def db_path():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_DDL)
    conn.execute(
        "INSERT INTO users (id, username, password_hash) VALUES ('user1', 'testuser', 'hash')"
    )
    conn.execute(
        "INSERT INTO users (id, username, password_hash) VALUES ('user2', 'otheruser', 'hash')"
    )
    conn.commit()
    conn.close()
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


@pytest.fixture
def client(db_path):
    from api.kb.graph_routes import router
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_2fa] = _fake_require_2fa

    with patch("api.kb.graph_routes.get_db_path", return_value=db_path):
        with TestClient(app) as c:
            yield c


# ===========================================================================
# Tests: GET /graph
# ===========================================================================

class TestGetKBGraph:
    def test_empty_graph_returns_nodes_edges(self, client):
        resp = client.get("/graph")
        assert resp.status_code == 200
        data = resp.json()
        assert "nodes" in data
        assert "edges" in data

    def test_graph_with_domain_filter(self, client):
        resp = client.get("/graph?domain=test")
        assert resp.status_code == 200

    def test_graph_with_account_filter(self, client, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO kb_accounts (id, user_id, display_name, layer, domains) "
            "VALUES ('acc-1', 'user1', 'TestAccount', 1, 'test_domain')"
        )
        conn.commit()
        conn.close()
        resp = client.get("/graph?account_id=acc-1")
        assert resp.status_code == 200


# ===========================================================================
# Tests: GET/PUT /deployment-config
# ===========================================================================

class TestDeploymentConfig:
    def test_get_deployment_config_returns_defaults(self, client):
        resp = client.get("/deployment-config")
        assert resp.status_code == 200
        data = resp.json()
        assert "mode" in data

    def test_put_deployment_config(self, client):
        resp = client.put("/deployment-config", json={
            "mode": "team",
            "max_users": 5,
            "allow_registration": True,
            "require_invite": False,
        })
        assert resp.status_code == 200
        assert resp.json()["mode"] == "team"

    def test_put_deployment_config_updates_get(self, client):
        client.put("/deployment-config", json={"mode": "family", "max_users": 3,
                                                "allow_registration": False, "require_invite": True})
        resp = client.get("/deployment-config")
        assert resp.json()["mode"] == "family"


# ===========================================================================
# Tests: Team CRUD
# ===========================================================================

class TestListTeams:
    def test_empty_teams(self, client):
        resp = client.get("/teams")
        assert resp.status_code == 200
        assert resp.json() == {"teams": []}

    def test_returns_owned_teams(self, client):
        client.post("/teams", json={"name": "My Team"})
        resp = client.get("/teams")
        assert len(resp.json()["teams"]) == 1


class TestCreateTeam:
    def test_create_returns_201(self, client):
        resp = client.post("/teams", json={"name": "My Team"})
        assert resp.status_code == 201
        data = resp.json()
        assert "team_id" in data
        assert data["role"] == "owner"

    def test_create_with_description(self, client):
        resp = client.post("/teams", json={
            "name": "Team B",
            "description": "A test team",
        })
        assert resp.status_code == 201

    def test_create_missing_name_returns_422(self, client):
        resp = client.post("/teams", json={})
        assert resp.status_code == 422


class TestGetTeam:
    def test_get_own_team(self, client):
        create = client.post("/teams", json={"name": "My Team"})
        team_id = create.json()["team_id"]
        resp = client.get(f"/teams/{team_id}")
        assert resp.status_code == 200
        assert resp.json()["name"] == "My Team"

    def test_get_nonexistent_returns_404(self, client):
        resp = client.get("/teams/nonexistent-id")
        assert resp.status_code == 404


class TestUpdateTeam:
    def test_update_name(self, client):
        create = client.post("/teams", json={"name": "Old Name"})
        team_id = create.json()["team_id"]
        resp = client.patch(f"/teams/{team_id}", json={"name": "New Name"})
        assert resp.status_code == 200
        assert resp.json()["name"] == "New Name"

    def test_update_nonexistent_returns_403(self, client):
        resp = client.patch("/teams/nonexistent", json={"name": "X"})
        assert resp.status_code == 403


class TestDeleteTeam:
    def test_delete_own_team_returns_204(self, client):
        create = client.post("/teams", json={"name": "To Delete"})
        team_id = create.json()["team_id"]
        resp = client.delete(f"/teams/{team_id}")
        assert resp.status_code == 204

    def test_delete_nonexistent_returns_403(self, client):
        resp = client.delete("/teams/nonexistent-id")
        assert resp.status_code == 403


# ===========================================================================
# Tests: Team members
# ===========================================================================

class TestTeamMembers:
    def test_list_members(self, client):
        create = client.post("/teams", json={"name": "TeamA"})
        team_id = create.json()["team_id"]
        resp = client.get(f"/teams/{team_id}/members")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["members"]) == 1  # creator is member

    def test_list_members_nonexistent_team_returns_404(self, client):
        resp = client.get("/teams/nonexistent/members")
        assert resp.status_code == 404

    def test_add_member_returns_201(self, client, db_path):
        # user2 already exists in DB
        create = client.post("/teams", json={"name": "TeamA"})
        team_id = create.json()["team_id"]
        resp = client.post(f"/teams/{team_id}/members", json={
            "user_id": "user2",
            "role": "member",
        })
        assert resp.status_code == 201

    def test_add_member_invalid_role_returns_422(self, client):
        create = client.post("/teams", json={"name": "TeamA"})
        team_id = create.json()["team_id"]
        resp = client.post(f"/teams/{team_id}/members", json={
            "user_id": "user2",
            "role": "invalid_role",
        })
        assert resp.status_code == 422

    def test_add_member_nonexistent_user_returns_404(self, client):
        create = client.post("/teams", json={"name": "TeamA"})
        team_id = create.json()["team_id"]
        resp = client.post(f"/teams/{team_id}/members", json={
            "user_id": "no-such-user",
            "role": "member",
        })
        assert resp.status_code == 404

    def test_update_member_role(self, client, db_path):
        create = client.post("/teams", json={"name": "TeamA"})
        team_id = create.json()["team_id"]
        client.post(f"/teams/{team_id}/members", json={"user_id": "user2", "role": "member"})
        resp = client.patch(f"/teams/{team_id}/members/user2", json={"role": "admin"})
        assert resp.status_code == 200

    def test_remove_member(self, client, db_path):
        create = client.post("/teams", json={"name": "TeamA"})
        team_id = create.json()["team_id"]
        client.post(f"/teams/{team_id}/members", json={"user_id": "user2", "role": "member"})
        resp = client.delete(f"/teams/{team_id}/members/user2")
        assert resp.status_code == 204
