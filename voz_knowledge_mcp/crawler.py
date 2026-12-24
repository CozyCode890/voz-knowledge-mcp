import json
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import urljoin

import requests

from .browser_cdp import BrowserCdpManager
from .knowledge import build_packet
from .knowledge import topic_digest as build_topic_digest
from .models import AssetRow, CrawlFailure, CrawlMode, CrawlResult, JsonDict, PostRow, SourceMode, ThreadPage
from .parser import BASE_URL, SHORT_POST_RE, VozParser, thread_url
from .storage import ArchiveStore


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
        try:
            url = thread_url(self.full_link(url, lambda link: self._look_up(link, mode)))
        except requests.RequestException as exc:
            raise VozCrawlerError(str(exc)) from exc
        if mode == "auto":
            return self._read_thread_auto(url, max_pages=max_pages)

        try:
            pages = self._crawl_with_mode(url, mode, max_pages)
            if self._looks_complete(pages):
                return self._persist(url, pages, mode)
        except Exception as exc:
            raise VozCrawlerError(str(exc)) from exc
        raise VozCrawlerError(f"{mode} mode returned no posts")

    def full_link(self, url: str, fetch: Callable[[str], str]) -> str:
        """Turn a link that names only a post into one that names its thread too; other links only have to be VOZ thread links."""
        url = (url or "").strip()
        short = SHORT_POST_RE.match(url)
        if not short:
            thread_url(url)
            return url
        page = self.parser.parse_thread_page(fetch(f"{BASE_URL}/p/{short.group(1)}/"), url)
        if not page.canonical_url:
            raise VozCrawlerError(f"Could not find the thread {url} belongs to.")
        return f"{page.canonical_url}post-{short.group(1)}"

    def _look_up(self, url: str, mode: CrawlMode) -> str:
        from .live import BrowserSession, VerificationNeeded  # live imports this module.

        if mode != "browser":
            try:
                html = self._fetch(requests.Session(), url)
                time.sleep(self.delay_seconds)  # The thread itself is read next.
                return html
            except VozCrawlerError:
                if mode == "public":
                    raise
        try:
            return BrowserSession(self).fetch(url)
        except VerificationNeeded as exc:
            raise VozCrawlerError(str(exc)) from exc

    def _read_thread_auto(self, url: str, max_pages: int | None) -> CrawlResult:
        """Open the browser only for what VOZ refuses to plain requests: its checks can keep the user, and searches, waiting."""
        try:
            pages = self._crawl_with_mode(url, "public", max_pages)
            if self._looks_complete(pages):
                return self._persist(url, pages, "public")
            public_error = "public mode returned no posts"
        except Exception as exc:  # noqa: BLE001 - the browser may still work.
            public_error = str(exc)
        try:
            pages = self._crawl_with_mode(url, "browser", max_pages)
        except Exception as exc:
            raise VozCrawlerError(str(exc)) from exc
        if not self._looks_complete(pages):
            raise VozCrawlerError("browser mode returned no posts")
        result = self._persist(url, pages, "browser")
        result["public_fallback_error"] = public_error
        return result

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
            session = requests.Session()
            return self._crawl_pages(url, max_pages, lambda page_url: self._fetch(session, page_url))
        if mode == "browser":
            from .live import BrowserSession  # live imports this module.

            return self._crawl_pages(url, max_pages, BrowserSession(self).fetch)
        raise ValueError(f"Unknown crawl mode: {mode}")

    def _crawl_pages(self, url: str, max_pages: int | None, fetch: Callable[[str], str]) -> list[ThreadPage]:
        first_html = fetch(url)
        first_page = self.parser.parse_thread_page(first_html, url)
        page_total = min(first_page.page_count, max_pages or first_page.page_count)
        pages = [first_page]
        self._write_raw(url, 1, first_html)
        for page_number in range(2, page_total + 1):
            time.sleep(self.delay_seconds)
            page_url = self._page_url(url, page_number)
            html = fetch(page_url)
            self._write_raw(url, page_number, html)
            pages.append(self.parser.parse_thread_page(html, page_url))
        return pages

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

    def _persist(self, url: str, pages: list[ThreadPage], mode: SourceMode) -> CrawlResult:
        title = pages[0].title
        total_posts = 0
        for page in pages:
            canonical_page = ThreadPage(url=url, title=title, page_count=pages[0].page_count, posts=page.posts)
            total_posts += self.store.save_thread_page(canonical_page, mode)["posts_saved"]
        archived_posts = self.store.get_thread_posts(url)
        archived_assets = self.store.list_assets(url)
        payload: CrawlResult = {
            "ok": True,
            "thread_url": url,
            "title": title,
            "source_mode": mode,
            "pages_read": len(pages),
            "posts_saved": total_posts,
            "posts": archived_posts,
            "assets": archived_assets,
        }
        json_path = self.exports_dir / f"{self._slug(url)}.json"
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
