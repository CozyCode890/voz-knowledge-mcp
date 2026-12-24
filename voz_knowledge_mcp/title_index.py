"""A local index of every public VOZ thread title, built from the sitemap that VOZ publishes for search engines."""

import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from typing import Literal, NamedTuple

import requests
from bs4 import BeautifulSoup

from .crawler import VozCrawlerError
from .models import IndexedThread, SearchSort
from .parser import BASE_URL, attribute, node_text, parse_listing, plain, thread_id
from .storage import connect

SITEMAP_URL = f"{BASE_URL}/sitemap.xml"
NEW_THREADS_URL = f"{BASE_URL}/f/-/index.rss?order=post_date"
NEW_THREADS_SECONDS = 30 * 60  # The feed holds the 20 newest threads, and VOZ gets about 11 an hour.
SITEMAP_SECONDS = 6 * 3600  # VOZ rebuilds its sitemap once a day.
RETRY_SECONDS = 5 * 60
LEASE_SECONDS = 5 * 60  # Longer than the slowest single download, so that only a dead process loses its turn.
MAX_NEW_PAGES = 10  # Per box. What a very long gap leaves out arrives with the next sitemap.
FRESHNESS_SECONDS = 3 * 365 * 86400  # A thread quiet for this long needs twice the title match to rank the same.

SITEMAP_RE = re.compile(r"<sitemap>\s*<loc>([^<]+)</loc>\s*(?:<lastmod>([^<]+)</lastmod>)?")
THREAD_ENTRY_RE = re.compile(r"<loc>https://voz\.vn/t/(?:([^<]*)\.)?(\d+)/</loc>\s*(?:<lastmod>([^<]+)</lastmod>)?")
BOX_ENTRY_RE = re.compile(r"<loc>(https://voz\.vn/f/([^/<]+)\.(\d+)/)</loc>")
BOX_LINK_RE = re.compile(r"/f/(?:[^/]*\.)?(\d+)/")
FEED_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.S)

# A key that was never saved reads as 0, so a misspelt one would go unnoticed without this list.
MetaKey = Literal["updated_at", "covered_to", "next_check", "next_sitemap", "lease"]


class IndexRow(NamedTuple):
    id: int
    slug: str
    last_post_at: int | None  # Seconds since 1970. None if unknown.
    title: str = ""  # With accents. The sitemap has only slugs, so most threads have none.
    box_id: str = ""
    box: str = ""


def slug_words(text: str) -> list[str]:
    """Split a title or a query into the words that VOZ would put in the thread's address."""
    return re.findall(r"[a-z0-9]+", plain(text))


