"""
Tests for kb.snapshot_service.SnapshotService (C1 coverage sprint).

Uses temp-file SQLite DBs — no network.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.snapshot_service import SnapshotService, get_snapshot_service

_DDL = """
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


def _make_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_DDL)
    conn.commit()
    conn.close()
    return path


# ===========================================================================
# Tests: SnapshotService.save
# ===========================================================================

class TestSnapshotSave:
    def test_save_returns_uuid(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic A", "summary of A")
            assert isinstance(snap_id, str)
            assert len(snap_id) == 36  # UUID format
        finally:
            os.unlink(path)

    def test_save_persists_row(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic A", "summary of A")
            conn = sqlite3.connect(path)
            rows = conn.execute("SELECT * FROM kb_snapshots WHERE id = ?", (snap_id,)).fetchall()
            conn.close()
            assert len(rows) == 1
        finally:
            os.unlink(path)

    def test_save_with_source_ids(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic A", "summary", source_ids=["src1", "src2"])
            conn = sqlite3.connect(path)
            row = conn.execute("SELECT source_ids FROM kb_snapshots WHERE id = ?", (snap_id,)).fetchone()
            conn.close()
            import json
            assert json.loads(row[0]) == ["src1", "src2"]
        finally:
            os.unlink(path)

    def test_save_with_session_id(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic A", "summary", session_id="sess-001")
            conn = sqlite3.connect(path)
            row = conn.execute("SELECT session_id FROM kb_snapshots WHERE id = ?", (snap_id,)).fetchone()
            conn.close()
            assert row[0] == "sess-001"
        finally:
            os.unlink(path)


# ===========================================================================
# Tests: SnapshotService.get_by_topic
# ===========================================================================

class TestGetByTopic:
    def test_empty_db_returns_empty(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            result = svc.get_by_topic("user1", "topic A")
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_matching_snapshots(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "topic A", "summary 1")
            svc.save("user1", "topic A", "summary 2")
            result = svc.get_by_topic("user1", "topic A")
            assert len(result) == 2
        finally:
            os.unlink(path)

    def test_ignores_other_users(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "topic A", "summary 1")
            svc.save("user2", "topic A", "summary for user2")
            result = svc.get_by_topic("user1", "topic A")
            assert len(result) == 1
        finally:
            os.unlink(path)

    def test_case_insensitive_topic_match(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "Topic A", "summary 1")
            result = svc.get_by_topic("user1", "topic a")
            assert len(result) == 1
        finally:
            os.unlink(path)

    def test_limit_applied(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            for i in range(5):
                svc.save("user1", "topic A", f"summary {i}")
            result = svc.get_by_topic("user1", "topic A", limit=3)
            assert len(result) == 3
        finally:
            os.unlink(path)

    def test_get_by_topic_exception_returns_empty(self):
        svc = SnapshotService(db_path="/nonexistent/path/db.db")
        result = svc.get_by_topic("user1", "topic A")
        assert result == []


# ===========================================================================
# Tests: SnapshotService.get_all
# ===========================================================================

class TestGetAll:
    def test_empty_db_returns_empty(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            result = svc.get_all("user1")
            assert result == []
        finally:
            os.unlink(path)

    def test_returns_snapshots_for_user(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "topic A", "summary A")
            svc.save("user1", "topic B", "summary B")
            result = svc.get_all("user1")
            assert len(result) == 2
        finally:
            os.unlink(path)

    def test_get_all_exception_returns_empty(self):
        svc = SnapshotService(db_path="/nonexistent/path/db.db")
        result = svc.get_all("user1")
        assert result == []


# ===========================================================================
# Tests: SnapshotService.compare
# ===========================================================================

class TestCompare:
    def test_compare_fewer_than_2_returns_none(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            svc.save("user1", "topic A", "only summary")
            result = svc.compare("user1", "topic A", api_key="fake-key")
            assert result is None
        finally:
            os.unlink(path)

    def test_compare_no_snapshots_returns_none(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            result = svc.compare("user1", "topic A")
            assert result is None
        finally:
            os.unlink(path)


# ===========================================================================
# Tests: SnapshotService.delete
# ===========================================================================

class TestDelete:
    def test_delete_existing_returns_true(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic A", "summary")
            result = svc.delete(snap_id, "user1")
            assert result is True
        finally:
            os.unlink(path)

    def test_delete_removes_row(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic A", "summary")
            svc.delete(snap_id, "user1")
            remaining = svc.get_by_topic("user1", "topic A")
            assert remaining == []
        finally:
            os.unlink(path)

    def test_delete_wrong_user_does_not_remove(self):
        path = _make_db()
        try:
            svc = SnapshotService(db_path=path)
            snap_id = svc.save("user1", "topic A", "summary")
            svc.delete(snap_id, "user2")  # wrong user
            remaining = svc.get_by_topic("user1", "topic A")
            assert len(remaining) == 1
        finally:
            os.unlink(path)

    def test_delete_exception_returns_false(self):
        svc = SnapshotService(db_path="/nonexistent/path/db.db")
        result = svc.delete("some-id", "user1")
        assert result is False


# ===========================================================================
# Tests: get_snapshot_service singleton
# ===========================================================================

class TestGetSnapshotService:
    def test_returns_snapshot_service_instance(self):
        import kb.snapshot_service as mod
        mod._service = None  # reset singleton
        path = _make_db()
        try:
            svc = get_snapshot_service(db_path=path)
            assert isinstance(svc, SnapshotService)
        finally:
            mod._service = None
            os.unlink(path)

    def test_same_instance_returned(self):
        import kb.snapshot_service as mod
        mod._service = None  # reset singleton
        path = _make_db()
        try:
            s1 = get_snapshot_service(db_path=path)
            s2 = get_snapshot_service(db_path=path)
            assert s1 is s2
        finally:
            mod._service = None
            os.unlink(path)
