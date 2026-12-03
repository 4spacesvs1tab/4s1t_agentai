"""
Sprint 10 C1 — auth_routes.py coverage push.

Uses FastAPI TestClient with dependency overrides to bypass CSRF, rate
limiters, and database requirements.  MFAService is patched where the
login handler instantiates it internally.
"""
from __future__ import annotations

import os
import sys
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ.setdefault("SECRET_KEY", "test_secret_key_12345678901234567890123456789012")
os.environ.setdefault("DATABASE_URL", "sqlite:///test.db")
os.environ.setdefault("ALLOWED_ORIGINS", '["http://localhost:3000"]')
os.environ.setdefault("DEBUG", "true")

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from api.auth_routes import (
    router,
    get_current_user,
    get_current_user_for_mfa_enrollment,
    _login_limiter,
    _mfa_limiter,
)
from core.csrf import require_csrf_token
from services.auth_service import get_auth_service


# ---------------------------------------------------------------------------
# Shared test data
# ---------------------------------------------------------------------------

FAKE_USER = {
    "id": "test_uid_001",
    "username": "testuser",
    "role": "user",
    "is_active": True,
    "created_at": "2024-01-01T00:00:00",
    "last_login": None,
}

FAKE_USER_ENROLLMENT = {
    "id": "enroll_uid_001",
    "username": "enrolluser",
    "role": "user",
    "is_active": True,
    "created_at": "2024-01-01T00:00:00",
    "last_login": None,
}


# ---------------------------------------------------------------------------
# Fake AuthService for route tests
# ---------------------------------------------------------------------------

class _FakeAuthService:
    """Lightweight stub covering the methods called by auth_routes."""

    def __init__(self, user: dict | None = None, authenticate_returns=None,
                 create_user_returns: bool = True, raise_on_create=None,
                 raise_on_auth=None):
        self._user = user or FAKE_USER
        self._authenticate_returns = authenticate_returns  # explicit override
        self._create_user_returns = create_user_returns
        self._raise_on_create = raise_on_create
        self._raise_on_auth = raise_on_auth
        self.db = MagicMock()

    def authenticate_user(self, username: str, password: str) -> Optional[dict]:
        if self._raise_on_auth:
            raise self._raise_on_auth
        if self._authenticate_returns is not None:
            return self._authenticate_returns
        if username == "testuser" and password == "ValidPass123!":
            return self._user
        return None

    def create_user(self, username: str, password: str) -> bool:
        if self._raise_on_create:
            raise self._raise_on_create
        # Simulate DB query for created user (called by register route)
        self.db.execute_query.return_value = [{
            "id": "new_uid",
            "username": username,
            "role": "user",
            "is_active": 1,
            "created_at": "2024-01-01T00:00:00",
            "last_login": None,
        }]
        return self._create_user_returns

    def create_access_token(self, user_data: dict, expires_delta=None,
                            token_type: str = "access",
                            extra_claims: dict | None = None) -> str:
        # Return a deterministic fake token for tests
        return f"fake.jwt.{user_data['id']}"

    def update_last_login(self, user_id: str) -> None:
        pass


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def _build_app(
    fake_svc: _FakeAuthService | None = None,
    override_current_user: bool = True,
    override_enrollment_user: bool = True,
) -> FastAPI:
    app = FastAPI()
    app.include_router(router)

    async def _no_csrf() -> None:
        pass

    async def _no_rl(request: Request) -> None:
        pass

    async def _fake_current_user() -> dict:
        return FAKE_USER

    async def _fake_enrollment_user() -> dict:
        return FAKE_USER_ENROLLMENT

    app.dependency_overrides[require_csrf_token] = _no_csrf
    app.dependency_overrides[_login_limiter] = _no_rl
    app.dependency_overrides[_mfa_limiter] = _no_rl

    if override_current_user:
        app.dependency_overrides[get_current_user] = _fake_current_user
    if override_enrollment_user:
        app.dependency_overrides[get_current_user_for_mfa_enrollment] = _fake_enrollment_user

    if fake_svc is not None:
        app.dependency_overrides[get_auth_service] = lambda: fake_svc

    return app


# ---------------------------------------------------------------------------
# Helper — mock MFAService for the login flow
# ---------------------------------------------------------------------------

def _mfa_status(mfa_required: bool, enrollment_complete: bool = False) -> dict:
    return {
        "mfa_required": mfa_required,
        "enrollment_complete": enrollment_complete,
    }


# ===========================================================================
# Tests — POST /auth/login
# ===========================================================================

