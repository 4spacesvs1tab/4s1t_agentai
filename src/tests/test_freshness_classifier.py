"""
Tests for kb.freshness_classifier (C1 coverage sprint).

All functions are pure (no I/O) — no fixtures needed.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.freshness_classifier import classify_freshness, is_stale, freshness_boost


class TestClassifyFreshness:
    def test_prediction_keyword_returns_none_ttl(self):
        assert classify_freshness("analyst predicts a 20% drop by 2027")[0] is None
        assert classify_freshness("The report forecasts strong growth")[0] is None

    def test_prediction_category(self):
        _, cat = classify_freshness("expects GDP to grow by 2028")
        assert cat == "prediction"

    def test_market_data_ttl_is_1(self):
        ttl, cat = classify_freshness("current price is 45,000 with volume rising")
        assert ttl == 1
        assert cat == "market_data"

    def test_news_ttl_is_7(self):
        # No market keywords in this text — "breaking" fires the news rule
        ttl, cat = classify_freshness("breaking: earthquake just struck the region today")
        assert ttl == 7
        assert cat == "news"

    def test_analysis_ttl_is_30(self):
        ttl, cat = classify_freshness("a deep-dive analysis of quarterly results")
        assert ttl == 30
        assert cat == "analysis"

    def test_evergreen_ttl_is_730(self):
        ttl, cat = classify_freshness("a comprehensive tutorial and guide to the framework")
        assert ttl == 730
        assert cat == "evergreen"

    def test_periodic_ttl_is_90(self):
        ttl, cat = classify_freshness("the monthly report summary for Q1")
        assert ttl == 90
        assert cat == "periodic"

    def test_default_fallthrough(self):
        ttl, cat = classify_freshness("some completely neutral text with no keywords")
        assert ttl == 90
        assert cat == "general"

    def test_case_insensitive(self):
        ttl, _ = classify_freshness("BREAKING NEWS: something happened")
        assert ttl == 7

    def test_empty_string_returns_default(self):
        ttl, cat = classify_freshness("")
        assert ttl == 90
        assert cat == "general"

    def test_first_rule_wins(self):
        # "predicts" appears before "market" keywords — prediction rule wins
        ttl, cat = classify_freshness("analyst predicts price will rise")
        assert ttl is None
        assert cat == "prediction"

    def test_only_first_1000_chars_inspected(self):
        # Put a market keyword after 1000 chars — should fall through to default
        padding = "x" * 1001
        ttl, cat = classify_freshness(padding + " price")
        assert cat == "general"


class TestIsStale:
    def test_prediction_never_stale(self):
        assert is_stale(None, "2020-01-01T00:00:00+00:00") is False

    def test_empty_published_at_never_stale(self):
        assert is_stale(30, "") is False

    def test_very_old_chunk_is_stale(self):
        assert is_stale(1, "2000-01-01T00:00:00+00:00") is True

    def test_recent_chunk_not_stale(self):
        from datetime import datetime, timezone, timedelta
        recent = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        assert is_stale(1, recent) is False

    def test_invalid_date_returns_false(self):
        assert is_stale(30, "not-a-date") is False


class TestFreshnessBoost:
    def test_prediction_always_boost_1(self):
        assert freshness_boost(None, "2020-01-01T00:00:00+00:00") == 1.0

    def test_empty_published_at_boost_1(self):
        assert freshness_boost(30, "") == 1.0

    def test_brand_new_chunk_boost_1(self):
        from datetime import datetime, timezone, timedelta
        recent = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        boost = freshness_boost(30, recent)
        assert boost == pytest.approx(1.0)

    def test_past_ttl_boost_half(self):
        boost = freshness_boost(1, "2000-01-01T00:00:00+00:00")
        assert boost == pytest.approx(0.5)

    def test_half_ttl_boost_1(self):
        from datetime import datetime, timezone, timedelta
        # 5 days old, TTL = 30 → age/ttl = 0.167 ≤ 0.5 → boost = 1.0
        pub = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        boost = freshness_boost(30, pub)
        assert boost == pytest.approx(1.0)

    def test_zero_ttl_returns_half(self):
        boost = freshness_boost(0, "2000-01-01T00:00:00+00:00")
        assert boost == pytest.approx(0.5)

    def test_invalid_date_returns_1(self):
        assert freshness_boost(30, "not-a-date") == 1.0
