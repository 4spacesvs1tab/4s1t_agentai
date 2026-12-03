"""
Tests for services.exceptions, services.circuit_breaker,
services.model_catalog_service (C1 coverage sprint).

No network, no DB — pure unit tests.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ===========================================================================
# Tests: services.exceptions
# ===========================================================================

class TestExceptions:
    def test_database_error_default_message(self):
        from services.exceptions import DatabaseError
        exc = DatabaseError()
        assert "Database" in str(exc)

    def test_auth_error_is_database_error(self):
        from services.exceptions import AuthError, DatabaseError
        exc = AuthError()
        assert isinstance(exc, DatabaseError)

    def test_configuration_error(self):
        from services.exceptions import ConfigurationError
        exc = ConfigurationError("bad config")
        assert "bad config" in str(exc)

    def test_validation_error_is_configuration_error(self):
        from services.exceptions import ValidationError, ConfigurationError
        exc = ValidationError()
        assert isinstance(exc, ConfigurationError)

    def test_service_error(self):
        from services.exceptions import ServiceError
        exc = ServiceError()
        assert "Service" in str(exc)

    def test_circuit_breaker_error_is_service_error(self):
        from services.exceptions import CircuitBreakerError, ServiceError
        exc = CircuitBreakerError()
        assert isinstance(exc, ServiceError)

    def test_external_api_error_is_service_error(self):
        from services.exceptions import ExternalAPIError, ServiceError
        exc = ExternalAPIError()
        assert isinstance(exc, ServiceError)

    def test_authorization_error(self):
        from services.exceptions import AuthorizationError, ServiceError
        exc = AuthorizationError()
        assert isinstance(exc, ServiceError)

    def test_permission_error_is_service_error(self):
        from services.exceptions import PermissionError as PE, ServiceError
        exc = PE()
        assert isinstance(exc, ServiceError)

    def test_mfa_error(self):
        from services.exceptions import MFAError, ServiceError
        exc = MFAError()
        assert isinstance(exc, ServiceError)

    def test_account_locked_error_has_locked_until(self):
        from services.exceptions import AccountLockedError, AuthError
        exc = AccountLockedError(locked_until="2026-04-17T20:00:00Z")
        assert exc.locked_until == "2026-04-17T20:00:00Z"
        assert isinstance(exc, AuthError)

    def test_authentication_error_alias(self):
        from services.exceptions import AuthenticationError, AuthError
        assert AuthenticationError is AuthError


# ===========================================================================
# Tests: services.circuit_breaker
# ===========================================================================

class TestCircuitBreakerConfig:
    def test_defaults(self):
        from services.circuit_breaker import CircuitBreakerConfig
        cfg = CircuitBreakerConfig()
        assert cfg.failure_threshold == 3
        assert cfg.recovery_timeout == 60
        assert cfg.success_threshold == 2

    def test_invalid_failure_threshold(self):
        from services.circuit_breaker import CircuitBreakerConfig
        with pytest.raises(ValueError):
            CircuitBreakerConfig(failure_threshold=0)

    def test_invalid_recovery_timeout(self):
        from services.circuit_breaker import CircuitBreakerConfig
        with pytest.raises(ValueError):
            CircuitBreakerConfig(recovery_timeout=0)

    def test_invalid_success_threshold(self):
        from services.circuit_breaker import CircuitBreakerConfig
        with pytest.raises(ValueError):
            CircuitBreakerConfig(success_threshold=0)

    def test_time_window_must_be_gte_recovery(self):
        from services.circuit_breaker import CircuitBreakerConfig
        with pytest.raises(ValueError):
            CircuitBreakerConfig(time_window=30, recovery_timeout=60)


class TestCircuitBreaker:
    def _make_cb(self, **kwargs):
        from services.circuit_breaker import CircuitBreaker, CircuitBreakerConfig
        cfg = CircuitBreakerConfig(**kwargs)
        return CircuitBreaker("test_cb", cfg)

    def test_initial_state_closed(self):
        from services.circuit_breaker import CircuitState
        cb = self._make_cb()
        assert cb.state == CircuitState.CLOSED

    def test_successful_call_returns_result(self):
        cb = self._make_cb()

        async def _run():
            async def ok():
                return 42
            return await cb.call(ok)

        result = asyncio.run(_run())
        assert result == 42

    def test_failure_increments_count(self):
        cb = self._make_cb(failure_threshold=5)

        async def _run():
            async def fail():
                raise ValueError("oops")
            try:
                await cb.call(fail)
            except Exception:
                pass

        asyncio.run(_run())
        assert cb._failure_count == 1

    def test_threshold_reached_opens_circuit(self):
        from services.circuit_breaker import CircuitState, CircuitBreakerError
        cb = self._make_cb(failure_threshold=2, time_window=120, recovery_timeout=60)

        async def _run():
            async def fail():
                raise ValueError("oops")
            for _ in range(2):
                try:
                    await cb.call(fail)
                except Exception:
                    pass

        asyncio.run(_run())
        assert cb.state == CircuitState.OPEN

    def test_open_circuit_rejects_calls(self):
        from services.circuit_breaker import CircuitState, CircuitBreakerError
        cb = self._make_cb(failure_threshold=1, time_window=120, recovery_timeout=60)

        async def _run():
            async def fail():
                raise ValueError("oops")
            try:
                await cb.call(fail)
            except Exception:
                pass
            # Circuit should be OPEN now — next call should raise CircuitBreakerError
            with pytest.raises(CircuitBreakerError):
                await cb.call(fail)

        asyncio.run(_run())

    def test_get_state_returns_dict(self):
        cb = self._make_cb()
        state = cb.get_state()
        assert state["name"] == "test_cb"
        assert state["state"] == "closed"
        assert state["is_closed"] is True
        assert state["is_open"] is False

    def test_get_state_open_circuit(self):
        from services.circuit_breaker import CircuitState
        cb = self._make_cb(failure_threshold=1, time_window=120, recovery_timeout=60)

        async def _run():
            async def fail():
                raise ValueError("oops")
            try:
                await cb.call(fail)
            except Exception:
                pass

        asyncio.run(_run())
        state = cb.get_state()
        assert state["is_open"] is True
        assert state["time_until_recovery"] is not None

    def test_str_repr(self):
        cb = self._make_cb()
        s = str(cb)
        assert "test_cb" in s
        assert "closed" in s

    def test_reset_counters_on_time_window_expiry(self):
        cb = self._make_cb(failure_threshold=5, time_window=2, recovery_timeout=1)
        # Simulate that last operation was long ago
        cb._last_operation_time = time.time() - 100

        async def _run():
            async def ok():
                return "ok"
            return await cb.call(ok)

        asyncio.run(_run())
        # Counters should have been reset
        assert cb._failure_count == 0

    def test_half_open_recovery(self):
        from services.circuit_breaker import CircuitState
        cb = self._make_cb(
            failure_threshold=1, time_window=120,
            recovery_timeout=1, success_threshold=1,
        )

        async def _run():
            async def fail():
                raise ValueError("oops")
            async def ok():
                return "ok"
            try:
                await cb.call(fail)
            except Exception:
                pass
            # Force past recovery timeout
            cb._last_failure_time = time.time() - 2
            # Next call should transition to HALF_OPEN and succeed → CLOSED
            result = await cb.call(ok)
            return result

        result = asyncio.run(_run())
        assert result == "ok"
        assert cb.state == CircuitState.CLOSED


# ===========================================================================
# Tests: services.model_catalog_service
# ===========================================================================

class _FakeProvider:
    """Minimal ProviderConfig stub."""
    def __init__(
        self,
        name="test_provider",
        base_url="http://localhost/v1",
        api_key=None,
        extra_headers=None,
        ssl_verify=False,
        model_filter="all",
        catalog_strategy="static",
        agent_preferences=None,
    ):
        self.name = name
        self.base_url = base_url
        self.api_key = api_key
        self.extra_headers = extra_headers or {}
        self.ssl_verify = ssl_verify
        self.model_filter = model_filter
        self.catalog_strategy = catalog_strategy
        self.agent_preferences = agent_preferences or {
            "fast": ["model-a", "model-b"],
            "smart": ["model-c"],
        }


class TestCacheEntry:
    def test_freshly_created_is_valid(self):
        from services.model_catalog_service import _CacheEntry
        entry = _CacheEntry(models=[{"id": "m1"}])
        assert entry.is_valid() is True


class TestModelCatalogServiceStatic:
    def test_get_models_static_returns_list(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        provider = _FakeProvider(catalog_strategy="static")

        async def _run():
            return await svc.get_models(provider)

        models = asyncio.run(_run())
        assert isinstance(models, list)
        assert len(models) > 0

    def test_static_fallback_deduplicates(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        # Duplicate model in two preference tiers
        provider = _FakeProvider(
            agent_preferences={"fast": ["model-a", "model-a"], "smart": ["model-a"]},
            catalog_strategy="static",
        )

        async def _run():
            return await svc.get_models(provider)

        models = asyncio.run(_run())
        ids = [m["id"] for m in models]
        assert ids.count("model-a") == 1

    def test_apply_filter_all(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        models = [{"id": "m:free"}, {"id": "m-pro"}]
        result = svc._apply_filter(models, "all")
        assert len(result) == 2

    def test_apply_filter_free(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        models = [{"id": "m:free"}, {"id": "m-pro"}]
        result = svc._apply_filter(models, "free")
        assert all(m["id"].endswith(":free") for m in result)
        assert len(result) == 1

    def test_apply_filter_pro(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        models = [{"id": "m:free"}, {"id": "m-pro"}]
        result = svc._apply_filter(models, "pro")
        assert not any(m["id"].endswith(":free") for m in result)
        assert len(result) == 1

    def test_cache_hit_returns_same(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        provider = _FakeProvider(catalog_strategy="static")

        async def _run():
            first = await svc.get_models(provider)
            second = await svc.get_models(provider)
            return first, second

        first, second = asyncio.run(_run())
        assert first == second

    def test_invalidate_specific_provider(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        provider = _FakeProvider(catalog_strategy="static")

        async def _run():
            await svc.get_models(provider)
            assert "test_provider" in svc._cache
            svc.invalidate("test_provider")
            assert "test_provider" not in svc._cache

        asyncio.run(_run())

    def test_invalidate_all(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        p1 = _FakeProvider(name="p1", catalog_strategy="static")
        p2 = _FakeProvider(name="p2", catalog_strategy="static")

        async def _run():
            await svc.get_models(p1)
            await svc.get_models(p2)
            svc.invalidate()
            assert len(svc._cache) == 0

        asyncio.run(_run())

    def test_get_model_catalog_service_singleton(self):
        from services.model_catalog_service import (
            get_model_catalog_service, ModelCatalogService,
            _catalog_service,
        )
        import services.model_catalog_service as mod
        mod._catalog_service = None  # reset singleton
        s1 = get_model_catalog_service()
        s2 = get_model_catalog_service()
        assert s1 is s2
        mod._catalog_service = None  # cleanup

    def test_fetch_api_falls_back_to_static_on_error(self):
        from services.model_catalog_service import ModelCatalogService
        svc = ModelCatalogService()
        # Bad URL causes connection error → static fallback
        provider = _FakeProvider(
            base_url="http://127.0.0.1:1/v1",
            catalog_strategy="api",
            api_key=None,
        )

        async def _run():
            return await svc._fetch_api(provider)

        models = asyncio.run(_run())
        assert isinstance(models, list)
        # Falls back to static preference models
        ids = [m["id"] for m in models]
        assert "model-a" in ids
