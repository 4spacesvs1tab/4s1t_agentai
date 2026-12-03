"""
Coverage tests for agents.orchestrator.OrchestratorAgent (C1 sprint).

Builds on test_orchestration.py patterns.
Focuses on paths not covered by pre-existing tests:
  - _is_complex() static method
  - run() with non-trivial task → decompose → spawn_agent paths
  - TransientError handling in _decompose_task
  - MAX_SUBTASKS injection guard
  - Multi-wave path via patched _spawn_agent

Strategy: patch _spawn_agent to avoid the real BaseAgent/LLM chain
(the pre-existing TestOrchestratorRun failures are caused by the LLM
mock not reaching the real agent execution path after Sprint 7/8 refactoring).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("SECRET_KEY", "CI_Test_S3cret_Key_64chars_long_ABCDEFGHIJK!@#$%^&*()")
os.environ.setdefault("DATABASE_URL", "sqlite:///test.db")
os.environ.setdefault("ALLOWED_ORIGINS", '["http://localhost:3000"]')
os.environ.setdefault("DEBUG", "true")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agents.orchestrator import OrchestratorAgent, _HANDOFF_TOKEN_THRESHOLD, MAX_SUBTASKS
from agents.agent_result import AgentResult
from agents.task_graph import SubTask, TaskGraph
from core.audit import AuditEventType
from core.exceptions import TransientError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_mock_infra():
    registry = MagicMock()
    registry.tools_for_agent.return_value = []
    registry.get.side_effect = KeyError("not found")

    executor = MagicMock()
    executor.execute = AsyncMock(return_value=MagicMock(success=True, result={}, error=None))

    audit_log = MagicMock()
    audit_log.log = AsyncMock()

    model_selector = MagicMock()
    model_selector.select.return_value = "deepseek-v3.2"
    model_selector.select_ordered.return_value = ["deepseek-v3.2"]

    return registry, executor, audit_log, model_selector


def _make_orch(api_client=None, workflow_id="test-wf") -> OrchestratorAgent:
    registry, executor, audit_log, model_selector = _make_mock_infra()
    return OrchestratorAgent(
        skill_registry=registry,
        skill_executor=executor,
        api_client=api_client or MagicMock(),
        model_selector=model_selector,
        audit_log=audit_log,
        workflow_id=workflow_id,
    )


def _mock_result(output: str = "done", error: str | None = None) -> AgentResult:
    return AgentResult(
        agent_type="research_agent",
        output=output,
        tool_calls_made=0,
        context_compactions=0,
        workflow_id="test-wf",
        error=error,
    )


def _graph_json(subtasks: list[dict], workflow_id: str = "test-wf") -> str:
    return json.dumps({"workflow_id": workflow_id, "subtasks": subtasks})


def _single_subtask():
    return [{"task_id": "t1", "description": "Research X", "agent_type": "research_agent",
              "model_preference": "general", "depends_on": []}]


def _two_wave():
    return [
        {"task_id": "t1", "description": "Research A", "agent_type": "research_agent",
         "model_preference": "general", "depends_on": []},
        {"task_id": "t2", "description": "Research B", "agent_type": "ba_agent",
         "model_preference": "general", "depends_on": []},
        {"task_id": "t3", "description": "Synthesize", "agent_type": "synthesis_agent",
         "model_preference": "general", "depends_on": ["t1", "t2"]},
    ]


# ---------------------------------------------------------------------------
# Tests: _is_complex (static method)
# ---------------------------------------------------------------------------

class TestIsComplex:
    def test_short_task_without_keyword_is_not_complex(self):
        """Very short task with no keywords → not complex."""
        assert OrchestratorAgent._is_complex("Hello") is False

    def test_long_task_is_complex(self):
        """Task longer than _TRIVIAL_MAX_LEN is always complex."""
        long_task = "a" * 1000
        assert OrchestratorAgent._is_complex(long_task) is True

    def test_keyword_triggers_complex(self):
        """Task containing a complex keyword → complex even if short."""
        # "research" and "analyse" are typical complex keywords
        assert OrchestratorAgent._is_complex("research this topic") is True

    def test_empty_task_is_not_complex(self):
        assert OrchestratorAgent._is_complex("") is False


# ---------------------------------------------------------------------------
# Tests: _decompose_task — additional paths
# ---------------------------------------------------------------------------

class TestDecomposeExtra(unittest.IsolatedAsyncioTestCase):
    def _make_orch_with_api(self, api_client):
        registry, executor, audit_log, model_selector = _make_mock_infra()
        return OrchestratorAgent(
            skill_registry=registry,
            skill_executor=executor,
            api_client=api_client,
            model_selector=model_selector,
            audit_log=audit_log,
            workflow_id="decompose-wf",
        )

    async def test_transient_error_returns_none(self):
        """TransientError during LLM call → returns None gracefully."""
        api_client = MagicMock()
        api_client.chat_completion = AsyncMock(side_effect=TransientError("rate limit"))
        orch = self._make_orch_with_api(api_client)
        result = await orch._decompose_task("complex research task", "")
        assert result is None

    async def test_injection_guard_truncates_subtasks(self):
        """Response with > MAX_SUBTASKS subtasks → truncated to MAX_SUBTASKS."""
        many_subtasks = [
            {"task_id": f"t{i}", "description": f"Task {i}",
             "agent_type": "research_agent", "model_preference": "general",
             "depends_on": []}
            for i in range(MAX_SUBTASKS + 5)
        ]
        big_graph = json.dumps({"workflow_id": "big-wf", "subtasks": many_subtasks})

        response = MagicMock()
        response.choices = [MagicMock()]
        response.choices[0].finish_reason = "stop"
        response.choices[0].message.content = big_graph
        response.choices[0].message.tool_calls = None

        api_client = MagicMock()
        api_client.chat_completion = AsyncMock(return_value=response)

        orch = self._make_orch_with_api(api_client)
        graph = await orch._decompose_task("very complex multi-step task " * 20, "")
        assert graph is not None
        assert len(graph.subtasks) == MAX_SUBTASKS


# ---------------------------------------------------------------------------
# Tests: run() with patched _spawn_agent
# ---------------------------------------------------------------------------

class TestOrchestratorRunPatched(unittest.IsolatedAsyncioTestCase):
    """
    Cover the run() non-trivial paths by patching _spawn_agent.
    This avoids the real BaseAgent/LLM call chain that was broken by
    Sprint 7/8 refactoring and is tracked as pre-existing failures.
    """

    def _make_orchestrator_complex(self, decompose_json: str) -> OrchestratorAgent:
        """Orchestrator that will take the complex (decompose) path."""
        response = MagicMock()
        response.choices = [MagicMock()]
        response.choices[0].finish_reason = "stop"
        response.choices[0].message.content = decompose_json
        response.choices[0].message.tool_calls = None

        api_client = MagicMock()
        api_client.chat_completion = AsyncMock(return_value=response)

        registry, executor, audit_log, model_selector = _make_mock_infra()
        return OrchestratorAgent(
            skill_registry=registry,
            skill_executor=executor,
            api_client=api_client,
            model_selector=model_selector,
            audit_log=audit_log,
            workflow_id="run-patched-wf",
        )

    async def test_single_subtask_bypass_after_decompose(self):
        """Non-trivial task → decompose returns 1 subtask → single-agent bypass."""
        orch = self._make_orchestrator_complex(_graph_json(_single_subtask()))

        mock_spawn = AsyncMock(return_value=_mock_result("research done"))
        with patch.object(orch, "_spawn_agent", mock_spawn):
            # Use a long task that triggers decomposition (not trivial-fast-path)
            result = await orch.run("research the comprehensive history of AI " * 5)

        assert result.workflow_id == "run-patched-wf"
        mock_spawn.assert_called_once()

    async def test_multi_wave_execution(self):
        """Non-trivial task → decompose returns 2-wave graph → both waves run."""
        orch = self._make_orchestrator_complex(_graph_json(_two_wave()))

        call_count = 0

        async def _fake_spawn(agent_type, task, context, wave_num=0, agent_index=0, **kwargs):
            nonlocal call_count
            call_count += 1
            return _mock_result(f"result from {agent_type}")

        with patch.object(orch, "_spawn_agent", side_effect=_fake_spawn):
            result = await orch.run("research the comprehensive history of AI " * 5)

        # 3 subtasks in 2 waves → _spawn_agent called 3 times
        assert call_count == 3

    async def test_wave_context_passed_to_next_wave(self):
        """Output from wave 0 is accumulated and passed to wave 1."""
        orch = self._make_orchestrator_complex(_graph_json(_two_wave()))

        received_contexts: list[str] = []

        async def _fake_spawn(agent_type, task, context, wave_num=0, agent_index=0, **kwargs):
            received_contexts.append(context)
            return _mock_result("wave output")

        with patch.object(orch, "_spawn_agent", side_effect=_fake_spawn):
            await orch.run("research the comprehensive history of AI " * 5)

        # wave 1 (synthesis) should have received the combined output of wave 0
        # wave 0 agents (t1, t2) have index 0 and 1, wave 1 (t3) has index 2
        wave_1_context = received_contexts[2]
        assert "wave output" in wave_1_context

    async def test_decompose_failure_falls_back_to_spawn(self):
        """When decompose returns None → single-agent bypass spawns directly."""
        api_client = MagicMock()
        api_client.chat_completion = AsyncMock(side_effect=RuntimeError("LLM down"))

        registry, executor, audit_log, model_selector = _make_mock_infra()
        orch = OrchestratorAgent(
            skill_registry=registry,
            skill_executor=executor,
            api_client=api_client,
            model_selector=model_selector,
            audit_log=audit_log,
            workflow_id="fallback-wf",
        )

        mock_spawn = AsyncMock(return_value=_mock_result("fallback result"))
        with patch.object(orch, "_spawn_agent", mock_spawn):
            result = await orch.run("research the comprehensive history of AI " * 5)

        assert result is not None
        mock_spawn.assert_called_once()
