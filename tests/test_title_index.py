import threading
import time
import unittest
from unittest.mock import patch

import requests

from tests.support import LiveTestCase, sample_page, sample_post
from voz_knowledge_mcp.crawler import VozCrawlerError
from voz_knowledge_mcp.live import MAX_BOX_LOOKUPS
from voz_knowledge_mcp.parser import split_words
from voz_knowledge_mcp.storage import connect
from voz_knowledge_mcp.title_index import NEW_THREADS_URL, SITEMAP_URL, TitleIndex, parse_feed

HOME = """<html id="XF"><h3 class="node-title"><a href="/f/may-tinh-xach-tay.47/">Máy tính xách tay</a></h3>
<h3 class="node-title"><a href="/f/may-tinh-xach-tay.72/">Máy tính xách tay</a></h3></html>"""
FILE_1 = "https://voz.vn/sitemap-1.xml"
FILE_2 = "https://voz.vn/sitemap-2.xml"


def sitemap_list(*files, day="23"):
    return "".join(f"<sitemap><loc>{url}</loc><lastmod>2026-12-{day}T05:39:35+00:00</lastmod></sitemap>\n" for url in files)


def sitemap_file(*threads, boxes=()):
    """threads: (slug.id, day of December 2026 of the last post)."""
    entries = [f"<url><loc>https://voz.vn/f/{box}/</loc></url>" for box in boxes]
    entries += [f"<url><loc>https://voz.vn/t/{slug}/</loc><lastmod>2026-12-{day}T00:00:00+00:00</lastmod></url>" for slug, day in threads]
    return f"<urlset>{''.join(entries)}</urlset>"


def feed(*threads):
    items = "".join(
        f"""<item><title>{title}</title><pubDate>Thu, 24 Dec 2026 07:08:02 +0000</pubDate>
        <link>https://voz.vn/t/{slug}/?utm_source=rss&amp;utm_medium=rss</link><guid isPermaLink="false">urn:xenforo:thread:{slug.rpartition(".")[2]}</guid>
        <category domain="https://voz.vn/f/ai.42/?utm_source=rss"><![CDATA[AI]]></category></item>"""
        for slug, title in threads
    )
    return f"<rss><channel><title>VOZ</title>{items}</channel></rss>"


def box_page(*slugs):
    rows = "".join(
        f"""<div class="structItem--thread"><div class="structItem-title"><a href="/t/{slug}/" data-tp-primary="on">Mới {slug}</a></div>
        <time class="structItem-latestDate" datetime="2026-12-24T03:10:40+0700"></time></div>"""
        for slug in slugs
    )
    return f'<html id="XF"><h1 class="p-title-value">Android</h1>{rows}</html>'


def thread_in_box(box_id):
    """A thread page. VOZ puts the box in its breadcrumbs, after the category."""
    crumbs = f'<a href="/#may-tinh.5">Máy tính</a><a href="/f/may-tinh-xach-tay.{box_id}/">Máy tính xách tay</a>'
    return f'<html id="XF"><ul class="p-breadcrumbs">{crumbs}</ul></html>'


