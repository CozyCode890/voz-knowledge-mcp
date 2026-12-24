import json
import sqlite3
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

from .knowledge import classify_topics, compact_post
from .models import ArchiveSource, AssetRow, FoundPost, JsonDict, ParsedPost, PostRow, SearchSort, ThreadPage, ThreadRow
from .parser import parse_time, query_words, split_words


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open an SQLite file for one transaction, then close it."""
    # sqlite3's own context manager commits but never closes, which locks the file on Windows.
    conn = sqlite3.connect(db_path, timeout=30)  # noqa: TID251 - closed below.
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


class ArchiveStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def save_thread_page(self, page: ThreadPage, source_mode: ArchiveSource) -> dict[str, int]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO threads(url, title, page_count, last_crawled_at, source_mode)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    title=excluded.title,
                    page_count=MAX(threads.page_count, excluded.page_count),
                    last_crawled_at=excluded.last_crawled_at,
                    source_mode=excluded.source_mode
                """,
                (page.url, page.title, page.page_count, now, source_mode),
            )
            for post in page.posts:
                self._save_post(conn, page.url, post, now)
                self._save_assets(conn, page.url, post, now)
        return {"posts_saved": len(page.posts)}

    def save_summary(self, thread_url: str, summary_markdown: str, scope: str = "thread") -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO summaries(thread_url, scope, summary_markdown, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (thread_url, scope, summary_markdown, now),
            )

    def get_thread(self, thread_url: str) -> ThreadRow | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT url, title, page_count, last_crawled_at, source_mode FROM threads WHERE url = ?",
                (thread_url,),
            ).fetchone()
        return cast(ThreadRow, dict(row)) if row else None

    def search_archive(self, query: str, limit: int = 50) -> list[FoundPost]:
        # A renamed thread is archived once under each address. Post ids are unique across VOZ.
        found = {post["post_id"] or f"{post['thread_url']} {place}": post for place, post in reversed(list(enumerate(self.find_posts([query]))))}
        return list(reversed(found.values()))[:limit]

    def find_posts(self, queries: list[str], sort: SearchSort = "relevance", newer_than: int = 0, in_text: bool = False) -> list[FoundPost]:
        """Find the posts that hold every word of at least one query, counting the title of their thread and their author.

        Posts with more of the words in their own text come first, then newer ones.
        newer_than: in seconds since 1970. It leaves out posts whose time is unknown.
        in_text: leave out posts that hold none of the words in their own text.
        """
        groups = [set(words) for words in query_words(queries)]
        around: dict[tuple[str, str], set[str]] = {}  # A thread has far more posts than titles and authors.
        found: list[tuple[float, int, FoundPost]] = []
        with self._connect() as conn:
            # Every post is read: about 3 seconds for 100,000 of them, and there is no second copy of the text to keep in step.
            for row in conn.execute(
                """
                SELECT p.thread_url, t.title, p.post_id, p.username, p.timestamp, p.body_text
                FROM posts p
                JOIN threads t ON t.url = p.thread_url
                """
            ):
                place = (row["title"], row["username"])
                if place not in around:
                    around[place] = set(split_words(" ".join(place)))
                text = set(split_words(row["body_text"]))
                share = max((len(words & text) / len(words) for words in groups if words <= text | around[place]), default=None)
                if share or (share is not None and not in_text):
                    written = parse_time(row["timestamp"]) or 0  # The times are text in the archive, and as text they do not always sort right.
                    if written >= newer_than:
                        found.append((share, written, cast(FoundPost, dict(row))))
        found.sort(key=lambda hit: (hit[0] if sort == "relevance" else 0, hit[1], int(hit[2]["post_id"] or 0)), reverse=True)
        return [post for _share, _written, post in found]

    def search_archive_grouped(self, query: str, limit_per_group: int = 5, max_matches: int = 500) -> JsonDict:
        matches = self.search_archive(query, limit=max_matches)
        grouped: dict[str, list[JsonDict]] = {}
        for match in matches:
            topics = classify_topics(match)
            for topic in topics:
                grouped.setdefault(topic, []).append({**match, "topics": topics, "signal_score": 1})
        groups = {}
        for topic, rows in grouped.items():
            groups[topic] = {
                "count": len(rows),
                "posts": [compact_post(row) for row in rows[:limit_per_group]],
            }
        return {
            "query": query,
            "total_matches": len(matches),
            "limit_per_group": limit_per_group,
            "groups": dict(sorted(groups.items())),
        }

    def list_assets(self, thread_url: str | None = None) -> list[AssetRow]:
        sql = "SELECT thread_url, post_id, asset_type, url, status FROM assets"
        params: tuple[str, ...] = ()
        if thread_url:
            sql += " WHERE thread_url = ?"
            params = (thread_url,)
        sql += " ORDER BY thread_url, post_id, asset_type, url"
        with self._connect() as conn:
            return [cast(AssetRow, dict(row)) for row in conn.execute(sql, params).fetchall()]

    def get_thread_posts(self, thread_url: str) -> list[PostRow]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT post_id, username, timestamp, body_text, quotes_json, links_json, images_json
                FROM posts
                WHERE thread_url = ?
                ORDER BY CAST(post_id AS INTEGER)
                """,
                (thread_url,),
            ).fetchall()
        return [cast(PostRow, dict(row)) for row in rows]

    def count_posts(self, thread_url: str) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS count FROM posts WHERE thread_url = ?", (thread_url,)).fetchone()
        return int(row["count"])

    def _save_post(self, conn: sqlite3.Connection, thread_url: str, post: ParsedPost, crawled_at: str) -> None:
        conn.execute(
            """
            INSERT INTO posts(
                thread_url, post_id, username, timestamp, body_text,
                quotes_json, links_json, images_json, crawled_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_url, post_id) DO UPDATE SET
                username=excluded.username,
                timestamp=excluded.timestamp,
                body_text=excluded.body_text,
                quotes_json=excluded.quotes_json,
                links_json=excluded.links_json,
                images_json=excluded.images_json,
                crawled_at=excluded.crawled_at
            """,
            (
                thread_url,
                post.post_id,
                post.username,
                post.timestamp,
                post.body_text,
                json.dumps(post.quotes, ensure_ascii=False),
                json.dumps(post.links, ensure_ascii=False),
                json.dumps(post.images, ensure_ascii=False),
                crawled_at,
            ),
        )

    def _save_assets(self, conn: sqlite3.Connection, thread_url: str, post: ParsedPost, crawled_at: str) -> None:
        for url in post.links:
            conn.execute(
                """
                INSERT OR REPLACE INTO assets(thread_url, post_id, asset_type, url, status, crawled_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (thread_url, post.post_id, "link", url, "found", crawled_at),
            )
        for url in post.images:
            conn.execute(
                """
                INSERT OR REPLACE INTO assets(thread_url, post_id, asset_type, url, status, crawled_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (thread_url, post.post_id, "image", url, "found", crawled_at),
            )

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return connect(self.db_path)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    url TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    page_count INTEGER NOT NULL DEFAULT 1,
                    last_crawled_at TEXT NOT NULL,
                    source_mode TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS posts (
                    thread_url TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    username TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    body_text TEXT NOT NULL,
                    quotes_json TEXT NOT NULL,
                    links_json TEXT NOT NULL,
                    images_json TEXT NOT NULL,
                    crawled_at TEXT NOT NULL,
                    PRIMARY KEY(thread_url, post_id),
                    FOREIGN KEY(thread_url) REFERENCES threads(url)
                );

                CREATE TABLE IF NOT EXISTS assets (
                    thread_url TEXT NOT NULL,
                    post_id TEXT NOT NULL,
                    asset_type TEXT NOT NULL,
                    url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    crawled_at TEXT NOT NULL,
                    PRIMARY KEY(thread_url, post_id, asset_type, url),
                    FOREIGN KEY(thread_url, post_id) REFERENCES posts(thread_url, post_id)
                );

                CREATE TABLE IF NOT EXISTS summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_url TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    summary_markdown TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(thread_url) REFERENCES threads(url)
                );
                """
            )
