"""
Tests for mcp/audit_logging.py (C1 coverage sprint).

Pure unit tests — no network, no DB.
Uses temp log files to avoid polluting the project.
"""
from __future__ import annotations

import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def _make_logger(suffix=".log"):
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    return path


# ===========================================================================
# Tests: dataclass log entries
# ===========================================================================

class TestResourceAccessLogEntry:
    def test_basic_creation(self):
        from mcp.audit_logging import ResourceAccessLogEntry
        entry = ResourceAccessLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            resource_uri="file:///test.txt",
            operation="GET",
            success=True,
        )
        assert entry.client_id == "client1"
        assert entry.success is True
        assert entry.error_message is None

    def test_with_error(self):
        from mcp.audit_logging import ResourceAccessLogEntry
        entry = ResourceAccessLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            resource_uri="file:///missing.txt",
            operation="GET",
            success=False,
            error_message="File not found",
        )
        assert entry.success is False
        assert entry.error_message == "File not found"

    def test_with_optional_fields(self):
        from mcp.audit_logging import ResourceAccessLogEntry
        entry = ResourceAccessLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="c1",
            resource_uri="file:///test.txt",
            operation="LIST",
            success=True,
            execution_time_ms=12.5,
            response_size_bytes=1024,
            authentication_method="token",
            permissions_checked=["read"],
        )
        assert entry.execution_time_ms == 12.5
        assert entry.response_size_bytes == 1024


class TestToolExecutionLogEntry:
    def test_basic_creation(self):
        from mcp.audit_logging import ToolExecutionLogEntry
        entry = ToolExecutionLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            tool_name="calculator",
            success=True,
            execution_time_ms=5.0,
        )
        assert entry.tool_name == "calculator"
        assert entry.timed_out is False

    def test_failed_execution(self):
        from mcp.audit_logging import ToolExecutionLogEntry
        entry = ToolExecutionLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            tool_name="bad_tool",
            success=False,
            execution_time_ms=0.1,
            error_message="Tool crashed",
        )
        assert entry.success is False
        assert entry.error_message == "Tool crashed"

    def test_timed_out(self):
        from mcp.audit_logging import ToolExecutionLogEntry
        entry = ToolExecutionLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="c1",
            tool_name="slow_tool",
            success=False,
            execution_time_ms=30000.0,
            timed_out=True,
        )
        assert entry.timed_out is True


class TestNotificationLogEntry:
    def test_basic_creation(self):
        from mcp.audit_logging import NotificationLogEntry
        entry = NotificationLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            notification_type="resources",
            event_type="sent",
            success=True,
        )
        assert entry.notification_type == "resources"
        assert entry.retry_count == 0

    def test_with_retries(self):
        from mcp.audit_logging import NotificationLogEntry
        entry = NotificationLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            notification_type="tools",
            event_type="failed",
            success=False,
            retry_count=3,
            error_message="Delivery failed",
        )
        assert entry.retry_count == 3


# ===========================================================================
# Tests: MCPAuditLogger
# ===========================================================================

