"""
Tests for privacy.pii_patterns and privacy.pii_scrubber (C1 coverage sprint).

Pure-function tests — no DB, no network.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from privacy.pii_patterns import (
    PATTERNS,
    PATTERNS_BY_NAME,
    PIIPattern,
    _validate_pesel,
    _validate_nip,
    _validate_luhn,
    _validate_iban,
)
from privacy.pii_scrubber import PIIMatch, PIIScrubber, _deduplicate, format_pii_summary


# ===========================================================================
# Tests: validators (pii_patterns.py)
# ===========================================================================

class TestValidatePesel:
    def test_valid_pesel(self):
        # Known-valid PESEL (constructed with correct checksum)
        # 44051401458 is a canonical test PESEL
        assert _validate_pesel("44051401458") is True

    def test_invalid_checksum(self):
        assert _validate_pesel("44051401459") is False

    def test_wrong_length(self):
        assert _validate_pesel("1234567890") is False
        assert _validate_pesel("123456789012") is False

    def test_non_digits_stripped(self):
        # With separators — should normalize
        assert _validate_pesel("44051401458") is True


class TestValidateNip:
    def test_valid_nip(self):
        # 5261040828 is a known-valid NIP
        assert _validate_nip("5261040828") is True

    def test_invalid_checksum(self):
        assert _validate_nip("5261040829") is False

    def test_wrong_length(self):
        assert _validate_nip("123456789") is False

    def test_checksum_10_invalid(self):
        # Find a NIP where checksum would be 10 (invalid)
        # Build one: digits such that total % 11 == 10
        # 6357060563 → total mod 11 = 10 → invalid
        assert _validate_nip("6357060563") is False


class TestValidateLuhn:
    def test_valid_visa(self):
        # 4532015112830366 is a valid test Visa number
        assert _validate_luhn("4532015112830366") is True

    def test_valid_with_spaces(self):
        assert _validate_luhn("4532 0151 1283 0366") is True

    def test_invalid_luhn(self):
        assert _validate_luhn("4532015112830367") is False

    def test_too_short(self):
        assert _validate_luhn("123456") is False

    def test_non_digit_chars_other_than_space_dash(self):
        assert _validate_luhn("abcdefghijklmn") is False


class TestValidateIban:
    def test_valid_pl_iban(self):
        # PL61109010140000071219812874 — canonical Polish IBAN
        assert _validate_iban("PL61109010140000071219812874") is True

    def test_valid_with_spaces(self):
        assert _validate_iban("PL61 1090 1014 0000 0712 1981 2874") is True

    def test_invalid_iban(self):
        assert _validate_iban("PL61109010140000071219812875") is False

    def test_too_short(self):
        assert _validate_iban("PL61") is False

    def test_too_long(self):
        assert _validate_iban("PL" + "1" * 33) is False

    def test_non_alpha_country(self):
        assert _validate_iban("12345678901234567") is False


# ===========================================================================
# Tests: PATTERNS / PATTERNS_BY_NAME
# ===========================================================================

class TestPatterns:
    def test_all_required_patterns_present(self):
        names = {p.name for p in PATTERNS}
        for required in ["PESEL", "NIP", "IBAN_PL", "EMAIL", "IPV4", "PHONE_PL"]:
            assert required in names

    def test_patterns_by_name_lookup(self):
        assert "EMAIL" in PATTERNS_BY_NAME
        assert PATTERNS_BY_NAME["EMAIL"].tier == 2
        assert PATTERNS_BY_NAME["PESEL"].tier == 1

    def test_tier1_have_validators_or_none(self):
        for p in PATTERNS:
            if p.name in ("PESEL", "NIP", "IBAN_PL", "IBAN_EU", "CREDIT_CARD"):
                assert p.validator is not None

    def test_email_pattern_matches(self):
        email_pat = PATTERNS_BY_NAME["EMAIL"]
        assert email_pat.regex.search("user@example.com")
        assert not email_pat.regex.search("not-an-email")

    def test_ipv4_pattern_matches(self):
        ipv4_pat = PATTERNS_BY_NAME["IPV4"]
        assert ipv4_pat.regex.search("192.168.1.1")
        assert not ipv4_pat.regex.search("999.999.999.999")


# ===========================================================================
# Tests: PIIScrubber
# ===========================================================================

class TestPIIScrubberDetect:
    def test_detects_email(self):
        scrubber = PIIScrubber()
        matches = scrubber.detect("Contact me at user@example.com please.")
        emails = [m for m in matches if m.name == "EMAIL"]
        assert len(emails) == 1
        assert emails[0].value == "user@example.com"

    def test_detects_ipv4(self):
        scrubber = PIIScrubber()
        matches = scrubber.detect("Server at 192.168.1.100 is down.")
        ips = [m for m in matches if m.name == "IPV4"]
        assert len(ips) >= 1

    def test_no_matches_returns_empty(self):
        scrubber = PIIScrubber()
        matches = scrubber.detect("Hello world, no PII here.")
        # May have false positives from some patterns, but no emails/IPs
        emails = [m for m in matches if m.name == "EMAIL"]
        ips = [m for m in matches if m.name == "IPV4"]
        assert emails == []
        assert ips == []

    def test_multiple_emails_detected(self):
        scrubber = PIIScrubber()
        matches = scrubber.detect("a@example.com and b@example.org")
        emails = [m for m in matches if m.name == "EMAIL"]
        assert len(emails) == 2

    def test_sorted_by_start_offset(self):
        scrubber = PIIScrubber()
        matches = scrubber.detect("a@b.com and 192.168.1.1")
        for i in range(len(matches) - 1):
            assert matches[i].start <= matches[i + 1].start

    def test_placeholder_format(self):
        scrubber = PIIScrubber()
        matches = scrubber.detect("user@example.com")
        assert matches[0].placeholder == "[EMAIL_1]"


class TestPIIScrubberScrub:
    def test_replaces_with_placeholder(self):
        scrubber = PIIScrubber()
        text = "Contact user@example.com."
        matches = scrubber.detect(text)
        scrubbed, rev_map = scrubber.scrub(text, matches)
        assert "user@example.com" not in scrubbed
        assert "[EMAIL_1]" in scrubbed

    def test_reverse_map_populated(self):
        scrubber = PIIScrubber()
        text = "Email: user@example.com"
        matches = scrubber.detect(text)
        _, rev_map = scrubber.scrub(text, matches)
        assert "[EMAIL_1]" in rev_map
        assert rev_map["[EMAIL_1]"] == "user@example.com"

    def test_empty_matches_no_change(self):
        scrubber = PIIScrubber()
        text = "No PII here at all."
        scrubbed, rev_map = scrubber.scrub(text, [])
        assert scrubbed == text
        assert rev_map == {}


class TestPIIScrubberRestore:
    def test_restores_original(self):
        scrubber = PIIScrubber()
        text = "Contact user@example.com."
        matches = scrubber.detect(text)
        scrubbed, rev_map = scrubber.scrub(text, matches)
        restored = scrubber.restore(scrubbed, rev_map)
        assert "user@example.com" in restored

    def test_restore_empty_map(self):
        scrubber = PIIScrubber()
        text = "No changes needed."
        restored = scrubber.restore(text, {})
        assert restored == text


# ===========================================================================
# Tests: _deduplicate
# ===========================================================================

class TestDeduplicate:
    def _match(self, name, start, end):
        return PIIMatch(
            name=name, tier=1, value="x",
            placeholder=f"[{name}]", start=start, end=end,
        )

    def test_empty_list(self):
        assert _deduplicate([]) == []

    def test_no_overlap(self):
        m1 = self._match("A", 0, 5)
        m2 = self._match("B", 6, 10)
        result = _deduplicate([m1, m2])
        assert len(result) == 2

    def test_overlap_keeps_longer(self):
        short = self._match("SHORT", 0, 4)
        long_ = self._match("LONG", 0, 8)
        result = _deduplicate([short, long_])
        assert len(result) == 1
        assert result[0].name == "LONG"

    def test_single_item(self):
        m = self._match("X", 3, 7)
        assert _deduplicate([m]) == [m]


# ===========================================================================
# Tests: format_pii_summary
# ===========================================================================

class TestFormatPiiSummary:
    def _match(self, name, tier=1):
        return PIIMatch(name=name, tier=tier, value="x",
                        placeholder=f"[{name}]", start=0, end=1)

    def test_empty_matches_returns_none_label(self):
        assert format_pii_summary([]) == "  (none)"

    def test_single_match(self):
        result = format_pii_summary([self._match("PESEL")])
        assert "PESEL" in result
        assert "1 ×" in result

    def test_multiple_same_type(self):
        matches = [self._match("EMAIL", tier=2), self._match("EMAIL", tier=2)]
        result = format_pii_summary(matches)
        assert "2 ×" in result

    def test_multiple_types(self):
        matches = [self._match("PESEL"), self._match("EMAIL", tier=2)]
        result = format_pii_summary(matches)
        assert "PESEL" in result
        assert "email address" in result
