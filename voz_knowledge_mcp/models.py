from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

# The allowed values live here once: type checks, MCP tool schemas and CLI choices all read them.
ArchiveSource = Literal["public", "live", "browser"]  # "browser" is no longer written, but older archives hold it.
SearchSort = Literal["relevance", "date"]
AssetType = Literal["link", "image"]

JsonDict = dict[str, Any]  # A finished tool result, ready for json.dumps.


@dataclass
class ParsedPost:
    post_id: str
    username: str
    timestamp: str
    body_text: str
    quotes: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    embeds: list[str] = field(default_factory=list)  # Quoted articles, link previews, code: not replies.


@dataclass
class ThreadPage:
    url: str
    title: str
    page_count: int
    posts: list[ParsedPost] = field(default_factory=list)
    number: int = 1
    canonical_url: str = ""  # The thread VOZ really served, which can differ from the one asked for.


# -- archive rows -----------------------------------------------------------------------------------


class ThreadRow(TypedDict):
    url: str
    title: str
    page_count: int
    last_crawled_at: str
    source_mode: ArchiveSource


class PostRow(TypedDict):
    post_id: str
    username: str
    timestamp: str
    body_text: str
    quotes_json: str
    links_json: str
    images_json: str


class FoundPost(TypedDict):
    thread_url: str
    title: str
    post_id: str
    username: str
    timestamp: str
    body_text: str


class AssetRow(TypedDict):
    thread_url: str
    post_id: str
    asset_type: AssetType
    url: str
    status: str


# -- processed posts --------------------------------------------------------------------------------


class Asset(TypedDict):
    asset_type: AssetType
    url: str


class CleanedLinks(TypedDict):
    useful: list[Asset]
    removed: list[Asset]


class PacketOnly(TypedDict, total=False):
    thread_index: int
    noise_reason: str


class NormalizedPost(PacketOnly):
    post_id: str
    username: str
    timestamp: str
    body_text: str
    quotes: list[str]
    links: list[str]
    images: list[str]
    removed_links: list[Asset]
    topics: list[str]
    signal_score: int


class CompactPost(TypedDict):
    post_id: str
    username: str
    timestamp: str
    body_text: str
    topics: list[str]
    signal_score: int
    links: list[str]
    images: list[str]


# -- crawl results ----------------------------------------------------------------------------------


class CrawlNotes(TypedDict, total=False):
    json_path: str


class CrawlResult(CrawlNotes):
    ok: Literal[True]
    thread_url: str
    title: str
    pages_read: int
    posts_saved: int
    posts: list[PostRow]
    assets: list[AssetRow]


class CrawlFailure(TypedDict):
    url: str
    ok: Literal[False]
    error: str


# -- live pages -------------------------------------------------------------------------------------


class ListingRow(TypedDict):
    title: str
    url: str
    box: str
    replies: int
    views: int
    started_at: str
    last_post_at: str


class IndexedThread(TypedDict):
    title: str
    url: str
    last_post_at: int | None  # Seconds since 1970. None if VOZ did not say, or in a way that could not be read.
    box_id: str  # "" until VOZ has shown which box the thread is in.
    box: str


class TitleMatchExtras(TypedDict, total=False):
    last_post_at: str  # A date in Vietnam. Left out when it is unknown.
    box: str


class TitleMatch(TitleMatchExtras):
    title: str
    url: str


class UncheckedMatches(TypedDict, total=False):
    box_not_checked: int  # Matching threads that may or may not be in the box asked for.


class TitleMatches(UncheckedMatches):
    """What the title index answers. Without an index there is none of this: that is not the same as no match."""

    titles_matching: int
    threads: list[TitleMatch]


class Box(TypedDict):
    box: str
    box_id: str
    box_url: str


class ChosenBox(Box, total=False):
    other_matching_boxes: list[Box]


class ArchivedMatchExtras(TypedDict, total=False):
    posted_at: str  # Left out when it is unknown.
    box: str


class ArchivedMatch(ArchivedMatchExtras):
    """A thread read before, with the post in it that fits a search best."""

    title: str
    url: str  # Of the post.
    text: str
    posts_matching: int


class SearchExtras(TypedDict, total=False):
    box: str
    box_id: str
    box_url: str
    other_matching_boxes: list[Box]
    titles_matching: int
    threads: list[TitleMatch]
    box_not_checked: int
    archived_threads_matching: int  # All of them, also those left out of archived_posts.
    archived_posts: list[ArchivedMatch]
    note: str


class SearchResult(SearchExtras):
    query: str
    needs_search: bool
    search_url: str
    web_query: str
    next_step: str


class PostExtras(TypedDict, total=False):
    replying_to: str
    links: list[str]
    links_omitted: int


class PostView(PostExtras):
    author: str
    posted_at: str
    link: str
    text: str


class UnreadLinks(TypedDict, total=False):
    links_not_read: list[str]


class SampledThread(UnreadLinks):
    title: str
    url: str
    pages_total: int
    pages_read: list[int]
    posts_read: int
    posts_omitted: int
    filler_posts_skipped: int
    posts: list[PostView]
