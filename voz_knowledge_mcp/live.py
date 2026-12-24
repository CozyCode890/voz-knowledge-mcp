"""Live VOZ access: keyword search, active threads, and partial or chunked thread reading."""

import contextlib
import json
import logging
import math
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, ClassVar, Protocol, TypedDict, TypeVar
from urllib.parse import urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from .browser_cdp import BrowserUnavailable
from .crawler import VozCrawler, VozCrawlerError
from .knowledge import is_noise_url
from .models import JsonDict, ListingRow, ParsedPost, PostView, SampledThread, SearchSort, SearchThread, ThreadPage
from .parser import (
    BASE_URL,
    attribute,
    linked_place,
    node_text,
    parse_count,
    parse_listing,
    parse_time,
    plain,
    split_words,
    thread_id,
    thread_url,
)

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page, Playwright

VIETNAM_TIME = timezone(timedelta(hours=7))
POSTS_PER_PAGE = 20
# MCP clients cap tool results (Claude Code: 25k tokens), and Vietnamese runs at about 2 characters per token.
RESULT_CHARS = 36_000
# Buy/sell boxes hold listings rather than opinions, so questions read them last.
TRADE_BOX_IDS = {"68", "72", "76", "77", "78", "79", "80", "81", "82"}
THIN_REPLIES = 3  # A thread with fewer replies than this is mostly a question nobody answered.
CHUNK_SECONDS = 40
MAX_POST_LINKS = 10
MAX_POST_LINKS_FULL = 60  # Reading a whole thread: guides list many links in one post.
AUTO_PASS_SECONDS = 10  # Cloudflare usually lets CloakBrowser through by itself within 4 to 7 seconds.
CLICK_SECONDS = 20  # How long to look for a checkbox and click it before asking the user.
MAX_CLICKS = 2  # A click made before the checkbox is ready does nothing.
CLICK_PAUSE_SECONDS = 6
CHECKBOX_OFFSET = 28  # From the left edge of Cloudflare's box to the middle of its checkbox.
MAX_RELOADS = 3  # Passing a check should let the next load through; this stops an endless loop when it does not.
LOGIN_SECONDS = 150
COOLDOWN_SECONDS = 180
BUSY_SECONDS = 30  # A few queued searches fit in this; a login or a check that waits for the user does not.
POST_RE = re.compile(r"/post-(\d+)")
# Posts made only of these words are bumps or thanks. Short opinions such as "đừng mua" must survive.
FILLER_RE = re.compile(
    r"(?:(?:cham|hong|book|bookmark|mark|danh dau|oanh dau|lot dep|up|upp|ke|theo doi|thanks|thank|tks|thks|cam on|bac|bro|thim|nhe|a|ah|\.|,|!)\s*)+"
)
# MCP servers run tools in parallel threads, but there is one browser window.
_browser_lock = threading.Lock()
T = TypeVar("T")
ANSWER_FORMAT = (
    "Unless a skill you are following sets its own format, answer in the user's language: a short conclusion first, "
    "then opinions for and opinions against, each with the "
    "post date and its link. End with how many threads and posts were read and the source. Only state what the posts "
    "support; if they do not answer the question, say so."
)


class VerificationNeeded(RuntimeError):
    """VOZ search could not be opened without the user."""


class VozError(VerificationNeeded):
    """VOZ opened, but answered with its own error page."""


class UserAway(VerificationNeeded):
    """The user was asked to pass a check or log in, and nobody did."""


class PageSource(Protocol):
    """Whatever can open a VOZ page that refuses plain requests: the browser window, or a stand-in in tests."""

    def fetch(self, url: str) -> str: ...


class Box(TypedDict):
    box: str
    box_id: str
    box_url: str


class ChosenBox(Box, total=False):
    other_matching_boxes: list[Box]


