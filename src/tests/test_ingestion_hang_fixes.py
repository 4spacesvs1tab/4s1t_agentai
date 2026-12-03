"""
Tests for the KB ingestion hang-prevention fixes.

Two failure modes were observed in the June 2026 incident:

1. website_adapter._fetch_rss() called feedparser.parse(url) which did its own
   urllib HTTP fetch with no timeout — a hung server blocked the scheduler for 13 days.
   Fix: pre-fetch with httpx (has 30 s timeout + Tor proxy) then pass the content
   to feedparser.parse().

2. run_ingestion_for_domain() had no timeout — one hung source blocked all
   subsequent scheduler jobs (brief generation, delivery).
   Fix: asyncio.wait_for(timeout=300) around run_in_executor.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import os
import sys
from unittest.mock import MagicMock, patch, call

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ---------------------------------------------------------------------------
# website_adapter — _fetch_rss uses httpx, not feedparser's internal fetch
# ---------------------------------------------------------------------------

class TestWebsiteAdapterFetchRss:
    """_fetch_rss must use httpx for the HTTP fetch, not feedparser's internal urllib."""

    def test_uses_httpx_not_feedparser_url_fetch(self):
        """feedparser.parse receives content string, not a URL.

        The pre-2026-06-13 bug: feedparser.parse(url) did its own urllib fetch
        with no timeout. Fix: httpx pre-fetches, then feedparser.parse(resp.text).

        feedparser is not necessarily installed in the test venv, so we inject
        a mock via sys.modules. httpx.Client is patched at the httpx module
        level because _get_http_client() does `import httpx; return httpx.Client(...)`.
        """
        rss_content = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<item><title>T1</title><link>http://ex.com/1</link><description>Body</description></item>
</channel></rss>"""

        captured_parse_args: list = []

        def capturing_parse(arg, *a, **kw):
            captured_parse_args.append(arg)
            result = MagicMock()
            result.entries = []
            return result

        mock_feedparser = MagicMock()
        mock_feedparser.parse.side_effect = capturing_parse

        mock_resp = MagicMock()
        mock_resp.text = rss_content

        mock_http_instance = MagicMock()
        mock_http_instance.get.return_value = mock_resp

        # Patch httpx.Client (what _get_http_client() calls internally)
        # and inject a mock feedparser module so import feedparser succeeds.
        with patch.dict("sys.modules", {"feedparser": mock_feedparser}):
            with patch("httpx.Client", return_value=mock_http_instance):
                from kb.ingestion import website_adapter
                website_adapter._fetch_rss("https://example.com/feed")

        # httpx must have fetched the URL
        mock_http_instance.get.assert_called_once_with("https://example.com/feed")
        # feedparser.parse must have been called with the response TEXT, not the URL
        assert len(captured_parse_args) == 1, (
            f"feedparser.parse called {len(captured_parse_args)} times (expected 1)"
        )
        assert captured_parse_args[0] != "https://example.com/feed", (
            "feedparser.parse was called with the URL — should receive content string"
        )
        assert captured_parse_args[0] == rss_content, (
            "feedparser.parse should receive the RSS XML text from the HTTP response"
        )

    def test_httpx_timeout_returns_empty_list(self):
        """A hung server (httpx.ReadTimeout) must return [] without raising."""
        import httpx
        from kb.ingestion.website_adapter import _fetch_rss

        mock_client = MagicMock()
        mock_client.get.side_effect = httpx.ReadTimeout("timed out")

        with patch("kb.ingestion.website_adapter._get_http_client", return_value=mock_client):
            result = _fetch_rss("https://hung-server.example.com/feed")

        assert result == [], "Timeout must return empty list, not raise"

    def test_httpx_connect_error_returns_empty_list(self):
        """A connection error must return [] without raising."""
        import httpx
        from kb.ingestion.website_adapter import _fetch_rss

        mock_client = MagicMock()
        mock_client.get.side_effect = httpx.ConnectError("connection refused")

        with patch("kb.ingestion.website_adapter._get_http_client", return_value=mock_client):
            result = _fetch_rss("https://unreachable.example.com/feed")

        assert result == []

    def test_http_error_status_returns_empty_list(self):
        """A non-2xx response must return [] without raising."""
        import httpx
        from kb.ingestion.website_adapter import _fetch_rss

        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "404", request=MagicMock(), response=MagicMock()
        )
        mock_client = MagicMock()
        mock_client.get.return_value = mock_resp

        with patch("kb.ingestion.website_adapter._get_http_client", return_value=mock_client):
            result = _fetch_rss("https://example.com/gone")

        assert result == []

    def test_valid_feed_returns_items(self):
        """A valid RSS feed is parsed and items are returned correctly."""
        from kb.ingestion.website_adapter import _fetch_rss

        rss_xml = """<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item>
    <title>Article One</title>
    <link>https://example.com/1</link>
    <description>Content of article one</description>
    <pubDate>Mon, 23 Jun 2026 10:00:00 +0000</pubDate>
  </item>
  <item>
    <title>Article Two</title>
    <link>https://example.com/2</link>
    <description>Content of article two</description>
  </item>
