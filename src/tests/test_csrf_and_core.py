"""
Tests for core.csrf (C1 coverage sprint).

Covers generate_csrf_token and validate_csrf_token pure logic.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.csrf import generate_csrf_token, validate_csrf_token


# ---------------------------------------------------------------------------
# Tests: generate_csrf_token / validate_csrf_token
# ---------------------------------------------------------------------------

class TestCsrfToken:
    def test_generate_returns_string(self):
        token = generate_csrf_token()
        assert isinstance(token, str)
        assert len(token) > 10

    def test_valid_token_validates_true(self):
        token = generate_csrf_token("test_form")
        assert validate_csrf_token(token) is True

    def test_tampered_token_validates_false(self):
        assert validate_csrf_token("invalid.tampered.token") is False

    def test_empty_token_validates_false(self):
        assert validate_csrf_token("") is False

    def test_different_payloads_different_tokens(self):
        t1 = generate_csrf_token("form_a")
        t2 = generate_csrf_token("form_b")
        assert t1 != t2

    def test_roundtrip_multiple_times(self):
        for i in range(3):
            token = generate_csrf_token(f"payload_{i}")
            assert validate_csrf_token(token) is True

    def test_garbage_token_returns_false(self):
        assert validate_csrf_token("garbage!!!") is False
