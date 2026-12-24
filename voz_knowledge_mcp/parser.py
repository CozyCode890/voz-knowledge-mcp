import re
import unicodedata
from collections.abc import Iterable
from datetime import datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from .models import ListingRow, ParsedPost, ThreadPage

TELEGRAM_RE = re.compile(r"\bt\(\.\)me/([A-Za-z0-9_]+)\b")
BASE_URL = "https://voz.vn"
THREAD_RE = re.compile(r"^(?:https?://(?:www\.)?voz\.vn)?/t/((?:[^/?#]+\.)?\d+)(?=[/?#]|$)")
# Links that lead to a post without naming its thread.
SHORT_POST_RE = re.compile(r"^(?:https?://(?:www\.)?voz\.vn)?/(?:p/|posts/|goto/post\?id=)(\d+)(?=[/?#&]|$)")


def thread_url(url: str) -> str:
    """Normalise any VOZ thread or post link to the thread's own URL, rejecting everything else."""
    match = THREAD_RE.match((url or "").strip())
    if not match:
        raise ValueError(f"Not a VOZ thread URL: {url}")
    return f"{BASE_URL}/t/{match.group(1)}/"


def thread_id(url: str) -> str:
    """The number that identifies a thread. Its words can change, and VOZ ignores them."""
    return re.split(r"[./]", thread_url(url).rstrip("/"))[-1]


def linked_place(url: str) -> tuple[int, str]:
    """The page number and post id a VOZ link points to; 0 and '' where it names none."""
    match = THREAD_RE.match(url.strip())
    rest = url.strip()[match.end() :] if match else ""
    page, post = re.search(r"/page-(\d+)", rest), re.search(r"[/#]post-(\d+)", rest)
    return int(page.group(1)) if page else 0, post.group(1) if post else ""


def attribute(node: Tag | None, name: str) -> str:
    """Read a single-valued HTML attribute, or '' when the node or the attribute is missing."""
    value = node.get(name) if node else None
    return value if isinstance(value, str) else ""


class VozParser:
    def parse_thread_page(self, html: str, url: str) -> ThreadPage:
        soup = BeautifulSoup(html, "html.parser")
        title = self._extract_title(soup)
        page_count = self._extract_page_count(soup)
        posts = [self._parse_post(article, url) for article in soup.select("article.message")]
        posts = [post for post in posts if post.body_text or post.links or post.images or post.embeds]
        current = soup.select_one(".pageNav-page--current")
        number = re.search(r"\d+", current.get_text()) if current else None
        canonical = attribute(soup.select_one('link[rel="canonical"]'), "href")
        return ThreadPage(
            url=url,
            title=title,
            page_count=page_count,
            posts=posts,
            number=int(number.group()) if number else 1,
            canonical_url=thread_url(canonical) if THREAD_RE.match(canonical) else "",
        )

    def _extract_title(self, soup: BeautifulSoup) -> str:
        node = soup.select_one("h1.p-title-value") or soup.select_one("h1")
        if node:
            return self._clean_text(node.get_text(" ", strip=True))
        if soup.title and soup.title.string:
            return self._clean_text(soup.title.string.split("|")[0])
        return ""

    def _extract_page_count(self, soup: BeautifulSoup) -> int:
        numbers: list[int] = [1]
        for node in soup.select(".pageNav a, .pageNavSimple a"):
            text = node.get_text(" ", strip=True)
            href = attribute(node, "href")
            if text.isdigit():
                numbers.append(int(text))
            match = re.search(r"page-(\d+)", href)
            if match:
                numbers.append(int(match.group(1)))
        return max(numbers)

    def _parse_post(self, article: Tag, base_url: str) -> ParsedPost:
        body = article.select_one(".bbWrapper") or article.select_one(".message-body") or article
        body_clone = BeautifulSoup(str(body), "html.parser")

        quotes: list[str] = []
        embeds: list[str] = []
        for quote in body_clone.select(".bbCodeBlock, blockquote"):
            if quote.decomposed:  # Already handled as part of an enclosing block.
                continue
            quote_text = self._clean_text(quote.get_text(" ", strip=True))
            if quote_text:
                quotes.append(quote_text)
                if not self._is_reply(quote):
                    embeds.append(self._clean_text(f"{quote_text} {attribute(quote, 'data-url')}"))
            quote.decompose()

        body_text = self._clean_text(body_clone.get_text(" ", strip=True))
        # A link inside a quoted reply belongs to the person quoted.
        own = BeautifulSoup(str(body), "html.parser")
        for quote in own.select("[data-quote], [data-source]"):
            if not quote.decomposed and self._is_reply(quote):
                quote.decompose()
        links = self._extract_links(own, base_url, body_text)
        images = self._extract_images(own, base_url)
        links.extend(image for image in images if image not in links)

        return ParsedPost(
            post_id=self._extract_post_id(article),
            username=self._extract_username(article),
            timestamp=self._extract_timestamp(article),
            body_text=body_text,
            quotes=quotes,
            links=self._dedupe(links),
            images=self._dedupe(images),
            embeds=embeds,
        )

    def _is_reply(self, quote: Tag) -> bool:
        """Whether the quote names its source: another post, not an article or a link preview pasted into this one."""
        return bool(quote.get("data-quote") or quote.get("data-source"))

    def _extract_post_id(self, article: Tag) -> str:
        for value in (attribute(article, "data-content"), attribute(article, "id")):
            if not value:
                continue
            match = re.search(r"post[-_]?(\d+)|js-post-(\d+)|p(\d+)", value)
            if match:
                return next(group for group in match.groups() if group)
        return ""

    def _extract_username(self, article: Tag) -> str:
        node = article.select_one(".message-name .username") or article.select_one(".message-name")
        return self._clean_text(node.get_text(" ", strip=True)) if node else ""

    def _extract_timestamp(self, article: Tag) -> str:
        node = article.select_one("time")
        if not node:
            return ""
        return attribute(node, "datetime") or attribute(node, "title") or self._clean_text(node.get_text(" ", strip=True))

    def _extract_links(self, body: Tag, base_url: str, body_text: str) -> list[str]:
        links = []
        for anchor in body.select("a[href]"):
            href = attribute(anchor, "href")
            if href:
                links.append(urljoin(base_url, href))
        for username in TELEGRAM_RE.findall(body_text):
            links.append(f"https://t.me/{username}")
        return self._dedupe(links)

    def _extract_images(self, body: Tag, base_url: str) -> list[str]:
        images = []
        for image in body.select("img"):
            src = attribute(image, "src") or attribute(image, "data-src") or attribute(image, "data-url")
            if src:
                images.append(urljoin(base_url, src))
        return self._dedupe(images)

    def _clean_text(self, text: str) -> str:
        return re.sub(r"\s+", " ", text or "").strip()

    def _dedupe(self, values: Iterable[str]) -> list[str]:
        seen = set()
        result = []
        for value in values:
            if value and value not in seen:
                seen.add(value)
                result.append(value)
        return result


