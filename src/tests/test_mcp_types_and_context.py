"""
Tests for mcp.mcp_types (dataclasses/enums) and mcp.context_serialization
(C1 coverage sprint).

Pure unit tests — no network, no DB.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ===========================================================================
# Tests: mcp.mcp_types
# ===========================================================================

class TestMessageType:
    def test_values(self):
        from mcp.mcp_types import MessageType
        assert MessageType.REQUEST.value == "request"
        assert MessageType.RESPONSE.value == "response"
        assert MessageType.NOTIFICATION.value == "notification"


class TestRequestMethod:
    def test_initialize(self):
        from mcp.mcp_types import RequestMethod
        assert RequestMethod.INITIALIZE.value == "initialize"

    def test_tool_call(self):
        from mcp.mcp_types import RequestMethod
        assert RequestMethod.TOOL_CALL.value == "tools/call"

    def test_ping(self):
        from mcp.mcp_types import RequestMethod
        assert RequestMethod.PING.value == "ping"


class TestMCPMessage:
    def test_default_creation(self):
        from mcp.mcp_types import MCPMessage, MessageType
        msg = MCPMessage()
        assert msg.id is not None
        assert msg.type == MessageType.REQUEST
        assert msg.protocol_version == "2024-01-01"

    def test_timestamp_string_parsed(self):
        from mcp.mcp_types import MCPMessage
        msg = MCPMessage(timestamp="2026-01-01T00:00:00")
        assert isinstance(msg.timestamp, datetime)


class TestMCPRequest:
    def test_default_creation(self):
        from mcp.mcp_types import MCPRequest, MessageType, RequestMethod
        req = MCPRequest()
        assert req.type == MessageType.REQUEST
        assert req.method == RequestMethod.INITIALIZE
        assert req.params == {}

    def test_with_params(self):
        from mcp.mcp_types import MCPRequest, RequestMethod
        req = MCPRequest(method=RequestMethod.TOOL_LIST, params={"key": "value"})
        assert req.params["key"] == "value"

    def test_params_defaults_to_empty_dict(self):
        from mcp.mcp_types import MCPRequest
        req = MCPRequest(params=None)
        assert req.params == {}


class TestMCPResponse:
    def test_default_creation(self):
        from mcp.mcp_types import MCPResponse, MessageType
        resp = MCPResponse()
        assert resp.type == MessageType.RESPONSE
        assert resp.result == {}

    def test_with_error(self):
        from mcp.mcp_types import MCPResponse
        resp = MCPResponse(error={"code": -1, "message": "oops"})
        assert resp.error["code"] == -1

    def test_with_result(self):
        from mcp.mcp_types import MCPResponse
        resp = MCPResponse(result={"data": "ok"})
        assert resp.result["data"] == "ok"


class TestResource:
    def test_basic_creation(self):
        from mcp.mcp_types import Resource
        r = Resource(uri="file:///test.txt", name="test.txt")
        assert r.uri == "file:///test.txt"
        assert r.mime_type == "text/plain"

    def test_timestamp_string_parsed(self):
        from mcp.mcp_types import Resource
        r = Resource(
            uri="file:///test.txt",
            name="test.txt",
            created_at="2026-01-01T00:00:00",
        )
        assert isinstance(r.created_at, datetime)


class TestResourceContents:
    def test_creation(self):
        from mcp.mcp_types import ResourceContents
        rc = ResourceContents(uri="file:///test.txt", contents="hello")
        assert rc.contents == "hello"
        assert rc.mime_type == "text/plain"


class TestTool:
    def test_creation(self):
        from mcp.mcp_types import Tool
        t = Tool(name="my_tool", description="Does something")
        assert t.name == "my_tool"
        assert t.input_schema == {}


class TestToolResult:
    def test_success_result(self):
        from mcp.mcp_types import ToolResult
        r = ToolResult(tool_name="my_tool", result={"value": 42})
        assert r.is_error is False
        assert r.result["value"] == 42

    def test_error_result(self):
        from mcp.mcp_types import ToolResult
        r = ToolResult(tool_name="my_tool", result="error msg", is_error=True)
        assert r.is_error is True


class TestPrompt:
    def test_creation(self):
        from mcp.mcp_types import Prompt
        p = Prompt(name="my_prompt", description="A test prompt")
        assert p.name == "my_prompt"
        assert p.arguments == []


class TestPromptArguments:
    def test_creation(self):
        from mcp.mcp_types import PromptArguments
        pa = PromptArguments(name="my_prompt", arguments={"key": "val"})
        assert pa.arguments["key"] == "val"


class TestPromptResult:
    def test_creation(self):
        from mcp.mcp_types import PromptResult
        pr = PromptResult(prompt_name="my_prompt", content="result content")
        assert pr.content == "result content"
        assert pr.metadata == {}


class TestConfiguration:
    def test_defaults(self):
        from mcp.mcp_types import Configuration
        cfg = Configuration()
        assert cfg.timeout_seconds == 30
        assert cfg.enable_logging is True

    def test_custom_values(self):
        from mcp.mcp_types import Configuration
        cfg = Configuration(timeout_seconds=60, log_level="DEBUG")
        assert cfg.timeout_seconds == 60


class TestClientCapabilities:
    def test_creation(self):
        from mcp.mcp_types import ClientCapabilities
        cc = ClientCapabilities()
        assert cc.tools is False
        assert cc.resources is False

    def test_enable_tools(self):
        from mcp.mcp_types import ClientCapabilities
        cc = ClientCapabilities(tools=True)
        assert cc.tools is True


class TestServerCapabilities:
    def test_creation(self):
        from mcp.mcp_types import ServerCapabilities
        sc = ServerCapabilities()
        assert sc.tools is True
        assert sc.resources is True


class TestInitializeParams:
    def test_creation(self):
        from mcp.mcp_types import InitializeParams, ClientCapabilities
        cc = ClientCapabilities()
        ip = InitializeParams(protocol_version="2024-01-01", capabilities=cc)
        assert ip.protocol_version == "2024-01-01"
        assert ip.locale == "en-US"


class TestInitializeResult:
    def test_creation(self):
        from mcp.mcp_types import InitializeResult, ServerCapabilities
        sc = ServerCapabilities()
        ir = InitializeResult(protocol_version="2024-01-01", capabilities=sc)
        assert ir.server_info is None


# ===========================================================================
# Tests: mcp.context_serialization
# ===========================================================================

class TestContextSerialization:
    def test_serialize_json(self):
        from mcp.context_serialization import serialize_context
        ctx = {"key": "value", "count": 42}
        result = serialize_context(ctx)
        assert isinstance(result, str)
        assert "key" in result

    def test_deserialize_json(self):
        from mcp.context_serialization import serialize_context, deserialize_context
        ctx = {"key": "value"}
        serialized = serialize_context(ctx)
        result = deserialize_context(serialized)
        assert result["key"] == "value"

    def test_serialize_with_datetime(self):
        from mcp.context_serialization import serialize_context
        ctx = {"ts": datetime(2026, 1, 1)}
        result = serialize_context(ctx)
        assert "2026" in result

    def test_serialize_yaml(self):
        try:
            import yaml
            from mcp.context_serialization import serialize_context, deserialize_context
            ctx = {"key": "value"}
            data = serialize_context(ctx, format="yaml")
            assert "key" in data
            result = deserialize_context(data, format="yaml")
            assert result["key"] == "value"
        except ImportError:
            pytest.skip("yaml not available")

    def test_serialize_unsupported_format_raises(self):
        from mcp.context_serialization import serialize_context
        with pytest.raises((ValueError, Exception)):
            serialize_context({}, format="xml")

    def test_serialize_resource_contents_text(self):
        from mcp.context_serialization import serialize_resource_contents, deserialize_resource_contents
        data = serialize_resource_contents("hello world")
        # JSON-serialized string value
        assert data is not None
        result = deserialize_resource_contents(data)
        assert result == "hello world"

    def test_serialize_resource_bytes(self):
        from mcp.context_serialization import serialize_resource_contents
        # bytes encoded as base64 in JSON
        data = serialize_resource_contents(b"binary content", format="binary")
        assert isinstance(data, bytes)

    def test_compress_decompress(self):
        from mcp.context_serialization import compress_context, decompress_context
        ctx = {"key": "value", "data": "x" * 1000}
        compressed = compress_context(ctx)
        assert isinstance(compressed, bytes)
        result = decompress_context(compressed)
        assert result["key"] == "value"
