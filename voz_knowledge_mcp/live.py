"""Live VOZ access: search links, active threads, and partial or chunked thread reading."""

import json
import math
import re
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TypedDict
from urllib.parse import urlencode, urljoin

import requests
from bs4 import BeautifulSoup, Tag

from .crawler import NEEDS_BROWSER, VozCrawler, VozCrawlerError
from .knowledge import is_noise_url
from .models import JsonDict, ListingRow, ParsedPost, PostView, SampledThread, SearchSort, ThreadPage
from .parser import BASE_URL, attribute, linked_place, thread_id, thread_url

VIETNAM_TIME = timezone(timedelta(hours=7))
# MCP clients cap tool results (Claude Code: 25k tokens), and Vietnamese runs at about 2 characters per token.
RESULT_CHARS = 36_000
CHUNK_SECONDS = 40
MAX_POST_LINKS = 10
MAX_POST_LINKS_FULL = 60  # Reading a whole thread: guides list many links in one post.
# Posts made only of these words are bumps or thanks. Short opinions such as "đừng mua" must survive.
FILLER_RE = re.compile(
    r"(?:(?:cham|hong|book|bookmark|mark|danh dau|oanh dau|lot dep|up|upp|ke|theo doi|thanks|thank|tks|thks|cam on|bac|bro|thim|nhe|a|ah|\.|,|!)\s*)+"
)
ANSWER_FORMAT = (
    "Unless a skill you are following sets its own format, answer in the user's language: a short conclusion first, "
    "then opinions for and opinions against, each with the "
    "post date and its link. End with how many threads and posts were read and the source. Only state what the posts "
    "support; if they do not answer the question, say so."
)
# VOZ refuses its search page to anything but a real browser, so the AI client searches and hands the links back.
SEARCH_STEPS = (
    "This server cannot search VOZ itself, so find the threads with your own tools. "
    "1) Always try Claude in Chrome first: the extension in the user's own Chrome. Never open VOZ in the app's built-in browser "
    "(tools named Claude_Browser, skill built-in-browser), because VOZ's Cloudflare check blocks it. "
    "The Claude in Chrome tools (names start with mcp__claude-in-chrome__) are often deferred: listed "
    "by name only, or found only through your tool search. Not loaded does not mean missing, so load them, then call "
    "tabs_context_mcp to check that Chrome is connected. If it is, open search_url in a new tab, collect the result links, "
    "and close that tab. If VOZ shows a verification check or a login there, do not try to pass it: use step 2. "
    "2) Use web search only after step 1 failed: the tools do not exist even after a tool search, Chrome is not connected, "
    "or VOZ blocked the page. Do not ask the user to connect Chrome. Search with fallback_web_query using your own web search "
    "tool, and say in the answer that web search was used, why Chrome was not, and that the newest posts may be missing. "
    "Then call ask_voz with urls set to the best links, exactly as found: a /post-N or /page-N ending makes it read that "
    "page too. It reads 3 threads, or up to 6 with max_threads. Skip buy/sell listings unless the question is about prices. "
    "If nothing is found, retry with fewer or different keywords, because VOZ requires every one to match. "
    "If you have neither tool, tell the user that VOZ could not be searched."
)


class Box(TypedDict):
    box: str
    box_id: str
    box_url: str


class ChosenBox(Box, total=False):
    other_matching_boxes: list[Box]


def plain(value: str) -> str:
    """Lowercase and strip Vietnamese accents, so 'dien thoai' matches 'Điện thoại'."""
    decomposed = unicodedata.normalize("NFD", (value or "").lower().replace("đ", "d"))
    return re.sub(r"\s+", " ", "".join(c for c in decomposed if not unicodedata.combining(c))).strip()