def parse_search_results(html: str) -> list[SearchThread]:
    """Parse search hits and group them by thread, keeping the order VOZ ranked them in."""
    threads: dict[str, SearchThread] = {}
    for row in BeautifulSoup(html, "html.parser").select(".contentRow"):
        link = row.select_one(".contentRow-title a[href]")
        if not link:
            continue
        href = attribute(link, "href")
        try:
            url = thread_url(href)
        except ValueError:
            continue
        for label in link.select(".label, .label-append"):
            label.decompose()
        minor = node_text(row.select_one(".contentRow-minor"))
        box = row.select_one(".contentRow-minor a[href^='/f/'], .contentRow-minor a[href^='/s/']")
        box_id = re.search(r"(\d+)/?$", attribute(box, "href"))
        number = re.search(r"Bài viết\s*#([\d.,]+)", minor)
        replies = re.search(r"Trả lời:\s*([\d.,]+\s*[KM]?)", minor)
        post_id = POST_RE.search(href)
        thread = threads.setdefault(
            url,
            {"title": node_text(link), "url": url, "box": node_text(box), "box_id": box_id.group(1) if box_id else "", "matches": []},
        )
        if replies:
            thread["replies"] = parse_count(replies.group(1))
        thread["matches"].append(
            {
                "link": urljoin(BASE_URL, href),
                "post_id": post_id.group(1) if post_id else "",
                "post_number": parse_count(number.group(1)) if number else 1,
                "author": node_text(row.select_one(".contentRow-minor .username")),
                "posted_at": attribute(row.select_one("time"), "datetime"),
                "excerpt": node_text(row.select_one(".contentRow-snippet")),
            }
        )
    return list(threads.values())


def page_state(html: str) -> str:
    """Classify a page opened in the browser: 'ready', 'error', 'login', or 'challenge' (Cloudflare or loading)."""
    root = BeautifulSoup(html, "html.parser").select_one("html#XF")
    if "_cf_chl_opt" in html or not root:
        return "challenge"
    # Login prompts, including two-step codes, replace the page's own template.
    template = attribute(root, "data-template")
    return "login" if template.startswith("login") else "error" if template == "error" else "ready"


def is_logged_in(html: str) -> bool:
    return attribute(BeautifulSoup(html, "html.parser").select_one("html#XF"), "data-logged-in") == "true"


def click_check(page: "Page") -> bool:
    """Move the mouse to Cloudflare's checkbox and click it like a person. Returns False when there is no checkbox."""
    from cloakbrowser.human import patch_page, resolve_config

    for frame in page.frames:
        if urlsplit(frame.url).hostname != "challenges.cloudflare.com":
            continue
        box = frame.frame_element().bounding_box()
        if box and box["width"] and box["height"]:
            if not hasattr(page, "_original"):  # Set by patch_page, which must run once per tab.
                patch_page(page, resolve_config("default", None))
            page.mouse.click(box["x"] + CHECKBOX_OFFSET, box["y"] + box["height"] / 2)
            return True
    return False


def _post_text(post: ParsedPost) -> str:
    return " ".join([post.body_text, *post.embeds]).strip()


def shared_limit(lengths: list[int], room: int) -> int:
    """The longest text that lets all of them fit: what short texts leave unused goes to the long ones."""
    left = len(lengths)
    for length in sorted(lengths):
        if length * left > room:
            return room // left
        room -= length
        left -= 1
    return max(lengths, default=0)


def heat(row: ListingRow, now: datetime) -> float:
    """Rank by replies and views per hour of age, fading out threads that have gone quiet."""

    def hours_since(value: str) -> float:
        seconds = parse_time(value)
        return 24 * 365 if seconds is None else max((now.timestamp() - seconds) / 3600, 0)

    activity = row["replies"] + row["views"] / 100
    age, quiet = hours_since(row["started_at"]), hours_since(row["last_post_at"])
    return activity / math.pow(age + 2, 1.2) * math.pow(0.5, quiet / 6)


def reading_order(thread: SearchThread, words: set[str]) -> tuple[bool, int]:
    """Sort key for the threads worth reading: answered ones first, then those whose title holds more of the search words.

    VOZ shows the number of replies only when the opening post matched. Sale listings are useful without any reply."""
    thin = thread["box_id"] not in TRADE_BOX_IDS and thread.get("replies", THIN_REPLIES) < THIN_REPLIES
    return thin, -len(words & set(split_words(thread["title"])))


