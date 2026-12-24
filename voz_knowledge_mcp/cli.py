import argparse
import json
import sys
from pathlib import Path
from typing import get_args

from .crawler import VozCrawler
from .live import LiveVoz
from .models import CrawlMode, SearchSort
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
    read.add_argument("--mode", default="auto", choices=get_args(CrawlMode))
    read.add_argument("--max-pages", type=positive_int)

    summary = sub.add_parser("summarize-thread")
    summary.add_argument("url")
    summary.add_argument("--mode", default="auto", choices=get_args(CrawlMode))

    search = sub.add_parser("search-archive")
    search.add_argument("query")
    search.add_argument("--limit", type=positive_int, default=50)

    grouped = sub.add_parser("search-archive-grouped")
    grouped.add_argument("query")
    grouped.add_argument("--limit-per-group", type=positive_int, default=5)
    grouped.add_argument("--max-matches", type=positive_int, default=500)

    links = sub.add_parser("extract-links")
    links.add_argument("url")
    links.add_argument("--mode", default="auto", choices=get_args(CrawlMode))

    packet = sub.add_parser("build-thread-packet")
    packet.add_argument("url")
    packet.add_argument("--mode", default="auto", choices=get_args(CrawlMode))
    packet.add_argument("--max-posts", type=positive_int)

    digest = sub.add_parser("topic-digest")
    digest.add_argument("url")
    digest.add_argument("topic")
    digest.add_argument("--mode", default="auto", choices=get_args(CrawlMode))
    digest.add_argument("--max-posts", type=positive_int, default=200)

    ask = sub.add_parser("ask", help="search VOZ live and read the best threads")
    ask.add_argument("query")
    ask.add_argument("--box")
    ask.add_argument("--max-threads", type=positive_int, default=3)

    live = sub.add_parser("search", help="search VOZ live and list threads")
    live.add_argument("query")
    live.add_argument("--box")
    live.add_argument("--sort", default="relevance", choices=get_args(SearchSort))
    live.add_argument("--newer-than-days", type=positive_int)
    live.add_argument("--title-only", action="store_true")
    live.add_argument("--limit", type=positive_int, default=10)

    hot = sub.add_parser("hot", help="list the most active threads right now")
    hot.add_argument("--box")
    hot.add_argument("--topic")
    hot.add_argument("--limit", type=positive_int, default=10)

    pages = sub.add_parser("read-pages", help="read a thread completely, one chunk at a time")
    pages.add_argument("url")
    pages.add_argument("--start-page", type=positive_int, default=1)

    sub.add_parser("install", help="download CloakBrowser now, so that the first search does not wait for it")
    sub.add_parser("login", help="open VOZ's login page in the dedicated browser and wait for you to log in")
    sub.add_parser("doctor", help="show whether CloakBrowser is downloaded and running")

    args = parser.parse_args()
    crawler = build_crawler(args)
    result: object
    if args.command == "ask":
        result = LiveVoz(crawler).ask(args.query, box=args.box, max_threads=args.max_threads)
    elif args.command == "search":
        result = LiveVoz(crawler).search(
            args.query,
            box=args.box,
            sort=args.sort,
            newer_than_days=args.newer_than_days,
            title_only=args.title_only,
            limit=args.limit,
        )
    elif args.command == "hot":
        result = LiveVoz(crawler).hot(box=args.box, topic=args.topic, limit=args.limit)
    elif args.command == "read-pages":
        result = LiveVoz(crawler).read_pages(args.url, start_page=args.start_page)
    elif args.command == "read-thread":
        result = crawler.read_thread(args.url, mode=args.mode, max_pages=args.max_pages)
    elif args.command == "summarize-thread":
        result = crawler.summarize_thread(args.url, mode=args.mode)
    elif args.command == "search-archive":
        result = crawler.store.search_archive(args.query, limit=args.limit)
    elif args.command == "search-archive-grouped":
        result = crawler.store.search_archive_grouped(args.query, limit_per_group=args.limit_per_group, max_matches=args.max_matches)
    elif args.command == "extract-links":
        result = crawler.extract_links(args.url, mode=args.mode)
    elif args.command == "build-thread-packet":
        result = crawler.build_thread_packet(args.url, mode=args.mode, max_posts=args.max_posts)
    elif args.command == "topic-digest":
        result = crawler.topic_digest(args.url, topic=args.topic, mode=args.mode, max_posts=args.max_posts)
    elif args.command == "install":
        result = crawler.cdp_manager.install()
    elif args.command == "login":
        result = LiveVoz(crawler).login()
    elif args.command == "doctor":
        result = crawler.cdp_manager.status()
    else:
        raise SystemExit(f"Unknown command: {args.command}")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
