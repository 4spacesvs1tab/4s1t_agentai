"""
Tests for application.account_service.AccountService (C1 coverage sprint).

Uses a fake AccountRepository — no SQLite, no network.
"""
from __future__ import annotations

import asyncio
import sys
import os
from typing import Any, Optional

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from application.account_service import AccountService
from kb.social_graph import KBAccount


# ---------------------------------------------------------------------------
# Fake repository
# ---------------------------------------------------------------------------

class _FakeAccountRepo:
    def __init__(self):
        self._saved: list[KBAccount] = []
        self._deactivated: list[tuple[str, str]] = []
        self._updated: list[tuple[str, str, dict]] = []

    def find_filtered(self, user_id: str, layer=None, domain=None):
        return [{"id": a.id, "display_name": a.display_name} for a in self._saved
                if a.user_id == user_id]

    def save(self, account: KBAccount):
        self._saved.append(account)

    def deactivate(self, account_id: str, user_id: str) -> bool:
        self._deactivated.append((account_id, user_id))
        return True

    def update_fields(self, account_id: str, user_id: str, fields: dict) -> bool:
        self._updated.append((account_id, user_id, fields))
        return True


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Tests: list_accounts
# ---------------------------------------------------------------------------

class TestListAccounts:
    def test_delegates_to_repo(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        result = _run(svc.list_accounts("user1"))
        assert isinstance(result, list)

    def test_returns_user_accounts(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        _run(svc.add_account("user1", "Source A", 1, "domain_a"))
        result = _run(svc.list_accounts("user1"))
        assert len(result) == 1


# ---------------------------------------------------------------------------
# Tests: add_account
# ---------------------------------------------------------------------------

class TestAddAccount:
    def test_returns_uuid(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        account_id = _run(svc.add_account("user1", "Source A", 1, "domain_a"))
        assert isinstance(account_id, str)
        assert len(account_id) == 36  # UUID format

    def test_saves_account_to_repo(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        _run(svc.add_account("user1", "Source A", 1, "domain_a"))
        assert len(repo._saved) == 1
        assert repo._saved[0].display_name == "Source A"

    def test_with_aliases(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        _run(svc.add_account("user1", "Source A", 1, "domain_a",
                              aliases={"twitter": "@source_a"}))
        assert repo._saved[0].aliases == {"twitter": "@source_a"}

    def test_without_aliases_defaults_empty(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        _run(svc.add_account("user1", "Source A", 1, "domain_a"))
        assert repo._saved[0].aliases == {}


# ---------------------------------------------------------------------------
# Tests: remove_account
# ---------------------------------------------------------------------------

class TestRemoveAccount:
    def test_delegates_deactivate(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        result = _run(svc.remove_account("acc1", "user1"))
        assert result is True
        assert ("acc1", "user1") in repo._deactivated


# ---------------------------------------------------------------------------
# Tests: update_account
# ---------------------------------------------------------------------------

class TestUpdateAccount:
    def test_no_fields_returns_true(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        result = _run(svc.update_account("acc1", "user1"))
        assert result is True
        assert len(repo._updated) == 0  # no fields → no repo call

    def test_updates_display_name(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        result = _run(svc.update_account("acc1", "user1", display_name="New Name"))
        assert result is True
        assert repo._updated[0][2] == {"display_name": "New Name"}

    def test_updates_multiple_fields(self):
        repo = _FakeAccountRepo()
        svc = AccountService(repo)
        _run(svc.update_account("acc1", "user1", display_name="N", domains="d1", layer=2))
        assert "display_name" in repo._updated[0][2]
        assert "domains" in repo._updated[0][2]
        assert "layer" in repo._updated[0][2]