class BrowserSession:
    """Opens VOZ pages in the dedicated browser: passes Cloudflare's check by itself, or waits for the user to."""

    # Until when, and why, pages are refused without trying. Shared by every session because the window is.
    _pause: ClassVar[tuple[float, str]] = (0.0, "")

    def __init__(self, crawler: VozCrawler, wait_seconds: float | None = None) -> None:
        self.crawler = crawler
        self.wait_seconds = wait_seconds if wait_seconds is not None else float(os.environ.get("VOZ_VERIFY_WAIT_SECONDS", "60"))

    def fetch(self, url: str) -> str:
        requested = time.monotonic()
        with self._browser_turn():
            until, reason = BrowserSession._pause
            if until > requested:
                raise VerificationNeeded(reason)
            return self._in_browser(lambda context, error_type: self._open(context, url, error_type))

    def login(self) -> JsonDict:
        """Pass VOZ's check, then let the user log in. Also ends the pause after a check nobody passed."""
        with self._browser_turn():
            return self._in_browser(self._login)

    @contextlib.contextmanager
    def _browser_turn(self) -> Iterator[None]:
        if not _browser_lock.acquire(timeout=BUSY_SECONDS):
            raise VerificationNeeded("Trình duyệt riêng đang bận với một lệnh khác, hoặc đang chờ bạn đăng nhập hay xác minh.")
        try:
            yield
        finally:
            _browser_lock.release()

    def _in_browser(self, act: "Callable[[BrowserContext, type[Exception]], T]") -> T:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        try:
            endpoint = self.crawler.cdp_manager.endpoint()
            with sync_playwright() as playwright:
                browser = self._connect(playwright, endpoint, PlaywrightError)
                return act(browser.contexts[0] if browser.contexts else browser.new_context(), PlaywrightError)
        except UserAway as exc:
            # Trying again at once would make the user wait again and tends to prolong Cloudflare's block.
            seconds = float(os.environ.get("VOZ_COOLDOWN_SECONDS", COOLDOWN_SECONDS))
            BrowserSession._pause = (time.monotonic() + seconds, f"{exc} Tạm ngừng mở VOZ bằng trình duyệt {seconds:.0f} giây; gọi login_voz để thử lại ngay.")
            raise
        except VozError:  # Only about this page: other calls can go on.
            raise
        except VerificationNeeded as exc:
            BrowserSession._pause = (time.monotonic(), str(exc))  # Calls already waiting for the browser fail the same way.
            raise
        except (BrowserUnavailable, PlaywrightError) as exc:
            reason = f"Trình duyệt riêng gặp lỗi: {str(exc).splitlines()[0]}"
            now = time.monotonic()
            if BrowserSession._pause[0] <= now:  # A failed login must not end the pause early.
                BrowserSession._pause = (now, reason)
            raise VerificationNeeded(reason) from exc

    def _connect(self, playwright: "Playwright", endpoint: str, error_type: type[Exception]) -> "Browser":
        deadline = time.monotonic() + 10
        while True:
            try:
                return playwright.chromium.connect_over_cdp(endpoint, timeout=10_000)
            except error_type:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)

    def _clicking_enabled(self) -> bool:
        return os.environ.get("VOZ_CAPTCHA_SOLVER", "click").strip().lower() == "click"

    def _try_click(self, page: "Page", error_type: type[Exception]) -> bool:
        try:
            return click_check(page)
        except error_type as exc:  # The check moved on or finished meanwhile; the page is read again right after.
            logging.getLogger(__name__).warning("Click on the Cloudflare check failed: %s", str(exc).splitlines()[0])
            return False

    def _open(self, context: "BrowserContext", url: str, error_type: type[Exception]) -> str:
        manager = self.crawler.cdp_manager
        page = context.new_page()  # Never an open tab: it may belong to another server, or to a user who is logging in.
        state = "challenge"
        shown = asked = False
        clicks, next_click, reloads = 0, 0.0, 0
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=self.crawler.timeout_seconds * 1000)
            blocked_since = time.monotonic()
            deadline = blocked_since + self.wait_seconds
            while True:
                html = self._html(page, error_type)
                state = page_state(html)
                if state in ("ready", "error"):
                    if asked:  # Passing a check can land on another page, so load the requested one again.
                        if reloads >= MAX_RELOADS:
                            raise UserAway("VOZ liên tục bắt xác minh lại.")
                        reloads += 1
                        page.goto(url, wait_until="domcontentloaded", timeout=self.crawler.timeout_seconds * 1000)
                        asked = False
                        continue
                    if state == "error":
                        message = node_text(BeautifulSoup(html, "html.parser").select_one(".p-body-pageContent .blockMessage"))
                        raise VozError(f"VOZ báo lỗi: {message or 'không rõ nguyên nhân'}")
                    return html
                now = time.monotonic()
                if not asked:
                    page.bring_to_front()
                    asked = True
                    blocked_since = now
                blocked = now - blocked_since
                waited = blocked >= AUTO_PASS_SECONDS
                if waited and not shown and "_cf_chl_opt" in html and self._clicking_enabled() and blocked < AUTO_PASS_SECONDS + CLICK_SECONDS:
                    if now >= next_click and clicks < MAX_CLICKS and self._try_click(page, error_type):
                        clicks += 1
                        next_click = time.monotonic() + CLICK_PAUSE_SECONDS
                    if clicks < MAX_CLICKS or now < next_click:
                        page.wait_for_timeout(1000)
                        continue
                if not shown and (waited or state == "login"):
                    shown = True
                    manager.reveal()
                    deadline = time.monotonic() + self.wait_seconds  # Counted from when the user can see the window.
                if shown and time.monotonic() >= deadline:
                    break
                page.wait_for_timeout(1000)
            what = "đăng nhập" if state == "login" else "bấm xác minh"
            raise UserAway(f"VOZ đang chờ bạn {what} trong cửa sổ trình duyệt riêng (đã chờ {self.wait_seconds:.0f} giây).")
        finally:
            if shown:
                manager.conceal()
            page.close()

    def _login(self, context: "BrowserContext", error_type: type[Exception]) -> JsonDict:
        manager = self.crawler.cdp_manager
        with contextlib.suppress(VozError):  # Its own error page also shows that VOZ opens.
            self._open(context, f"{BASE_URL}/search/search?keywords=voz&search_type=post", error_type)
        BrowserSession._pause = (0.0, "")  # VOZ opens again.
        page = context.new_page()
        shown = handed_over = False
        deadline = time.monotonic() + LOGIN_SECONDS
        try:
            page.goto(f"{BASE_URL}/login/", wait_until="domcontentloaded", timeout=self.crawler.timeout_seconds * 1000)
            while not is_logged_in(self._html(page, error_type)):
                if not shown:
                    shown = True
                    page.bring_to_front()
                    manager.reveal()
                if time.monotonic() >= deadline:
                    handed_over = True
                    manager.hand_to_user()  # Never hide the window from someone who is still typing.
                    return {
                        "ok": False,
                        "voz_open": True,
                        "logged_in": False,
                        "next_step": (
                            "VOZ opens again, so search and public threads work now without a login. Only if the user needs "
                            "members-only content: ask them to finish logging in, then close the browser window."
                        ),
                    }
                page.wait_for_timeout(1000)
            return {"ok": True, "voz_open": True, "logged_in": True}
        finally:
            if not handed_over:
                if shown:
                    manager.conceal()
                with contextlib.suppress(error_type):
                    page.close()

    def _html(self, page: "Page", error_type: type[Exception]) -> str:
        try:
            return page.content()
        except error_type:  # The page is navigating; page_state counts an empty page as a challenge.
            return ""


