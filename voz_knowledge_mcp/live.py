"""Live VOZ access: search links, active threads, and partial or chunked thread reading."""

import json
import math
import re
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urljoin

import requests
from bs4 import BeautifulSoup

from .crawler import NEEDS_BROWSER, VozCrawler, VozCrawlerError
from .knowledge import is_noise_url
from .models import (
    ArchivedMatch,
    ChosenBox,
    FoundPost,
    IndexedThread,
    JsonDict,
    ListingRow,
    ParsedPost,
    PostView,
    SampledThread,
    SearchExtras,
    SearchResult,
    SearchSort,
    ThreadPage,
    TitleMatch,
    TitleMatches,
)
from .parser import BASE_URL, THREAD_RE, attribute, linked_place, node_text, parse_listing, parse_time, plain, query_words, thread_id, thread_url
from .title_index import TitleIndex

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
MAX_FOUND = 20
MAX_ARCHIVED = 10
EXCERPT_CHARS = 300
MAX_BOX_LOOKUPS = 12
BOX_LOOKUP_SECONDS = 20
INDEX_WAIT_SECONDS = 5  # Long enough to fetch the newest threads, too short for the sitemap.
# VOZ refuses its full-text search page to anything but a real browser, so there the AI client searches and hands the links back.
SEARCH_STEPS = (
    "Find the threads with your own tools. "
    "1) Web search, with your own web search tool. If it can limit the results to a domain, set voz.vn there and send the question itself in plain "
    "words: that finds the most. Otherwise send web_query. Try a second wording before you give up on it. "
    "2) Claude in Chrome, the extension in the user's own Chrome, uses VOZ's own search, which covers every post. Use it when step 1 gave "
    "fewer than 3 threads that fit the question, or you have no web search tool. Go straight to it when the newest posts matter, because "
    "web search misses them. Never open VOZ in the app's built-in browser "
    "(tools named Claude_Browser, skill built-in-browser), because VOZ's Cloudflare check blocks it. "
    "The Claude in Chrome tools (names start with mcp__claude-in-chrome__) are often deferred: listed "
    "by name only, or found only through your tool search. Not loaded does not mean missing, so load them, then call "
    "tabs_context_mcp to check that Chrome is connected. If it is, open search_url in a new tab, collect the result links, "
    "and close that tab. If VOZ shows a verification check or a login there, do not try to pass it. "
    "If nothing is found there, retry with fewer or different keywords, because VOZ requires every one to match. "
    "Do not ask the user to connect Chrome. If it was needed but could not be used, go on with what web search found, and say in the answer "
    "why, and that posts may be missing, the newest ones above all. "
    "Then call ask_voz with urls set to the best links, exactly as found: a /post-N or /page-N ending makes it read that "
    "page too. It reads 3 threads, or up to 6 with max_threads. Skip buy/sell listings unless the question is about prices. "
    "If you have neither tool, tell the user that the text of VOZ's posts could not be searched."
)
ARCHIVE_STEPS = (
    "archived_posts holds posts read before on this computer whose text matches: the best one of each thread, for "
    f"up to {MAX_ARCHIVED} of the archived_threads_matching. "
    "Where one fits the question, give its url to ask_voz as well, exactly as it is: that reads the page again as it is now. "
    "They come only from threads read before, so finding none there, or few, says nothing about VOZ. "
)
FOUND_STEPS = (
    "threads holds VOZ threads whose title matches. Pick the ones that fit the question and call ask_voz with urls set to their links. "
    "It reads 3 threads, or up to 6 with max_threads. Skip buy/sell listings unless the question is about prices. "
    "Most titles come without accents. This index knows titles only, not what the posts say, so if the picks are few or off topic, "
    "call search_voz again with other words in variants. Only when the answer must be deep inside long threads whose titles do not mention "
    "it, search the text of all posts as follows. "
)
NOT_FOUND_STEPS = (
    "No VOZ thread title matches. First call search_voz again with fewer words, and other words for the same thing in variants. "
    "If that finds nothing either, search the text of all posts as follows. "
)
NOT_IN_BOX_STEPS = (
    "Some VOZ thread titles match, but none of the threads checked is in this box, and box_not_checked more were not checked. "
    "First call search_voz again with more exact words, or without box. "
    "If that finds nothing either, search the text of all posts as follows. "
)


