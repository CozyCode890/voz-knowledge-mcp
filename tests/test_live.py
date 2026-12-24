import json
import unicodedata
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import requests

from tests.support import SHORT_LINKS, LiveTestCase, parse_post, sample_page, sample_post
from voz_knowledge_mcp.crawler import VozCrawlerError
from voz_knowledge_mcp.live import (
    EXCERPT_CHARS,
    MAX_ARCHIVED,
    RESULT_CHARS,
    VIETNAM_TIME,
    excerpt,
    heat,
    shared_limit,
)
from voz_knowledge_mcp.models import ListingRow
from voz_knowledge_mcp.parser import linked_place, parse_count, parse_listing, thread_id, thread_url

HOME = """<html id="XF">
<h3 class="node-title"><a href="/f/may-tinh-xach-tay.47/">Máy tính xách tay</a></h3>
<h3 class="node-title"><a href="/f/dien-thoai-di-dong.76/">Điện thoại di động</a></h3>
<h3 class="node-title"><a href="/f/may-tinh-xach-tay.72/">Máy tính xách tay</a></h3></html>"""


def listing(*rows):
    return "".join(
        f"""<div class="structItem structItem--thread"><div class="structItem-title"><a href="/t/{slug}/" data-tp-primary="on">{title}</a></div>
        <ul class="structItem-parts"><li class="structItem-startDate"><time datetime="{started}"></time></li>
        <li><a href="/f/diem-bao.33/">Điểm báo</a></li></ul>
        <div class="structItem-cell--meta"><dl><dd>{replies}</dd></dl><dl><dd>{views}</dd></dl></div>
        <time class="structItem-latestDate" datetime="{latest}"></time></div>"""
        for slug, title, replies, views, started, latest in rows
    )


def thread_page(number, total, text="Bài viết đủ dài để không bị coi là nhiễu, có nội dung thật", per_page=20, thread="a.1"):
    current = f'<li class="pageNav-page--current"><a>{number}</a></li>'
    links = current + "".join(f'<a href="/t/a.1/page-{n}">{n}</a>' for n in (2, total) if n <= total)
    posts = "".join(
        f"""<article class="message" data-content="post-{n}"><h4 class="message-name"><a class="username">u{n}</a></h4>
        <time datetime="2026-12-01T00:00:00+0700"></time><div class="bbWrapper">{text} {n}</div></article>"""
        for n in range((number - 1) * per_page + 1, number * per_page + 1)
    )
    head = f'<link rel="canonical" href="https://voz.vn/t/{thread}/page-{number}">'
    return f'<html id="XF">{head}<h1 class="p-title-value">Chủ đề</h1><nav class="pageNav">{links}</nav>{posts}</html>'


class ParsingTest(unittest.TestCase):
    def test_thread_url_normalises_and_rejects_other_addresses(self):
        for value in ("https://voz.vn/t/a-b.12/post-9", "/t/a-b.12/", "https://voz.vn/t/a-b.12/page-3#x", "https://www.voz.vn/t/a-b.12"):
            self.assertEqual(thread_url(value), "https://voz.vn/t/a-b.12/")
        for value in ("http://127.0.0.1/t/a.1/", "https://voz.vn.evil.com/t/a.1/", "https://voz.vn/u/a.1/", "https://voz.vn/t/a.1x/", ""):
            with self.assertRaises(ValueError):
                thread_url(value)

    def test_counts(self):
        cases = {"31": 31, "1.709": 1709, "2K": 2000, "1,2K": 1200, "2M": 2_000_000, "": 0, "–": 0}
        self.assertEqual({key: parse_count(key) for key in cases}, cases)

    def test_thread_id_ignores_the_words(self):
        self.assertEqual({thread_id(f"https://voz.vn/t/{slug}/post-3") for slug in ("cu.12", "moi-2.12", "12")}, {"12"})

    def test_linked_place(self):
        cases = {
            "https://voz.vn/t/a.1/": (0, ""),
            "https://voz.vn/t/a.1/page-7": (7, ""),
            "https://voz.vn/t/a.1/post-99": (0, "99"),
            "https://voz.vn/t/a.1/page-7#post-99": (7, "99"),
            "https://voz.vn/t/page-2.1/": (0, ""),  # A slug is not a place.
        }
        self.assertEqual({url: linked_place(url) for url in cases}, cases)

    def test_listing(self):
        row = parse_listing(listing(("a.1", "Tin", "31", "2K", "2026-12-23T18:44:22+0700", "2026-12-24T03:10:40+0700")))[0]
        self.assertEqual((row["title"], row["box"], row["replies"], row["views"]), ("Tin", "Điểm báo", 31, 2000))
        self.assertTrue(row["started_at"] and row["last_post_at"])


