import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from tests.support import FakeBrowser, LiveTestCase, parse_post, search_page
from voz_knowledge_mcp.live import (
    RESULT_CHARS,
    VIETNAM_TIME,
    VerificationNeeded,
    heat,
    parse_count,
    parse_listing,
    parse_search_results,
    thread_url,
)
from voz_knowledge_mcp.models import ListingRow

HOME = """<html id="XF">
<h3 class="node-title"><a href="/f/may-tinh-xach-tay.47/">Máy tính xách tay</a></h3>
<h3 class="node-title"><a href="/f/dien-thoai-di-dong.76/">Điện thoại di động</a></h3>
<h3 class="node-title"><a href="/f/may-tinh-xach-tay.72/">Máy tính xách tay</a></h3></html>"""


def hit(path, box="/f/may-tinh-xach-tay.47/", extra="Chủ đề"):
    return f"""<div class="contentRow"><h3 class="contentRow-title"><a href="{path}"><span class="label">thắc mắc</span> Pin <em>laptop</em></a></h3>
    <div class="contentRow-snippet">pin trâu</div><div class="contentRow-minor"><a class="username">an</a> {extra}
    <time datetime="2026-12-18T18:40:33+0700"></time> <a href="{box}">Box</a></div></div>"""


def listing(*rows):
    return "".join(
        f"""<div class="structItem structItem--thread"><div class="structItem-title"><a href="/t/{slug}/" data-tp-primary="on">{title}</a></div>
        <ul class="structItem-parts"><li class="structItem-startDate"><time datetime="{started}"></time></li>
        <li><a href="/f/diem-bao.33/">Điểm báo</a></li></ul>
        <div class="structItem-cell--meta"><dl><dd>{replies}</dd></dl><dl><dd>{views}</dd></dl></div>
        <time class="structItem-latestDate" datetime="{latest}"></time></div>"""
        for slug, title, replies, views, started, latest in rows
    )


def thread_page(number, total, text="Bài viết đủ dài để không bị coi là nhiễu, có nội dung thật", per_page=20):
    links = "".join(f'<a href="/t/a.1/page-{n}">{n}</a>' for n in (2, total) if n <= total)
    posts = "".join(
        f"""<article class="message" data-content="post-{n}"><h4 class="message-name"><a class="username">u{n}</a></h4>
        <time datetime="2026-12-01T00:00:00+0700"></time><div class="bbWrapper">{text} {n}</div></article>"""
        for n in range((number - 1) * per_page + 1, number * per_page + 1)
    )
    return f'<html id="XF"><h1 class="p-title-value">Chủ đề</h1><nav class="pageNav">{links}</nav>{posts}</html>'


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

    def test_search_hits_are_grouped_by_thread(self):
        threads = parse_search_results(
            search_page(hit("/t/a.1/post-77", extra="Bài viết #1.709"), hit("/t/b.2/", extra="Chủ đề Trả lời: 12"), hit("/t/a.1/"), hit("/u/x.1/"))
        )
        self.assertEqual([t["url"] for t in threads], ["https://voz.vn/t/a.1/", "https://voz.vn/t/b.2/"])
        self.assertEqual([m["post_number"] for m in threads[0]["matches"]], [1709, 1])
        self.assertEqual((threads[0]["title"], threads[0]["box_id"], threads[1]["replies"]), ("Pin laptop", "47", 12))

    def test_listing(self):
        row = parse_listing(listing(("a.1", "Tin", "31", "2K", "2026-12-23T18:44:22+0700", "2026-12-24T03:10:40+0700")))[0]
        self.assertEqual((row["title"], row["box"], row["replies"], row["views"]), ("Tin", "Điểm báo", 31, 2000))
        self.assertTrue(row["started_at"] and row["last_post_at"])

    def test_username_with_a_number_is_not_the_post_number(self):
        row = hit("/t/a.1/post-9", extra="Bài viết #185").replace(">an<", ">Barbarian#1514<")
        self.assertEqual(parse_search_results(search_page(row))[0]["matches"][0]["post_number"], 185)


class PostViewTest(LiveTestCase):
    def test_quoted_article_and_link_preview_stay_in_the_text(self):
        reply = '<blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="an" data-source="post: 1">câu hỏi</blockquote>'
        article = '<blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="" data-source=""><div>toàn văn bài báo</div></blockquote>'
        preview = '<div class="bbCodeBlock bbCodeBlock--unfurl" data-url="https://example.com/x">Tiêu đề tin</div>'
        view = self.live()._post_view("https://voz.vn/t/a.1/", parse_post(reply + article + preview), 1000)
        self.assertEqual(view["text"], "toàn văn bài báo Tiêu đề tin https://example.com/x")
        self.assertEqual(view["replying_to"], "câu hỏi")

    def test_short_opinions_survive_and_bumps_do_not(self):
        live = self.live()
        for text in ("Đừng mua, màn xấu", "Pin tụt nhanh lắm", "Hay bị nóng máy", "Ngon", "Không"):
            self.assertFalse(live._is_noise(parse_post(text)), text)
        for text in ("Hóng", "chấm.", "Thanks bác", "up up"):
            self.assertTrue(live._is_noise(parse_post(text)), text)