def parse_count(value: str) -> int:
    """Read VOZ counters: '31', '1.709' (thousands), '2K', '1,2M'."""
    match = re.match(r"([\d.,]+)\s*([KMB]?)", (value or "").strip().upper())
    if not match:
        return 0
    number, suffix = match.groups()
    if suffix:
        return int(float(number.replace(",", ".")) * {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[suffix])
    return int(re.sub(r"\D", "", number) or 0)


def _text(node: Tag | None) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node else ""


def _time(node: Tag | None) -> str:
    return attribute(node, "datetime")


def parse_listing(html: str) -> list[ListingRow]:
    """Parse the thread rows of a box or of the 'new posts' page."""
    rows: list[ListingRow] = []
    for item in BeautifulSoup(html, "html.parser").select(".structItem--thread"):
        link = item.select_one(".structItem-title a[data-tp-primary]") or item.select_one(".structItem-title a[href*='/t/']")
        if not link:
            continue
        try:
            url = thread_url(attribute(link, "href"))
        except ValueError:
            continue
        box = item.select_one(".structItem-parts a[href^='/f/'], .structItem-parts a[href^='/s/']")
        counts = [parse_count(_text(node)) for node in item.select(".structItem-cell--meta dd")]
        rows.append(
            {
                "title": _text(link),
                "url": url,
                "box": _text(box),
                "replies": counts[0] if counts else 0,
                "views": counts[1] if len(counts) > 1 else 0,
                "started_at": _time(item.select_one(".structItem-startDate time")),
                "last_post_at": _time(item.select_one("time.structItem-latestDate")),
            }
        )
    return rows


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
        try:
            return max((now - datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")).total_seconds() / 3600, 0)
        except (ValueError, TypeError):
            return 24 * 365

    activity = row["replies"] + row["views"] / 100
    age, quiet = hours_since(row["started_at"]), hours_since(row["last_post_at"])
    return activity / math.pow(age + 2, 1.2) * math.pow(0.5, quiet / 6)


class LiveVoz:
    def __init__(self, crawler: VozCrawler) -> None:
        self.crawler = crawler
        self.http = requests.Session()
        self._last_request = 0.0

    # -- search ---------------------------------------------------------------------------------

    def search(
        self,
        query: str,
        box: str | None = None,
        sort: SearchSort = "relevance",
        newer_than_days: int | None = None,
        title_only: bool = False,
    ) -> JsonDict:
        """Prepare the VOZ search page and a fallback web query for the AI client to run, as next_step explains."""
        query = (query or "").strip()
        if not query:
            raise ValueError("query is empty")
        params: dict[str, str | int] = {"keywords": query, "search_type": "post", "order": sort}
        result: JsonDict = {"needs_search": True, "query": query}
        notes = []
        if newer_than_days:
            params["c[newer_than]"] = (self._now() - timedelta(days=newer_than_days)).date().isoformat()
        if title_only:
            params["c[title_only]"] = 1
        if box:
            try:
                chosen = self._resolve_box(box)
            except (VozCrawlerError, requests.RequestException):
                notes.append(f"The box '{box}' could not be looked up, so search_url covers every box.")
            else:
                result.update(chosen)
                params.update({"c[nodes][0]": chosen["box_id"], "c[child_nodes]": 1})
        result["search_url"] = f"{BASE_URL}/search/search?{urlencode(params)}"
        result["fallback_web_query"] = f"site:voz.vn/t {query}"
        if box or newer_than_days or title_only or sort != "relevance":
            notes.append(
                "Only search_url applies box, sort, newer_than_days and title_only. After a web search, apply them yourself: "
                "use your tool's own filters if it has any, and check the box and the post dates."
            )
        if notes:
            result["note"] = " ".join(notes)
        result["next_step"] = SEARCH_STEPS
        return result

    # -- question answering ---------------------------------------------------------------------

    def ask(self, query: str = "", urls: list[str] | None = None, box: str | None = None, max_threads: int = 3) -> JsonDict:
        if not urls:
            return self.search(query, box=box)
        links: dict[str, list[str]] = {}  # The links to each thread, by thread id, in the order given.
        threads: list[SampledThread] = []
        failed: list[dict[str, str]] = []
        for url in urls:
            try:
                link = self.crawler.full_link(url, self._get)
                links.setdefault(thread_id(link), []).append(link)
            except (ValueError, VozCrawlerError, requests.RequestException) as exc:  # One bad link must not lose the others.
                failed.append({"url": url, "error": str(exc)})
        max_threads = min(max(max_threads, 1), 6)
        groups = list(links.values())
        chosen, skipped = groups[:max_threads], [thread_url(group[0]) for group in groups[max_threads:]]
        for group in chosen:
            url = thread_url(group[0])
            try:
                threads.append(self._sample_thread(url, group, RESULT_CHARS // len(chosen)))
            except (VozCrawlerError, requests.RequestException) as exc:
                failed.append({"url": url, "error": str(exc)})
        result: JsonDict = {
            "ok": bool(threads),
            "query": query,
            "threads": threads,
            "threads_read": len(threads),
            "posts_read": sum(thread["posts_read"] for thread in threads),
            "answer_format": ANSWER_FORMAT,
        }
        if failed:
            result["failed"] = failed
        if skipped:
            result["threads_not_read"] = skipped
        return result

    def _sample_thread(self, url: str, links: list[str], budget: int) -> SampledThread:
        """Read the first page, the page each link points to, and the two newest pages."""
        first = self._thread_page(url, 1)
        by_number = {1: first}
        linked_posts: set[str] = set()
        linked_pages: set[int] = set()
        links_not_read: list[str] = []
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
                except (VozCrawlerError, requests.RequestException):  # The post is gone: its page may still be there.
                    links_not_read.append(link)
            if number:
                by_number[number] = by_number.get(number) or self._thread_page(url, number)
                linked_pages.add(number)
        for number in (first.page_count - 1, first.page_count):
            if number > 1 and number not in by_number:
                by_number[number] = self._thread_page(url, number)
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
        while number <= total:
            if pages and time.monotonic() - started > CHUNK_SECONDS:
                break
            page = self._thread_page(url, number)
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
        return {
            "ok": True,
            "title": pages[0].title if pages else "",
            "url": url,
            "pages_total": total,
            "pages_read": [start_page, number - 1] if pages else [],
            "next_page": number if number <= total else None,
            "filler_posts_skipped": filler,
            "posts": views,
        }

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
            except (VozCrawlerError, requests.RequestException):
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
        """Fetch a public page, pausing between requests."""
        pause = self.crawler.delay_seconds - (time.monotonic() - self._last_request)
        if pause > 0:
            time.sleep(pause)
        try:
            return self.crawler._fetch(self.http, url)
        finally:
            self._last_request = time.monotonic()

    def _read_page(self, page_url: str, url: str) -> ThreadPage:
        page = self.crawler.parser.parse_thread_page(self._get(page_url), url)
        if not page.posts:
            raise VozCrawlerError(f"No readable posts on {page_url}. {NEEDS_BROWSER}")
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
                boxes.append((_text(link), match.group(1), urljoin(BASE_URL, href)))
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
