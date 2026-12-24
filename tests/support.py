"""Shared set-up for the tests: temporary archives, sample posts and VOZ pages."""

import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

from voz_knowledge_mcp.crawler import VozCrawler, VozCrawlerError
from voz_knowledge_mcp.live import LiveVoz, PageSource, VerificationNeeded
from voz_knowledge_mcp.models import ParsedPost, SourceMode, ThreadPage
from voz_knowledge_mcp.parser import VozParser
from voz_knowledge_mcp.storage import ArchiveStore

FIXTURE = Path(__file__).parent / "fixtures" / "voz_thread_page.html"
SAMPLE_URL = "https://voz.vn/t/sample.123/"
# Every way VOZ links to post 25 without naming its thread.
SHORT_LINKS = ("https://voz.vn/p/25/", "/p/25", "https://voz.vn/posts/25/", "https://voz.vn/goto/post?id=25", "/goto/post?id=25&x=1#post-25")


def sample_post(post_id: str, body_text: str, username: str = "tester", links: list[str] | None = None, images: list[str] | None = None) -> ParsedPost:
    return ParsedPost(post_id, username, "2026-01-01T00:00:00+0700", body_text, links=links or [], images=images or [])


def sample_page(*posts: ParsedPost, title: str = "Content Creator", url: str = SAMPLE_URL) -> ThreadPage:
    return ThreadPage(url=url, title=title, page_count=1, posts=list(posts))


def parse_post(body: str) -> ParsedPost:
    """Run one post body, as HTML, through the real parser."""
    html = f'<html id="XF"><article class="message" data-content="post-5"><div class="bbWrapper">{body}</div></article></html>'
    return VozParser().parse_thread_page(html, SAMPLE_URL).posts[0]


def search_page(*rows: str) -> str:
    return f'<html id="XF" data-template="search_results">{"".join(rows)}</html>'


class ArchiveTestCase(unittest.TestCase):
    """Gives each test an empty archive in its own temporary folder."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = ArchiveStore(self.root / "archive.sqlite")


class CrawlerTestCase(ArchiveTestCase):
    """Adds a crawler that never waits between pages. Nothing here may reach the network."""

    def setUp(self) -> None:
        super().setUp()
        self.reports = self.root / "reports" / "voz"
        self.crawler = VozCrawler(self.store, self.root / "archive", reports_dir=self.reports, delay_seconds=0)

    def crawl_with(self, crawl: Callable[[SourceMode], ThreadPage]) -> list[SourceMode]:
        """Replace crawling with `crawl`, and return the list that records each mode tried."""
        modes: list[SourceMode] = []

        def fake(_url: str, mode: SourceMode, _max_pages: int | None) -> list[ThreadPage]:
            modes.append(mode)
            return [crawl(mode)]

        patcher = patch.object(self.crawler, "_crawl_with_mode", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return modes


class FakeBrowser:
    def __init__(self, html: str = "", error: Exception | None = None) -> None:
        self.html, self.error = html, error
        self.urls: list[str] = []

    def fetch(self, url: str) -> str:
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.html


class LiveTestCase(CrawlerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fetched: list[str] = []

    def live(self, pages: Callable[[str], str] | dict[str, str] | None = None, browser: PageSource | None = None) -> LiveVoz:
        """A LiveVoz that reads `pages` instead of voz.vn. Without a browser, VOZ search counts as blocked."""

        def fetch(_session: object, url: str) -> str:
            self.fetched.append(url)
            value = pages(url) if callable(pages) else (pages or {}).get(url)
            if value is None:
                raise VozCrawlerError(f"unexpected fetch {url}")
            return value

        patcher = patch.object(self.crawler, "_fetch", side_effect=fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        return LiveVoz(self.crawler, browser or FakeBrowser(error=VerificationNeeded("no browser")))