def plain(value: str) -> str:
    """Lowercase and strip Vietnamese accents, so 'dien thoai' matches 'Điện thoại'."""
    decomposed = unicodedata.normalize("NFD", (value or "").lower().replace("đ", "d"))
    return re.sub(r"\s+", " ", re.sub(r"[\u0300-\u036f]+", "", decomposed)).strip()


def split_words(text: str) -> list[str]:
    """The words of a text, without case or accents."""
    return re.findall(r"[^\W_]+", plain(text))


def query_words(queries: list[str]) -> list[list[str]]:
    """The words of each query, leaving out queries without any. If that leaves none, nothing can be searched: that is not the same as no match."""
    groups = [words for query in queries if (words := split_words(query))]
    if not groups:
        raise ValueError("The query holds no words to search for.")
    return groups


def parse_time(value: str) -> int | None:
    """Read a time as VOZ writes it into seconds since 1970, or None if it is missing or cannot be read."""
    try:
        return int(datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").timestamp())  # noqa: TID251 - the one place that does it.
    except ValueError:
        return None


def parse_count(value: str) -> int:
    """Read VOZ counters: '31', '1.709' (thousands), '2K', '1,2M'."""
    match = re.match(r"([\d.,]+)\s*([KMB]?)", (value or "").strip().upper())
    if not match:
        return 0
    number, suffix = match.groups()
    if suffix:
        return int(float(number.replace(",", ".")) * {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[suffix])
    return int(re.sub(r"\D", "", number) or 0)


def node_text(node: Tag | None) -> str:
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
        counts = [parse_count(node_text(node)) for node in item.select(".structItem-cell--meta dd")]
        rows.append(
            {
                "title": node_text(link),
                "url": url,
                "box": node_text(box),
                "replies": counts[0] if counts else 0,
                "views": counts[1] if len(counts) > 1 else 0,
                "started_at": _time(item.select_one(".structItem-startDate time")),
                "last_post_at": _time(item.select_one("time.structItem-latestDate")),
            }
        )
    return rows
