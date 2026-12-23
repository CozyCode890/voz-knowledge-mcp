import json
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urljoin

import requests

from .browser_cdp import BrowserCdpManager
from .knowledge import build_packet
from .knowledge import topic_digest as build_topic_digest
from .models import AssetRow, CrawlFailure, CrawlMode, CrawlResult, JsonDict, PostRow, SourceMode, ThreadPage
from .parser import VozParser
from .storage import ArchiveStore

if TYPE_CHECKING:
    from playwright.sync_api import Playwright


class VozCrawlerError(RuntimeError):
    pass


class VozCrawler:
    def __init__(
        self,
        store: ArchiveStore,
        archive_dir: Path,
        reports_dir: Path | None = None,
        delay_seconds: float = 0.7,
        timeout_seconds: int = 20,
    ) -> None:
        self.store = store
        self.archive_dir = Path(archive_dir)
        self.reports_dir = Path(reports_dir) if reports_dir else self.archive_dir.parent / "reports" / "voz"
        self.cdp_manager = BrowserCdpManager(self.archive_dir)
        self.delay_seconds = delay_seconds
        self.timeout_seconds = timeout_seconds
        self.parser = VozParser()
        self.raw_dir = self.archive_dir / "raw"
        self.exports_dir = self.archive_dir / "exports"
        self.packets_dir = self.archive_dir / "packets"
        self.summaries_dir = self.reports_dir / "summaries"
        for directory in (self.raw_dir, self.exports_dir, self.packets_dir, self.summaries_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def read_thread(self, url: str, mode: CrawlMode = "auto", max_pages: int | None = None) -> CrawlResult:
        if mode == "auto":
            return self._read_thread_auto(url, max_pages=max_pages)

        try:
            pages = self._crawl_with_mode(url, mode, max_pages)
            if self._looks_complete(pages):
                return self._persist(url, pages, mode)
        except Exception as exc:
            raise VozCrawlerError(str(exc)) from exc
        raise VozCrawlerError(f"{mode} mode returned no posts")

    def _read_thread_auto(self, url: str, max_pages: int | None) -> CrawlResult:
        public_result: CrawlResult | None = None
        public_error: Exception | None = None
        browser_error: Exception
        try:
            public_pages = self._crawl_with_mode(url, "public", max_pages)
            if self._looks_complete(public_pages):
                public_result = self._persist(url, public_pages, "public")
            else:
                public_error = VozCrawlerError("public mode returned no posts")
        except Exception as exc:  # noqa: BLE001 - the browser may still work.
            public_error = exc

        try:
            browser_pages = self._crawl_with_mode(url, "browser", max_pages)
            if self._looks_complete(browser_pages):
                result = self._persist(url, browser_pages, "browser")
                if public_error:
                    result["public_fallback_error"] = str(public_error)
                return result
            browser_error = VozCrawlerError("browser mode returned no posts")
        except Exception as exc:  # noqa: BLE001 - reported below.
            browser_error = exc

        if public_result:
            public_result["browser_fallback_error"] = str(browser_error)
            return public_result
        raise VozCrawlerError(str(browser_error))

    def crawl_threads(self, urls: Iterable[str], mode: CrawlMode = "auto", max_pages: int | None = None) -> list[CrawlResult | CrawlFailure]:
        results: list[CrawlResult | CrawlFailure] = []
        for url in urls:
            try:
                results.append(self.read_thread(url, mode=mode, max_pages=max_pages))
            except Exception as exc:  # noqa: BLE001 - one bad thread must not lose the others.
                results.append({"url": url, "ok": False, "error": str(exc)})
        return results

    def extract_links(self, url: str, mode: CrawlMode = "auto") -> JsonDict:
        result = self.read_thread(url, mode=mode)
        assets = self.store.list_assets(result["thread_url"])
        return {"thread_url": result["thread_url"], "assets": assets}

    def summarize_thread(self, url: str, mode: CrawlMode = "auto") -> JsonDict:
        result = self.read_thread(url, mode=mode)
        posts = self.store.get_thread_posts(result["thread_url"])
        summary = self._build_summary(result["title"], result["thread_url"], posts, self.store.list_assets(result["thread_url"]))
        self.store.save_summary(result["thread_url"], summary)
        path = self.summaries_dir / f"{self._slug(result['thread_url'])}.md"
        path.write_text(summary, encoding="utf-8")
        return {"thread_url": result["thread_url"], "summary_markdown": summary, "report_path": str(path)}

    def build_thread_packet(self, url: str, mode: CrawlMode = "auto", max_posts: int | None = None) -> JsonDict:
        result = self.read_thread(url, mode=mode)
        thread = self.store.get_thread(result["thread_url"]) or {"url": result["thread_url"], "title": result.get("title", "")}
        posts = self.store.get_thread_posts(result["thread_url"])
        assets = self.store.list_assets(result["thread_url"])
        packet = build_packet(thread, posts, assets)
        packet_path = self.packets_dir / f"{self._slug(result['thread_url'])}-packet.json"
        packet_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")
        return self._packet_response(packet, packet_path, max_posts=max_posts)

    def topic_digest(self, url: str, topic: str, mode: CrawlMode = "auto", max_posts: int = 200) -> JsonDict:
        result = self.read_thread(url, mode=mode)
        thread = self.store.get_thread(result["thread_url"]) or {"url": result["thread_url"], "title": result.get("title", "")}
        posts = self.store.get_thread_posts(result["thread_url"])
        assets = self.store.list_assets(result["thread_url"])
        return build_topic_digest(thread, posts, assets, topic=topic, max_posts=max_posts)

    def _crawl_with_mode(self, url: str, mode: SourceMode, max_pages: int | None) -> list[ThreadPage]:
        if mode == "public":
            return self._crawl_public(url, max_pages=max_pages, session=requests.Session())
        if mode == "browser":
            return self._crawl_browser(url, max_pages=max_pages)
        raise ValueError(f"Unknown crawl mode: {mode}")

    def _crawl_public(self, url: str, max_pages: int | None, session: requests.Session) -> list[ThreadPage]:
        first_html = self._fetch(session, url)
        first_page = self.parser.parse_thread_page(first_html, url)
        page_total = min(first_page.page_count, max_pages or first_page.page_count)
        pages = [first_page]
        self._write_raw(url, 1, first_html)
        for page_number in range(2, page_total + 1):
            time.sleep(self.delay_seconds)
            page_url = self._page_url(url, page_number)
            html = self._fetch(session, page_url)
            self._write_raw(url, page_number, html)
            pages.append(self.parser.parse_thread_page(html, page_url))
        return pages

    def _crawl_browser(self, url: str, max_pages: int | None) -> list[ThreadPage]:
        cdp_urls = self._browser_cdp_urls()
        if not cdp_urls:
            raise VozCrawlerError("Set VOZ_BROWSER_CDP_URLS or a browser-specific CDP URL")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise VozCrawlerError("Install playwright and browser support for browser fallback") from exc

        last_error: Exception | None = None
        with sync_playwright() as p:
            for cdp_url in cdp_urls:
                try:
                    pages = self._crawl_browser_url(p, cdp_url, url, max_pages)
                    if self._looks_complete(pages):
                        return pages
                    last_error = VozCrawlerError(f"{cdp_url} returned no posts")
                except Exception as exc:  # noqa: BLE001 - try the next browser.
                    last_error = exc
        raise VozCrawlerError(str(last_error) if last_error else "No browser CDP endpoint worked")

    def _crawl_browser_url(self, playwright: "Playwright", cdp_url: str, url: str, max_pages: int | None) -> list[ThreadPage]:
        pages: list[ThreadPage] = []
        browser = playwright.chromium.connect_over_cdp(cdp_url)
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_seconds * 1000)
                first_html = page.content()
                first_page = self.parser.parse_thread_page(first_html, url)
                page_total = min(first_page.page_count, max_pages or first_page.page_count)
                pages.append(first_page)
                self._write_raw(url, 1, first_html)
                for page_number in range(2, page_total + 1):
                    self.cdp_manager.touch(cdp_url)  # A long thread can take longer than the idle limit.
                    time.sleep(self.delay_seconds)
                    page_url = self._page_url(url, page_number)
                    page.goto(page_url, wait_until="domcontentloaded", timeout=self.timeout_seconds * 1000)
                    html = page.content()
                    self._write_raw(url, page_number, html)
                    pages.append(self.parser.parse_thread_page(html, page_url))
            finally:
                page.close()
        finally:
            browser.close()
        return pages

    def _browser_cdp_urls(self) -> list[str]:
        configured = self.cdp_manager.cdp_urls(auto_launch=False)
        if configured:
            return configured
        primary = self.cdp_manager.primary_url()  # Launch one browser, not every installed one.
        return [primary] if primary else []

    def _fetch(self, session: requests.Session, url: str) -> str:
        headers = {
            "User-Agent": "Mozilla/5.0 VOZKnowledgeCollector/0.1",
            "Accept-Language": "vi,en;q=0.8",
        }
        response = session.get(url, headers=headers, timeout=self.timeout_seconds)
        if response.status_code in (401, 403):
            raise VozCrawlerError(f"Login required or blocked: HTTP {response.status_code}")
        response.raise_for_status()
        return response.text

    def _persist(self, original_url: str, pages: list[ThreadPage], mode: SourceMode) -> CrawlResult:
        thread_url = original_url
        title = pages[0].title
        total_posts = 0
        for page in pages:
            canonical_page = ThreadPage(url=thread_url, title=title, page_count=pages[0].page_count, posts=page.posts)
            total_posts += self.store.save_thread_page(canonical_page, mode)["posts_saved"]
        archived_posts = self.store.get_thread_posts(thread_url)
        archived_assets = self.store.list_assets(thread_url)
        payload: CrawlResult = {
            "ok": True,
            "thread_url": thread_url,
            "title": title,
            "source_mode": mode,
            "pages_read": len(pages),
            "posts_saved": total_posts,
            "posts": archived_posts,
            "assets": archived_assets,
        }
        json_path = self.exports_dir / f"{self._slug(thread_url)}.json"
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        payload["json_path"] = str(json_path)
        return payload

    def _build_summary(self, title: str, thread_url: str, posts: list[PostRow], assets: list[AssetRow]) -> str:
        excerpts = [post["body_text"] for post in posts if post["body_text"]]
        top_posts = excerpts[:8]
        links = [asset["url"] for asset in assets if asset["asset_type"] == "link"][:30]
        lines = [f"# {title or thread_url}", "", f"- Thread: {thread_url}", f"- Posts archived: {len(posts)}", ""]
        lines.append("## Key excerpts")
        if top_posts:
            lines.extend(f"- {excerpt[:280]}" for excerpt in top_posts)
        else:
            lines.append("- No readable post text archived yet.")
        lines.extend(["", "## Links"])
        if links:
            lines.extend(f"- {link}" for link in links)
        else:
            lines.append("- No links found.")
        lines.extend(["", "## Checklist for manual review", "- Verify claims and external links."])
        lines.extend(["- Revisit image-only posts with OCR if needed.", "- Mark high-signal posts for deeper synthesis."])
        return "\n".join(lines) + "\n"

    def _packet_response(self, packet: JsonDict, packet_path: Path, max_posts: int | None) -> JsonDict:
        response = {key: value for key, value in packet.items() if key not in {"posts", "removed_noise", "removed_links"}}
        if max_posts is not None:
            response["posts"] = packet["posts"][:max_posts]
            response["returned_posts"] = len(response["posts"])
        response["packet_path"] = str(packet_path)
        response["full_packet_written"] = True
        return response

    def _looks_complete(self, pages: list[ThreadPage]) -> bool:
        return bool(pages and any(page.posts for page in pages))

    def _page_url(self, url: str, page_number: int) -> str:
        base = url.rstrip("/") + "/"
        return urljoin(base, f"page-{page_number}")

    def _write_raw(self, url: str, page_number: int, html: str) -> None:
        path = self.raw_dir / f"{self._slug(url)}-page-{page_number}.html"
        path.write_text(html, encoding="utf-8")

    def _slug(self, value: str) -> str:
        return "".join(char if char.isalnum() else "-" for char in value.lower()).strip("-")[:120]
