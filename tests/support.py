"""Shared set-up for the tests: temporary archives, sample posts and VOZ pages."""

import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

from voz_knowledge_mcp.crawler import NEEDS_BROWSER, VozCrawler, VozCrawlerError
from voz_knowledge_mcp.live import LiveVoz
from voz_knowledge_mcp.models import ParsedPost, ThreadPage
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


def voz_page(url: str) -> str:
    """A two-page thread as VOZ serves it, one post per page."""
    number = url.partition("page-")[2] or "1"
    nav = '<nav class="pageNav"><a href="/t/a.1/page-2">2</a></nav>'
    return f'<html id="XF">{nav}<article class="message" data-content="post-{number}"><div class="bbWrapper">Ý kiến {number}</div></article></html>'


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

    def crawl_returns(self, *pages: ThreadPage) -> None:
        """Replace reading voz.vn with these pages."""
        patcher = patch.object(self.crawler, "_crawl", return_value=list(pages))
        patcher.start()
        self.addCleanup(patcher.stop)


class LiveTestCase(CrawlerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fetched: list[str] = []

    def live(self, pages: Callable[[str], str] | dict[str, str] | None = None) -> LiveVoz:
        """A LiveVoz that reads `pages` instead of voz.vn. Any other address is refused in the words the crawler really uses."""

        def fetch(_session: object, url: str) -> str:
            self.fetched.append(url)
            value = pages(url) if callable(pages) else (pages or {}).get(url)
            if value is None:
                raise VozCrawlerError(f"VOZ refused {url} (HTTP 403). {NEEDS_BROWSER}")
            return value

        patcher = patch.object(self.crawler, "_fetch", side_effect=fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        return LiveVoz(self.crawler)
