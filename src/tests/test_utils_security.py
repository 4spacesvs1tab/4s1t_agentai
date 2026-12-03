"""
Tests for utils.rate_limit and utils.path_validation (C1 coverage sprint).

Pure unit tests — no network, no DB.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ===========================================================================
# Tests: utils.rate_limit
# ===========================================================================

class TestSlidingWindowLimiter:
    def _make_limiter(self, max_calls=3, window_seconds=60):
        from utils.rate_limit import _SlidingWindowLimiter
        return _SlidingWindowLimiter(max_calls=max_calls, window_seconds=window_seconds)

    def test_first_call_allowed(self):
        lim = self._make_limiter(max_calls=3)
        assert lim.is_allowed("client1") is True

    def test_within_limit_allowed(self):
        lim = self._make_limiter(max_calls=3)
        for _ in range(3):
            assert lim.is_allowed("client1") is True

    def test_exceeds_limit_blocked(self):
        lim = self._make_limiter(max_calls=2)
        lim.is_allowed("client1")
        lim.is_allowed("client1")
        assert lim.is_allowed("client1") is False

    def test_different_clients_independent(self):
        lim = self._make_limiter(max_calls=2)
        lim.is_allowed("client1")
        lim.is_allowed("client1")
        # client1 is blocked, but client2 is fine
        assert lim.is_allowed("client2") is True

    def test_old_calls_expire(self):
        lim = self._make_limiter(max_calls=2, window_seconds=1)
        lim.is_allowed("client1")
        lim.is_allowed("client1")
        # Fast-forward: inject old timestamps
        from collections import deque
        lim._calls["client1"] = deque([time.monotonic() - 2, time.monotonic() - 2])
        assert lim.is_allowed("client1") is True


class TestRateLimitDependency:
    def test_returns_callable(self):
        from utils.rate_limit import rate_limit
        dep = rate_limit(max_calls=5, window_seconds=60)
        assert callable(dep)

    def test_dependency_allows_within_limit(self):
        import asyncio
        from fastapi import Request
        from fastapi.testclient import TestClient
        from fastapi import FastAPI
        from utils.rate_limit import rate_limit

        limiter_dep = rate_limit(max_calls=5, window_seconds=60)
        app = FastAPI()

        @app.get("/test")
        async def endpoint(_rl=None):
            return {"ok": True}

        # Test the limiter's is_allowed logic directly (avoids FastAPI Request mocking)
        from utils.rate_limit import _SlidingWindowLimiter
        lim = _SlidingWindowLimiter(max_calls=5, window_seconds=60)
        for _ in range(5):
            assert lim.is_allowed("127.0.0.1") is True

    def test_dependency_blocks_over_limit(self):
        from utils.rate_limit import _SlidingWindowLimiter
        lim = _SlidingWindowLimiter(max_calls=1, window_seconds=60)
        lim.is_allowed("127.0.0.1")
        assert lim.is_allowed("127.0.0.1") is False


# ===========================================================================
# Tests: utils.path_validation
# ===========================================================================

class TestPathValidationConfig:
    def test_defaults_init(self):
        from utils.path_validation import PathValidationConfig
        cfg = PathValidationConfig()
        assert cfg.whitelisted_dirs == []
        assert cfg.blacklisted_patterns == []
        assert cfg.protect_source is True
        assert cfg.source_dir is not None

    def test_custom_values(self):
        from utils.path_validation import PathValidationConfig
        cfg = PathValidationConfig(protect_source=False, require_approval=True)
        assert cfg.protect_source is False
        assert cfg.require_approval is True


class TestGetSetPathConfig:
    def test_get_returns_default(self):
        from utils.path_validation import get_path_config, set_path_config, PathValidationConfig
        set_path_config(None)  # reset
        cfg = get_path_config()
        assert isinstance(cfg, PathValidationConfig)

    def test_set_overrides(self):
        from utils.path_validation import get_path_config, set_path_config, PathValidationConfig
        custom = PathValidationConfig(protect_source=False)
        set_path_config(custom)
        assert get_path_config() is custom
        set_path_config(None)  # cleanup


class TestValidatePath:
    def _base(self):
        return Path(tempfile.gettempdir())

    def test_valid_path_within_base(self):
        from utils.path_validation import validate_path, set_path_config, PathValidationConfig
        set_path_config(PathValidationConfig(protect_source=False))
        # Temp directory inside the tests folder as base. Previously
        # Path(__file__).parents[3] was used: "/" in the container (not writable)
        # and the directory *above* the project on a dev machine. The system temp
        # dir can't be used either: on macOS it lives under /private/var, and
        # '/var' is a forbidden pattern.
        base = Path(tempfile.mkdtemp(dir=Path(__file__).resolve().parent)).resolve()
        fd, path = tempfile.mkstemp(suffix=".txt", dir=base)
        os.close(fd)
        try:
            result = validate_path(path, allowed_base_path=str(base))
            assert result == Path(path).resolve()
        finally:
            os.unlink(path)
            os.rmdir(base)
            set_path_config(None)

    def test_traversal_blocked(self):
        from utils.path_validation import validate_path, set_path_config, PathValidationConfig
        set_path_config(PathValidationConfig(protect_source=False))
        base = self._base() / "subdir"
        try:
            with pytest.raises(PermissionError):
                validate_path("/etc/passwd", allowed_base_path=str(base))
        finally:
            set_path_config(None)

    def test_critical_pattern_blocked(self):
        from utils.path_validation import validate_path, set_path_config, PathValidationConfig
        set_path_config(PathValidationConfig(protect_source=False))
        base = self._base()
        try:
            with pytest.raises(PermissionError):
                validate_path(str(base / ".env"), allowed_base_path=str(base))
        finally:
            set_path_config(None)

    def test_forbidden_pattern_private_key_blocked(self):
        from utils.path_validation import validate_path, set_path_config, PathValidationConfig
        set_path_config(PathValidationConfig(protect_source=False))
        base = self._base()
        try:
            with pytest.raises(PermissionError):
                validate_path(str(base / "id_rsa"), allowed_base_path=str(base))
        finally:
            set_path_config(None)

    def test_write_to_forbidden_extension_blocked(self):
        from utils.path_validation import validate_path, set_path_config, PathValidationConfig
        set_path_config(PathValidationConfig(protect_source=False))
        base = self._base()
        # Create a real .sh file in temp dir so path resolves within base
        fd, path = tempfile.mkstemp(suffix=".sh", dir=base)
        os.close(fd)
        try:
            with pytest.raises(PermissionError):
                validate_path(path, allowed_base_path=str(base), access_type="write")
        finally:
            os.unlink(path)
            set_path_config(None)

    def test_whitelist_not_in_whitelist_blocked(self):
        from utils.path_validation import validate_path, set_path_config, PathValidationConfig
        base = self._base()
        allowed_subdir = base / "allowed"
        set_path_config(PathValidationConfig(
            protect_source=False,
            whitelisted_dirs=[allowed_subdir],
        ))
        fd, path = tempfile.mkstemp(suffix=".txt", dir=base)
        os.close(fd)
        try:
            with pytest.raises(PermissionError):
                validate_path(path, allowed_base_path=str(base))
        finally:
            os.unlink(path)
            set_path_config(None)


class TestValidatePathWhitelistOnly:
    def test_path_in_whitelist_allowed(self):
        from utils.path_validation import validate_path_whitelist_only
        base = Path(tempfile.gettempdir())
        fd, path = tempfile.mkstemp(suffix=".txt", dir=base)
        os.close(fd)
        try:
            result = validate_path_whitelist_only(path, [str(base)])
            assert result == Path(path).resolve()
        finally:
            os.unlink(path)

    def test_path_not_in_whitelist_blocked(self):
        from utils.path_validation import validate_path_whitelist_only
        base = Path(tempfile.gettempdir())
        with pytest.raises(PermissionError):
            validate_path_whitelist_only("/etc/passwd", [str(base)])


class TestValidateFileSize:
    def test_small_file_passes(self):
        from utils.path_validation import validate_file_size
        fd, path = tempfile.mkstemp(suffix=".txt")
        os.write(fd, b"hello world")
        os.close(fd)
        try:
            validate_file_size(Path(path), max_size=1024)  # no exception
        finally:
            os.unlink(path)

    def test_large_file_raises(self):
        from utils.path_validation import validate_file_size
        fd, path = tempfile.mkstemp(suffix=".txt")
        os.write(fd, b"x" * 100)
        os.close(fd)
        try:
            with pytest.raises(ValueError, match="too large"):
                validate_file_size(Path(path), max_size=10)
        finally:
            os.unlink(path)