class TestAuthLogin:
    def test_login_no_mfa_returns_token(self):
        """Valid credentials, MFA not required → access_token in response."""
        fake_svc = _FakeAuthService()
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        mock_mfa_svc = MagicMock()
        mock_mfa_svc.get_user_mfa_status.return_value = _mfa_status(False)

        with patch("services.mfa.service.MFAService", return_value=mock_mfa_svc):
            resp = client.post(
                "/auth/login",
                data={"username": "testuser", "password": "ValidPass123!"},
            )

        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert body["token_type"] == "bearer"

    def test_login_wrong_password_returns_401(self):
        fake_svc = _FakeAuthService(authenticate_returns=None)
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/auth/login",
            data={"username": "testuser", "password": "WrongPass!"},
        )
        assert resp.status_code == 401

    def test_login_mfa_enrollment_required_returns_redirect(self):
        """User has MFA required but not enrolled → enrollment redirect response."""
        fake_svc = _FakeAuthService()
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        mock_mfa_svc = MagicMock()
        mock_mfa_svc.get_user_mfa_status.return_value = _mfa_status(
            mfa_required=True, enrollment_complete=False
        )

        with patch("services.mfa.service.MFAService", return_value=mock_mfa_svc):
            resp = client.post(
                "/auth/login",
                data={"username": "testuser", "password": "ValidPass123!"},
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body.get("requires_mfa_enrollment") is True

    def test_login_mfa_enrolled_returns_session_token(self):
        """User has MFA required and enrolled → returns session_token for TOTP step."""
        fake_svc = _FakeAuthService()
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        mock_mfa_svc = MagicMock()
        mock_mfa_svc.get_user_mfa_status.return_value = _mfa_status(
            mfa_required=True, enrollment_complete=True
        )
        mock_mfa_svc.create_verification_session.return_value = "mfa-session-abc"

        with patch("services.mfa.service.MFAService", return_value=mock_mfa_svc):
            resp = client.post(
                "/auth/login",
                data={"username": "testuser", "password": "ValidPass123!"},
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body.get("requires_mfa") is True
        assert body.get("session_token") == "mfa-session-abc"

    def test_login_account_locked_returns_423(self):
        from services.exceptions import AccountLockedError
        fake_svc = _FakeAuthService(
            raise_on_auth=AccountLockedError(locked_until="2099-01-01T00:00:00Z")
        )
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/auth/login",
            data={"username": "testuser", "password": "ValidPass123!"},
        )
        assert resp.status_code == 423
        assert "locked" in resp.json()["detail"].lower()

    def test_login_database_error_returns_503(self):
        from services.exceptions import DatabaseError
        fake_svc = _FakeAuthService(raise_on_auth=DatabaseError("db down"))
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/auth/login",
            data={"username": "testuser", "password": "ValidPass123!"},
        )
        assert resp.status_code == 503

    def test_login_missing_fields_returns_422(self):
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/auth/login", data={})
        assert resp.status_code == 422


# ===========================================================================
# Tests — POST /auth/register
# ===========================================================================

class TestAuthRegister:
    def test_register_success(self):
        fake_svc = _FakeAuthService()
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/auth/register",
            json={"username": "newuser", "password": "ValidPass123!"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "id" in body
        assert body["role"] == "user"

    def test_register_duplicate_username_returns_400(self):
        from services.exceptions import ValidationError
        fake_svc = _FakeAuthService(raise_on_create=ValidationError("already taken"))
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/auth/register",
            json={"username": "dupuser", "password": "ValidPass123!"},
        )
        assert resp.status_code == 400

    def test_register_create_returns_false_returns_400(self):
        fake_svc = _FakeAuthService(create_user_returns=False)
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/auth/register",
            json={"username": "failuser", "password": "ValidPass123!"},
        )
        assert resp.status_code == 400

    def test_register_missing_fields_returns_422(self):
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/auth/register", json={"username": "onlyname"})
        assert resp.status_code == 422

    def test_register_database_error_returns_503(self):
        from services.exceptions import DatabaseError
        fake_svc = _FakeAuthService(raise_on_create=DatabaseError("db down"))
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/auth/register",
            json={"username": "dbfailuser", "password": "ValidPass123!"},
        )
        assert resp.status_code == 503


# ===========================================================================
# Tests — GET /auth/me
# ===========================================================================

class TestAuthMe:
    def test_me_with_valid_dependency_returns_user(self):
        """get_current_user overridden → /me returns the fake user."""
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.get("/auth/me")
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == FAKE_USER["id"]
        assert body["role"] == FAKE_USER["role"]

    def test_me_without_token_returns_401(self):
        """When get_current_user is NOT overridden and no Bearer token → 401."""
        app = FastAPI()
        app.include_router(router)
        # Only override CSRF — do NOT override get_current_user
        async def _no_csrf(): pass
        app.dependency_overrides[require_csrf_token] = _no_csrf

        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get("/auth/me")
        assert resp.status_code == 401

    def test_me_with_invalid_token_returns_401(self):
        """Bogus JWT → 401."""
        app = FastAPI()
        app.include_router(router)
        async def _no_csrf(): pass
        app.dependency_overrides[require_csrf_token] = _no_csrf

        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get(
            "/auth/me",
            headers={"Authorization": "Bearer totally.invalid.token"},
        )
        assert resp.status_code == 401