class PostViewTest(LiveTestCase):
    def test_quoted_article_and_link_preview_stay_in_the_text(self):
        reply = '<blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="an" data-source="post: 1">câu hỏi</blockquote>'
        article = '<blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="" data-source=""><div>toàn văn bài báo</div></blockquote>'
        preview = '<div class="bbCodeBlock bbCodeBlock--unfurl" data-url="https://example.com/x">Tiêu đề tin</div>'
        view = self.live()._post_view("https://voz.vn/t/a.1/", parse_post(reply + article + preview), 1000)
        self.assertEqual(view["text"], "toàn văn bài báo Tiêu đề tin https://example.com/x")
        self.assertEqual(view["replying_to"], "câu hỏi")

    def test_useful_links_are_kept_and_forum_links_are_not(self):
        body = '<a href="https://github.com/a/b">tool</a> <a href="https://voz.vn/goto/post?id=9">↑</a> <a href="https://voz.vn/u/a.1/">@a</a>'
        view = self.live()._post_view("https://voz.vn/t/a.1/", parse_post(body), 1000)
        self.assertEqual(view.get("links"), ["https://github.com/a/b"])
        self.assertNotIn("links", self.live()._post_view("https://voz.vn/t/a.1/", parse_post("không có link"), 1000))

    def test_a_cut_list_of_links_says_so(self):
        body = "".join(f'<a href="https://example.com/{n}">{n}</a> ' for n in range(25))
        view = self.live()._post_view("https://voz.vn/t/a.1/", parse_post(body), 1000)
        self.assertEqual((len(view["links"]), view["links_omitted"]), (10, 15))

    def test_short_opinions_survive_and_bumps_do_not(self):
        live = self.live()
        for text in ("Đừng mua, màn xấu", "Pin tụt nhanh lắm", "Hay bị nóng máy", "Ngon", "Không"):
            self.assertFalse(live._is_noise(parse_post(text)), text)
        for text in ("Hóng", "chấm.", "Thanks bác", "up up"):
            self.assertTrue(live._is_noise(parse_post(text)), text)


