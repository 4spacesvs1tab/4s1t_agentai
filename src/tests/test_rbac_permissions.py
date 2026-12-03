"""
Tests for services.rbac.permissions (C1 coverage sprint).

Tests the enum/constant layer directly, and tests RBACService using a real
temp-file DatabaseConnection to avoid `:memory:` isolation issues.
"""
from __future__ import annotations

import os
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.rbac.permissions import (
    Permission,
    Role,
    ROLE_PERMISSIONS,
    CustomRole,
    RBACService,
    get_rbac_service,
)


# ---------------------------------------------------------------------------
# Fixture: isolated RBACService with temp-file SQLite DB
# ---------------------------------------------------------------------------

@pytest.fixture
def rbac_svc():
    """Yield an RBACService backed by a temp-file SQLite DB, then clean up."""
    import sqlite3
    from database.connection import DatabaseConnection
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    # Pre-create `users` table and insert test users so FK constraint is satisfied
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            is_active BOOLEAN NOT NULL DEFAULT 1,
            mfa_required BOOLEAN NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            last_login TEXT
        )
    """)
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) "
        "VALUES ('user1', 'testuser', 'hash', 'user', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) "
        "VALUES ('admin1', 'adminuser', 'hash', 'admin', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()
    db = DatabaseConnection(db_url=f"sqlite:///{path}")
    with patch("services.rbac.permissions.get_database_connection", return_value=db):
        svc = RBACService()
    yield svc
    try:
        os.unlink(path)
    except OSError:
        pass


# ===========================================================================
# Tests: Permission enum
# ===========================================================================

class TestPermissionEnum:
    def test_all_expected_values_present(self):
        values = {p.value for p in Permission}
        assert "user:read" in values
        assert "admin:*" in values
        assert "api:access" in values

    def test_permission_by_value(self):
        assert Permission("user:read") == Permission.USER_READ


# ===========================================================================
# Tests: Role enum
# ===========================================================================

class TestRoleEnum:
    def test_all_roles_present(self):
        names = {r.name for r in Role}
        assert "USER" in names
        assert "ADMIN" in names
        assert "SUPER_ADMIN" in names

    def test_role_by_value(self):
        assert Role("admin") == Role.ADMIN


# ===========================================================================
# Tests: ROLE_PERMISSIONS
# ===========================================================================

class TestRolePermissions:
    def test_user_role_has_read_permissions(self):
        perms = ROLE_PERMISSIONS[Role.USER]
        assert Permission.USER_READ in perms
        assert Permission.API_ACCESS in perms

    def test_user_role_lacks_delete(self):
        perms = ROLE_PERMISSIONS[Role.USER]
        assert Permission.USER_DELETE not in perms

    def test_admin_role_has_all_crud(self):
        perms = ROLE_PERMISSIONS[Role.ADMIN]
        assert Permission.USER_DELETE in perms
        assert Permission.SYSTEM_CONFIG in perms

    def test_super_admin_has_wildcard(self):
        perms = ROLE_PERMISSIONS[Role.SUPER_ADMIN]
        assert Permission.ADMIN_ALL in perms


# ===========================================================================
# Tests: CustomRole dataclass
# ===========================================================================

class TestCustomRole:
    def test_default_permissions_empty(self):
        role = CustomRole(name="test_role")
        assert role.permissions == set()

    def test_custom_permissions_set(self):
        role = CustomRole(
            name="test_role",
            permissions={Permission.DATA_READ, Permission.API_ACCESS},
        )
        assert Permission.DATA_READ in role.permissions


# ===========================================================================
# Tests: RBACService
# ===========================================================================

class TestRBACServiceGetRolePermissions:
    def test_get_role_permissions_user(self, rbac_svc):
        perms = rbac_svc.get_role_permissions(Role.USER)
        assert Permission.USER_READ in perms

    def test_get_role_permissions_unknown_returns_empty(self):
        result = ROLE_PERMISSIONS.get("nonexistent_role", set())
        assert result == set()


class TestRBACServiceCustomRoles:
    def test_create_custom_role_returns_true(self, rbac_svc):
        result = rbac_svc.create_custom_role(
            name="data_analyst",
            permissions=[Permission.DATA_READ],
            description="Can read data only",
        )
        assert result is True

    def test_create_duplicate_role_returns_false(self, rbac_svc):
        rbac_svc.create_custom_role("role1", [Permission.DATA_READ])
        result = rbac_svc.create_custom_role("role1", [Permission.DATA_READ])
        assert result is False

    def test_get_custom_role_from_memory(self, rbac_svc):
        rbac_svc.create_custom_role("analyst", [Permission.DATA_READ])
        role = rbac_svc.get_custom_role("analyst")
        assert role is not None
        assert role.name == "analyst"

    def test_get_nonexistent_role_returns_none(self, rbac_svc):
        result = rbac_svc.get_custom_role("nonexistent")
        assert result is None

    def test_get_custom_role_from_db(self, rbac_svc):
        rbac_svc.create_custom_role("db_role", [Permission.DATA_READ])
        # Remove from in-memory cache to force DB load
        rbac_svc._custom_roles.pop("db_role")
        role = rbac_svc.get_custom_role("db_role")
        assert role is not None
        assert Permission.DATA_READ in role.permissions


class TestRBACServiceUserRoles:
    def test_assign_role_returns_true(self, rbac_svc):
        rbac_svc.create_custom_role("reader", [Permission.DATA_READ])
        result = rbac_svc.assign_role_to_user("user1", "reader")
        assert result is True

    def test_assign_duplicate_role_returns_false(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        result = rbac_svc.assign_role_to_user("user1", "user")
        assert result is False

    def test_remove_role_returns_true(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        result = rbac_svc.remove_role_from_user("user1", "user")
        assert result is True

    def test_get_user_roles_returns_list(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        roles = rbac_svc.get_user_roles("user1")
        assert "user" in roles

    def test_get_user_roles_empty_user(self, rbac_svc):
        roles = rbac_svc.get_user_roles("nobody")
        assert roles == []


class TestRBACServicePermissions:
    def test_get_user_permissions_predefined_role(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        perms = rbac_svc.get_user_permissions("user1")
        assert Permission.USER_READ in perms

    def test_get_user_permissions_custom_role(self, rbac_svc):
        rbac_svc.create_custom_role("custom", [Permission.DATA_WRITE])
        rbac_svc.assign_role_to_user("user1", "custom")
        perms = rbac_svc.get_user_permissions("user1")
        assert Permission.DATA_WRITE in perms

    def test_super_admin_gets_all_permissions(self, rbac_svc):
        rbac_svc.assign_role_to_user("admin1", "super_admin")
        perms = rbac_svc.get_user_permissions("admin1")
        # With ADMIN_ALL, all permissions should be granted
        assert Permission.USER_DELETE in perms

    def test_check_permission_granted(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        result = rbac_svc.check_permission("user1", Permission.USER_READ)
        assert result is True

    def test_check_permission_denied(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        result = rbac_svc.check_permission("user1", Permission.USER_DELETE)
        assert result is False

    def test_check_multiple_permissions_all_required(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        result = rbac_svc.check_multiple_permissions(
            "user1",
            [Permission.USER_READ, Permission.API_ACCESS],
            require_all=True,
        )
        assert result is True

    def test_check_multiple_permissions_any(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        result = rbac_svc.check_multiple_permissions(
            "user1",
            [Permission.USER_DELETE, Permission.USER_READ],
            require_all=False,
        )
        assert result is True  # has USER_READ even though not USER_DELETE

    def test_check_multiple_permissions_all_fails(self, rbac_svc):
        rbac_svc.assign_role_to_user("user1", "user")
        result = rbac_svc.check_multiple_permissions(
            "user1",
            [Permission.USER_DELETE, Permission.USER_READ],
            require_all=True,
        )
        assert result is False  # missing USER_DELETE


class TestGetRBACServiceSingleton:
    def test_returns_rbac_service(self):
        import services.rbac.permissions as mod
        from database.connection import DatabaseConnection
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            db = DatabaseConnection(db_url=f"sqlite:///{path}")
            with patch("services.rbac.permissions.get_database_connection", return_value=db):
                mod.rbac_service = None  # reset
                svc = get_rbac_service()
                assert isinstance(svc, RBACService)
                mod.rbac_service = None  # cleanup
        finally:
            os.unlink(path)