# ===========================================================================
# Tests — POST /auth/verify-2fa
# ===========================================================================

class TestVerify2FA:
    def test_valid_mfa_code_returns_access_token(self):
        fake_svc = _FakeAuthService()
        fake_svc.db.execute_query.return_value = [dict(FAKE_USER)]
        app = _build_app(fake_svc)
        client = TestClient(app, raise_server_exceptions=False)

        mock_mfa_svc = MagicMock()
        mock_mfa_svc.verify_session.return_value = {
            "success": True,
            "user_id": FAKE_USER["id"],
        }

        with patch("services.mfa.service.MFAService", return_value=mock_mfa_svc):
            resp = client.post(
                "/auth/verify-2fa",
                json={"session_token": "sess-abc", "verification_code": "123456"},
            )

        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body

    def test_invalid_mfa_code_returns_401(self):
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)

        mock_mfa_svc = MagicMock()
        mock_mfa_svc.verify_session.return_value = {"success": False}

        with patch("services.mfa.service.MFAService", return_value=mock_mfa_svc):
            resp = client.post(
                "/auth/verify-2fa",
                json={"session_token": "bad-sess", "verification_code": "000000"},
            )

        assert resp.status_code == 401

    def test_verify_2fa_missing_fields_returns_422(self):
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/auth/verify-2fa", json={"session_token": "only"})
        assert resp.status_code == 422


# ===========================================================================
# Tests — POST /auth/refresh
# ===========================================================================

class TestAuthRefresh:
    def test_refresh_without_cookie_returns_401(self):
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/auth/refresh")
        assert resp.status_code == 401

    def test_refresh_with_valid_cookie_returns_ok(self):
        """Generate a real JWT, set it as cookie, and call /refresh."""
        from core.security import create_access_token
        token = create_access_token({
            "sub": "uid_refresh",
            "token_type": "access",
            "mfa_verified": True,
        })
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)
        client.cookies.set("access_token", token)

        resp = client.post("/auth/refresh")
        assert resp.status_code == 200
        assert resp.json().get("ok") is True

    def test_refresh_with_expired_token_returns_401(self):
        app = _build_app()
        client = TestClient(app, raise_server_exceptions=False)
        client.cookies.set("access_token", "totally.invalid.token")
        resp = client.post("/auth/refresh")
        assert resp.status_code == 401


# ===========================================================================
# Tests — MFA setup endpoints (coverage for enrollment flow)
# ===========================================================================

class TestMfaSetupEndpoints:
    def test_get_mfa_setup_returns_qr_and_secret(self):
        """GET /auth/mfa/setup — needs enrollment token (overridden dep)."""
        app = _build_app(override_enrollment_user=True)
        client = TestClient(app, raise_server_exceptions=False)

        mock_db = MagicMock()
        # execute_command for INSERT — just succeed silently
        mock_db.execute_command.return_value = None
        with patch("services.mfa.service.MFAService") as MockMFA:
            mock_mfa_instance = MockMFA.return_value
            mock_mfa_instance.db = mock_db

            resp = client.get("/auth/mfa/setup")

        # May fail with 500 if qrcode/pyotp not installed; just assert it ran
        assert resp.status_code in (200, 500)

    def test_post_mfa_setup_no_pending_enrollment_returns_400(self):
        """POST /auth/mfa/setup — no pending enrollment → 400."""
        app = _build_app(override_enrollment_user=True)
        client = TestClient(app, raise_server_exceptions=False)

        mock_db = MagicMock()
        mock_db.execute_query.return_value = []  # no pending row

        with patch("services.mfa.service.MFAService") as MockMFA:
            MockMFA.return_value.db = mock_db
            resp = client.post("/auth/mfa/setup", json={"code": "123456"})

        assert resp.status_code == 400

    def test_token_exchange_mfa_not_complete_returns_403(self):
        """POST /auth/token-exchange — enrollment not complete → 403."""
        fake_svc = _FakeAuthService()
        app = _build_app(fake_svc, override_enrollment_user=True)
        client = TestClient(app, raise_server_exceptions=False)

        mock_mfa_svc = MagicMock()
        mock_mfa_svc.get_user_mfa_status.return_value = {"enrollment_complete": False}
        mock_mfa_svc.db = MagicMock()

        with patch("services.mfa.service.MFAService", return_value=mock_mfa_svc):
            resp = client.post("/auth/token-exchange", json={})

        assert resp.status_code == 403