class SearchTest(LiveTestCase):
    def test_search_link_carries_every_filter(self):
        result = self.live({"https://voz.vn/": HOME}).search("pin laptop", box="may tinh xach tay", sort="date", newer_than_days=7, title_only=True)
        address = urlparse(result["search_url"])
        sent = parse_qs(address.query)
        self.assertEqual((address.netloc, address.path), ("voz.vn", "/search/search"))
        self.assertEqual((sent["keywords"], sent["order"], sent["c[nodes][0]"], sent["c[title_only]"]), (["pin laptop"], ["date"], ["47"], ["1"]))
        self.assertIn("c[newer_than]", sent)
        self.assertEqual(result["other_matching_boxes"][0]["box_id"], "72")

    def test_search_explains_both_ways_and_asks_voz_nothing(self):
        for call in ("search", "ask"):
            result = getattr(self.live(), call)("pin laptop")
            self.assertEqual((result["needs_search"], result["web_query"]), (True, "site:voz.vn/t pin laptop"))
            self.assertNotIn("ok", result)  # Nothing was found or read yet.
            step = result["next_step"]
            chrome = ("mcp__claude-in-chrome__", "deferred", "tabs_context_mcp", "search_url", "Never open VOZ in the app's built-in browser")
            for text in (*chrome, "web_query", "fewer than 3 threads", "newest posts matter", "posts may be missing", "ask_voz"):
                self.assertIn(text, step)
            self.assertLess(step.index("1) Web search"), step.index("2) Claude in Chrome"))
        self.assertEqual(self.fetched, [])

    def test_unknown_box_lists_the_valid_ones(self):
        with self.assertRaisesRegex(ValueError, "Điện thoại di động"):
            self.live({"https://voz.vn/": HOME}).search("pin", box="nope")

    def test_failed_box_lookup_still_searches_every_box(self):
        result = self.live().search("pin", box="Android")
        self.assertIn("'Android' could not be looked up", result["note"])
        self.assertNotIn("Claude in Chrome", result["note"])  # Reading advice here would contradict next_step.
        self.assertNotIn("nodes", result["search_url"])

    def test_filters_that_a_web_search_drops_are_pointed_out(self):
        live = self.live({"https://voz.vn/": HOME})
        self.assertNotIn("After a web search", live.search("pin")["note"])
        filters: list[dict[str, Any]] = [{"box": "76"}, {"sort": "date"}, {"newer_than_days": 7}, {"title_only": True}]
        for option in filters:
            with self.subTest(option):
                self.assertIn("After a web search, apply them yourself", live.search("pin", **option)["note"])

    def test_a_query_without_words_is_refused(self):
        # Nothing was searched, so "no title matches" would be untrue.
        bad: list[dict[str, Any]] = [{}, {"title_only": True}, {"variants": ["!"]}]
        for options in bad:
            with self.subTest(options), self.assertRaisesRegex(ValueError, "no words"):
                self.live().search("???", **options)
        self.assertIn("next_step", self.live().search("???", variants=["pin"]))

    def test_empty_query_is_refused(self):
        for call in ("search", "ask"):
            with self.assertRaisesRegex(ValueError, "query is empty"):
                getattr(self.live(), call)(" ")