def _post_text(post: ParsedPost) -> str:
    return " ".join([post.body_text, *post.embeds]).strip()


def vietnam_time(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, VIETNAM_TIME)  # noqa: TID251 - the one place that does it.


def _title_match(thread: IndexedThread) -> TitleMatch:
    match: TitleMatch = {"title": thread["title"], "url": thread["url"]}
    if thread["last_post_at"] is not None:
        match["last_post_at"] = vietnam_time(thread["last_post_at"]).date().isoformat()
    if thread["box"]:
        match["box"] = thread["box"]
    return match


def excerpt(text: str, words: set[str]) -> str:
    """The part of a text that holds the most of these words, given without accents."""
    if len(text) <= EXCERPT_CHARS:
        return text
    text = unicodedata.normalize("NFC", text)  # An accent stored apart from its letter would split a word.
    places = [(match.start(), word) for match in re.finditer(r"[^\W_]+", text) if (word := plain(match.group())) in words]
    reach = EXCERPT_CHARS - 50  # Some text before the first word shows what it is about.
    start = max((at for at, _ in places), key=lambda at: len({word for place, word in places if at <= place < at + reach}), default=0)
    start = min(max(start - 50, 0), len(text) - EXCERPT_CHARS)
    end = start + EXCERPT_CHARS
    return f"{'[…] ' if start else ''}{text[start:end]}{' […]' if end < len(text) else ''}"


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


