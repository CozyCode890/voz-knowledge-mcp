import argparse
import json
import sys
from pathlib import Path
from typing import get_args

from .crawler import VozCrawler
from .live import LiveVoz
from .models import SearchSort
from .storage import ArchiveStore


def positive_int(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number, 1 or more, not {value!r}")
    return int(value)


def build_crawler(args: argparse.Namespace) -> VozCrawler:
    archive_dir = Path(args.archive_dir)
    reports_dir = Path(args.reports_dir)
    db_path = Path(args.db_path) if args.db_path else archive_dir / "voz_archive.sqlite"
    return VozCrawler(ArchiveStore(db_path), archive_dir, reports_dir=reports_dir)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to a legacy code page.
    parser = argparse.ArgumentParser(description="VOZ knowledge collector")
    parser.add_argument("--archive-dir", default="archive")
    parser.add_argument("--reports-dir", default="reports/voz")
    parser.add_argument("--db-path")
    sub = parser.add_subparsers(dest="command", required=True)

    read = sub.add_parser("read-thread")
    read.add_argument("url")
    read.add_argument("--max-pages", type=positive_int)

    summary = sub.add_parser("summarize-thread")
    summary.add_argument("url")

    search = sub.add_parser("search-archive")
    search.add_argument("query")
    search.add_argument("--limit", type=positive_int, default=50)

    grouped = sub.add_parser("search-archive-grouped")
    grouped.add_argument("query")
    grouped.add_argument("--limit-per-group", type=positive_int, default=5)
    grouped.add_argument("--max-matches", type=positive_int, default=500)

    links = sub.add_parser("extract-links")
    links.add_argument("url")

    packet = sub.add_parser("build-thread-packet")
    packet.add_argument("url")
    packet.add_argument("--max-posts", type=positive_int)

    digest = sub.add_parser("topic-digest")
    digest.add_argument("url")
    digest.add_argument("topic")
    digest.add_argument("--max-posts", type=positive_int, default=200)

    ask = sub.add_parser("ask", help="read the useful parts of the VOZ threads you link to")
    ask.add_argument("urls", nargs="+", metavar="url")
    ask.add_argument("--max-threads", type=positive_int, default=3)

    live = sub.add_parser("search", help="find threads by title, and print the link to search inside posts")
    live.add_argument("query")
    live.add_argument("--box")
    live.add_argument("--sort", default="relevance", choices=get_args(SearchSort))
    live.add_argument("--newer-than-days", type=positive_int)
    live.add_argument("--title-only", action="store_true")
    live.add_argument("--variant", action="append", help="other keywords for the same thing; can be repeated")

    sub.add_parser("update-index", help="download the list of thread titles that search uses (about 3 minutes the first time)")

    hot = sub.add_parser("hot", help="list the most active threads right now")
    hot.add_argument("--box")
    hot.add_argument("--topic")
    hot.add_argument("--limit", type=positive_int, default=10)

    pages = sub.add_parser("read-pages", help="read a thread completely, one chunk at a time")
    pages.add_argument("url")
    pages.add_argument("--start-page", type=positive_int, default=1)

    args = parser.parse_args()
    crawler = build_crawler(args)
    result: object
    if args.command == "ask":
        result = LiveVoz(crawler).ask(urls=args.urls, max_threads=args.max_threads)
    elif args.command == "search":
        result = LiveVoz(crawler).search(
            args.query,
            box=args.box,
            sort=args.sort,
            newer_than_days=args.newer_than_days,
            title_only=args.title_only,
            variants=args.variant,
        )
    elif args.command == "update-index":
        voz = LiveVoz(crawler)
        updated = voz.index.update(voz._get, report=lambda message: print(message, file=sys.stderr))
        result = {"ok": updated} if updated else {"ok": False, "error": "Another VOZ server is updating the index now."}
    elif args.command == "hot":
        result = LiveVoz(crawler).hot(box=args.box, topic=args.topic, limit=args.limit)
    elif args.command == "read-pages":
        result = LiveVoz(crawler).read_pages(args.url, start_page=args.start_page)
    elif args.command == "read-thread":
        result = crawler.read_thread(args.url, max_pages=args.max_pages)
    elif args.command == "summarize-thread":
        result = crawler.summarize_thread(args.url)
    elif args.command == "search-archive":
        result = crawler.store.search_archive(args.query, limit=args.limit)
    elif args.command == "search-archive-grouped":
        result = crawler.store.search_archive_grouped(args.query, limit_per_group=args.limit_per_group, max_matches=args.max_matches)
    elif args.command == "extract-links":
        result = crawler.extract_links(args.url)
    elif args.command == "build-thread-packet":
        result = crawler.build_thread_packet(args.url, max_posts=args.max_posts)
    elif args.command == "topic-digest":
        result = crawler.topic_digest(args.url, topic=args.topic, max_posts=args.max_posts)
    else:
        raise SystemExit(f"Unknown command: {args.command}")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