class SearchTest(LiveTestCase):
    def test_search_sends_filters_to_voz(self):
        browser = FakeBrowser(search_page(hit("/t/a.1/")))
        result = self.live({"https://voz.vn/": HOME}, browser).search("pin laptop", box="may tinh xach tay", sort="date", newer_than_days=7, title_only=True)
        sent = parse_qs(urlparse(browser.urls[0]).query)
        self.assertEqual((sent["keywords"], sent["order"], sent["c[nodes][0]"], sent["c[title_only]"]), (["pin laptop"], ["date"], ["47"], ["1"]))
        self.assertIn("c[newer_than]", sent)
        self.assertEqual((result["ok"], len(result["threads"]), result["other_matching_boxes"][0]["box_id"]), (True, 1, "72"))

    def test_unknown_box_lists_the_valid_ones(self):
        with self.assertRaisesRegex(ValueError, "Điện thoại di động"):
            self.live({"https://voz.vn/": HOME}).search("pin", box="nope")

    def test_blocked_search_hands_over_to_web_search(self):
        for call in ("search", "ask"):
            result = getattr(self.live(browser=FakeBrowser(error=VerificationNeeded("chờ xác minh"))), call)("pin laptop")
            self.assertEqual((result["ok"], result["needs_web_search"], result["reason"]), (False, True, "chờ xác minh"))
            self.assertIn("pin laptop", result["web_query"])

    def test_no_results_is_not_a_failure(self):
        result = self.live(browser=FakeBrowser(search_page())).ask("zzz")
        self.assertEqual((result["ok"], result["threads"]), (True, []))
        self.assertIn("note", result)

    def test_blocked_box_lookup_still_offers_web_search(self):
        self.assertTrue(self.live().search("pin", box="Android")["needs_web_search"])


class AskTest(LiveTestCase):
    def test_reads_first_matching_and_newest_pages(self):
        browser = FakeBrowser(search_page(hit("/t/a.1/post-85", extra="Bài viết #85")))
        live = self.live(lambda url: thread_page(int(url.partition("page-")[2] or 1), 30), browser)
        thread = live.ask("pin")["threads"][0]
        self.assertEqual(thread["pages_read"], [1, 5, 29, 30])
        self.assertIn("https://voz.vn/t/a.1/post-85", [post["link"] for post in thread["posts"]])
        self.assertEqual(self.crawler.store.count_posts("https://voz.vn/t/a.1/"), 80)

    def test_size_limit_keeps_opening_post_match_and_newest(self):
        browser = FakeBrowser(search_page(hit("/t/a.1/post-85", extra="Bài viết #85")))
        live = self.live(lambda url: thread_page(int(url.partition("page-")[2] or 1), 30, text="dài " * 600), browser)
        thread = live.ask("pin")["threads"][0]
        ids = [int(post["link"].rsplit("-", 1)[1]) for post in thread["posts"]]
        self.assertTrue({1, 85, 600} <= set(ids))
        self.assertEqual(ids, sorted(ids))
        self.assertGreater(thread["posts_omitted"], 0)
        self.assertLessEqual(sum(len(post["text"]) for post in thread["posts"]), RESULT_CHARS)

    def test_trade_boxes_are_read_last(self):
        browser = FakeBrowser(search_page(hit("/t/ban.1/", box="/f/may-tinh-xach-tay.72/"), hit("/t/hoi.2/")))
        live = self.live(lambda url: thread_page(1, 1), browser)
        self.assertEqual(live.ask("pin", max_threads=1)["threads"][0]["url"], "https://voz.vn/t/hoi.2/")

    def test_urls_skip_search_and_one_failure_keeps_the_rest(self):
        browser = FakeBrowser(error=VerificationNeeded("blocked"))
        live = self.live({"https://voz.vn/t/a.1/": thread_page(1, 1)}, browser)
        result = live.ask(urls=["https://voz.vn/t/a.1/page-2", "https://voz.vn/t/gone.2/"])
        self.assertEqual((result["ok"], result["threads_read"], result["failed"][0]["url"]), (True, 1, "https://voz.vn/t/gone.2/"))

    def test_blocked_threads_wait_for_the_user_only_once(self):
        browser = FakeBrowser(error=VerificationNeeded("chờ"))
        result = self.live(browser=browser).ask(urls=[f"https://voz.vn/t/a.{n}/" for n in range(3)])
        self.assertEqual((result["ok"], len(result["failed"]), len(browser.urls)), (False, 3, 1))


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
