"""
Sprint 10 C1 — agent_routes.py additional coverage.

Covers the routes not reached by test_6f_rest_api.py:
  - api_root, get_system_status, list_available_tools, execute_tool,
    get_agent_profile, list_providers, simulate_tool_execution,
    verify_session_or_api_token, list/add/remove/block nostr contacts.

Uses direct async calls (matching test_6f_rest_api.py pattern) where
TestClient would add too much setup overhead.
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

os.environ.setdefault("SECRET_KEY", "test_secret_key_12345678901234567890123456789012")
os.environ.setdefault("DATABASE_URL", "sqlite:///test.db")
os.environ.setdefault("ALLOWED_ORIGINS", '["http://localhost:3000"]')
os.environ.setdefault("DEBUG", "true")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_key_info(user_id: str = "user_001") -> Dict[str, Any]:
    return {
        "key_id": "k1",
        "user_id": user_id,
        "role": "user",
        "scopes": "read,write",
        "name": "test key",
        "provider_override": None,
        "model_override": None,
    }


# ===========================================================================
# api_root
# ===========================================================================

class TestApiRoot:
    def test_returns_list_object(self):
        from api.agent_routes import api_root

        mock_prov = MagicMock()
        mock_prov.models = {"general": "model-x"}
        mock_providers = {"prov_a": mock_prov}

        # load_all_providers is imported inside api_root; patch at source
        with patch("config.provider_config.load_all_providers", return_value=mock_providers):
            result = _run(api_root())

        assert result["object"] == "list"
        assert "data" in result

    def test_returns_empty_on_provider_error(self):
        from api.agent_routes import api_root

        with patch("config.provider_config.load_all_providers", side_effect=Exception("config error")):
            result = _run(api_root())

        assert result["object"] == "list"
        assert result["data"] == []


# ===========================================================================
# get_system_status
# ===========================================================================

class TestGetSystemStatus:
    def test_returns_operational_status(self):
        from api.agent_routes import get_system_status

        with patch("config.provider_config.get_active_provider") as mock_prov:
            mock_prov.return_value = MagicMock(api_key="sk-test")
            result = _run(get_system_status())

        assert result["status"] == "operational"
        assert "components" in result
        assert "version" in result

    def test_degraded_when_no_api_key(self):
        from api.agent_routes import get_system_status

        with patch("config.provider_config.get_active_provider") as mock_prov:
            mock_prov.return_value = MagicMock(api_key=None)
            result = _run(get_system_status())

        assert result["components"]["nanogpt"] == "degraded"

    def test_auth_unhealthy_on_db_error(self):
        from api.agent_routes import get_system_status
        import sqlite3

        with patch("config.provider_config.get_active_provider") as mock_prov, \
             patch("sqlite3.connect", side_effect=sqlite3.OperationalError("busy")):
            mock_prov.return_value = MagicMock(api_key="sk-x")
            result = _run(get_system_status())

        assert result["components"]["auth"] == "unhealthy"


# ===========================================================================
# list_available_tools
# ===========================================================================

class TestListAvailableTools:
    def test_returns_tools_list(self):
        from api.agent_routes import list_available_tools

        key_info = _make_key_info()
        result = _run(list_available_tools(_key=key_info))

        assert "tools" in result
        assert isinstance(result["tools"], list)
        assert len(result["tools"]) >= 1
        # Verify structure
        tool = result["tools"][0]
        assert "name" in tool
        assert "description" in tool


# ===========================================================================
# simulate_tool_execution / execute_tool
# ===========================================================================

class TestSimulateToolExecution:
    def test_calculator_add(self):
        from api.agent_routes import simulate_tool_execution

        result = _run(simulate_tool_execution("calculator", {"operation": "add", "a": 3, "b": 4}))
        assert result == 7

    def test_calculator_subtract(self):
        from api.agent_routes import simulate_tool_execution

        result = _run(simulate_tool_execution("calculator", {"operation": "subtract", "a": 10, "b": 3}))
        assert result == 7

    def test_calculator_multiply(self):
        from api.agent_routes import simulate_tool_execution

        result = _run(simulate_tool_execution("calculator", {"operation": "multiply", "a": 6, "b": 7}))
        assert result == 42

    def test_calculator_divide(self):
        from api.agent_routes import simulate_tool_execution

        result = _run(simulate_tool_execution("calculator", {"operation": "divide", "a": 10, "b": 2}))
        assert result == 5.0

    def test_calculator_divide_by_zero(self):
        from api.agent_routes import simulate_tool_execution

        result = _run(simulate_tool_execution("calculator", {"operation": "divide", "a": 5, "b": 0}))
        assert result == "Cannot divide by zero"

    def test_calculator_unknown_operation_raises(self):
        from api.agent_routes import simulate_tool_execution

        with pytest.raises(ValueError, match="Unknown operation"):
            _run(simulate_tool_execution("calculator", {"operation": "modulo", "a": 5, "b": 3}))

    def test_echo_tool(self):
        from api.agent_routes import simulate_tool_execution

        result = _run(simulate_tool_execution("echo", {"text": "hello world"}))
        assert result["echo"] == "hello world"
        assert "received_at" in result

    def test_unknown_tool_raises(self):
        from api.agent_routes import simulate_tool_execution

        with pytest.raises(ValueError, match="Unknown tool"):
            _run(simulate_tool_execution("no_such_tool", {}))


class TestExecuteTool:
    def test_calculator_execute_success(self):
        from api.agent_routes import execute_tool, ToolExecutionRequest

        key_info = _make_key_info()
        req = ToolExecutionRequest(tool_name="calculator",
                                   arguments={"operation": "add", "a": 1, "b": 2})
        result = _run(execute_tool(req, _key=key_info))

        assert result.success is True
        assert result.result == 3
        assert result.tool_name == "calculator"

    def test_unknown_tool_execute_returns_failure(self):
        from api.agent_routes import execute_tool, ToolExecutionRequest

        key_info = _make_key_info()
        req = ToolExecutionRequest(tool_name="unknown_tool", arguments={})
        result = _run(execute_tool(req, _key=key_info))

        assert result.success is False
        assert result.error is not None


# ===========================================================================
# get_agent_profile
# ===========================================================================

class TestGetAgentProfile:
    def test_returns_profile_dict(self):
        from api.agent_routes import get_agent_profile

        key_info = _make_key_info()
        result = _run(get_agent_profile(_key=key_info))

        assert "agent_id" in result
        assert "permissions" in result


# ===========================================================================
# list_providers
# ===========================================================================

class TestListProviders:
    def test_returns_providers_list(self):
        from api.agent_routes import list_providers

        mock_provider = MagicMock()
        mock_provider.display_name = "Test Provider"
        mock_provider.base_url = "https://api.example.com"
        mock_provider.catalog_strategy = "static"
        mock_provider.model_filter = None
        mock_provider.agent_preferences = {"general": "model-x"}

        mock_providers = {"test_prov": mock_provider}

        key_info = _make_key_info()
        with patch("config.provider_config.load_all_providers", return_value=mock_providers):
            result = _run(list_providers(_key=key_info))

        assert "providers" in result
        assert result["total"] >= 1


# ===========================================================================
# verify_session_or_api_token — fallback to JWT path
# ===========================================================================

class TestVerifySessionOrApiToken:
    def test_valid_api_key_returned_directly(self):
        """Bearer key validates against api_keys DB → returns key_info."""
        from api.agent_routes import verify_session_or_api_token

        expected = _make_key_info()
        mock_req = MagicMock()
        mock_req.headers = {}

        with patch("api.agent_routes.get_api_key_service") as mock_svc:
            mock_svc.return_value.validate_api_key.return_value = expected
            result = _run(verify_session_or_api_token(
                request=mock_req,
                authorization="Bearer valid_api_key",
            ))

        assert result == expected

    def test_falls_back_to_session_jwt_when_key_invalid(self):
        """API key doesn't match; fall back to require_auth (JWT/cookie)."""
        from api.agent_routes import verify_session_or_api_token

        fake_user = {"id": "jwt_user", "role": "user", "mfa_verified": True}
        mock_req = MagicMock()

        with patch("api.agent_routes.get_api_key_service") as mock_svc, \
             patch("api.security_dependencies.require_auth", return_value=fake_user) as mock_auth:
            mock_svc.return_value.validate_api_key.return_value = None
            # require_auth is async; wrap it
            async def _fake_require_auth(req):
                return fake_user
            mock_auth.side_effect = _fake_require_auth

            result = _run(verify_session_or_api_token(
                request=mock_req,
                authorization="Bearer not_a_valid_key",
            ))

        assert result["id"] == "jwt_user"

    def test_no_bearer_header_falls_back_to_session(self):
        """No Authorization header → skip API key check, try session directly."""
        from api.agent_routes import verify_session_or_api_token

        fake_user = {"id": "session_user", "role": "user", "mfa_verified": True}
        mock_req = MagicMock()

        with patch("api.security_dependencies.require_auth") as mock_auth:
            async def _fake_require_auth(req):
                return fake_user
            mock_auth.side_effect = _fake_require_auth

            result = _run(verify_session_or_api_token(
                request=mock_req,
                authorization=None,
            ))

        assert result["id"] == "session_user"


# ===========================================================================
# admin_reset_client
# ===========================================================================

class TestAdminResetClient:
    def test_reset_client_calls_reset_and_returns_ok(self):
        from api.agent_routes import admin_reset_client

        user_info = {"id": "admin_uid", "role": "admin", "mfa_verified": True}
        with patch("core.api_client.reset_api_client", new_callable=AsyncMock) as mock_reset:
            result = _run(admin_reset_client(_user=user_info))

        assert result["ok"] is True
        mock_reset.assert_awaited_once()
