"""
Tests for database.connection_enhanced.DatabaseConnection (C1 coverage sprint).

Uses in-memory SQLite to test all methods without touching the real DB.
"""
from __future__ import annotations

import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from database.connection_enhanced import DatabaseConnection
from services.exceptions import DatabaseError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_conn(path: str = None) -> DatabaseConnection:
    if path is None:
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
    return DatabaseConnection(db_url=f"sqlite:///{path}")


# ---------------------------------------------------------------------------
# Tests: _create_connection
# ---------------------------------------------------------------------------

class TestCreateConnection:
    def test_invalid_url_raises(self):
        conn = DatabaseConnection(db_url="postgresql://localhost/test")
        with pytest.raises(DatabaseError):
            conn._create_connection()

    def test_valid_url_returns_connection(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = _make_conn(path)
            sqlite_conn = conn._create_connection()
            assert sqlite_conn is not None
            sqlite_conn.close()
        finally:
            os.unlink(path)

    def test_in_memory_db_works(self):
        conn = DatabaseConnection(db_url="sqlite:///:memory:")
        sqlite_conn = conn._create_connection()
        assert sqlite_conn is not None
        sqlite_conn.close()


# ---------------------------------------------------------------------------
# Tests: get_connection context manager
# ---------------------------------------------------------------------------

class TestGetConnection:
    def test_yields_connection(self):
        conn = DatabaseConnection(db_url="sqlite:///:memory:")
        with conn.get_connection() as c:
            assert c is not None

    def test_closed_manager_raises(self):
        conn = DatabaseConnection(db_url="sqlite:///:memory:")
        conn.close_all_connections()
        with pytest.raises(DatabaseError):
            with conn.get_connection():
                pass


# ---------------------------------------------------------------------------
# Tests: execute_query
# ---------------------------------------------------------------------------

class TestExecuteQuery:
    def test_select_returns_rows(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = DatabaseConnection(db_url=f"sqlite:///{path}")
            conn.execute_command("CREATE TABLE t (id INTEGER, val TEXT)")
            conn.execute_command("INSERT INTO t VALUES (1, 'hello')")
            rows = conn.execute_query("SELECT * FROM t")
            assert len(rows) == 1
            assert rows[0]["val"] == "hello"
        finally:
            os.unlink(path)

    def test_empty_table_returns_empty_list(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = DatabaseConnection(db_url=f"sqlite:///{path}")
            conn.execute_command("CREATE TABLE t (id INTEGER)")
            rows = conn.execute_query("SELECT * FROM t")
            assert rows == []
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: execute_command
# ---------------------------------------------------------------------------

class TestExecuteCommand:
    def test_insert_returns_rowcount(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = DatabaseConnection(db_url=f"sqlite:///{path}")
            conn.execute_command("CREATE TABLE t (id INTEGER, val TEXT)")
            rowcount = conn.execute_command("INSERT INTO t VALUES (1, 'a')")
            assert rowcount == 1
        finally:
            os.unlink(path)

    def test_update_returns_rowcount(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = DatabaseConnection(db_url=f"sqlite:///{path}")
            conn.execute_command("CREATE TABLE t (id INTEGER, val TEXT)")
            conn.execute_command("INSERT INTO t VALUES (1, 'a')")
            rowcount = conn.execute_command("UPDATE t SET val = 'b' WHERE id = 1")
            assert rowcount == 1
        finally:
            os.unlink(path)

    def test_integrity_error_propagates(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = DatabaseConnection(db_url=f"sqlite:///{path}")
            conn.execute_command("CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT)")
            conn.execute_command("INSERT INTO t VALUES (1, 'a')")
            import sqlite3
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute_command("INSERT INTO t VALUES (1, 'b')")
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: initialize_database
# ---------------------------------------------------------------------------

class TestInitializeDatabase:
    def test_creates_users_table(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = DatabaseConnection(db_url=f"sqlite:///{path}")
            conn.initialize_database()
            rows = conn.execute_query("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")
            assert len(rows) == 1
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: health_check
# ---------------------------------------------------------------------------

class TestHealthCheck:
    def test_healthy_db(self):
        conn = DatabaseConnection(db_url="sqlite:///:memory:")
        result = conn.health_check()
        assert result["status"] == "healthy"

    def test_unhealthy_after_close(self):
        conn = DatabaseConnection(db_url="sqlite:///:memory:")
        conn.close_all_connections()
        result = conn.health_check()
        assert result["status"] == "unhealthy"


# ---------------------------------------------------------------------------
# Tests: close_all_connections
# ---------------------------------------------------------------------------

class TestCloseAllConnections:
    def test_sets_closed_flag(self):
        conn = DatabaseConnection(db_url="sqlite:///:memory:")
        conn.close_all_connections()
        assert conn._closed is True