</channel></rss>"""

        mock_resp = MagicMock()
        mock_resp.text = rss_xml
        mock_resp.raise_for_status = MagicMock()
        mock_client = MagicMock()
        mock_client.get.return_value = mock_resp

        with patch("kb.ingestion.website_adapter._get_http_client", return_value=mock_client):
            items = _fetch_rss("https://example.com/feed")

        assert len(items) == 2
        assert items[0]["title"] == "Article One"
        assert items[0]["link"] == "https://example.com/1"
        assert items[1]["title"] == "Article Two"

    def test_feedparser_not_installed_falls_back_to_raw(self):
        """When feedparser is not installed, _fetch_rss_raw is used."""
        from kb.ingestion import website_adapter

        with patch.dict("sys.modules", {"feedparser": None}):
            with patch.object(website_adapter, "_fetch_rss_raw", return_value=[]) as mock_raw:
                website_adapter._fetch_rss("https://example.com/feed")

        mock_raw.assert_called_once_with("https://example.com/feed")


# ---------------------------------------------------------------------------
# ingestion_job — run_ingestion_for_domain times out after _INGESTION_TIMEOUT_S
# ---------------------------------------------------------------------------

class TestIngestionJobTimeout:
    """run_ingestion_for_domain must return 0 after timeout, not hang forever."""

    @pytest.mark.asyncio
    async def test_returns_zero_on_timeout(self):
        """A hung _run_ingestion_sync causes timeout → returns 0, logs error."""
        from kb.scheduling import ingestion_job

        async def _slow_future():
            await asyncio.sleep(9999)
            return 99

        with patch.object(ingestion_job, "_INGESTION_TIMEOUT_S", 0.05):
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

            # Simulate a hung call by making run_in_executor return a slow coroutine
            original_wait_for = asyncio.wait_for

            async def patched_wait_for(fut, timeout):
                return await original_wait_for(_slow_future(), timeout=timeout)

            with patch("asyncio.wait_for", side_effect=patched_wait_for):
                result = await ingestion_job.run_ingestion_for_domain(
                    "user1", "domain_a", "/tmp/test.db", executor
                )

            executor.shutdown(wait=False)

        assert result == 0

    @pytest.mark.asyncio
    async def test_normal_ingestion_returns_chunk_count(self):
        """Normal ingestion (completes within timeout) returns chunk count."""
        from kb.scheduling import ingestion_job
        from kb.scheduling.ingestion_job import _INGESTION_TIMEOUT_S

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

        with patch.object(ingestion_job, "_run_ingestion_sync", return_value=7):
            result = await ingestion_job.run_ingestion_for_domain(
                "user1", "domain_a", "/tmp/test.db", executor
            )

        executor.shutdown(wait=False)
        assert result == 7

    @pytest.mark.asyncio
    async def test_ingestion_error_returns_zero(self):
        """IngestionError is caught and returns 0."""
        from kb.scheduling import ingestion_job
        from core.exceptions import IngestionError

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

        with patch.object(
            ingestion_job, "_run_ingestion_sync",
            side_effect=IngestionError("test error")
        ):
            result = await ingestion_job.run_ingestion_for_domain(
                "user1", "domain_a", "/tmp/test.db", executor
            )

        executor.shutdown(wait=False)
        assert result == 0

    @pytest.mark.asyncio
    async def test_timeout_logs_error(self):
        """Timeout must call logger.error with 'timed out' and domain name."""
        from kb.scheduling import ingestion_job

        async def _slow_future():
            await asyncio.sleep(9999)
            return 0

        with patch.object(ingestion_job, "_INGESTION_TIMEOUT_S", 0.05):
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

            original_wait_for = asyncio.wait_for

            async def patched_wait_for(fut, timeout):
                return await original_wait_for(_slow_future(), timeout=timeout)

            with patch("asyncio.wait_for", side_effect=patched_wait_for):
                with patch.object(ingestion_job.logger, "error") as mock_error:
                    await ingestion_job.run_ingestion_for_domain(
                        "user1", "domain_a", "/tmp/test.db", executor
                    )

            executor.shutdown(wait=False)

        assert mock_error.called, "logger.error was not called on timeout"
        logged_msg = mock_error.call_args[0][0] % mock_error.call_args[0][1:]
        assert "timed out" in logged_msg, f"Expected 'timed out' in: {logged_msg}"
        assert "domain_a" in logged_msg, f"Expected domain name in: {logged_msg}"