class ArchivedPostsTest(LiveTestCase):
    """What search_voz adds from the text of posts read before."""

    def save(self, thread: str, *posts: tuple[str, str, str], title: str = "Tư vấn mua máy") -> None:
        """posts: (id, day of December 2026, a whole time, or "" if unknown, text)."""
        page = sample_page(*(sample_post(number, text) for number, _day, text in posts), title=title, url=f"https://voz.vn/t/{thread}/")
        for post, (_number, day, _text) in zip(page.posts, posts, strict=True):
            post.timestamp = f"2026-12-{day}T10:00:00+0700" if day.isdecimal() else day
        self.store.save_thread_page(page, "live")

    def test_the_best_post_of_each_thread_comes_with_its_link(self):
        self.save("a.1", ("11", "05", "Dell này pin chai nhanh"), ("12", "06", "Pin: chai, còn 60%"), ("13", "07", "không liên quan"))
        self.save("b.2", ("21", "20", "thay pin ở đâu"), title="Laptop bị chai")
        result = self.live().search("chai pin")
        self.assertEqual(
            result["archived_posts"],
            [  # All the words in the post itself come before some of them in the title.
                {
                    "title": "Tư vấn mua máy",
                    "url": "https://voz.vn/t/a.1/post-12",
                    "text": "Pin: chai, còn 60%",
                    "posts_matching": 2,
                    "posted_at": "2026-12-06T10:00:00+0700",
                },
                {
                    "title": "Laptop bị chai",
                    "url": "https://voz.vn/t/b.2/post-21",
                    "text": "thay pin ở đâu",
                    "posts_matching": 1,
                    "posted_at": "2026-12-20T10:00:00+0700",
                },
            ],
        )
        self.assertTrue(result["needs_search"])  # The archive never stands for all of VOZ.
        self.assertIn("archived_posts holds", result["next_step"])
        self.assertEqual(self.fetched, [])

    def test_variants_sort_and_age_apply(self):
        self.save("a.1", ("11", "05", "pin chai"))
        self.save("b.2", ("21", "20", "pin phồng"), title="Máy chai lì")
        self.save("c.3", ("31", "", "pin chai"))
        live = self.live()

        def found(**options: Any) -> list[str]:
            return [match["url"].rpartition("-")[2] for match in live.search("pin chai", **options)["archived_posts"]]

        self.assertEqual(found(), ["11", "31", "21"])
        self.assertEqual(found(variants=["phồng pin"]), ["21", "11", "31"])
        self.assertEqual(found(sort="date"), ["21", "11", "31"])
        with patch.object(live, "_now", return_value=datetime(2026, 12, 24, tzinfo=VIETNAM_TIME)):
            self.assertEqual(found(newer_than_days=10), ["21"])

    def test_times_are_compared_as_times_and_not_as_text(self):
        self.save("a.1", ("11", "Tháng một 5, 2020", "pin chai"))  # What the parser falls back to. As text, it comes after every date.
        self.save("b.2", ("21", "2026-12-20T09:00:00+0700", "pin chai"))
        self.save("c.3", ("31", "2026-12-20T03:30:00+0000", "pin chai"))  # 10:30 in Vietnam.
        self.save("d.4", ("41", "2026-12-20T10:00:00+0700", "pin chai"))
        live = self.live()
        with patch.object(live, "_now", return_value=datetime(2026, 12, 24, tzinfo=VIETNAM_TIME)):
            for days, expected in ((None, "3421"), (30, "342")):
                with self.subTest(days):
                    found = live.search("pin chai", newer_than_days=days)["archived_posts"]
                    self.assertEqual("".join(match["url"].rpartition("-")[2][0] for match in found), expected)

    def test_an_unknown_date_is_left_out(self):
        self.save("a.1", ("11", "", "pin chai"))
        self.assertNotIn("posted_at", self.live().search("pin chai")["archived_posts"][0])

    def test_a_title_alone_is_no_match_because_the_title_index_has_it(self):
        self.save("a.1", ("11", "05", "chuẩn bác ơi"), title="Pin chai")
        result = self.live().search("pin chai")
        self.assertEqual(result["archived_posts"], [])
        self.assertNotIn("archived_posts", result["next_step"])

    def test_title_only_leaves_the_posts_out(self):
        self.save("a.1", ("11", "05", "pin chai"))
        result = self.live().search("pin chai", title_only=True)
        self.assertNotIn("archived_posts", result)
        self.assertNotIn("archived_posts", result["next_step"])

    def test_a_renamed_thread_is_listed_once(self):
        self.save("cu.1", ("11", "05", "pin chai"))
        self.save("moi.1", ("11", "05", "pin chai"), ("12", "06", "pin chai"))
        matches = self.live().search("pin chai")["archived_posts"]
        self.assertEqual([(match["url"], match["posts_matching"]) for match in matches], [("https://voz.vn/t/moi.1/post-12", 2)])

    def test_links_archived_by_early_versions_do_not_break_the_search(self):
        for number, url in enumerate(("https://voz.vn/p/5/", "https://voz.vn/t/a.1/page-2"), 1):
            self.store.save_thread_page(sample_page(sample_post(str(number), "pin chai"), url=url), "public")
        self.assertEqual([match["url"] for match in self.live().search("pin chai")["archived_posts"]], ["https://voz.vn/t/a.1/post-2"])

    def test_the_list_is_limited(self):
        for number in range(1, MAX_ARCHIVED + 5):
            self.save(f"a.{number}", (str(number), "05", "pin chai"))
        result = self.live().search("pin chai")
        self.assertEqual((len(result["archived_posts"]), result["archived_threads_matching"]), (MAX_ARCHIVED, MAX_ARCHIVED + 4))

    def test_ask_voz_reads_the_page_of_an_archived_post(self):
        self.save("a.1", ("99", "05", "pin chai"))
        live = self.live(lambda url: thread_page(5 if "post-99" in url else linked_place(url)[0] or 1, 30))
        asked = live.ask(urls=[live.search("pin chai")["archived_posts"][0]["url"]])
        self.assertEqual(asked["threads"][0]["pages_read"], [1, 5, 29, 30])


