"""
Tests for services.mfa.service.MFAService (C1 coverage sprint).

Uses temp-file SQLite DB + patched get_database_connection.
Requires pyotp, qrcode, cryptography — all present in project deps.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pyotp
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.mfa.service import (
    MFAService,
    MFAType,
    get_mfa_service,
    _encrypt_totp_secret,
    _decrypt_totp_secret,
    _get_fernet,
)


_USERS_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
"""


@pytest.fixture
def mfa_svc():
    from database.connection import DatabaseConnection
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_USERS_DDL)
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) "
        "VALUES ('user1', 'testuser', 'hash', 'user', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) "
        "VALUES ('user2', 'other', 'hash', 'user', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()
    db = DatabaseConnection(db_url=f"sqlite:///{path}")
    with patch("services.mfa.service.get_database_connection", return_value=db):
        svc = MFAService()
    yield svc
    try:
        os.unlink(path)
    except OSError:
        pass


# ===========================================================================
# Tests: module-level helper functions
# ===========================================================================

class TestFernetHelpers:
    def test_encrypt_decrypt_roundtrip(self):
        plain = "JBSWY3DPEHPK3PXP"
        encrypted = _encrypt_totp_secret(plain)
        assert encrypted != plain
        decrypted = _decrypt_totp_secret(encrypted)
        assert decrypted == plain

    def test_decrypt_plaintext_fallback(self):
        # Legacy plaintext (not a Fernet token) is returned as-is
        plain = "JBSWY3DPEHPK3PXP"
        result = _decrypt_totp_secret(plain)
        assert result == plain

    def test_get_fernet_returns_instance(self):
        from cryptography.fernet import Fernet
        f = _get_fernet()
        assert f is not None


# ===========================================================================
# Tests: generate_totp_secret / generate_backup_codes
# ===========================================================================

