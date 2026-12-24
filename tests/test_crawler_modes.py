import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch

from tests.support import FIXTURE, SAMPLE_URL, CrawlerTestCase, sample_page, sample_post
from voz_knowledge_mcp.crawler import VozCrawlerError
from voz_knowledge_mcp.live import VerificationNeeded
from voz_knowledge_mcp.models import SourceMode, ThreadPage


class CrawlModesTest(CrawlerTestCase):
    def test_auto_reads_public_then_uses_browser_when_browser_succeeds(self):
        modes = self.crawl_with(lambda mode: sample_page(sample_post("1", f"{mode} body"), title=f"{mode} title"))
        result = self.crawler.read_thread(SAMPLE_URL, mode="auto", max_pages=1)
        self.assertEqual(modes, ["public", "browser"])
        self.assertEqual((result["source_mode"], result["title"]), ("browser", "browser title"))

    def test_auto_keeps_public_when_browser_fails_after_public_succeeds(self):
        def crawl(mode: SourceMode) -> ThreadPage:
            if mode == "browser":
                raise RuntimeError("browser unavailable")
            return sample_page(sample_post("1", "public body"))

        self.crawl_with(crawl)
        result = self.crawler.read_thread(SAMPLE_URL, mode="auto", max_pages=1)
        self.assertEqual((result["source_mode"], result["browser_fallback_error"]), ("public", "browser unavailable"))

    def test_a_single_mode_never_falls_back(self):
        modes = self.crawl_with(lambda _mode: sample_page())
        with self.assertRaisesRegex(VozCrawlerError, "public mode returned no posts"):
            self.crawler.read_thread(SAMPLE_URL, mode="public")
        self.assertEqual(modes, ["public"])

    def test_unknown_modes_are_refused_even_without_a_type_checker(self):
        for mode in ("cookie", "chrome"):
            with self.subTest(mode), self.assertRaisesRegex(ValueError, "Unknown crawl mode"):
                self.crawler._crawl_with_mode(SAMPLE_URL, cast(Any, mode), max_pages=1)


class PublicFetchTest(CrawlerTestCase):
    def test_every_page_request_has_a_timeout(self):
        # Ruff only sees a missing timeout on requests.get, not on a session. Without one, a stalled page hangs the tool.
        session = MagicMock()
        session.get.return_value.status_code = 200
        self.crawler._fetch(session, SAMPLE_URL)
        self.assertEqual(session.get.call_args.kwargs["timeout"], self.crawler.timeout_seconds)

    def test_refused_pages_are_reported_as_blocked(self):
        for status in (401, 403):
            session = MagicMock()
            session.get.return_value.status_code = status
            with self.subTest(status), self.assertRaisesRegex(VozCrawlerError, f"HTTP {status}"):
                self.crawler._fetch(session, SAMPLE_URL)


class BrowserCrawlTest(CrawlerTestCase):
    def test_pages_go_through_the_session_that_passes_checks(self):
        html = FIXTURE.read_text(encoding="utf-8")
        with patch("voz_knowledge_mcp.live.BrowserSession.fetch", return_value=html) as fetch:
            pages = self.crawler._crawl_with_mode(SAMPLE_URL, "browser", None)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [SAMPLE_URL, f"{SAMPLE_URL}page-2", f"{SAMPLE_URL}page-3"])
        self.assertTrue(all(page.posts for page in pages))

    def test_a_blocked_browser_is_an_ordinary_crawl_error(self):
        blocked = patch("voz_knowledge_mcp.live.BrowserSession.fetch", side_effect=VerificationNeeded("chờ bạn"))
        with blocked, self.assertRaisesRegex(VozCrawlerError, "chờ bạn"):
            self.crawler.read_thread(SAMPLE_URL, mode="browser")


if __name__ == "__main__":
    unittest.main()