class TestMCPAuditLogger:
    @pytest.fixture(autouse=True)
    def log_file(self, tmp_path):
        self.path = str(tmp_path / "test_audit.log")
        yield self.path

    def _make_logger(self):
        from mcp.audit_logging import MCPAuditLogger
        return MCPAuditLogger(log_file_path=self.path)

    def _resource_entry(self, success=True, error=None, exec_time=None, resp_size=None):
        from mcp.audit_logging import ResourceAccessLogEntry
        return ResourceAccessLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            resource_uri="file:///test.txt",
            operation="GET",
            success=success,
            error_message=error,
            execution_time_ms=exec_time,
            response_size_bytes=resp_size,
        )

    def _tool_entry(self, success=True, timed_out=False, error=None, resources=None):
        from mcp.audit_logging import ToolExecutionLogEntry
        return ToolExecutionLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            tool_name="calculator",
            success=success,
            execution_time_ms=5.0,
            error_message=error,
            timed_out=timed_out,
            resource_usage=resources,
        )

    def _notification_entry(self, success=True, retry_count=0):
        from mcp.audit_logging import NotificationLogEntry
        return NotificationLogEntry(
            timestamp="2026-01-01T00:00:00",
            client_id="client1",
            notification_type="resources",
            event_type="sent",
            success=success,
            retry_count=retry_count,
        )

    def test_create_logger(self):
        logger = self._make_logger()
        assert logger is not None
        assert logger.log_file_path == self.path

    def test_log_resource_access_success(self):
        logger = self._make_logger()
        entry = self._resource_entry(success=True)
        logger.log_resource_access(entry)  # should not raise

    def test_log_resource_access_failure(self):
        logger = self._make_logger()
        entry = self._resource_entry(success=False, error="Access denied")
        logger.log_resource_access(entry)  # should not raise

    def test_log_resource_access_with_timing(self):
        logger = self._make_logger()
        entry = self._resource_entry(success=True, exec_time=12.5, resp_size=1024)
        logger.log_resource_access(entry)  # should not raise

    def test_log_tool_execution_success(self):
        logger = self._make_logger()
        entry = self._tool_entry(success=True)
        logger.log_tool_execution(entry)  # should not raise

    def test_log_tool_execution_failure(self):
        logger = self._make_logger()
        entry = self._tool_entry(success=False, error="Tool error")
        logger.log_tool_execution(entry)  # should not raise

    def test_log_tool_execution_timeout(self):
        logger = self._make_logger()
        entry = self._tool_entry(success=False, timed_out=True)
        logger.log_tool_execution(entry)  # should not raise

    def test_log_tool_execution_with_resources(self):
        logger = self._make_logger()
        entry = self._tool_entry(resources={"cpu_percent": 50, "memory_mb": 128})
        logger.log_tool_execution(entry)  # should not raise

    def test_log_notification_success(self):
        logger = self._make_logger()
        entry = self._notification_entry(success=True)
        logger.log_notification(entry)  # should not raise

    def test_log_notification_failure(self):
        logger = self._make_logger()
        entry = self._notification_entry(success=False)
        logger.log_notification(entry)  # should not raise

    def test_log_notification_with_retries(self):
        logger = self._make_logger()
        entry = self._notification_entry(success=False, retry_count=2)
        logger.log_notification(entry)  # should not raise

    def test_get_log_entries_empty(self):
        logger = self._make_logger()
        # No entries written yet — log file may be empty
        entries = logger.get_log_entries()
        assert isinstance(entries, list)

    def test_get_log_entries_after_logging(self):
        logger = self._make_logger()
        logger.log_resource_access(self._resource_entry())
        logger.log_tool_execution(self._tool_entry())
        entries = logger.get_log_entries()
        assert isinstance(entries, list)
        assert len(entries) > 0

    def test_get_log_entries_filter_resource(self):
        logger = self._make_logger()
        logger.log_resource_access(self._resource_entry())
        logger.log_tool_execution(self._tool_entry())
        entries = logger.get_log_entries(filter_type="resource")
        assert isinstance(entries, list)

    def test_get_log_entries_filter_tool(self):
        logger = self._make_logger()
        logger.log_resource_access(self._resource_entry())
        logger.log_tool_execution(self._tool_entry())
        entries = logger.get_log_entries(filter_type="tool")
        assert isinstance(entries, list)

    def test_get_log_entries_filter_notification(self):
        logger = self._make_logger()
        logger.log_notification(self._notification_entry())
        entries = logger.get_log_entries(filter_type="notification")
        assert isinstance(entries, list)

    def test_get_log_entries_limit(self):
        logger = self._make_logger()
        for i in range(5):
            logger.log_resource_access(self._resource_entry())
        entries = logger.get_log_entries(limit=3)
        assert len(entries) <= 3

    def test_get_statistics_no_log_file(self, tmp_path):
        from mcp.audit_logging import MCPAuditLogger
        # Point to a non-existent log file
        audit = MCPAuditLogger(log_file_path=str(tmp_path / "nonexistent.log"))
        stats = audit.get_statistics()
        assert stats["total_entries"] == 0
        assert stats["resource_access"]["total"] == 0

    def test_get_statistics_with_entries(self):
        logger = self._make_logger()
        logger.log_resource_access(self._resource_entry(success=True))
        logger.log_resource_access(self._resource_entry(success=False, error="err"))
        logger.log_tool_execution(self._tool_entry(success=True))
        stats = logger.get_statistics()
        assert isinstance(stats, dict)
        assert "total_entries" in stats
        assert "resource_access" in stats
        assert "tool_execution" in stats

    def test_get_log_entries_nonexistent_file(self, tmp_path):
        from mcp.audit_logging import MCPAuditLogger
        audit = MCPAuditLogger(log_file_path=str(tmp_path / "nonexistent.log"))
        entries = audit.get_log_entries()
        assert entries == []