class IndexTestCase(LiveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.site: dict[str, str] = {
            SITEMAP_URL: sitemap_list(FILE_1, FILE_2),
            FILE_1: sitemap_file(("do-pin-laptop.10", "01"), ("ban-dien-thoai.11", "02"), ("laptop-chai-pin.12", "20"), boxes=("android.32", "f12.12")),
            FILE_2: sitemap_file(("thay-pin-dien-thoai.20", "03"), ("thinkpad-t14s-gen-2.21", "04")),
            NEW_THREADS_URL: feed(("thinkpad-t14s-gen-2.21", "Thinkpad T14s Gen 2"), ("hoi-ve-ai-pin.22", "Hỏi về AI &amp; pin")),
        }
        self.voz = self.live(self.site.get)  # type: ignore[arg-type]
        self.index = self.voz.index

    def update(self, later_hours: float = 0) -> bool:
        self.fetched.clear()
        with patch("voz_knowledge_mcp.title_index.time.time", return_value=time.time() + later_hours * 3600):
            return self.index.update(self.voz._get)

    def found(self, *queries, **options):
        return [int(thread["url"].rstrip("/").rpartition(".")[2]) for thread in self.index.search(list(queries), **options)[1]]


class SearchIndexTest(IndexTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.update()

    def test_words_are_those_of_the_address(self):
        self.assertEqual(split_words("Điện thoại Galaxy S25+ (5.5G)"), ["dien", "thoai", "galaxy", "s25", "5", "5g"])
        self.assertEqual(split_words('"NEAR/2* OR -'), ["near", "2", "or"])

    def test_every_word_must_match_in_any_order_and_without_accents(self):
        self.assertEqual(sorted(self.found("Pin Laptop")), [10, 12])
        self.assertEqual(self.found("pin laptop thinkpad"), [])

    def test_variants_are_added_together(self):
        self.assertEqual(sorted(self.found("chai pin", "điện thoại", "laptop")), [10, 11, 12, 20])

    def test_text_that_looks_like_a_search_expression_is_plain_words(self):
        for query in ('pin" OR laptop', "NOT pin", "slug:pin"):
            self.assertEqual(self.found(query), [], query)

    def test_sort_and_age(self):
        day = 86400
        self.assertEqual(self.found("pin", sort="date")[:3], [22, 12, 20])
        self.assertEqual(self.found("laptop", newer_than=1797552000 - 10 * day), [12])  # 2026-12-18 less 10 days.
        self.assertEqual(self.index.search(["pin"], limit=1)[0], 4)

    def test_a_fresh_thread_outranks_an_equal_old_one(self):
        self.site[SITEMAP_URL] = sitemap_list(FILE_1, day="24")
        self.site[FILE_1] = sitemap_file(("loa-bluetooth.13", "01"), ("loa-bluetooth.14", "02")).replace("2026-12-02", "2020-12-02")
        self.update(later_hours=7)
        self.assertEqual(self.found("loa bluetooth"), [13, 14])

    def test_real_titles_are_shown_where_known(self):
        titles = {thread["title"] for thread in self.index.search(["ai", "chai pin"])[1]}
        self.assertEqual(titles, {"Hỏi về AI & pin", "laptop chai pin"})


class UpdateIndexTest(IndexTestCase):
    def test_feed(self):
        row = parse_feed(self.site[NEW_THREADS_URL])[1]
        self.assertEqual((row.id, row.slug, row.title, row.box_id, row.box, row.last_post_at), (22, "hoi-ve-ai-pin", "Hỏi về AI & pin", "42", "AI", 1798096082))

    def test_not_ready_until_the_whole_sitemap_was_read_and_then_picks_up_where_it_stopped(self):
        missing = self.site.pop(FILE_2)
        with self.assertRaises(VozCrawlerError):
            self.update()
        self.assertIsNone(self.index.updated_at)
        self.site[FILE_2] = missing
        self.assertTrue(self.update())
        self.assertIsNotNone(self.index.updated_at)
        self.assertEqual(self.fetched, [NEW_THREADS_URL, SITEMAP_URL, FILE_2])

    def test_new_threads_in_the_feed_need_a_single_request(self):
        self.update()
        self.site[NEW_THREADS_URL] = feed(("hoi-ve-ai.22", "Hỏi về AI"), ("tin-moi.23", "Tin mới"))
        self.update(later_hours=1)
        self.assertEqual((self.fetched, self.found("tin moi")), ([NEW_THREADS_URL], [23]))

    def test_a_gap_is_filled_from_the_boxes(self):
        self.update()
        self.site[NEW_THREADS_URL] = feed(("a.90", "A"), ("b.91", "B"))
        box = "https://voz.vn/f/android.32/"
        order = "?order=post_date&direction=desc"
        self.site[f"{box}{order}"] = box_page("ghim-cu.1", "c.60", "d.50")  # A pinned old thread is not the end.
        self.site[f"{box}page-2{order}"] = box_page("e.40", "ban-dien-thoai.11")
        self.update(later_hours=1)
        self.assertEqual(self.fetched, [NEW_THREADS_URL, f"{box}{order}", f"{box}page-2{order}"])  # Not the nameless box 12.
        thread = self.index.search(["e"])[1][0]
        self.assertEqual((thread["title"], thread["box_id"], thread["box"]), ("Mới e.40", "32", "Android"))
        self.update(later_hours=2)
        self.assertEqual(self.fetched, [NEW_THREADS_URL])

    def test_a_gap_that_could_not_be_filled_is_tried_again(self):
        self.update()
        self.site[NEW_THREADS_URL] = feed(("a.90", "A"))
        for _ in range(2):
            with self.assertRaises(VozCrawlerError):
                self.update(later_hours=1)
            self.assertEqual(len(self.fetched), 2)

    def test_daily_sitemap_drops_deleted_threads_and_follows_renamed_ones(self):
        self.update()
        self.site[SITEMAP_URL] = sitemap_list(FILE_1, day="24") + sitemap_list(FILE_2)
        self.site[FILE_1] = sitemap_file(("do-pin-laptop.10", "24"), ("tai-nghe.12", "20"))
        self.update(later_hours=7)
        self.assertEqual(self.fetched, [NEW_THREADS_URL, SITEMAP_URL, FILE_1])  # The second file did not change.
        self.assertEqual((self.found("ban dien thoai"), self.found("chai"), self.found("tai nghe")), ([], [], [12]))
        self.assertEqual(self.found("pin", sort="date")[:2], [22, 10])
        self.assertIn(20, self.found("thay pin"))

    def test_a_sitemap_file_cut_short_deletes_nothing(self):
        self.update()
        self.site[SITEMAP_URL] = sitemap_list(FILE_1, day="24")
        self.site[FILE_1] = sitemap_file(("do-pin-laptop.10", "24"), ("laptop-chai-pin.12", "20")).replace("</urlset>", "")
        with self.assertRaisesRegex(VozCrawlerError, "incomplete"):
            self.update(later_hours=7)
        self.assertEqual(self.found("ban dien thoai"), [11])

    def test_a_new_sitemap_format_is_an_error_and_not_an_empty_forum(self):
        for name, old, new in (("address", "/</loc><lastmod>", "/latest</loc><lastmod>"), ("date", "T00:00:00+00:00", " 00:00")):
            with self.subTest(name):
                changed = {url: self.site[url].replace(old, new) for url in (FILE_1, FILE_2)}
                with patch.dict(self.site, changed), self.assertRaisesRegex(VozCrawlerError, "format"):
                    self.update()
                self.assertIsNone(self.index.updated_at)
        self.site |= dict.fromkeys((FILE_1, FILE_2), sitemap_file())
        with self.assertRaisesRegex(VozCrawlerError, "names no threads"):
            self.update()
        self.assertIsNone(self.index.updated_at)

    def test_a_feed_that_cannot_be_read_does_not_pass_for_no_news(self):
        self.update()
        updated_at = self.index.updated_at
        self.site[NEW_THREADS_URL] = feed()
        with self.assertRaisesRegex(VozCrawlerError, "feed"):
            self.update(later_hours=1)
        self.assertEqual(self.index.updated_at, updated_at)

    def test_searches_can_read_while_an_update_writes(self):
        self.update()
        with connect(self.index.db_path) as reader:
            rows = reader.execute("SELECT id FROM threads")
            rows.fetchone()  # A search under way. Without WAL, the update could not commit until it ends.
            with connect(self.index.db_path) as writer:
                writer.execute("PRAGMA busy_timeout = 0")
                writer.execute("DELETE FROM threads WHERE id = 10")
            self.assertEqual(len(rows.fetchall()), 5)
        self.assertEqual(self.found("do pin laptop"), [])

    def test_the_sitemap_cannot_send_requests_elsewhere(self):
        self.site[SITEMAP_URL] = sitemap_list("http://127.0.0.1/x.xml")
        with self.assertRaisesRegex(VozCrawlerError, "another site"):
            self.update()
        self.assertEqual(self.fetched, [NEW_THREADS_URL, SITEMAP_URL])

    def test_only_one_process_updates_at_a_time(self):
        other = TitleIndex(self.index.db_path)
        inside: list[bool] = []

        def fetch(url: str) -> str:
            inside.append(other.update(self.voz._get))
            return self.site[url]

        self.assertTrue(self.index.update(fetch))
        self.assertEqual(set(inside), {False})
        self.assertTrue(other.update(self.voz._get))  # The turn is given back at the end.

    def test_background_update_runs_once_and_not_again_until_due(self):
        release = threading.Event()

        def fetch(url: str) -> str:
            release.wait(10)
            return self.site[url]

        self.assertTrue(self.index.update_in_background(fetch))
        first = TitleIndex._running[self.index.db_path]
        self.assertTrue(TitleIndex(self.index.db_path).update_in_background(fetch))
        self.assertIs(TitleIndex._running[self.index.db_path], first)
        release.set()
        first.join(10)
        self.assertIsNotNone(self.index.updated_at)
        self.assertFalse(self.index.update_in_background(fetch))
        self.assertIs(TitleIndex._running[self.index.db_path], first)

    def test_a_failed_background_update_waits_before_the_next_try(self):
        self.site.clear()
        self.assertFalse(self.index.update_in_background(self.voz._get, 10))
        self.assertFalse(self.index.update_in_background(self.voz._get, 10))
        self.assertEqual(self.fetched, [NEW_THREADS_URL])


class SearchVozTest(IndexTestCase):
    def test_threads_come_first_and_searching_inside_posts_is_the_last_resort(self):
        self.update()
        self.fetched.clear()
        result = self.voz.search("chai pin", variants=["pin laptop"])
        self.assertEqual((result["needs_search"], result["titles_matching"]), (False, 2))
        self.assertIn({"title": "laptop chai pin", "url": "https://voz.vn/t/laptop-chai-pin.12/", "last_post_at": "2026-12-20"}, result["threads"])
        step = result["next_step"]
        self.assertLess(step.index("call ask_voz"), step.index("Claude in Chrome"))
        self.assertIn("variants", step)
        self.assertIn("search_url", result)
        self.assertEqual(self.fetched, [])

    def test_no_match_asks_for_other_words_first(self):
        self.update()
        result = self.voz.search("khong co gi")
        self.assertEqual((result["needs_search"], result["threads"]), (True, []))
        self.assertTrue(result["next_step"].startswith("No VOZ thread title matches"))

    def test_without_an_index_the_other_ways_are_offered(self):
        result = self.voz.search("pin")
        self.assertTrue(result["needs_search"])
        self.assertNotIn("threads", result)
        self.assertIn("update-index", result["note"])
        self.assertNotIn("No VOZ thread title matches", result["next_step"])

    def test_the_server_builds_the_index_while_it_answers(self):
        self.voz.keep_index_fresh = True
        self.assertEqual(self.voz.search("chai pin")["threads"][0]["url"], "https://voz.vn/t/laptop-chai-pin.12/")
        with patch.object(self.index, "update_in_background", return_value=True), patch.object(TitleIndex, "updated_at", None):
            self.assertIn("being built now", self.voz.search("pin")["note"])

    def test_the_update_reads_voz_in_its_own_session(self):
        # requests.Session is not safe to share between threads, and the search goes on using its own.
        self.voz.keep_index_fresh = True
        with patch.object(self.index, "update_in_background", return_value=False) as update:
            self.voz.search("pin")
        self.assertIsNot(update.call_args.args[0].__self__.http, self.voz.http)

    def test_dates_are_those_of_vietnam_and_left_out_when_unknown(self):
        self.site[FILE_1] = sitemap_file(("loa-toi.10", "20"), ("loa-la.12", "??")).replace("20T00:00:00", "20T18:00:00")
        self.update()
        threads = {thread["title"]: thread.get("last_post_at") for thread in self.voz.search("loa")["threads"]}
        self.assertEqual(threads, {"loa toi": "2026-12-21", "loa la": None})

    def test_an_old_index_says_so(self):
        self.update(later_hours=-72)
        self.assertIn("last updated on", self.voz.search("pin")["note"])

    def test_searches_work_while_the_first_build_still_looks_for_new_threads(self):
        self.site[NEW_THREADS_URL] = feed(("a.90", "A"))  # Its box pages cannot be read, so the update stops there.
        with self.assertRaises(VozCrawlerError):
            self.update()
        result = self.voz.search("chai pin")
        self.assertEqual(result["titles_matching"], 1)
        self.assertNotIn("note", result)

    def test_box_is_looked_up_once(self):
        self.update()
        self.site |= {
            "https://voz.vn/": HOME,
            "https://voz.vn/t/do-pin-laptop.10/": thread_in_box(47),
            "https://voz.vn/t/laptop-chai-pin.12/": thread_in_box(72),
        }
        self.fetched.clear()
        for requests_made in (3, 1):  # Only the home page the second time.
            result = self.voz.search("pin laptop", box="72")
            self.assertEqual([(t["url"], t["box"]) for t in result["threads"]], [("https://voz.vn/t/laptop-chai-pin.12/", "Máy tính xách tay")])
            self.assertEqual(len(self.fetched), requests_made)
            self.fetched.clear()

    def test_archived_posts_of_another_box_are_left_out(self):
        self.update()
        self.site["https://voz.vn/"] = HOME
        for slug in ("do-pin-laptop.10", "laptop-chai-pin.12", "la.99"):
            self.store.save_thread_page(sample_page(sample_post("1", "bị phồng"), title=slug, url=f"https://voz.vn/t/{slug}/"), "live")
        for number, box in ((10, 47), (12, 72)):
            with connect(self.index.db_path) as conn:
                conn.execute("UPDATE threads SET box_id = ?, box = 'Máy tính xách tay' WHERE id = ?", (str(box), number))
        result = self.voz.search("phồng", box="72")
        found = {match["title"]: match.get("box") for match in result["archived_posts"]}
        self.assertEqual(found, {"laptop-chai-pin.12": "Máy tính xách tay", "la.99": None})
        self.assertIn("without a box may be from another one", result["note"])
        self.assertEqual(len(self.voz.search("phồng")["archived_posts"]), 3)

    def search_in_box(self, *thread_pages):
        """Search box 72 for 20 matching threads: VOZ answers for the first ones with these pages or errors, and refuses the others."""
        self.site[FILE_1] = sitemap_file(*((f"loa-hay.{n}", "01") for n in range(100, 120)))
        self.site[FILE_2] = sitemap_file(("x.200", "01"))
        self.update()
        self.site["https://voz.vn/"] = HOME
        answers = iter(thread_pages)

        def answer(url: str) -> str | None:
            page = next(answers, None) if "/t/" in url else self.site.get(url)
            if isinstance(page, Exception):
                raise page
            return page

        self.fetched.clear()
        return self.live(answer).search("loa", box="72")  # type: ignore[arg-type]

    def test_the_number_of_box_lookups_is_limited(self):
        result = self.search_in_box(*[thread_in_box(47)] * 20)
        self.assertEqual((result["threads"], len(self.fetched)), ([], 1 + MAX_BOX_LOOKUPS))
        self.assertEqual(result["box_not_checked"], 20 - MAX_BOX_LOOKUPS)
        self.assertIn(f"{20 - MAX_BOX_LOOKUPS} more matching threads", result["note"])

    def test_a_box_that_voz_does_not_show_is_unknown_and_not_another_box(self):
        deleted = requests.Response()
        deleted.status_code = 404
        result = self.search_in_box(requests.HTTPError(response=deleted), requests.ConnectionError(), '<html id="XF"></html>')
        self.assertEqual((result["threads"], result["box_not_checked"]), ([], 19))  # All but the deleted one.
        self.assertTrue(result["next_step"].startswith("Some VOZ thread titles match"))


if __name__ == "__main__":
    unittest.main()
