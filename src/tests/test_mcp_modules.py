"""
Tests for mcp/security.py, mcp/tool_result_processing.py, mcp/tool_framework.py,
and mcp/sandbox.py (C1 coverage sprint).

Pure unit tests — no network, no DB.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ===========================================================================
# Tests: mcp.security
# ===========================================================================

class TestClientIdentity:
    def test_creation(self):
        from mcp.security import ClientIdentity
        ci = ClientIdentity(client_id="client1", permissions={"read", "write"})
        assert ci.client_id == "client1"
        assert "read" in ci.permissions

    def test_default_empty_permissions(self):
        from mcp.security import ClientIdentity
        ci = ClientIdentity(client_id="client1")
        assert ci.permissions == set()


class TestAuthenticationManager:
    def test_add_valid_token(self):
        from mcp.security import AuthenticationManager
        mgr = AuthenticationManager()
        result = mgr.add_valid_token("my-token", {"read"})
        assert result is True
        assert mgr.is_valid_token("my-token") is True

    def test_invalid_token_not_recognized(self):
        from mcp.security import AuthenticationManager
        mgr = AuthenticationManager()
        assert mgr.is_valid_token("bad-token") is False

    def test_authenticate_valid_client(self):
        from mcp.security import AuthenticationManager
        mgr = AuthenticationManager(valid_tokens={"token123": {"read"}})
        identity = mgr.authenticate_client("client1", "token123")
        assert identity is not None
        assert identity.client_id == "client1"
        assert "read" in identity.permissions

    def test_authenticate_invalid_token_returns_none(self):
        from mcp.security import AuthenticationManager
        mgr = AuthenticationManager()
        result = mgr.authenticate_client("client1", "wrong-token")
        assert result is None

    def test_has_permission_true(self):
        from mcp.security import AuthenticationManager, ClientIdentity
        mgr = AuthenticationManager()
        ci = ClientIdentity(client_id="c1", permissions={"read"})
        assert mgr.has_permission(ci, "read") is True

    def test_has_permission_false(self):
        from mcp.security import AuthenticationManager, ClientIdentity
        mgr = AuthenticationManager()
        ci = ClientIdentity(client_id="c1", permissions={"read"})
        assert mgr.has_permission(ci, "write") is False


class TestRateLimiter:
    def test_first_request_allowed(self):
        from mcp.security import RateLimiter
        limiter = RateLimiter(requests_per_minute=10)
        assert limiter.is_allowed("client1") is True

    def test_within_limit_allowed(self):
        from mcp.security import RateLimiter
        limiter = RateLimiter(requests_per_minute=5)
        for _ in range(5):
            assert limiter.is_allowed("client1") is True

    def test_over_limit_blocked(self):
        from mcp.security import RateLimiter
        limiter = RateLimiter(requests_per_minute=2)
        limiter.is_allowed("client1")
        limiter.is_allowed("client1")
        assert limiter.is_allowed("client1") is False

    def test_different_clients_independent(self):
        from mcp.security import RateLimiter
        limiter = RateLimiter(requests_per_minute=1)
        limiter.is_allowed("client1")
        # client2 not rate-limited yet
        assert limiter.is_allowed("client2") is True

    def test_get_remaining_requests(self):
        from mcp.security import RateLimiter
        limiter = RateLimiter(requests_per_minute=10)
        limiter.is_allowed("client1")
        remaining = limiter.get_remaining_requests("client1")
        assert isinstance(remaining, int)


# ===========================================================================
# Tests: mcp.tool_result_processing
# ===========================================================================

class TestProcessedToolResult:
    def test_creation(self):
        from mcp.tool_result_processing import ProcessedToolResult
        r = ProcessedToolResult(
            tool_name="my_tool",
            original_result="original",
            processed_result="processed",
        )
        assert r.tool_name == "my_tool"
        assert r.is_error is False
        assert r.validation_errors == []


class TestToolResultSchema:
    def test_creation(self):
        from mcp.tool_result_processing import ToolResultSchema
        s = ToolResultSchema(tool_name="my_tool", expected_type="string")
        assert s.expected_type == "string"
        assert s.required_fields == []


class TestToolResultProcessor:
    def _make_processor(self):
        from mcp.tool_result_processing import ToolResultProcessor
        return ToolResultProcessor()

    def _make_tool_result(self, name="my_tool", result="hello", is_error=False):
        from mcp.mcp_types import ToolResult
        return ToolResult(tool_name=name, result=result, is_error=is_error)

    def test_register_schema(self):
        from mcp.tool_result_processing import ToolResultSchema
        proc = self._make_processor()
        schema = ToolResultSchema(tool_name="my_tool")
        assert proc.register_result_schema(schema) is True

    def test_process_string_result(self):
        proc = self._make_processor()
        result = proc.process_result(self._make_tool_result(result="hello"))
        assert result.formatted_output == "hello"
        assert result.is_error is False

    def test_process_dict_result(self):
        proc = self._make_processor()
        result = proc.process_result(self._make_tool_result(result={"key": "val"}))
        assert "key" in result.formatted_output

    def test_process_list_result(self):
        proc = self._make_processor()
        result = proc.process_result(self._make_tool_result(result=["a", "b", "c"]))
        assert "a" in result.formatted_output

    def test_process_empty_list(self):
        proc = self._make_processor()
        result = proc.process_result(self._make_tool_result(result=[]))
        assert result.formatted_output == "[]"

    def test_process_single_item_list(self):
        proc = self._make_processor()
        result = proc.process_result(self._make_tool_result(result=["only_item"]))
        assert "only_item" in result.formatted_output

    def test_process_error_result(self):
        proc = self._make_processor()
        result = proc.process_result(self._make_tool_result(result="error msg", is_error=True))
        assert result.is_error is True
        assert "error msg" in result.formatted_output

    def test_validation_type_mismatch(self):
        from mcp.tool_result_processing import ToolResultSchema
        proc = self._make_processor()
        schema = ToolResultSchema(tool_name="my_tool", expected_type="number")
        proc.register_result_schema(schema)
        result = proc.process_result(self._make_tool_result(result="not a number"))
        assert len(result.validation_errors) > 0

    def test_validation_required_fields(self):
        from mcp.tool_result_processing import ToolResultSchema
        proc = self._make_processor()
        schema = ToolResultSchema(tool_name="my_tool", expected_type="object",
                                   required_fields=["name"])
        proc.register_result_schema(schema)
        result = proc.process_result(self._make_tool_result(result={"other": "val"}))
        assert any("name" in e for e in result.validation_errors)

    def test_validation_min_length(self):
        from mcp.tool_result_processing import ToolResultSchema
        proc = self._make_processor()
        schema = ToolResultSchema(tool_name="my_tool", expected_type="string",
                                   min_length=10)
        proc.register_result_schema(schema)
        result = proc.process_result(self._make_tool_result(result="short"))
        assert len(result.validation_errors) > 0

    def test_validation_max_length(self):
        from mcp.tool_result_processing import ToolResultSchema
        proc = self._make_processor()
        schema = ToolResultSchema(tool_name="my_tool", expected_type="string",
                                   max_length=3)
        proc.register_result_schema(schema)
        result = proc.process_result(self._make_tool_result(result="toolong"))
        assert len(result.validation_errors) > 0

    def test_validation_number_range(self):
        from mcp.tool_result_processing import ToolResultSchema
        proc = self._make_processor()
        schema = ToolResultSchema(tool_name="my_tool", expected_type="number",
                                   min_value=0.0, max_value=100.0)
        proc.register_result_schema(schema)
        result = proc.process_result(self._make_tool_result(result=150))
        assert len(result.validation_errors) > 0

    def test_validation_allowed_values(self):
        from mcp.tool_result_processing import ToolResultSchema
        proc = self._make_processor()
        schema = ToolResultSchema(tool_name="my_tool", allowed_values=["a", "b"])
        proc.register_result_schema(schema)
        result = proc.process_result(self._make_tool_result(result="c"))
        assert len(result.validation_errors) > 0

    def test_transform_uppercase(self):
        proc = self._make_processor()
        from mcp.tool_result_processing import ProcessedToolResult
        pr = ProcessedToolResult(
            tool_name="t", original_result="hello", processed_result="hello",
            formatted_output="hello"
        )
        transformed = proc.transform_result(pr, "uppercase")
        assert transformed.formatted_output == "HELLO"

    def test_transform_lowercase(self):
        proc = self._make_processor()
        from mcp.tool_result_processing import ProcessedToolResult
        pr = ProcessedToolResult(
            tool_name="t", original_result="HELLO", processed_result="HELLO",
            formatted_output="HELLO"
        )
        transformed = proc.transform_result(pr, "lowercase")
        assert transformed.formatted_output == "hello"

    def test_transform_json(self):
        proc = self._make_processor()
        from mcp.tool_result_processing import ProcessedToolResult
        pr = ProcessedToolResult(
            tool_name="t", original_result={"k": "v"}, processed_result={"k": "v"},
            formatted_output='{"k": "v"}'
        )
        transformed = proc.transform_result(pr, "json")
        assert "k" in transformed.formatted_output

    def test_process_multiple_results(self):
        proc = self._make_processor()
        for i in range(3):
            proc.process_result(self._make_tool_result(result=f"result_{i}"))
        # Verify last result processed correctly
        result = proc.process_result(self._make_tool_result(result="final"))
        assert result.formatted_output == "final"


# ===========================================================================
# Tests: mcp.tool_framework
# ===========================================================================

def _make_registration(func, name, description="Test"):
    """Helper: build a ToolRegistration from a callable."""
    from mcp.tool_framework import ToolRegistration, ToolMetadata
    from mcp.mcp_types import Tool
    tool_obj = Tool(name=name, description=description)
    metadata = ToolMetadata(name=name, description=description)
    return ToolRegistration(tool=tool_obj, executor=func, metadata=metadata)


class TestToolMetadata:
    def test_creation(self):
        from mcp.tool_framework import ToolMetadata
        m = ToolMetadata(name="my_tool", description="Does something")
        assert m.name == "my_tool"
        assert m.category == "general"

    def test_registration_enabled_by_default(self):
        from mcp.tool_framework import ToolRegistration, ToolMetadata
        from mcp.mcp_types import Tool
        reg = ToolRegistration(
            tool=Tool(name="t", description=""),
            executor=lambda args: None,
            metadata=ToolMetadata(name="t", description=""),
        )
        assert reg.enabled is True


class TestToolRegistry:
    def test_initial_empty(self):
        from mcp.tool_framework import ToolRegistry
        reg = ToolRegistry()
        assert len(reg.list_tools()) == 0

    def test_register_tool(self):
        from mcp.tool_framework import ToolRegistry
        reg = ToolRegistry()

        def my_func(args): return "result"

        result = reg.register_tool(_make_registration(my_func, "my_tool"))
        assert result is True
        assert reg.get_tool("my_tool") is not None

    def test_register_same_name_overwrites(self):
        from mcp.tool_framework import ToolRegistry
        reg = ToolRegistry()

        def my_func(args): return "result"

        tr = _make_registration(my_func, "my_tool")
        reg.register_tool(tr)
        result = reg.register_tool(tr)
        # Registry allows overwrite — returns True and tool is still present
        assert result is True
        assert reg.get_tool("my_tool") is not None

    def test_get_nonexistent_tool_returns_none(self):
        from mcp.tool_framework import ToolRegistry
        reg = ToolRegistry()
        assert reg.get_tool("nonexistent") is None

    def test_list_tools_returns_names(self):
        from mcp.tool_framework import ToolRegistry
        reg = ToolRegistry()

        def func_a(args): return "a"
        def func_b(args): return "b"

        reg.register_tool(_make_registration(func_a, "tool_a"))
        reg.register_tool(_make_registration(func_b, "tool_b"))
        tools = reg.list_tools()
        assert len(tools) == 2

    def test_unregister_tool(self):
        from mcp.tool_framework import ToolRegistry
        reg = ToolRegistry()

        def my_func(args): return "result"

        reg.register_tool(_make_registration(my_func, "my_tool"))
        result = reg.unregister_tool("my_tool")
        assert result is True
        assert reg.get_tool("my_tool") is None

    def test_unregister_nonexistent_returns_false(self):
        from mcp.tool_framework import ToolRegistry
        reg = ToolRegistry()
        assert reg.unregister_tool("nonexistent") is False


class TestToolExecutor:
    def test_execute_sync_tool(self):
        from mcp.tool_framework import ToolExecutor, ToolRegistry
        reg = ToolRegistry()

        def calc(args): return {"result": args.get("x", 0) + 1}

        reg.register_tool(_make_registration(calc, "calc", "Calculator"))
        executor = ToolExecutor(reg)

        result = asyncio.run(executor.execute_tool("calc", {"x": 5}))
        assert result.tool_name == "calc"
        assert result.is_error is False

    def test_execute_unknown_tool_returns_error(self):
        from mcp.tool_framework import ToolExecutor, ToolRegistry
        reg = ToolRegistry()
        executor = ToolExecutor(reg)

        result = asyncio.run(executor.execute_tool("unknown_tool", {}))
        assert result.is_error is True

    def test_execute_async_tool(self):
        from mcp.tool_framework import ToolExecutor, ToolRegistry
        reg = ToolRegistry()

        async def async_calc(args):
            return {"result": 42}

        reg.register_tool(_make_registration(async_calc, "async_calc", "Async"))
        executor = ToolExecutor(reg)

        result = asyncio.run(executor.execute_tool("async_calc", {}))
        assert not result.is_error


class TestToolDecorator:
    def test_tool_decorator(self):
        from mcp.tool_framework import tool, ToolRegistry, ToolRegistration, ToolMetadata
        from mcp.mcp_types import Tool
        reg = ToolRegistry()

        @tool(name="decorated_tool", description="Test tool")
        def my_decorated_func(args):
            return args.get("input", "default")

        meta_dict = my_decorated_func._tool_metadata
        tool_obj = Tool(name=meta_dict["name"], description=meta_dict["description"])
        metadata = ToolMetadata(name=meta_dict["name"], description=meta_dict["description"])
        tr = ToolRegistration(tool=tool_obj, executor=my_decorated_func, metadata=metadata)
        reg.register_tool(tr)
        assert reg.get_tool("decorated_tool") is not None


class TestBuiltinTools:
    def test_calculator_tool_add(self):
        from mcp.tool_framework import calculator_tool
        result = calculator_tool({"operation": "add", "a": 3, "b": 4})
        assert result["result"] == 7

    def test_calculator_tool_multiply(self):
        from mcp.tool_framework import calculator_tool
        result = calculator_tool({"operation": "multiply", "a": 3, "b": 4})
        assert result["result"] == 12

    def test_calculator_tool_divide_by_zero(self):
        from mcp.tool_framework import calculator_tool
        result = calculator_tool({"operation": "divide", "a": 1, "b": 0})
        # Returns a result dict where result indicates error (no ZeroDivisionError raised)
        assert "result" in result or "error" in result

    def test_echo_tool(self):
        from mcp.tool_framework import echo_tool
        result = asyncio.run(echo_tool({"message": "hello"}))
        assert "echo" in result or "hello" in str(result)