def _seconds(value: str) -> int | None:
    try:
        return int(datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except ValueError:
        return None


def _slug(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1].rpartition(".")[0]


def parse_sitemap(xml: str) -> list[IndexRow]:
    if "</urlset>" not in xml:  # A download cut short would make the threads after the cut look deleted.
        raise VozCrawlerError("VOZ sent an incomplete sitemap file.")
    rows = [IndexRow(int(number), slug, _seconds(changed)) for slug, number, changed in THREAD_ENTRY_RE.findall(xml)]
    if f"<loc>{BASE_URL}/t/" in xml and not any(row.last_post_at for row in rows):
        raise VozCrawlerError("VOZ changed the format of its sitemap: no thread in it could be read with its date.")
    return rows


def parse_feed(xml: str) -> list[IndexRow]:
    """Read the threads of a VOZ RSS feed. There are always some."""
    rows = []
    for item in FEED_ITEM_RE.findall(xml):
        number = re.search(r"urn:xenforo:thread:(\d+)", item)
        link, title, date = (re.search(rf"<{tag}>(.*?)</{tag}>", item, re.S) for tag in ("link", "title", "pubDate"))
        box = re.search(r'<category domain="[^"]*/f/(?:[^/"]*\.)?(\d+)/[^"]*"><!\[CDATA\[(.*?)\]\]>', item, re.S)
        if number and link and title and date:
            rows.append(
                IndexRow(
                    id=int(number.group(1)),
                    slug=_slug(link.group(1).partition("?")[0]),
                    last_post_at=int(parsedate_to_datetime(date.group(1)).timestamp()),
                    title=unescape(title.group(1)).strip(),
                    box_id=box.group(1) if box else "",
                    box=box.group(2) if box else "",
                )
            )
    if not rows:  # Taken as "nothing new", this would leave an old index that calls itself up to date.
        raise VozCrawlerError("VOZ sent a feed of new threads that could not be read.")
    return rows


class TitleIndex:
    """Lives in its own file, apart from the archive: it can be deleted and built again."""

    _running: dict[Path, threading.Thread] = {}  # noqa: RUF012 - shared on purpose: every tool call makes a new TitleIndex.
    _running_lock = threading.Lock()

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path).resolve()
        with connect(self.db_path) as conn:
            # Searches go on while an update writes. The words are kept once, in threads; the triggers keep the index in step.
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS threads (
                    id INTEGER PRIMARY KEY,
                    slug TEXT NOT NULL,
                    words TEXT NOT NULL,
                    last_post_at INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    box_id TEXT NOT NULL DEFAULT '',
                    box TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS boxes (id TEXT PRIMARY KEY, url TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sitemaps (url TEXT PRIMARY KEY, version TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
                CREATE VIRTUAL TABLE IF NOT EXISTS titles USING fts5(words, content='threads', content_rowid='id');
                CREATE TRIGGER IF NOT EXISTS thread_added AFTER INSERT ON threads BEGIN
                    INSERT INTO titles(rowid, words) VALUES (new.id, new.words);
                END;
                CREATE TRIGGER IF NOT EXISTS thread_removed AFTER DELETE ON threads BEGIN
                    INSERT INTO titles(titles, rowid, words) VALUES ('delete', old.id, old.words);
                END;
                CREATE TRIGGER IF NOT EXISTS thread_renamed AFTER UPDATE OF words ON threads WHEN old.words <> new.words BEGIN
                    INSERT INTO titles(titles, rowid, words) VALUES ('delete', old.id, old.words);
                    INSERT INTO titles(rowid, words) VALUES (new.id, new.words);
                END;
                """
            )

    # -- searching ------------------------------------------------------------------------------

    @property
    def updated_at(self) -> int | None:
        """None until the whole sitemap was read once: do not search before, or missing threads would pass for no result."""
        return self._meta("updated_at") or None

    def search(self, queries: Iterable[str], sort: SearchSort = "relevance", newer_than: int = 0, limit: int = 20) -> tuple[int, list[IndexedThread]]:
        """Count the threads whose title holds every word of at least one query, and return the best of them."""
        groups = [" AND ".join(f'"{word}"' for word in words) for query in queries if (words := slug_words(query))]
        if not groups:
            return 0, []
        match = " OR ".join(f"({group})" for group in dict.fromkeys(groups))
        # bm25 is negative, and lower is better.
        order = "t.last_post_at DESC" if sort == "date" else "bm25(titles) / (1.0 + MAX(:now - t.last_post_at, 0) / :freshness)"
        source = "FROM titles JOIN threads t ON t.id = titles.rowid WHERE titles MATCH :match AND t.last_post_at >= :newer_than"
        values = {"match": match, "newer_than": newer_than, "now": int(time.time()), "freshness": float(FRESHNESS_SECONDS), "limit": limit}
        with connect(self.db_path) as conn:
            total = conn.execute(f"SELECT COUNT(*) {source}", values).fetchone()[0]
            rows = conn.execute(
                f"SELECT t.id, t.slug, t.words, t.last_post_at, t.title, t.box_id, t.box {source} ORDER BY {order}, t.id DESC LIMIT :limit",
                values,
            ).fetchall()
        return total, [
            {
                "title": row["title"] or row["words"],
                "url": f"{BASE_URL}/t/{row['slug']}.{row['id']}/" if row["slug"] else f"{BASE_URL}/t/{row['id']}/",
                "last_post_at": row["last_post_at"] or None,
                "box_id": row["box_id"],
                "box": row["box"],
            }
            for row in rows
        ]

    def boxes_of(self, thread_ids: Iterable[str]) -> dict[str, tuple[str, str]]:
        """The id and name of the box of each thread in the index, "" while VOZ has not shown it."""
        with connect(self.db_path) as conn:
            rows = [conn.execute("SELECT id, box_id, box FROM threads WHERE id = ?", (int(number),)).fetchone() for number in thread_ids]
        return {str(row["id"]): (row["box_id"], row["box"]) for row in rows if row}

    def learn_box(self, thread: IndexedThread, html: str) -> None:
        """Fill in the box of a found thread from its page."""
        soup = BeautifulSoup(html, "html.parser")
        links = [link for link in soup.select(".p-breadcrumbs a[href]") if BOX_LINK_RE.match(attribute(link, "href"))]
        if not links:
            return
        found = BOX_LINK_RE.match(attribute(links[-1], "href"))
        thread["box_id"], thread["box"] = found.group(1) if found else "", node_text(links[-1])
        with connect(self.db_path) as conn:
            conn.execute("UPDATE threads SET box_id = ?, box = ? WHERE id = ?", (thread["box_id"], thread["box"], int(thread_id(thread["url"]))))

    # -- updating -------------------------------------------------------------------------------

    def update_in_background(self, fetch: Callable[[str], str], wait_seconds: float = 0) -> bool:
        """Start an update if one is due, give it wait_seconds to finish, and say whether one is still running."""
        with self._running_lock:
            thread = self._running.get(self.db_path)
            if not (thread and thread.is_alive()):
                if time.time() < self._meta("next_check"):
                    return False
                # A daemon, so that it never keeps the server alive. A file cut off by the exit is read again next time.
                thread = threading.Thread(target=self._update_quietly, args=(fetch,), name="voz-title-index", daemon=True)
                self._running[self.db_path] = thread
                thread.start()
        thread.join(wait_seconds)
        return thread.is_alive()

    def _update_quietly(self, fetch: Callable[[str], str]) -> None:
        try:
            self.update(fetch)
        except (VozCrawlerError, requests.RequestException, sqlite3.Error):
            return  # The next search tries again, and until then the AI client is sent to its other ways of searching.

    def update(self, fetch: Callable[[str], str], report: Callable[[str], None] = lambda _message: None) -> bool:
        """Bring the index up to date. Returns False if another process is already doing so."""
        if not self._take_lease():
            return False
        self._set_meta("next_check", int(time.time()) + RETRY_SECONDS)
        try:
            newest = parse_feed(fetch(NEW_THREADS_URL))
            self._save(newest)
            if self.updated_at is None or time.time() >= self._meta("next_sitemap"):
                self._read_sitemap(fetch, report)
            if min(row.id for row in newest) > self._meta("covered_to"):  # More new threads than the feed holds.
                self._read_new_threads(fetch, report)
            self._raise_meta("covered_to", max(row.id for row in newest))
            now = int(time.time())
            self._set_meta("updated_at", now)
            self._set_meta("next_check", now + NEW_THREADS_SECONDS)
        finally:
            self._set_meta("lease", 0)
        return True

    def _read_sitemap(self, fetch: Callable[[str], str], report: Callable[[str], None]) -> None:
        files: list[tuple[str, str]] = SITEMAP_RE.findall(fetch(SITEMAP_URL))
        if not files:
            raise VozCrawlerError("VOZ sent no list of sitemap files.")
        with connect(self.db_path) as conn:
            known = {row["url"]: row["version"] for row in conn.execute("SELECT url, version FROM sitemaps")}
        for number, (url, version) in enumerate(files, 1):
            if version and known.get(url) == version:
                continue
            if not url.startswith(f"{BASE_URL}/"):
                raise VozCrawlerError(f"The VOZ sitemap points to another site: {url}")
            report(f"Reading sitemap file {number} of {len(files)}")
            xml = fetch(url)
            rows = parse_sitemap(xml)
            self._set_meta("lease", int(time.time()) + LEASE_SECONDS)
            # "f12.12" is a box without a public name: it shows no threads.
            boxes = [(box_id, address) for address, slug, box_id in BOX_ENTRY_RE.findall(xml) if slug != f"f{box_id}"]
            self._save(rows, whole_range=True, boxes=boxes, sitemap=(url, version))
            self._raise_meta("covered_to", max((row.id for row in rows), default=0))
        if not self._meta("covered_to"):
            raise VozCrawlerError("The VOZ sitemap names no threads.")
        now = int(time.time())
        self._set_meta("updated_at", now)  # Searches use the index from here on.
        self._set_meta("next_sitemap", now + SITEMAP_SECONDS)

    def _read_new_threads(self, fetch: Callable[[str], str], report: Callable[[str], None]) -> None:
        """Read the newest threads of every box, back to the ones already covered."""
        covered_to = self._meta("covered_to")
        with connect(self.db_path) as conn:
            boxes = [(row["id"], row["url"]) for row in conn.execute("SELECT id, url FROM boxes ORDER BY CAST(id AS INTEGER)")]
        for number, (box_id, url) in enumerate(boxes, 1):
            report(f"Reading new threads of box {number} of {len(boxes)}")
            for page in range(1, MAX_NEW_PAGES + 1):
                html = fetch(f"{url}{f'page-{page}' if page > 1 else ''}?order=post_date&direction=desc")
                name = node_text(BeautifulSoup(html, "html.parser").select_one("h1.p-title-value"))
                rows = [
                    IndexRow(int(thread_id(row["url"])), _slug(row["url"]), _seconds(row["last_post_at"]), row["title"], box_id, name)
                    for row in parse_listing(html)
                ]
                self._save(rows)
                self._set_meta("lease", int(time.time()) + LEASE_SECONDS)
                if not rows or rows[-1].id <= covered_to:  # The last row: pinned old threads come first.
                    break

    def _save(self, rows: list[IndexRow], whole_range: bool = False, boxes: Iterable[tuple[str, str]] = (), sitemap: tuple[str, str] | None = None) -> None:
        """Save threads in one transaction. whole_range: threads missing between the first and the last one are gone from VOZ."""
        with connect(self.db_path) as conn:
            if whole_range and rows:
                ids = {row.id for row in rows}
                stored = conn.execute("SELECT id FROM threads WHERE id BETWEEN ? AND ?", (min(ids), max(ids)))
                conn.executemany("DELETE FROM threads WHERE id = ?", [(row["id"],) for row in stored.fetchall() if row["id"] not in ids])
            conn.executemany(
                """
                INSERT INTO threads(id, slug, words, last_post_at, title, box_id, box) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title=CASE WHEN excluded.title <> '' OR excluded.slug <> threads.slug THEN excluded.title ELSE threads.title END,
                    slug=excluded.slug,
                    words=excluded.words,
                    last_post_at=MAX(threads.last_post_at, excluded.last_post_at),
                    box_id=CASE WHEN excluded.box_id <> '' THEN excluded.box_id ELSE threads.box_id END,
                    box=CASE WHEN excluded.box_id <> '' THEN excluded.box ELSE threads.box END
                WHERE excluded.slug <> threads.slug OR excluded.last_post_at > threads.last_post_at
                    OR (excluded.title <> '' AND excluded.title <> threads.title) OR (excluded.box_id <> '' AND excluded.box_id <> threads.box_id)
                """,
                [(row.id, row.slug, " ".join(slug_words(row.slug)), row.last_post_at or 0, row.title, row.box_id, row.box) for row in rows],
            )
            conn.executemany("INSERT INTO boxes(id, url) VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET url=excluded.url", list(boxes))
            if sitemap:
                conn.execute("INSERT INTO sitemaps(url, version) VALUES (?, ?) ON CONFLICT(url) DO UPDATE SET version=excluded.version", sitemap)

    # -- state shared between processes ---------------------------------------------------------

    def _take_lease(self) -> bool:
        """The local server and the remote connector share this file. Only one of them may update it at a time."""
        now = int(time.time())
        with connect(self.db_path) as conn:
            taken = conn.execute(
                "INSERT INTO meta(key, value) VALUES ('lease', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE meta.value < ?",
                (now + LEASE_SECONDS, now),
            )
            return taken.rowcount == 1

    def _meta(self, key: MetaKey) -> int:
        with connect(self.db_path) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return int(row["value"]) if row else 0

    def _set_meta(self, key: MetaKey, value: int) -> None:
        with connect(self.db_path) as conn:
            conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def _raise_meta(self, key: MetaKey, value: int) -> None:
        self._set_meta(key, max(self._meta(key), value))
