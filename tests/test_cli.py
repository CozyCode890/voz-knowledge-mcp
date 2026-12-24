import io
import json
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from tests.support import ArchiveTestCase, sample_page, sample_post, voz_page
from voz_knowledge_mcp import cli
from voz_knowledge_mcp.storage import ArchiveStore


class CliTest(ArchiveTestCase):
    def run_cli(self, *args: str) -> str:
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252")  # What a legacy Windows console uses.
        argv = ["cli", "--archive-dir", str(self.root), "--reports-dir", str(self.root / "reports"), *args]
        with patch("sys.stdout", console), patch("sys.argv", argv):
            cli.main()
            console.flush()
        return raw.getvalue().decode("utf-8")

    def test_prints_vietnamese_on_a_legacy_windows_console(self):
        ArchiveStore(self.root / "voz_archive.sqlite").save_thread_page(sample_page(sample_post("1", "Điện thoại")), "public")
        self.assertIn("Điện thoại", self.run_cli("search-archive", "thoại"))

    def test_search_prints_the_links_without_reading_anything(self):
        with patch("requests.Session.get", side_effect=AssertionError("no request expected")):
            self.assertIn("https://voz.vn/search/search?keywords=pin", self.run_cli("search", "pin"))

    def test_search_uses_the_index_that_update_index_built(self):
        item = "<title>Pin</title><link>https://voz.vn/t/pin.13/</link><pubDate>Thu, 24 Dec 2026 07:08:02 +0000</pubDate><guid>urn:xenforo:thread:13</guid>"
        site = {
            "https://voz.vn/f/-/index.rss?order=post_date": f"<rss><item>{item}</item></rss>",
            "https://voz.vn/sitemap.xml": "<sitemap><loc>https://voz.vn/sitemap-1.xml</loc><lastmod>1</lastmod></sitemap>",
            "https://voz.vn/sitemap-1.xml": "<urlset><url><loc>https://voz.vn/t/laptop-chai-pin.12/</loc><lastmod>2026-12-23T00:00:00+00:00</lastmod></url></urlset>",
        }
        with (
            patch("voz_knowledge_mcp.crawler.VozCrawler._fetch", side_effect=lambda _session, url: site[url]),
            patch("voz_knowledge_mcp.live.time.sleep"),
            redirect_stderr(io.StringIO()) as progress,
        ):
            self.assertEqual(json.loads(self.run_cli("update-index")), {"ok": True})
        self.assertIn("file 1 of 1", progress.getvalue())
        result = json.loads(self.run_cli("search", "phồng pin", "--variant", "chai pin"))
        self.assertEqual(result["threads"][0]["url"], "https://voz.vn/t/laptop-chai-pin.12/")

    def test_ask_reads_every_link_given(self):
        with patch("voz_knowledge_mcp.crawler.VozCrawler._fetch", side_effect=lambda _session, url: voz_page(url)):
            result = json.loads(self.run_cli("ask", "https://voz.vn/t/a.1/", "https://voz.vn/t/b.2/", "--max-threads", "1"))
        self.assertEqual((result["threads_read"], result["threads_not_read"]), (1, ["https://voz.vn/t/b.2/"]))

    def test_rejects_values_outside_the_allowed_ones(self):
        numbers = {
            "read-thread x": ["--max-pages"],
            "search-archive x": ["--limit"],
            "search-archive-grouped x": ["--limit-per-group", "--max-matches"],
            "build-thread-packet x": ["--max-posts"],
            "topic-digest x y": ["--max-posts"],
            "ask x": ["--max-threads"],
            "search x": ["--newer-than-days"],
            "hot": ["--limit"],
            "read-pages x": ["--start-page"],
        }
        cases = [(command, option, bad, "1 or more") for command, options in numbers.items() for option in options for bad in ("0", "two")]
        cases.append(("search x", "--sort", "views", "invalid choice: 'views'"))
        for command, option, value, message in cases:
            errors = io.StringIO()
            with self.subTest(command=command, option=option, value=value), redirect_stderr(errors):
                with self.assertRaises(SystemExit):
                    self.run_cli(*command.split(), option, value)
                self.assertIn(f"argument {option}: ", errors.getvalue())
                self.assertIn(message, errors.getvalue())


if __name__ == "__main__":
    unittest.main()
