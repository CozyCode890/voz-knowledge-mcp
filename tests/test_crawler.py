import unittest
from unittest.mock import MagicMock, patch

import requests

from tests.support import SAMPLE_URL, CrawlerTestCase, sample_page, sample_post, voz_page
from voz_knowledge_mcp.crawler import VozCrawlerError


class ReadThreadTest(CrawlerTestCase):
    def test_a_read_thread_is_archived(self):
        with patch.object(self.crawler, "_crawl", return_value=[sample_page(sample_post("1", "public body"))]):
            result = self.crawler.read_thread(SAMPLE_URL, max_pages=1)
        self.assertEqual((result["title"], result["pages_read"], result["posts_saved"]), ("Content Creator", 1, 1))
        self.assertEqual(self.store.count_posts(SAMPLE_URL), 1)

    def test_a_thread_without_posts_is_an_error_that_says_what_to_do(self):
        with (
            patch.object(self.crawler, "_crawl", return_value=[sample_page()]),
            self.assertRaisesRegex(VozCrawlerError, "No readable posts.*Claude in Chrome"),
        ):
            self.crawler.read_thread(SAMPLE_URL)
        self.assertIsNone(self.store.get_thread(SAMPLE_URL))

    def test_network_errors_are_reported_as_crawler_errors(self):
        with patch.object(self.crawler, "_crawl", side_effect=requests.ConnectionError("offline")), self.assertRaisesRegex(VozCrawlerError, "offline"):
            self.crawler.read_thread(SAMPLE_URL)

    def test_one_bad_thread_does_not_lose_the_others(self):
        pages = [VozCrawlerError("gone"), [sample_page(sample_post("1", "body"))]]
        with patch.object(self.crawler, "_crawl", side_effect=pages):
            results = self.crawler.crawl_threads(["https://voz.vn/t/gone.1/", SAMPLE_URL])
        self.assertEqual([result["ok"] for result in results], [False, True])


class CrawlTest(CrawlerTestCase):
    def crawl(self, url: str, max_pages: int | None = None) -> list[str]:
        """Archive a two-page thread, and return the addresses fetched."""
        with patch.object(self.crawler, "_fetch", side_effect=lambda _session, address: voz_page(address)) as fetched:
            self.crawler.read_thread(url, max_pages=max_pages)
        return [call.args[1] for call in fetched.call_args_list]

    def test_reads_and_archives_every_page_once(self):
        self.assertEqual(self.crawl(SAMPLE_URL), [SAMPLE_URL, f"{SAMPLE_URL}page-2"])
        self.assertEqual([post["body_text"] for post in self.store.get_thread_posts(SAMPLE_URL)], ["Ý kiến 1", "Ý kiến 2"])

    def test_max_pages_stops_early(self):
        self.assertEqual(len(self.crawl(SAMPLE_URL, max_pages=1)), 1)

    def test_links_into_a_thread_archive_the_whole_thread(self):
        # VOZ answers /post-N/page-2 with 404, and the post address would be archived as a second thread.
        for link in ("post-9", "page-2", "page-2#post-9"):
            with self.subTest(link):
                self.assertEqual(self.crawl(SAMPLE_URL + link)[:2], [SAMPLE_URL, f"{SAMPLE_URL}page-2"])
                self.assertIsNone(self.store.get_thread(SAMPLE_URL + link))

    def test_waits_between_pages(self):
        self.crawler.delay_seconds = 0.7
        with patch("voz_knowledge_mcp.crawler.time.sleep") as sleep:
            self.crawl(SAMPLE_URL)
        self.assertEqual([call.args for call in sleep.call_args_list], [(0.7,)])

    def test_other_sites_are_refused(self):
        with self.assertRaisesRegex(ValueError, "Not a VOZ thread"):
            self.crawl("http://127.0.0.1/t/a.1/")


class PublicFetchTest(CrawlerTestCase):
    def test_every_page_request_has_a_timeout(self):
        # Ruff only sees a missing timeout on requests.get, not on a session. Without one, a stalled page hangs the tool.
        session = MagicMock()
        session.get.return_value.status_code = 200
        self.crawler._fetch(session, SAMPLE_URL)
        self.assertEqual(session.get.call_args.kwargs["timeout"], self.crawler.timeout_seconds)

    def test_refused_pages_point_to_claude_in_chrome(self):
        for status in (401, 403):
            session = MagicMock()
            session.get.return_value.status_code = status
            with self.subTest(status), self.assertRaisesRegex(VozCrawlerError, f"HTTP {status}.*Claude in Chrome.*without saving"):
                self.crawler._fetch(session, SAMPLE_URL)


if __name__ == "__main__":
    unittest.main()