class LiveVoz:
    def __init__(self, crawler: VozCrawler, browser: PageSource | None = None) -> None:
        self.crawler = crawler
        self.browser = browser or BrowserSession(crawler)
        self.http = requests.Session()
        self._last_request = 0.0
        self._browser_failure = ""
        self._used_login = False  # Whether a thread was read with the user's own login.

    def login(self) -> JsonDict:
        return BrowserSession(self.crawler).login()

    # -- search ---------------------------------------------------------------------------------

    def search(
        self,
        query: str,
        box: str | None = None,
        sort: SearchSort = "relevance",
        newer_than_days: int | None = None,
        title_only: bool = False,
        limit: int = 10,
    ) -> JsonDict:
        query = (query or "").strip()
        if not query:
            raise ValueError("query is empty")
        params: dict[str, str | int] = {"keywords": query, "search_type": "post", "order": sort}
        result: JsonDict = {"query": query, "searched_at": self._now().isoformat(timespec="seconds")}
        if newer_than_days:
            params["c[newer_than]"] = (self._now() - timedelta(days=newer_than_days)).date().isoformat()
        if title_only:
            params["c[title_only]"] = 1
        try:
            if box:
                chosen = self._resolve_box(box)
                result.update(chosen)
                params.update({"c[nodes][0]": chosen["box_id"], "c[child_nodes]": 1})
            html = self.browser.fetch(f"{BASE_URL}/search/search?{urlencode(params)}")
        except VerificationNeeded as exc:
            return {**result, **self._web_fallback(query, str(exc))}
        threads = parse_search_results(html)
        result.update({"ok": True, "source": "Tìm trực tiếp trên VOZ", "threads": threads[: max(limit, 1)]})
        if not threads:
            result["note"] = "No thread matches every keyword. Retry with fewer or different keywords before telling the user nothing exists."
        return result

    def _web_fallback(self, query: str, reason: str) -> JsonDict:
        return {
            "ok": False,
            "needs_web_search": True,
            "reason": reason,
            "web_query": f"site:voz.vn/t {query}",
            "next_step": (
                "Search the web with your own search tool using web_query, then call ask_voz with urls set to the voz.vn "
                "thread links you found. Tell the user the reason above, that web search was used instead, and that "
                "the newest posts may be missing. If you have no web search tool, relay the reason and stop."
            ),
        }

    # -- question answering ---------------------------------------------------------------------

    def ask(self, query: str = "", urls: list[str] | None = None, box: str | None = None, max_threads: int = 3) -> JsonDict:
        max_threads = min(max(max_threads, 1), 6)
        failed: list[dict[str, str]] = []
        links: dict[str, list[str]] = {}  # The links to each thread, by thread id, in the order given.
        if urls:
            for url in urls:
                try:
                    link = self.crawler.full_link(url, self._get)
                    links.setdefault(thread_id(link), []).append(link)
                except (ValueError, VozCrawlerError, VerificationNeeded, requests.RequestException) as exc:  # One bad link must not lose the others.
                    failed.append({"url": url, "error": str(exc)})
            targets: list[SearchThread] = [{"title": "", "url": thread_url(group[0]), "box": "", "box_id": "", "matches": []} for group in links.values()]
            result: JsonDict = {"ok": True, "query": query, "source": "Đọc trực tiếp từ link VOZ được cung cấp"}
        else:
            result = self.search(query, box=box, limit=50)
            if not result["ok"]:
                return result
            targets = result.pop("threads")
            words = set(split_words(query))
            targets.sort(key=lambda thread: (not box and thread["box_id"] in TRADE_BOX_IDS, *reading_order(thread, words)))
        chosen, skipped = targets[:max_threads], targets[max_threads:]
        threads: list[SampledThread] = []
        for target in chosen:
            try:
                threads.append(self._sample_thread(target, links.get(thread_id(target["url"]), []), RESULT_CHARS // len(chosen)))
            except (VozCrawlerError, VerificationNeeded, requests.RequestException) as exc:
                failed.append({"url": target["url"], "error": str(exc)})
        result.update(
            {
                "ok": bool(threads) or not (chosen or failed),
                "threads": threads,
                "threads_read": len(threads),
                "posts_read": sum(thread["posts_read"] for thread in threads),
                "answer_format": ANSWER_FORMAT,
            }
        )
        if failed:
            result["failed"] = failed
        if self._used_login:
            result["read_while_logged_in"] = True
        if skipped:
            result["other_threads"] = [{"title": t["title"], "url": t["url"]} for t in skipped[:10]]
        return result

    def _sample_thread(self, target: SearchThread, links: list[str], budget: int) -> SampledThread:
        """Read the first page, the page of the best match, the page each link points to, and the two newest pages."""
        url = target["url"]
        first = self._thread_page(url, 1)
        by_number = {1: first}
        linked_posts = {match["post_id"] for match in target["matches"]}
        linked_pages: set[int] = set()
        links_not_read: list[str] = []
        pages_not_read: list[int] = []

        def read(number: int) -> bool:
            """Read one more page. Losing it must not lose the pages read before."""
            if number not in by_number and number not in pages_not_read:
                try:
                    by_number[number] = self._thread_page(url, number)
                except (VozCrawlerError, VerificationNeeded, requests.RequestException):
                    pages_not_read.append(number)
            return number in by_number

        for link in links:
            number, post_id = linked_place(link)
            number = min(number, first.page_count)
            if post_id:
                linked_posts.add(post_id)
                if post_id in {post.post_id for page in by_number.values() for post in page.posts}:
                    continue
                try:
                    page = self._post_page(first, url, post_id)
                    by_number.setdefault(page.number, page)
                    continue
                except (VozCrawlerError, VerificationNeeded, requests.RequestException):  # The post is gone: its page may still be there.
                    links_not_read.append(link)
            if number and read(number):
                linked_pages.add(number)
        wanted = [first.page_count - 1, first.page_count]
        if target["matches"]:
            wanted.append((target["matches"][0]["post_number"] - 1) // POSTS_PER_PAGE + 1)
        for number in wanted:
            if 1 < number <= first.page_count:
                read(number)
        numbers = sorted(by_number)
        pages = [by_number[number] for number in numbers]
        self._archive(url, first, pages)

        posts = self._unique_posts(pages)
        useful = [post for post in posts if post.post_id in linked_posts or not self._is_noise(post)]
        # Under a size limit, keep the opening post and the linked posts, then take turns between linked pages and the newest posts.
        on_linked_page = {post.post_id for number in linked_pages for post in by_number[number].posts}
        from_pages = [i for i, post in enumerate(useful) if post.post_id in on_linked_page]
        newest = [i for i, post in reversed(list(enumerate(useful))) if post.post_id not in on_linked_page]
        turn = {index: place for group in (from_pages, newest) for place, index in enumerate(group)}
        ranked = sorted(
            range(len(useful)),
            key=lambda i: (useful[i] is not posts[0], useful[i].post_id not in linked_posts, turn[i]),
        )
        kept: dict[int, PostView] = {}
        used = 0
        for index in ranked:
            # The opening post may be a whole article; replies are shorter.
            view = self._post_view(url, useful[index], 4000 if useful[index] is posts[0] else 1200)
            size = self._size(view)
            if kept and used + size > budget:
                break
            kept[index] = view
            used += size
        thread: SampledThread = {
            "title": first.title,
            "url": url,
            "pages_total": first.page_count,
            "pages_read": numbers,
            "posts_read": len(kept),
            "posts_omitted": len(useful) - len(kept),
            "filler_posts_skipped": len(posts) - len(useful),
            "posts": [kept[index] for index in sorted(kept)],
        }
        if links_not_read:
            thread["links_not_read"] = links_not_read
        if pages_not_read:
            thread["pages_not_read"] = sorted(pages_not_read)
        return thread

    # -- full reading for research --------------------------------------------------------------

    def read_pages(self, url: str, start_page: int = 1) -> JsonDict:
        url = thread_url(self.crawler.full_link(url, self._get))
        start_page = max(start_page, 1)
        started = time.monotonic()
        pages: list[ThreadPage] = []
        views: list[PostView] = []
        used = filler = 0
        number, total = start_page, start_page
        error = ""
        while number <= total:
            if pages and time.monotonic() - started > CHUNK_SECONDS:
                break
            try:
                page = self._thread_page(url, number)
            except (VozCrawlerError, VerificationNeeded, requests.RequestException) as exc:
                if not pages:
                    raise
                error = str(exc)  # Hand over the pages read so far; next_page is the one that failed.
                break
            total = page.page_count
            if number > total:  # VOZ serves the last page for numbers past the end.
                break
            useful = [post for post in page.posts if not self._is_noise(post)]
            # A single page always fits: links, then the longest posts, are cut only when the page would overflow the result.
            max_links = MAX_POST_LINKS_FULL
            overhead = sum(self._size(self._post_view(url, post, 0, max_links)) for post in useful)
            if overhead > RESULT_CHARS // 2:
                max_links = MAX_POST_LINKS
                overhead = sum(self._size(self._post_view(url, post, 0, max_links)) for post in useful)
            limit = max(shared_limit([len(_post_text(post)) for post in useful], RESULT_CHARS - overhead), 300)
            page_views = [self._post_view(url, post, limit, max_links) for post in useful]
            size = sum(self._size(view) for view in page_views)
            if pages and used + size > RESULT_CHARS:
                break
            pages.append(page)
            views.extend(page_views)
            used += size
            filler += len(page.posts) - len(useful)
            number += 1
        if pages:
            self._archive(url, pages[0], pages)
        result: JsonDict = {
            "ok": True,
            "title": pages[0].title if pages else "",
            "url": url,
            "pages_total": total,
            "pages_read": [start_page, number - 1] if pages else [],
            "next_page": number if number <= total else None,
            "filler_posts_skipped": filler,
            "posts": views,
        }
        if error:
            result["error"] = error
        if self._used_login:
            result["read_while_logged_in"] = True
        return result

    def save_report(self, title: str, markdown: str) -> JsonDict:
        if not (markdown or "").strip():
            raise ValueError("markdown is empty")
        slug = re.sub(r"[^a-z0-9]+", "-", plain(title)).strip("-")[:80] or "voz"
        stem = f"{self._now():%Y-%m-%d}-{slug}"
        attempt = 1
        while True:
            path = self.crawler.reports_dir / (f"{stem}.md" if attempt == 1 else f"{stem}-{attempt}.md")
            try:
                with path.open("x", encoding="utf-8") as handle:
                    handle.write(markdown.rstrip() + "\n")
                return {"ok": True, "report_path": str(path.resolve())}
            except FileExistsError:
                attempt += 1

    # -- active threads -------------------------------------------------------------------------

    def hot(self, box: str | None = None, topic: str | None = None, limit: int = 10) -> JsonDict:
        now = self._now()
        result: JsonDict = {"ok": True, "checked_at": now.isoformat(timespec="seconds")}
        base, pages = f"{BASE_URL}/whats-new/posts/", 6 if topic else 3
        if box:
            chosen = self._resolve_box(box)
            result.update(chosen)
            base = chosen["box_url"]
        rows: dict[str, ListingRow] = {}
        for number in range(1, pages + 1):
            try:
                found = parse_listing(self._get(base if number == 1 else f"{base}page-{number}"))
            except (VozCrawlerError, VerificationNeeded, requests.RequestException):
                if not rows:
                    raise
                break
            for row in found:
                row["box"] = row["box"] or result.get("box", "")
                rows.setdefault(row["url"], row)
            if not found:
                break
        # Whole words only: "ai" must not match "hai" or "giải".
        words = [re.compile(rf"(?<!\w){re.escape(word)}(?!\w)") for word in plain(topic or "").split()]
        matching = [row for row in rows.values() if all(word.search(plain(f"{row['title']} {row['box']}")) for word in words)]
        matching.sort(key=lambda row: heat(row, now), reverse=True)
        result.update({"threads_scanned": len(rows), "threads": matching[: max(limit, 1)]})
        if topic:
            result["topic"] = topic
            if not matching:
                result["note"] = "No recently active thread title matches this topic. Try search_voz with sort='date'."
        return result

    # -- shared helpers -------------------------------------------------------------------------

    def _now(self) -> datetime:
        return datetime.now(VIETNAM_TIME)

    def _get(self, url: str) -> str:
        """Fetch a public page politely; use the browser window only when VOZ refuses the plain request."""
        pause = self.crawler.delay_seconds - (time.monotonic() - self._last_request)
        if pause > 0:
            time.sleep(pause)
        try:
            return self.crawler._fetch(self.http, url)
        except VozCrawlerError:
            if self._browser_failure:  # Do not wait for the browser, or the user, again for every page.
                raise VerificationNeeded(self._browser_failure) from None
            try:
                html = self.browser.fetch(url)
            except VozError:  # Only about this page.
                raise
            except VerificationNeeded as exc:
                self._browser_failure = str(exc)
                raise
            self._used_login = self._used_login or is_logged_in(html)
            return html
        finally:
            self._last_request = time.monotonic()

    def _read_page(self, page_url: str, url: str) -> ThreadPage:
        page = self.crawler.parser.parse_thread_page(self._get(page_url), url)
        if not page.posts:
            raise VozCrawlerError(f"No readable posts on {page_url}.")
        return page

    def _thread_page(self, url: str, number: int) -> ThreadPage:
        return self._read_page(url if number == 1 else f"{url}page-{number}", url)

    def _post_page(self, first: ThreadPage, url: str, post_id: str) -> ThreadPage:
        """Let VOZ find the page a post is on. It follows a post id anywhere, even into another thread."""
        page = self._read_page(f"{url}post-{post_id}", url)
        if page.canonical_url != first.canonical_url:
            raise VozCrawlerError(f"Post {post_id} is not in {url}")
        return page

    def _archive(self, url: str, first: ThreadPage, pages: list[ThreadPage]) -> None:
        self.crawler.store.save_thread_page(ThreadPage(url=url, title=first.title, page_count=first.page_count, posts=self._unique_posts(pages)), "live")

    def _unique_posts(self, pages: list[ThreadPage]) -> list[ParsedPost]:
        return list({post.post_id: post for page in pages for post in page.posts}.values())

    def _is_noise(self, post: ParsedPost) -> bool:
        if post.links or post.images or post.embeds:
            return False
        return not post.body_text or bool(FILLER_RE.fullmatch(plain(post.body_text)))

    def _size(self, view: PostView) -> int:
        return len(json.dumps(view, ensure_ascii=False, indent=2))

    def _post_view(self, url: str, post: ParsedPost, max_chars: int, max_links: int = MAX_POST_LINKS) -> PostView:
        text = _post_text(post)
        view: PostView = {
            "author": post.username,
            "posted_at": post.timestamp,
            "link": f"{url}post-{post.post_id}",
            "text": text if len(text) <= max_chars else text[:max_chars] + " […]",
        }
        links = [link for link in post.links if not is_noise_url(link)]
        if links:
            view["links"] = links[:max_links]
        if len(links) > max_links:
            view["links_omitted"] = len(links) - max_links
        if len(post.quotes) > len(post.embeds):
            reply = next((q for q in post.quotes if not any(e.startswith(q) for e in post.embeds)), "")
            if reply:
                view["replying_to"] = reply[:160]
        return view

    def _resolve_box(self, name: str) -> ChosenBox:
        """Find a box by name (accents optional), id, or URL from the forum's home page."""
        boxes: list[tuple[str, str, str]] = []
        for link in BeautifulSoup(self._get(f"{BASE_URL}/"), "html.parser").select(".node-title a[href]"):
            href = attribute(link, "href")
            match = re.search(r"^/[fs]/[^/]*?\.?(\d+)/", href)
            if match:
                boxes.append((node_text(link), match.group(1), urljoin(BASE_URL, href)))
        wanted = plain(name)
        tests: list[Callable[[tuple[str, str, str]], bool]] = [
            lambda b: wanted == b[1] or name.strip().rstrip("/") == b[2].rstrip("/"),
            lambda b: plain(b[0]) == wanted,
            lambda b: wanted in plain(b[0]),
        ]
        for test in tests:
            found = [b for b in boxes if test(b)]
            if found:
                result: ChosenBox = {"box": found[0][0], "box_id": found[0][1], "box_url": found[0][2]}
                if len(found) > 1:
                    result["other_matching_boxes"] = [{"box": b[0], "box_id": b[1], "box_url": b[2]} for b in found[1:]]
                return result
        raise ValueError(f"No VOZ box matches '{name}'. Available: " + ", ".join(dict.fromkeys(b[0] for b in boxes)))