class TestGenerators:
    def test_generate_totp_secret_returns_base32(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        assert isinstance(secret, str)
        assert len(secret) >= 16

    def test_generate_backup_codes_default_count(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes()
        assert len(codes) == 10

    def test_generate_backup_codes_custom_count(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=5)
        assert len(codes) == 5

    def test_backup_codes_are_unique(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=10)
        assert len(set(codes)) == 10


# ===========================================================================
# Tests: enable_totp_for_user / disable_totp_for_user
# ===========================================================================

class TestEnableDisableTOTP:
    def test_enable_totp_returns_true(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        result = mfa_svc.enable_totp_for_user("user1", secret)
        assert result is True

    def test_enable_totp_twice_returns_false(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        result = mfa_svc.enable_totp_for_user("user1", secret)
        assert result is False

    def test_disable_totp_returns_true(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        result = mfa_svc.disable_totp_for_user("user1")
        assert result is True

    def test_disable_sets_is_enabled_false(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        mfa_svc.disable_totp_for_user("user1")
        assert not mfa_svc.is_mfa_enabled_for_user("user1")

    def test_is_mfa_enabled_false_by_default(self, mfa_svc):
        assert mfa_svc.is_mfa_enabled_for_user("user1") is False

    def test_is_mfa_enabled_true_after_enable(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        assert mfa_svc.is_mfa_enabled_for_user("user1") is True


# ===========================================================================
# Tests: verify_totp_code
# ===========================================================================

class TestVerifyTOTPCode:
    def test_valid_totp_code_returns_true(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        # Generate current valid code
        code = pyotp.TOTP(secret).now()
        assert mfa_svc.verify_totp_code("user1", code) is True

    def test_invalid_totp_code_returns_false(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        assert mfa_svc.verify_totp_code("user1", "000000") is False

    def test_no_totp_registered_returns_false(self, mfa_svc):
        assert mfa_svc.verify_totp_code("user1", "123456") is False


# ===========================================================================
# Tests: enable_backup_codes_for_user / verify_backup_code
# ===========================================================================

class TestBackupCodes:
    def test_enable_backup_codes_returns_true(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=5)
        result = mfa_svc.enable_backup_codes_for_user("user1", codes)
        assert result is True

    def test_valid_backup_code_returns_true_false(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=5)
        mfa_svc.enable_backup_codes_for_user("user1", codes)
        is_valid, is_consumed = mfa_svc.verify_backup_code("user1", codes[0])
        assert is_valid is True
        assert is_consumed is False

    def test_invalid_backup_code_returns_false(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=5)
        mfa_svc.enable_backup_codes_for_user("user1", codes)
        is_valid, _ = mfa_svc.verify_backup_code("user1", "BADCODE1")
        assert is_valid is False

    def test_used_backup_code_cannot_be_reused(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=5)
        mfa_svc.enable_backup_codes_for_user("user1", codes)
        mfa_svc.verify_backup_code("user1", codes[0])  # use it
        is_valid, _ = mfa_svc.verify_backup_code("user1", codes[0])
        assert is_valid is False

    def test_no_backup_codes_returns_false(self, mfa_svc):
        is_valid, _ = mfa_svc.verify_backup_code("user1", "ANYCODE1")
        assert is_valid is False

    def test_update_backup_codes_when_already_exist(self, mfa_svc):
        codes1 = mfa_svc.generate_backup_codes(count=3)
        codes2 = mfa_svc.generate_backup_codes(count=3)
        mfa_svc.enable_backup_codes_for_user("user1", codes1)
        result = mfa_svc.enable_backup_codes_for_user("user1", codes2)
        assert result is True


# ===========================================================================
# Tests: get_user_mfa_methods
# ===========================================================================

class TestGetUserMFAMethods:
    def test_empty_user_returns_empty_list(self, mfa_svc):
        methods = mfa_svc.get_user_mfa_methods("user1")
        assert methods == []

    def test_returns_totp_method(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        methods = mfa_svc.get_user_mfa_methods("user1")
        assert len(methods) == 1
        assert methods[0]["method_type"] == MFAType.TOTP

    def test_returns_backup_codes_method(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=3)
        mfa_svc.enable_backup_codes_for_user("user1", codes)
        methods = mfa_svc.get_user_mfa_methods("user1")
        assert any(m["method_type"] == MFAType.BACKUP_CODES for m in methods)


# ===========================================================================
# Tests: create_verification_session / validate_mfa_session / invalidate_mfa_session
# ===========================================================================

class TestMFASessions:
    def test_create_verification_session_returns_token(self, mfa_svc):
        token = mfa_svc.create_verification_session("user1")
        assert isinstance(token, str)
        assert len(token) > 10

    def test_create_mfa_session_returns_token(self, mfa_svc):
        token = mfa_svc.create_mfa_session("user1")
        assert isinstance(token, str)

    def test_validate_valid_session(self, mfa_svc):
        token = mfa_svc.create_verification_session("user1")
        result = mfa_svc.validate_mfa_session("user1", token)
        assert result is True

    def test_validate_invalid_session(self, mfa_svc):
        result = mfa_svc.validate_mfa_session("user1", "no-such-token")
        assert result is False

    def test_validate_wrong_user(self, mfa_svc):
        token = mfa_svc.create_verification_session("user1")
        result = mfa_svc.validate_mfa_session("user2", token)
        assert result is False

    def test_invalidate_session_returns_true(self, mfa_svc):
        token = mfa_svc.create_verification_session("user1")
        result = mfa_svc.invalidate_mfa_session("user1", token)
        assert result is True

    def test_invalidated_session_no_longer_valid(self, mfa_svc):
        token = mfa_svc.create_verification_session("user1")
        mfa_svc.invalidate_mfa_session("user1", token)
        result = mfa_svc.validate_mfa_session("user1", token)
        assert result is False


# ===========================================================================
# Tests: verify_session
# ===========================================================================

class TestVerifySession:
    def test_invalid_session_token_returns_failure(self, mfa_svc):
        result = mfa_svc.verify_session("no-such-token", "123456")
        assert result["success"] is False

    def test_verify_session_with_valid_totp(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        token = mfa_svc.create_verification_session("user1")
        code = pyotp.TOTP(secret).now()
        result = mfa_svc.verify_session(token, code)
        assert result["success"] is True
        assert result["user_id"] == "user1"

    def test_verify_session_with_invalid_code_returns_failure(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        token = mfa_svc.create_verification_session("user1")
        result = mfa_svc.verify_session(token, "000000")
        assert result["success"] is False

    def test_verify_session_with_backup_code(self, mfa_svc):
        codes = mfa_svc.generate_backup_codes(count=5)
        mfa_svc.enable_backup_codes_for_user("user1", codes)
        token = mfa_svc.create_verification_session("user1")
        result = mfa_svc.verify_session(token, codes[0])
        assert result["success"] is True


# ===========================================================================
# Tests: get_user_mfa_status
# ===========================================================================

class TestGetUserMFAStatus:
    def test_no_mfa_returns_mfa_required_true(self, mfa_svc):
        status = mfa_svc.get_user_mfa_status("user1")
        assert status["mfa_required"] is True
        assert status["mfa_enabled"] is False

    def test_with_totp_enabled_returns_enrollment_complete(self, mfa_svc):
        secret = mfa_svc.generate_totp_secret()
        mfa_svc.enable_totp_for_user("user1", secret)
        status = mfa_svc.get_user_mfa_status("user1")
        assert status["mfa_enabled"] is True
        assert status["enrollment_complete"] is True


# ===========================================================================
# Tests: get_mfa_service singleton
# ===========================================================================

class TestGetMFAServiceSingleton:
    def test_returns_mfa_service_instance(self):
        import services.mfa.service as mod
        from database.connection import DatabaseConnection
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.executescript(_USERS_DDL)
        conn.commit()
        conn.close()
        db = DatabaseConnection(db_url=f"sqlite:///{path}")
        try:
            with patch("services.mfa.service.get_database_connection", return_value=db):
                mod.mfa_service = None
                svc = get_mfa_service()
                assert isinstance(svc, MFAService)
                mod.mfa_service = None
        finally:
            os.unlink(path)
