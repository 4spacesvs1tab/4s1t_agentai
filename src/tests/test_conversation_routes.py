"""
Tests for api/conversation_routes.py (C1 coverage sprint).

Uses FastAPI TestClient with temp-file SQLite DB and patched get_db_path.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.security_dependencies import require_2fa

FAKE_USER = {
    "id": "user1",
    "username": "testuser",
    "role": "user",
    "mfa_verified": True,
}


async def _fake_require_2fa():
    return FAKE_USER


_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT DEFAULT 'user',
    is_active INTEGER DEFAULT 1,
    memory_scope TEXT DEFAULT 'off',
    memory_retention_days INTEGER DEFAULT 90,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT,
    summary TEXT,
    model TEXT,
    message_count INTEGER DEFAULT 0,
    memory_scope TEXT DEFAULT 'private',
    domains TEXT,
    tags TEXT,
    is_root INTEGER DEFAULT 1,
    in_kb INTEGER DEFAULT 0,
    started_at TEXT NOT NULL,
    last_active TEXT NOT NULL,
    expires_at TEXT,
    fork_parent_id TEXT,
    fork_seq INTEGER,
    source TEXT DEFAULT 'webui',
    nostr_npub TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS conv_links (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL,
    FOREIGN KEY (source_id) REFERENCES conversations(id),
    FOREIGN KEY (target_id) REFERENCES conversations(id),
    UNIQUE (source_id, target_id, relation_type)
);

CREATE TABLE IF NOT EXISTS kb_user_facts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    fact_type TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    fact_value TEXT NOT NULL,
    confidence REAL DEFAULT 1.0,
    source TEXT NOT NULL,
    consent_level TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS kb_user_interests (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    mention_timestamps TEXT NOT NULL DEFAULT '[]',
    last_mentioned TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id),
    UNIQUE (user_id, topic)
);

CREATE TABLE IF NOT EXISTS kb_session_memory_consent (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    consented_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id TEXT PRIMARY KEY,
    conv_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    content_ctx TEXT,
    model TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (conv_id) REFERENCES conversations(id),
    UNIQUE (conv_id, seq)
);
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
    conn.commit()
    conn.close()
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


@pytest.fixture
def client(db_path):
    from api.conversation_routes import router
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_2fa] = _fake_require_2fa

    with patch("api.conversation_routes.get_db_path", return_value=db_path):
        with TestClient(app) as c:
            yield c


def _insert_conv(db_path, conv_id="conv_1", user_id="user1", title="Test Conv"):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO conversations (id, user_id, title, started_at, last_active) "
        "VALUES (?, ?, ?, '2026-01-01T00:00:00', '2026-01-01T00:00:00')",
        (conv_id, user_id, title),
    )
    conn.commit()
    conn.close()


# ===========================================================================
# Tests: POST /api/v1/conversations/sync
# ===========================================================================

class TestSyncConversation:
    def test_sync_new_conversation(self, client):
        resp = client.post("/api/v1/conversations/sync", json={
            "conversation_id": "conv_123",
            "title": "Test",
            "message_count": 0,
        })
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_sync_updates_existing(self, client):
        client.post("/api/v1/conversations/sync", json={
            "conversation_id": "conv_123",
            "title": "Old Title",
            "message_count": 1,
        })
        resp = client.post("/api/v1/conversations/sync", json={
            "conversation_id": "conv_123",
            "title": "New Title",
            "message_count": 5,
        })
        assert resp.status_code == 200

    def test_sync_with_timestamps(self, client):
        resp = client.post("/api/v1/conversations/sync", json={
            "conversation_id": "conv_456",
            "message_count": 3,
            "started_at": "2026-01-01T00:00:00",
            "last_active": "2026-01-02T00:00:00",
        })
        assert resp.status_code == 200

    def test_sync_minimal_fields(self, client):
        resp = client.post("/api/v1/conversations/sync", json={
            "conversation_id": "conv_789",
        })
        assert resp.status_code == 200


# ===========================================================================
# Tests: GET /api/v1/conversations
# ===========================================================================

class TestListConversations:
    def test_empty_list(self, client):
        resp = client.get("/api/v1/conversations")
        assert resp.status_code == 200
        data = resp.json()
        assert "conversations" in data
        assert data["total"] == 0

    def test_returns_synced_conversation(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1", "My Conv")
        resp = client.get("/api/v1/conversations")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["conversations"][0]["title"] == "My Conv"

    def test_with_limit_offset(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1", "Conv 1")
        _insert_conv(db_path, "conv_2", "user1", "Conv 2")
        resp = client.get("/api/v1/conversations?limit=1&offset=0")
        assert resp.status_code == 200
        assert len(resp.json()["conversations"]) == 1


# ===========================================================================
# Tests: GET /api/v1/conversations/{conv_id}
# ===========================================================================

class TestGetConversation:
    def test_get_existing(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1", "My Conv")
        resp = client.get("/api/v1/conversations/conv_1")
        assert resp.status_code == 200
        data = resp.json()
        assert data["title"] == "My Conv"
        assert "links" in data

    def test_get_nonexistent_returns_404(self, client):
        resp = client.get("/api/v1/conversations/nonexistent")
        assert resp.status_code == 404


# ===========================================================================
# Tests: DELETE /api/v1/conversations/{conv_id}
# ===========================================================================

class TestDeleteConversation:
    def test_delete_existing(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        resp = client.delete("/api/v1/conversations/conv_1")
        assert resp.status_code == 204

    def test_delete_nonexistent_returns_404(self, client):
        resp = client.delete("/api/v1/conversations/nonexistent")
        assert resp.status_code == 404


# ===========================================================================
# Tests: DELETE /api/v1/conversations (bulk)
# ===========================================================================

class TestBulkDeleteConversations:
    def test_bulk_delete_empty_list(self, client):
        resp = client.delete("/api/v1/conversations")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 0

    def test_bulk_delete_existing(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        _insert_conv(db_path, "conv_2", "user1")
        resp = client.delete("/api/v1/conversations?ids=conv_1&ids=conv_2")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 2


# ===========================================================================
# Tests: GET /api/v1/conversations/links
# ===========================================================================

class TestListLinks:
    def test_empty_links(self, client):
        resp = client.get("/api/v1/conversations/links")
        assert resp.status_code == 200
        assert resp.json() == {"links": []}


# ===========================================================================
# Tests: POST /api/v1/conversations/{conv_id}/link
# ===========================================================================

class TestCreateLink:
    def test_create_valid_link(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        _insert_conv(db_path, "conv_2", "user1")
        resp = client.post("/api/v1/conversations/conv_1/link", json={
            "target_id": "conv_2",
            "relation_type": "continues",
        })
        assert resp.status_code == 201
        data = resp.json()
        assert data["relation_type"] == "continues"

    def test_invalid_relation_type_returns_400(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        _insert_conv(db_path, "conv_2", "user1")
        resp = client.post("/api/v1/conversations/conv_1/link", json={
            "target_id": "conv_2",
            "relation_type": "invalid_type",
        })
        assert resp.status_code == 400

    def test_self_link_returns_400(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        resp = client.post("/api/v1/conversations/conv_1/link", json={
            "target_id": "conv_1",
            "relation_type": "continues",
        })
        assert resp.status_code == 400

    def test_nonexistent_source_returns_404(self, client, db_path):
        _insert_conv(db_path, "conv_2", "user1")
        resp = client.post("/api/v1/conversations/nonexistent/link", json={
            "target_id": "conv_2",
            "relation_type": "continues",
        })
        assert resp.status_code == 404

    def test_duplicate_link_returns_409(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        _insert_conv(db_path, "conv_2", "user1")
        client.post("/api/v1/conversations/conv_1/link", json={
            "target_id": "conv_2", "relation_type": "continues",
        })
        resp = client.post("/api/v1/conversations/conv_1/link", json={
            "target_id": "conv_2", "relation_type": "continues",
        })
        assert resp.status_code == 409


# ===========================================================================
# Tests: DELETE /api/v1/conversations/{conv_id}/link/{target_id}
# ===========================================================================

class TestDeleteLink:
    def test_delete_existing_link(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        _insert_conv(db_path, "conv_2", "user1")
        client.post("/api/v1/conversations/conv_1/link", json={
            "target_id": "conv_2", "relation_type": "continues",
        })
        resp = client.delete("/api/v1/conversations/conv_1/link/conv_2")
        assert resp.status_code == 204

    def test_delete_nonexistent_link_returns_404(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        resp = client.delete("/api/v1/conversations/conv_1/link/nonexistent")
        assert resp.status_code == 404

    def test_delete_link_source_not_found(self, client):
        resp = client.delete("/api/v1/conversations/nonexistent/link/conv_2")
        assert resp.status_code == 404


# ===========================================================================
# Tests: POST /api/v1/conversations/{conv_id}/add-to-kb
# ===========================================================================

class TestAddToKB:
    def test_add_to_kb(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        resp = client.post("/api/v1/conversations/conv_1/add-to-kb", json={
            "domains": ["domain_a"],
            "tags": ["tag1"],
            "scope": "private",
        })
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_add_to_kb_nonexistent_returns_404(self, client):
        resp = client.post("/api/v1/conversations/nonexistent/add-to-kb", json={
            "domains": ["domain_a"],
        })
        assert resp.status_code == 404


# ===========================================================================
# Tests: POST /api/v1/conversations/{conv_id}/spawn
# ===========================================================================

class TestSpawnConversation:
    def test_spawn_creates_linked_conv(self, client, db_path):
        _insert_conv(db_path, "conv_parent", "user1", "Parent Conv")
        resp = client.post("/api/v1/conversations/conv_parent/spawn", json={})
        assert resp.status_code == 201
        data = resp.json()
        assert "new_conversation_id" in data or "new_id" in data
        assert data.get("parent_id") == "conv_parent"

    def test_spawn_nonexistent_parent_returns_404(self, client):
        resp = client.post("/api/v1/conversations/nonexistent/spawn", json={})
        assert resp.status_code == 404

    def test_spawn_with_custom_title(self, client, db_path):
        _insert_conv(db_path, "conv_parent", "user1", "Parent")
        resp = client.post("/api/v1/conversations/conv_parent/spawn", json={
            "title": "Custom Fork Title"
        })
        assert resp.status_code == 201


# ===========================================================================
# Tests: GET/PUT /api/v1/user/memory-settings
# ===========================================================================

class TestMemorySettings:
    def test_get_default_memory_settings(self, client):
        resp = client.get("/api/v1/user/memory-settings")
        assert resp.status_code == 200
        data = resp.json()
        assert "memory_scope" in data
        assert "memory_retention_days" in data

    def test_update_memory_settings(self, client):
        resp = client.put("/api/v1/user/memory-settings", json={
            "memory_scope": "private",
            "memory_retention_days": 30,
        })
        assert resp.status_code == 200
        assert resp.json()["memory_scope"] == "private"

    def test_update_invalid_scope_returns_400(self, client):
        resp = client.put("/api/v1/user/memory-settings", json={
            "memory_scope": "invalid_scope",
            "memory_retention_days": 30,
        })
        assert resp.status_code == 400


# ===========================================================================
# Tests: GET /api/v1/user/facts, DELETE /api/v1/user/facts
# ===========================================================================

class TestUserFacts:
    def _insert_fact(self, db_path, fact_id="fact_1"):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO kb_user_facts "
            "(id, user_id, fact_type, fact_key, fact_value, source, consent_level, created_at, updated_at) "
            "VALUES (?, 'user1', 'preference', 'key1', 'val1', 'explicit', 'private', "
            "'2026-01-01T00:00:00', '2026-01-01T00:00:00')",
            (fact_id,),
        )
        conn.commit()
        conn.close()

    def test_list_facts_empty(self, client):
        resp = client.get("/api/v1/user/facts")
        assert resp.status_code == 200
        assert resp.json() == {"facts": [], "total": 0}

    def test_list_facts_returns_entries(self, client, db_path):
        self._insert_fact(db_path)
        resp = client.get("/api/v1/user/facts")
        assert resp.status_code == 200
        assert resp.json()["total"] == 1

    def test_edit_fact(self, client, db_path):
        self._insert_fact(db_path)
        resp = client.put("/api/v1/user/facts/fact_1", json={"fact_value": "new_val"})
        assert resp.status_code == 200
        assert resp.json()["fact_value"] == "new_val"

    def test_edit_nonexistent_fact_returns_404(self, client):
        resp = client.put("/api/v1/user/facts/nonexistent", json={"fact_value": "x"})
        assert resp.status_code == 404

    def test_delete_fact(self, client, db_path):
        self._insert_fact(db_path)
        resp = client.delete("/api/v1/user/facts/fact_1")
        assert resp.status_code == 204

    def test_delete_nonexistent_fact_returns_404(self, client):
        resp = client.delete("/api/v1/user/facts/nonexistent")
        assert resp.status_code == 404

    def test_clear_all_facts(self, client, db_path):
        self._insert_fact(db_path, "fact_1")
        self._insert_fact(db_path, "fact_2")
        resp = client.delete("/api/v1/user/facts")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 2


# ===========================================================================
# Tests: GET /api/v1/user/interests
# ===========================================================================

class TestUserInterests:
    def test_list_interests_empty(self, client):
        resp = client.get("/api/v1/user/interests")
        assert resp.status_code == 200
        data = resp.json()
        assert "interests" in data


# ===========================================================================
# Tests: message sync routes
# ===========================================================================

class TestMessageSync:
    def test_post_messages(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        resp = client.post("/api/v1/conversations/conv_1/messages", json={
            "messages": [
                {"id": "msg_1", "seq": 1, "role": "user", "content": "Hello"},
                {"id": "msg_2", "seq": 2, "role": "assistant", "content": "Hi there"},
            ]
        })
        assert resp.status_code == 200
        assert resp.json()["synced"] == 2

    def test_post_messages_idempotent(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        client.post("/api/v1/conversations/conv_1/messages", json={
            "messages": [{"id": "msg_1", "seq": 1, "role": "user", "content": "Hello"}]
        })
        # Same message again — idempotent
        resp = client.post("/api/v1/conversations/conv_1/messages", json={
            "messages": [{"id": "msg_1", "seq": 1, "role": "user", "content": "Hello"}]
        })
        assert resp.status_code == 200
        assert resp.json()["synced"] == 0

    def test_post_messages_conv_not_found(self, client):
        resp = client.post("/api/v1/conversations/nonexistent/messages", json={
            "messages": [{"id": "msg_1", "seq": 1, "role": "user", "content": "Hello"}]
        })
        assert resp.status_code == 404

    def test_get_messages(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        client.post("/api/v1/conversations/conv_1/messages", json={
            "messages": [{"id": "msg_1", "seq": 1, "role": "user", "content": "Hello"}]
        })
        resp = client.get("/api/v1/conversations/conv_1/messages")
        assert resp.status_code == 200
        assert resp.json()["total"] == 1

    def test_get_messages_conv_not_found(self, client):
        resp = client.get("/api/v1/conversations/nonexistent/messages")
        assert resp.status_code == 404

    def test_delete_messages(self, client, db_path):
        _insert_conv(db_path, "conv_1", "user1")
        client.post("/api/v1/conversations/conv_1/messages", json={
            "messages": [{"id": "msg_1", "seq": 1, "role": "user", "content": "Hello"}]
        })
        resp = client.delete("/api/v1/conversations/conv_1/messages")
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 1
