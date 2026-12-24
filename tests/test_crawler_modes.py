import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch

from tests.support import FIXTURE, SAMPLE_URL, SHORT_LINKS, CrawlerTestCase, sample_page, sample_post
from voz_knowledge_mcp.crawler import VozCrawlerError
from voz_knowledge_mcp.live import VerificationNeeded
from voz_knowledge_mcp.models import SourceMode, ThreadPage


class CrawlModesTest(CrawlerTestCase):
    def test_auto_leaves_the_browser_alone_when_public_works(self):
        modes = self.crawl_with(lambda mode: sample_page(sample_post("1", f"{mode} body")))
        self.assertEqual(self.crawler.read_thread(SAMPLE_URL)["source_mode"], "public")
        self.assertEqual(modes, ["public"])

    def test_auto_uses_the_browser_when_public_is_refused_or_empty(self):
        def refused(mode: SourceMode) -> ThreadPage:
            if mode == "public":
                raise VozCrawlerError("HTTP 403")
            return sample_page(sample_post("1", "body"))

        def empty(mode: SourceMode) -> ThreadPage:
            return sample_page() if mode == "public" else sample_page(sample_post("1", "body"))

        for crawl, reason in ((refused, "HTTP 403"), (empty, "no posts")):
            with self.subTest(reason):
                self.crawl_with(crawl)
                result = self.crawler.read_thread(SAMPLE_URL)
                self.assertEqual(result["source_mode"], "browser")
                self.assertIn(reason, result["public_fallback_error"])

    def test_a_single_mode_never_falls_back(self):
        modes = self.crawl_with(lambda _mode: sample_page())
        with self.assertRaisesRegex(VozCrawlerError, "public mode returned no posts"):
            self.crawler.read_thread(SAMPLE_URL, mode="public")
        self.assertEqual(modes, ["public"])

    def test_unknown_modes_are_refused_even_without_a_type_checker(self):
        for mode in ("cookie", "chrome"):
            with self.subTest(mode), self.assertRaisesRegex(ValueError, "Unknown crawl mode"):
                self.crawler._crawl_with_mode(SAMPLE_URL, cast(Any, mode), max_pages=1)


class LinkTest(CrawlerTestCase):
    def test_links_to_a_page_or_post_archive_under_the_thread(self):
        self.crawl_with(lambda _mode: sample_page(sample_post("1", "ý kiến")))
        for link in ("page-2", "post-25", "page-2#post-25"):
            self.assertEqual(self.crawler.read_thread(SAMPLE_URL + link, mode="public")["thread_url"], SAMPLE_URL)

    def test_short_post_links_lead_to_their_thread(self):
        self.crawl_with(lambda _mode: sample_page(sample_post("1", "ý kiến")))
        found = f'<link rel="canonical" href="{SAMPLE_URL}page-2">'
        for link in SHORT_LINKS:
            with self.subTest(link), patch.object(self.crawler, "_fetch", return_value=found):
                self.assertEqual(self.crawler.read_thread(link, mode="public")["thread_url"], SAMPLE_URL)

    def test_a_refused_short_link_is_looked_up_in_the_browser_except_in_public_mode(self):
        self.crawl_with(lambda _mode: sample_page(sample_post("1", "ý kiến")))
        found = f'<link rel="canonical" href="{SAMPLE_URL}">'
        refused = patch.object(self.crawler, "_fetch", side_effect=VozCrawlerError("HTTP 403"))
        with refused, patch("voz_knowledge_mcp.live.BrowserSession.fetch", return_value=found) as fetch:
            self.assertEqual(self.crawler.read_thread("https://voz.vn/p/25/")["thread_url"], SAMPLE_URL)
            fetch.reset_mock()
            with self.assertRaisesRegex(VozCrawlerError, "403"):
                self.crawler.read_thread("https://voz.vn/p/25/", mode="public")
            fetch.assert_not_called()

    def test_other_sites_are_refused(self):
        for link in ("http://127.0.0.1/t/a.1/", "http://127.0.0.1/p/25/", "https://voz.vn.evil.com/goto/post?id=25"):
            with self.subTest(link), self.assertRaisesRegex(ValueError, "Not a VOZ thread"):
                self.crawler.read_thread(link)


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