class ExcerptTest(unittest.TestCase):
    def test_a_short_text_is_whole(self):
        self.assertEqual(excerpt("Pin chai", {"pin"}), "Pin chai")

    def test_a_long_text_is_cut_to_where_the_words_are_together(self):
        text = "pin " + "x " * 400 + "máy này Điện thoại Pin chai lắm " + "y " * 400
        for form in ("NFC", "NFD"):
            cut = excerpt(unicodedata.normalize(form, text), {"dien", "thoai", "pin", "chai"})
            with self.subTest(form):
                self.assertIn("máy này Điện thoại Pin chai lắm", cut)
                self.assertTrue(cut.startswith("[…] ") and cut.endswith(" […]"))
                self.assertLessEqual(len(cut), EXCERPT_CHARS + 8)

    def test_the_words_may_be_at_either_end_or_only_in_the_title(self):
        filler = "x " * 400
        self.assertTrue(excerpt("pin " + filler, {"pin"}).startswith("pin"))
        end = excerpt(filler + "pin", {"pin"})
        self.assertTrue(end.endswith("pin"))
        self.assertGreater(len(end), EXCERPT_CHARS)  # All the room is used.
        self.assertTrue(excerpt(filler, {"pin"}).startswith("x"))


class AskTest(LiveTestCase):
    def forum(self, total=30, **options):
        """A thread of `total` pages that, like VOZ, answers /post-N with the page holding that post."""

        def fetch(url):
            number, post = linked_place(url)
            return thread_page((int(post) - 1) // 20 + 1 if post else number or 1, total, **options)

        return self.live(fetch)

    def test_reads_first_linked_and_newest_pages(self):
        for link in ("https://voz.vn/t/a.1/post-85", "https://voz.vn/t/a.1/page-5#post-85"):
            thread = self.forum().ask(urls=[link])["threads"][0]
            self.assertEqual(thread["pages_read"], [1, 5, 29, 30])
            self.assertIn("https://voz.vn/t/a.1/post-85", [post["link"] for post in thread["posts"]])
        self.assertEqual(self.crawler.store.count_posts("https://voz.vn/t/a.1/"), 80)

    def test_page_links_are_read_and_stay_inside_the_thread(self):
        for link, pages in (("page-5", [1, 5, 29, 30]), ("page-99", [1, 29, 30]), ("", [1, 29, 30])):
            with self.subTest(link):
                self.assertEqual(self.forum().ask(urls=[f"https://voz.vn/t/a.1/{link}"])["threads"][0]["pages_read"], pages)

    def test_links_to_one_thread_are_read_together_without_repeats(self):
        live = self.forum()
        result = live.ask(urls=[f"https://voz.vn/t/a.1/post-{n}" for n in (85, 86, 205)])
        self.assertEqual((result["threads_read"], result["threads"][0]["pages_read"]), (1, [1, 5, 11, 29, 30]))
        self.assertEqual(len(self.fetched), len(set(self.fetched)))
        self.assertEqual(len(self.fetched), 5)

    def test_post_from_another_thread_is_reported_not_mixed_in(self):
        # VOZ answers /t/a.1/post-N with the post's real thread, whatever the link says.
        other = thread_page(1, 1, thread="b.2")
        live = self.live({"https://voz.vn/t/a.1/": thread_page(1, 1), "https://voz.vn/t/a.1/post-999": other})
        thread = live.ask(urls=["https://voz.vn/t/a.1/post-999"])["threads"][0]
        self.assertEqual((thread["posts_read"], thread["links_not_read"]), (20, ["https://voz.vn/t/a.1/post-999"]))

    def test_page_of_a_missing_post_is_still_read(self):
        pages = {f"https://voz.vn/t/a.1/{path}": thread_page(n, 9) for path, n in (("", 1), ("page-5", 5), ("page-8", 8), ("page-9", 9))}
        link = "https://voz.vn/t/a.1/page-5#post-9999"
        thread = self.live(pages).ask(urls=[link])["threads"][0]
        self.assertEqual((thread["pages_read"], thread["links_not_read"]), ([1, 5, 8, 9], [link]))

    def test_posts_of_a_merged_thread_are_read(self):
        # The old address leads to the merged thread, for the first page and for the post alike.
        live = self.live(lambda url: thread_page(3 if "post-" in url else linked_place(url)[0] or 1, 9, thread="moi.2"))
        thread = live.ask(urls=["https://voz.vn/t/cu.1/post-51"])["threads"][0]
        self.assertEqual(thread["pages_read"], [1, 3, 8, 9])
        self.assertNotIn("links_not_read", thread)

    def test_one_thread_under_two_names_counts_once(self):
        result = self.forum().ask(urls=[f"https://voz.vn/t/{link}" for link in ("cu.1/post-85", "moi.1/page-7", "1/")], max_threads=1)
        self.assertEqual((result["threads_read"], result["threads"][0]["pages_read"]), (1, [1, 5, 7, 29, 30]))
        self.assertNotIn("threads_not_read", result)

    def test_short_post_links_lead_to_their_thread(self):
        # Web searches also return these.
        pages = {"https://voz.vn/p/25/": 2, "https://voz.vn/t/a.1/": 1, "https://voz.vn/t/a.1/page-2": 2, "https://voz.vn/t/a.1/post-25": 2}
        live = self.live({url: thread_page(n, 2) for url, n in pages.items()})
        for link in SHORT_LINKS:
            with self.subTest(link):
                thread = live.ask(urls=[link])["threads"][0]
                self.assertEqual((thread["url"], thread["pages_read"]), ("https://voz.vn/t/a.1/", [1, 2]))
                self.assertEqual(live.read_pages(link), live.read_pages("https://voz.vn/t/a.1/"))

    def test_a_link_from_elsewhere_does_not_lose_the_others(self):
        result = self.live(lambda _url: thread_page(1, 1)).ask(urls=["https://example.com/", "https://voz.vn/t/a.1/"])
        self.assertEqual((result["ok"], result["failed"][0]["url"]), (True, "https://example.com/"))
        self.assertEqual(self.fetched, ["https://voz.vn/t/a.1/"])

    def test_a_page_without_posts_points_to_claude_in_chrome(self):
        live = self.live(lambda _url: '<html id="XF" data-template="login">Đăng nhập</html>')
        result = live.ask(urls=["https://voz.vn/t/a.1/"])
        self.assertEqual((result["ok"], result["threads_read"]), (False, 0))
        self.assertIn("Claude in Chrome", result["failed"][0]["error"])
        with self.assertRaisesRegex(VozCrawlerError, "Claude in Chrome"):
            live.read_pages("https://voz.vn/t/a.1/")
        self.assertIsNone(self.store.get_thread("https://voz.vn/t/a.1/"))

    def test_size_limit_shares_room_between_a_linked_page_and_the_newest_posts(self):
        thread = self.forum(text="dài " * 600).ask(urls=["https://voz.vn/t/a.1/page-5"])["threads"][0]
        ids = {int(post["link"].rsplit("-", 1)[1]) for post in thread["posts"]}
        self.assertGreater(thread["posts_omitted"], 0)
        self.assertGreater(len(ids & set(range(81, 101))), 5)
        self.assertGreater(len(ids & set(range(561, 601))), 5)

    def test_size_limit_keeps_opening_post_linked_and_newest(self):
        thread = self.forum(text="dài " * 600).ask(urls=["https://voz.vn/t/a.1/post-85"])["threads"][0]
        ids = [int(post["link"].rsplit("-", 1)[1]) for post in thread["posts"]]
        self.assertTrue({1, 85, 600} <= set(ids))
        self.assertEqual(ids, sorted(ids))
        self.assertGreater(thread["posts_omitted"], 0)
        self.assertLessEqual(sum(len(post["text"]) for post in thread["posts"]), RESULT_CHARS)

    def test_one_failure_keeps_the_rest(self):
        live = self.live({"https://voz.vn/t/a.1/": thread_page(1, 1)})
        result = live.ask(urls=["https://voz.vn/t/a.1/page-2", "https://voz.vn/t/gone.2/"])
        self.assertEqual((result["ok"], result["threads_read"], result["failed"][0]["url"]), (True, 1, "https://voz.vn/t/gone.2/"))

    def test_refusals_and_network_errors_lose_only_what_they_hit(self):
        # A deleted post is a 404 from requests, a refused page is a VozCrawlerError: both must be survived everywhere.
        pages = {f"https://voz.vn/t/a.1/{path}": thread_page(n, 3) for path, n in (("", 1), ("page-2", 2), ("page-3", 3))}
        lost = ["https://voz.vn/p/9999/", "https://voz.vn/t/gone.2/"]
        for error in (VozCrawlerError("refused"), requests.HTTPError("404"), requests.ConnectionError("offline")):

            def fetch(url, error=error):
                if url not in pages:
                    raise error
                return pages[url]

            with self.subTest(type(error).__name__):
                live = self.live(fetch)
                result = live.ask(urls=[*lost, "https://voz.vn/t/a.1/post-9999"])
                self.assertEqual([item["url"] for item in result["failed"]], lost)
                self.assertEqual(result["threads"][0]["pages_read"], [1, 2, 3])
                self.assertEqual(result["threads"][0]["links_not_read"], ["https://voz.vn/t/a.1/post-9999"])
                self.assertIn("could not be looked up", live.search("pin", box="Android")["note"])

    def test_only_posts_handed_over_count_as_read(self):
        result = self.forum(text="dài " * 600).ask(urls=["https://voz.vn/t/a.1/"])
        self.assertEqual(result["posts_read"], len(result["threads"][0]["posts"]))

    def test_threads_over_the_limit_are_listed(self):
        result = self.live(lambda _url: thread_page(1, 1)).ask(urls=[f"https://voz.vn/t/a.{n}/" for n in range(1, 4)], max_threads=2)
        self.assertEqual((result["threads_read"], result["threads_not_read"]), (2, ["https://voz.vn/t/a.3/"]))


class ReadPagesTest(LiveTestCase):
    def test_chunks_cover_every_page_once(self):
        live = self.live(lambda url: thread_page(int(url.partition("page-")[2] or 1), 7, text="nội dung " * 100))
        seen, page, calls = [], 1, 0
        while page:
            chunk = live.read_pages("https://voz.vn/t/a.1/", start_page=page)
            seen += [post["link"] for post in chunk["posts"]]
            page, calls = chunk["next_page"], calls + 1
        self.assertGreater(calls, 1)
        self.assertEqual(len(seen), 140)
        self.assertEqual(len(set(seen)), 140)

    def test_a_long_opening_post_is_whole_when_the_page_has_room(self):
        guide = "hướng dẫn " * 900 + "".join(f'<a href="https://example.com/{n}">{n}</a> ' for n in range(25))
        page = thread_page(1, 1).replace("có nội dung thật 1<", f"{guide}<")
        opening = self.live(lambda _url: page).read_pages("https://voz.vn/t/a.1/")["posts"][0]
        self.assertGreater(len(opening["text"]), 9000)
        self.assertNotIn("[…]", opening["text"])
        self.assertEqual((len(opening["links"]), "links_omitted" in opening), (25, False))

    def test_long_posts_get_the_room_that_short_ones_leave(self):
        self.assertEqual(shared_limit([9000] + [40] * 19, 30_000), 9000)
        self.assertEqual(shared_limit([30_000, 5000] + [100] * 18, 33_000), 26_200)
        self.assertEqual(shared_limit([9000] * 20, 30_000), 1500)
        self.assertEqual(shared_limit([], 30_000), 0)

    def test_a_page_full_of_links_still_fits(self):
        links = "".join(f'<a href="https://example.com/{"x" * 60}/{n}">{n}</a> ' for n in range(40))
        posts = self.live(lambda _url: thread_page(1, 1, text=links)).read_pages("https://voz.vn/t/a.1/")["posts"]
        self.assertEqual({post["links_omitted"] for post in posts}, {30})
        self.assertLessEqual(len(json.dumps(posts, ensure_ascii=False, indent=2)), RESULT_CHARS * 1.1)

    def test_start_past_the_end_stops(self):
        chunk = self.live(lambda url: thread_page(3, 3)).read_pages("https://voz.vn/t/a.1/", start_page=9)
        self.assertEqual((chunk["posts"], chunk["next_page"], chunk["pages_total"]), ([], None, 3))

    def test_report_is_never_overwritten(self):
        live = self.live()
        first, second = (live.save_report("Đánh giá ../laptop", text)["report_path"] for text in ("một", "hai"))
        self.assertNotEqual(first, second)
        self.assertEqual(Path(first).read_text(encoding="utf-8"), "một\n")
        self.assertEqual(Path(first).parent, self.crawler.reports_dir.resolve())
        self.assertTrue(Path(first).name.endswith("-danh-gia-laptop.md"))

    def test_long_urls_and_quotes_count_toward_the_size_limit(self):
        url = f"https://voz.vn/t/{'tieu-de-rat-dai-' * 8}.1/"
        quote = f'<blockquote class="bbCodeBlock" data-quote="an">{"trích dẫn " * 30}</blockquote>'
        live = self.live(lambda u: thread_page(int(u.partition("page-")[2] or 1), 40, text=quote + "Ý kiến ngắn"))
        size = sum(len(json.dumps(post, ensure_ascii=False, indent=2)) for post in live.read_pages(url)["posts"])
        self.assertLessEqual(size, RESULT_CHARS)


class HotTest(LiveTestCase):
    def rows(self):
        now = datetime.now(VIETNAM_TIME)

        def ago(hours):
            return (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S%z")

        return listing(
            ("cu.1", "Thread khổng lồ", "20K", "2M", ago(20000), ago(0)),
            ("nguoi.2", "Đã nguội", "300", "9K", ago(60), ago(50)),
            ("hai.4", "Giải đấu có hai đội", "1", "9", ago(60), ago(50)),
            ("nong.3", "Điện thoại Samsung", "120", "8K", ago(8), ago(0)),
        )

    def test_recent_busy_threads_beat_old_giants(self):
        result = self.live(lambda url: self.rows()).hot()
        self.assertEqual(result["threads"][0]["title"], "Điện thoại Samsung")
        self.assertEqual(result["threads_scanned"], 4)
        self.assertEqual(self.fetched[1], "https://voz.vn/whats-new/posts/page-2")

    def test_topic_ignores_accents(self):
        live = self.live(lambda url: self.rows())
        self.assertEqual(len(live.hot(topic="dien thoai")["threads"]), 1)
        self.assertEqual(live.hot(topic="AI")["threads"], [])
        self.assertIn("note", live.hot(topic="xe máy"))

    def test_heat_survives_missing_dates(self):
        row: ListingRow = {"title": "", "url": "", "box": "", "replies": 1, "views": 1, "started_at": "", "last_post_at": ""}
        self.assertGreaterEqual(heat(row, datetime.now(VIETNAM_TIME)), 0)


if __name__ == "__main__":
    unittest.main()
