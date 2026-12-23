import unittest
from typing import Any, cast
from unittest.mock import MagicMock, patch

from tests.support import FIXTURE, SAMPLE_URL, CrawlerTestCase, sample_page, sample_post
from voz_knowledge_mcp.crawler import VozCrawlerError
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
    def test_cdp_urls_preserve_priority(self):
        # Written out on purpose: these names and their order are documented in the README.
        browsers = ["CHROME", "BRAVE", "EDGE", "CHROMIUM", "ARC", "VIVALDI", "OPERA", "COCCOC"]
        listed = ["http://127.0.0.1:9322", "http://127.0.0.1:9324"]
        per_browser = {f"VOZ_{name}_CDP_URL": f"http://127.0.0.1:{9400 + n}" for n, name in enumerate(browsers)}
        env = {**per_browser, "VOZ_BROWSER_CDP_URLS": ", ".join(listed), "VOZ_BROWSER_CDP_URL": "http://127.0.0.1:9500"}
        env["VOZ_BRAVE_CDP_URL"] = listed[0]  # A duplicate keeps its first place.
        others = [url for name, url in per_browser.items() if name != "VOZ_BRAVE_CDP_URL"]

        with patch.dict("os.environ", env, clear=True), patch.object(self.crawler.cdp_manager, "_is_installed", return_value=False):
            self.assertEqual(self.crawler._browser_cdp_urls(), [*listed, *others, "http://127.0.0.1:9500"])

    def test_browser_read_does_not_wait_for_network_idle(self):
        # VOZ pages keep loading ads and never go idle, so that wait always timed out.
        playwright, context = MagicMock(), MagicMock()
        playwright.chromium.connect_over_cdp.return_value.contexts = [context]
        page = context.new_page.return_value
        page.content.return_value = FIXTURE.read_text(encoding="utf-8")

        self.crawler._crawl_browser_url(playwright, "http://127.0.0.1:1", SAMPLE_URL, None)

        self.assertEqual([call.kwargs["wait_until"] for call in page.goto.call_args_list], ["domcontentloaded"] * 3)

    def test_crawler_launches_one_browser_not_all(self):
        manager = self.crawler.cdp_manager
        with (
            patch.dict("os.environ", {"VOZ_BROWSER_CDP_LAUNCH_WAIT": "0"}, clear=True),
            patch.object(manager, "_is_installed", return_value=True),
            patch.object(manager, "_launch", return_value=True) as launch,
        ):
            self.assertEqual(len(self.crawler._browser_cdp_urls()), 1)
        launch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