class LiveVoz:
    def __init__(self, crawler: VozCrawler, keep_index_fresh: bool = False) -> None:
        """keep_index_fresh: update the title index in the background, for a server that goes on running after a search."""
        self.crawler = crawler
        self.index = TitleIndex(crawler.store.db_path.with_name("voz_titles.sqlite"))
        self.keep_index_fresh = keep_index_fresh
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
        variants: list[str] | None = None,
    ) -> SearchResult:
        """Find threads by title in the local index and by text in the archive, and prepare the other ways to search inside posts."""
        query = (query or "").strip()
        if not query:
            raise ValueError("query is empty")
        queries = [query, *(variants or [])]
        query_words(queries)  # Refuses a search that has no words.
        params: dict[str, str | int] = {"keywords": query, "search_type": "post", "order": sort}
        extras: SearchExtras = {}
        needs_search = True
        notes = []
        box_id = ""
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
                extras["box"], extras["box_id"], extras["box_url"] = chosen["box"], chosen["box_id"], chosen["box_url"]
                if "other_matching_boxes" in chosen:
                    extras["other_matching_boxes"] = chosen["other_matching_boxes"]
                box_id = chosen["box_id"]
                params.update({"c[nodes][0]": chosen["box_id"], "c[child_nodes]": 1})
        found, index_notes = self._search_titles(queries, box_id, sort, newer_than_days)
        first_steps = ""
        if found is not None:
            needs_search = not found["threads"]
            extras["titles_matching"], extras["threads"] = found["titles_matching"], found["threads"]
            if "box_not_checked" in found:
                extras["box_not_checked"] = found["box_not_checked"]
            first_steps = FOUND_STEPS if found["threads"] else NOT_IN_BOX_STEPS if found.get("box_not_checked") else NOT_FOUND_STEPS
        if not title_only:
            archived = self._search_archive(queries, box_id, sort, newer_than_days)
            extras["archived_threads_matching"] = len(archived)
            extras["archived_posts"] = archived = archived[:MAX_ARCHIVED]
            if archived:
                first_steps = ARCHIVE_STEPS + first_steps
            if box_id and any("box" not in match for match in archived):
                notes.append("The archived posts without a box may be from another one.")
        if box or newer_than_days or title_only or sort != "relevance":
            notes.append(
                "Web search does not apply box, sort, newer_than_days or title_only; search_url does. "
                "After a web search, apply them yourself: "
                "use your tool's own filters if it has any, and check the box and the post dates."
            )
        if notes or index_notes:
            extras["note"] = " ".join(index_notes + notes)
        return {
            "query": query,
            "needs_search": needs_search,
            **extras,
            "search_url": f"{BASE_URL}/search/search?{urlencode(params)}",
            "web_query": f"site:voz.vn/t {query}",
            "next_step": first_steps + SEARCH_STEPS,
        }

    def _search_titles(self, queries: list[str], box_id: str, sort: SearchSort, newer_than_days: int | None) -> tuple[TitleMatches | None, list[str]]:
        """Search the title index. The result is None while there is no index yet."""
        updating = False
        if self.keep_index_fresh:
            # In its own session: this one goes on reading VOZ for the search.
            updating = self.index.update_in_background(LiveVoz(self.crawler)._get, INDEX_WAIT_SECONDS)
        updated_at = self.index.updated_at
        if updated_at is None:
            how = "It is being built now, which takes about 3 minutes" if updating else "Build it with the update-index command"
            return None, [f"The index of VOZ thread titles is not ready. {how}; until then, follow next_step."]
        newer_than = self._days_ago(newer_than_days)
        # A box filter can only be applied after the search, because the sitemap does not name the box.
        total, threads = self.index.search(queries, sort=sort, newer_than=newer_than, limit=500 if box_id else MAX_FOUND)
        notes = []
        unchecked = 0
        if box_id:
            threads, unchecked = self._in_box(threads, box_id)
            if unchecked:
                notes.append(f"{unchecked} more matching threads were left out because their box was not checked. More exact words reach them.")
        if self._now() - vietnam_time(updated_at) > timedelta(days=2):
            notes.append(f"The index of thread titles was last updated on {vietnam_time(updated_at).date()}, so newer threads are missing.")
        result: TitleMatches = {
            "titles_matching": len(threads) if box_id else total,
            "threads": [_title_match(thread) for thread in threads],
        }
        if unchecked:
            result["box_not_checked"] = unchecked
        return result, notes

    def _search_archive(self, queries: list[str], box_id: str, sort: SearchSort, newer_than_days: int | None) -> list[ArchivedMatch]:
        """Search the text of the posts read before. With a box, threads known to be in another one are left out."""
        newer_than = self._days_ago(newer_than_days)
        threads: dict[str, list[FoundPost]] = {}  # By id: a renamed thread is archived once under each address.
        for post in self.crawler.store.find_posts(queries, sort, newer_than, in_text=True):
            if THREAD_RE.match(post["thread_url"]):  # Early versions archived a thread under any link that led to it.
                threads.setdefault(thread_id(post["thread_url"]), []).append(post)
        boxes = self.index.boxes_of(list(threads))
        words = {word for group in query_words(queries) for word in group}
        matches: list[ArchivedMatch] = []
        for number, posts in threads.items():
            found_in, box = boxes.get(number, ("", ""))
            if box_id and found_in and found_in != box_id:
                continue
            best = posts[0]
            match: ArchivedMatch = {
                "title": best["title"],
                "url": f"{thread_url(best['thread_url'])}post-{best['post_id']}",
                "text": excerpt(best["body_text"], words),
                "posts_matching": len({post["post_id"] for post in posts}),
            }
            if best["timestamp"]:
                match["posted_at"] = best["timestamp"]
            if box:
                match["box"] = box
            matches.append(match)
        return matches

    def _in_box(self, threads: list[IndexedThread], box_id: str) -> tuple[list[IndexedThread], int]:
        """Keep the threads of one box, asking VOZ about some of those whose box is unknown. Also count the ones whose box stays unknown."""
        started = time.monotonic()
        kept: list[IndexedThread] = []
        lookups = unchecked = 0
        for thread in threads:
            if len(kept) == MAX_FOUND:
                break
            if not thread["box_id"]:
                if lookups == MAX_BOX_LOOKUPS or time.monotonic() - started > BOX_LOOKUP_SECONDS:
                    unchecked += 1
                    continue
                lookups += 1
                try:
                    self.index.learn_box(thread, self._get(thread["url"]))
                except (VozCrawlerError, requests.RequestException) as exc:
                    if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code == 404:
                        continue  # Deleted since the last update.
                if not thread["box_id"]:  # VOZ refused, or its page did not say.
                    unchecked += 1
                    continue
            if thread["box_id"] == box_id:
                kept.append(thread)
        return kept, unchecked

    # -- question answering ---------------------------------------------------------------------

    def ask(self, query: str = "", urls: list[str] | None = None, box: str | None = None, max_threads: int = 3) -> JsonDict:
        if not urls:
            return dict(self.search(query, box=box))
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

    def _days_ago(self, days: int | None) -> int:
        """That time in seconds since 1970, or 0 for no limit."""
        return int((self._now() - timedelta(days=days)).timestamp()) if days else 0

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
