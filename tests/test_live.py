import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from voz_knowledge_mcp.crawler import VozCrawler, VozCrawlerError
from voz_knowledge_mcp.live import (
    _click_solve_async,
    RESULT_CHARS,
    BrowserSession,
    VIETNAM_TIME,
    LiveVoz,
    VerificationNeeded,
    heat,
    page_state,
    parse_count,
    parse_listing,
    parse_search_results,
    thread_url,
)
from voz_knowledge_mcp.parser import VozParser
from voz_knowledge_mcp.storage import ArchiveStore


HOME = """<html id="XF">
<h3 class="node-title"><a href="/f/may-tinh-xach-tay.47/">Máy tính xách tay</a></h3>
<h3 class="node-title"><a href="/f/dien-thoai-di-dong.76/">Điện thoại di động</a></h3>
<h3 class="node-title"><a href="/f/may-tinh-xach-tay.72/">Máy tính xách tay</a></h3></html>"""


def hit(path, box="/f/may-tinh-xach-tay.47/", extra="Chủ đề"):
    return f"""<div class="contentRow"><h3 class="contentRow-title"><a href="{path}"><span class="label">thắc mắc</span> Pin <em>laptop</em></a></h3>
    <div class="contentRow-snippet">pin trâu</div><div class="contentRow-minor"><a class="username">an</a> {extra}
    <time datetime="2026-12-18T18:40:33+0700"></time> <a href="{box}">Box</a></div></div>"""


def results(*rows):
    return f'<html id="XF" data-template="search_results">{"".join(rows)}</html>'


def listing(*rows):
    return "".join(
        f"""<div class="structItem structItem--thread"><div class="structItem-title"><a href="/t/{slug}/" data-tp-primary="on">{title}</a></div>
        <ul class="structItem-parts"><li class="structItem-startDate"><time datetime="{started}"></time></li><li><a href="/f/diem-bao.33/">Điểm báo</a></li></ul>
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


class FakeBrowser:
    def __init__(self, html="", error=None):
        self.html, self.error, self.urls = html, error, []

    def fetch(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.html


class LiveTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.crawler = VozCrawler(ArchiveStore(root / "a.sqlite"), root / "archive", reports_dir=root / "reports", delay_seconds=0)
        self.fetched = []

    def live(self, pages=None, browser=None):
        def fetch(_session, url):
            self.fetched.append(url)
            value = pages(url) if callable(pages) else (pages or {}).get(url)
            if value is None:
                raise VozCrawlerError(f"unexpected fetch {url}")
            return value

        patcher = patch.object(self.crawler, "_fetch", side_effect=fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        return LiveVoz(self.crawler, browser or FakeBrowser(error=VerificationNeeded("no browser")))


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
            results(hit("/t/a.1/post-77", extra="Bài viết #1.709"), hit("/t/b.2/", extra="Chủ đề Trả lời: 12"), hit("/t/a.1/"), hit("/u/x.1/"))
        )
        self.assertEqual([t["url"] for t in threads], ["https://voz.vn/t/a.1/", "https://voz.vn/t/b.2/"])
        self.assertEqual([m["post_number"] for m in threads[0]["matches"]], [1709, 1])
        self.assertEqual((threads[0]["title"], threads[0]["box_id"], threads[1]["replies"]), ("Pin laptop", "47", 12))

    def test_listing(self):
        row = parse_listing(listing(("a.1", "Tin", "31", "2K", "2026-12-23T18:44:22+0700", "2026-12-24T03:10:40+0700")))[0]
        self.assertEqual((row["title"], row["box"], row["replies"], row["views"]), ("Tin", "Điểm báo", 31, 2000))
        self.assertTrue(row["started_at"] and row["last_post_at"])

    def test_page_state(self):
        self.assertEqual(page_state(results()), "ready")
        self.assertEqual(page_state('<html id="XF" data-template="login"></html>'), "login")
        self.assertEqual(page_state("<html><script>window._cf_chl_opt={}</script></html>"), "challenge")
        self.assertEqual(page_state("<html></html>"), "challenge")


class ReviewFindingsTest(LiveTestCase):
    def post(self, body):
        html = f'<html id="XF"><article class="message" data-content="post-5"><div class="bbWrapper">{body}</div></article></html>'
        return VozParser().parse_thread_page(html, "https://voz.vn/t/a.1/").posts[0]

    def test_quoted_article_and_link_preview_stay_in_the_text(self):
        reply = '<blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="an" data-source="post: 1">câu hỏi</blockquote>'
        article = '<blockquote class="bbCodeBlock bbCodeBlock--quote" data-quote="" data-source=""><div>toàn văn bài báo</div></blockquote>'
        preview = '<div class="bbCodeBlock bbCodeBlock--unfurl" data-url="https://example.com/x">Tiêu đề tin</div>'
        view = self.live()._post_view("https://voz.vn/t/a.1/", self.post(reply + article + preview), 1000)
        self.assertEqual(view["text"], "toàn văn bài báo Tiêu đề tin https://example.com/x")
        self.assertEqual(view["replying_to"], "câu hỏi")

    def test_short_opinions_survive_and_bumps_do_not(self):
        live = self.live()
        for text in ("Đừng mua, màn xấu", "Pin tụt nhanh lắm", "Hay bị nóng máy", "Ngon", "Không"):
            self.assertFalse(live._is_noise(self.post(text)), text)
        for text in ("Hóng", "chấm.", "Thanks bác", "up up"):
            self.assertTrue(live._is_noise(self.post(text)), text)

    def test_username_with_a_number_is_not_the_post_number(self):
        row = hit("/t/a.1/post-9", extra="Bài viết #185").replace(">an<", ">Barbarian#1514<")
        self.assertEqual(parse_search_results(results(row))[0]["matches"][0]["post_number"], 185)

    def test_two_step_login_and_error_pages(self):
        self.assertEqual(page_state('<html id="XF" data-template="login_two_step"></html>'), "login")
        self.assertEqual(page_state('<html id="XF" data-template="error"></html>'), "error")

    def test_blocked_box_lookup_still_offers_web_search(self):
        self.assertTrue(self.live().search("pin", box="Android")["needs_web_search"])

    def test_blocked_threads_wait_for_the_user_only_once(self):
        browser = FakeBrowser(error=VerificationNeeded("chờ"))
        result = self.live(browser=browser).ask(urls=[f"https://voz.vn/t/a.{n}/" for n in range(3)])
        self.assertEqual((result["ok"], len(result["failed"]), len(browser.urls)), (False, 3, 1))

    def test_parallel_calls_share_one_wait_and_never_overlap(self):
        active, peak, calls = [], [], []

        def fetch(_self, url):
            active.append(url)
            peak.append(len(active))
            calls.append(url)
            time.sleep(0.2)
            active.pop()
            raise VerificationNeeded("chờ")

        errors = []

        def run():
            try:
                BrowserSession(self.crawler).fetch("https://voz.vn/search/")
            except VerificationNeeded as exc:
                errors.append(str(exc))

        with patch.object(BrowserSession, "_fetch", fetch):
            threads = [threading.Thread(target=run) for _ in range(3)]
            [thread.start() for thread in threads]
            [thread.join() for thread in threads]
        self.assertEqual((max(peak), len(calls), errors), (1, 1, ["chờ"] * 3))

    def test_long_urls_and_quotes_count_toward_the_size_limit(self):
        url = f"https://voz.vn/t/{'tieu-de-rat-dai-' * 8}.1/"
        quote = f'<blockquote class="bbCodeBlock" data-quote="an">{"trích dẫn " * 30}</blockquote>'
        live = self.live(lambda u: thread_page(int(u.partition("page-")[2] or 1), 40, text=quote + "Ý kiến ngắn"))
        size = sum(len(json.dumps(post, ensure_ascii=False, indent=2)) for post in live.read_pages(url)["posts"])
        self.assertLessEqual(size, RESULT_CHARS)

    def test_server_registers_live_tools_and_shows_error_text(self):
        import asyncio

        from mcp.server.mcpserver.exceptions import ToolError

        from voz_knowledge_mcp import server

        names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
        self.assertTrue({"ask_voz", "search_voz", "hot_threads", "read_voz_pages", "save_voz_report", "read_thread"} <= names)
        with patch.object(server, "_live", return_value=self.live()), self.assertRaisesRegex(ToolError, "Not a VOZ thread"):
            server.read_voz_pages("https://example.com/")


class SearchTest(LiveTestCase):
    def test_search_sends_filters_to_voz(self):
        browser = FakeBrowser(results(hit("/t/a.1/")))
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
        result = self.live(browser=FakeBrowser(results())).ask("zzz")
        self.assertEqual((result["ok"], result["threads"]), (True, []))
        self.assertIn("note", result)


class AskTest(LiveTestCase):
    def test_reads_first_matching_and_newest_pages(self):
        browser = FakeBrowser(results(hit("/t/a.1/post-85", extra="Bài viết #85")))
        live = self.live(lambda url: thread_page(int(url.partition("page-")[2] or 1), 30), browser)
        thread = live.ask("pin")["threads"][0]
        self.assertEqual(thread["pages_read"], [1, 5, 29, 30])
        self.assertIn("https://voz.vn/t/a.1/post-85", [post["link"] for post in thread["posts"]])
        self.assertEqual(self.crawler.store.count_posts("https://voz.vn/t/a.1/"), 80)

    def test_size_limit_keeps_opening_post_match_and_newest(self):
        browser = FakeBrowser(results(hit("/t/a.1/post-85", extra="Bài viết #85")))
        live = self.live(lambda url: thread_page(int(url.partition("page-")[2] or 1), 30, text="dài " * 600), browser)
        thread = live.ask("pin")["threads"][0]
        ids = [int(post["link"].rsplit("-", 1)[1]) for post in thread["posts"]]
        self.assertTrue({1, 85, 600} <= set(ids))
        self.assertEqual(ids, sorted(ids))
        self.assertGreater(thread["posts_omitted"], 0)
        self.assertLessEqual(sum(len(post["text"]) for post in thread["posts"]), RESULT_CHARS)

    def test_trade_boxes_are_read_last(self):
        browser = FakeBrowser(results(hit("/t/ban.1/", box="/f/may-tinh-xach-tay.72/"), hit("/t/hoi.2/")))
        live = self.live(lambda url: thread_page(1, 1), browser)
        self.assertEqual(live.ask("pin", max_threads=1)["threads"][0]["url"], "https://voz.vn/t/hoi.2/")

    def test_urls_skip_search_and_one_failure_keeps_the_rest(self):
        browser = FakeBrowser(error=VerificationNeeded("blocked"))
        live = self.live({"https://voz.vn/t/a.1/": thread_page(1, 1)}, browser)
        result = live.ask(urls=["https://voz.vn/t/a.1/page-2", "https://voz.vn/t/gone.2/"])
        self.assertEqual((result["ok"], result["threads_read"], result["failed"][0]["url"]), (True, 1, "https://voz.vn/t/gone.2/"))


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
        self.assertGreaterEqual(heat({"replies": 1, "views": 1, "started_at": "", "last_post_at": ""}, datetime.now(VIETNAM_TIME)), 0)

class FakePage:
    """A browser tab that shows the given pages in turn, one per content() call."""

    def __init__(self, url, *htmls):
        self.url, self.htmls, self.visits, self.closed = url, list(htmls), [], False

    def content(self):
        return self.htmls.pop(0) if len(self.htmls) > 1 else self.htmls[0]

    def goto(self, url, **_kwargs):
        self.url = url
        self.visits.append(url)

    def bring_to_front(self):
        pass

    def wait_for_timeout(self, _milliseconds):
        pass

    def close(self):
        self.closed = True


class BrowserTabTest(LiveTestCase):
    CHECK = "<html><script>window._cf_chl_opt={}</script></html>"

    def open(self, pages, new=None, wait=5, endpoint=""):
        context = SimpleNamespace(pages=pages, new_page=lambda: new or self.fail("opened another tab"))
        return BrowserSession(self.crawler, wait)._open(context, "https://voz.vn/t/a.1/", RuntimeError, endpoint)

    def test_blocked_thread_tab_is_reused(self):
        tab = FakePage("https://voz.vn/t/cu.9/", self.CHECK)
        with self.assertRaises(VerificationNeeded):
            self.open([tab], wait=0)
        self.assertFalse(tab.closed)

    def test_two_step_login_is_not_interrupted(self):
        code = '<html id="XF" data-template="login_two_step"></html>'
        tab = FakePage("about:blank", code, code, code, results())
        self.open([], new=tab)
        self.assertEqual(len(tab.visits), 2)  # The first load, then one reload after the login is complete.

    def test_click_solver_waits_for_a_real_check_that_does_not_pass_by_itself(self):
        opted_in = patch.dict(os.environ, {"VOZ_CAPTCHA_SOLVER": "click"})
        with opted_in, patch.object(BrowserSession, "_try_click_solve") as solve:
            self.open([], new=FakePage("about:blank", self.CHECK, results()), endpoint="http://127.0.0.1:9222")
            with patch("voz_knowledge_mcp.live.AUTO_PASS_SECONDS", 0):  # Still loading, so not a Cloudflare page.
                self.open([], new=FakePage("about:blank", "<html></html>", results()), endpoint="http://127.0.0.1:9222")
        solve.assert_not_called()

    def test_click_solver_only_touches_the_blocked_tab(self):
        used = []

        class Context:
            def __init__(self, value):
                self.value = value

            async def __aenter__(self):
                return self.value

            async def __aexit__(self, *_exc):
                pass

        def tab(url, html):
            async def content():
                return html

            return SimpleNamespace(url=url, content=content)

        def solver(page, **_kwargs):
            async def solve_captcha(**_kwargs):
                used.append(page)

            return Context(SimpleNamespace(solve_captcha=solve_captcha))

        url = "https://voz.vn/t/a.1/"
        ready, blocked = tab(url, results()), tab(url, self.CHECK)
        other = tab("https://voz.vn/t/b.2/", self.CHECK)
        pages = [other, ready, blocked]

        async def connect(*_args, **_kwargs):
            return SimpleNamespace(contexts=[SimpleNamespace(pages=pages)])

        playwright = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect))
        fakes = {
            "playwright.async_api": SimpleNamespace(async_playwright=lambda: Context(playwright)),
            "playwright_captcha": SimpleNamespace(
                CaptchaType=SimpleNamespace(CLOUDFLARE_INTERSTITIAL="i"), ClickSolver=solver, FrameworkType=SimpleNamespace(PLAYWRIGHT="p")
            ),
        }
        with patch.dict("sys.modules", fakes):
            self.assertTrue(asyncio.run(_click_solve_async("http://127.0.0.1:9222", url)))
            pages.remove(blocked)
            self.assertFalse(asyncio.run(_click_solve_async("http://127.0.0.1:9222", url)))
        self.assertEqual(used, [blocked])

    def test_click_solver_runs_once_when_opted_in(self):
        tab = FakePage("about:blank", self.CHECK, results())
        with patch.dict(os.environ, {"VOZ_CAPTCHA_SOLVER": "click"}), patch("voz_knowledge_mcp.live.AUTO_PASS_SECONDS", 0), patch.object(
            BrowserSession, "_try_click_solve", return_value=True
        ) as solve:
            html = self.open([], new=tab, endpoint="http://127.0.0.1:9222")
        solve.assert_called_once_with("http://127.0.0.1:9222", "https://voz.vn/t/a.1/")
        self.assertEqual(page_state(html), "ready")
        self.assertEqual(len(tab.visits), 2)  # Passing the check can land elsewhere, so the page is loaded again.

    def test_slow_click_solver_leaves_the_full_manual_wait(self):
        tab = FakePage("about:blank", self.CHECK)
        polls = []

        def user_passes_check(_milliseconds):
            polls.append(1)
            tab.htmls = [results()]

        tab.wait_for_timeout = user_passes_check
        with patch.dict(os.environ, {"VOZ_CAPTCHA_SOLVER": "click"}), patch("voz_knowledge_mcp.live.AUTO_PASS_SECONDS", 0), patch.object(
            BrowserSession, "_try_click_solve", side_effect=lambda *_: time.sleep(0.6)
        ):
            html = self.open([], new=tab, wait=0.5, endpoint="http://127.0.0.1:9222")
        self.assertEqual(page_state(html), "ready")
        self.assertEqual(len(polls), 1)

    def test_click_solver_is_cut_off_when_it_hangs(self):
        cancelled = threading.Event()

        async def hang(_endpoint, _url):
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()

        with patch("voz_knowledge_mcp.live._click_solve_async", hang), patch("voz_knowledge_mcp.live.CLICK_SOLVE_SECONDS", 0.1):
            self.assertFalse(BrowserSession(self.crawler, 1)._try_click_solve("http://127.0.0.1:9222", "https://voz.vn/t/a.1/"))
        self.assertTrue(cancelled.is_set())

    def test_click_solver_stays_off_by_default(self):
        tab = FakePage("about:blank", self.CHECK)
        with patch.dict(os.environ, {}, clear=True), patch.object(BrowserSession, "_try_click_solve") as solve:
            with self.assertRaises(VerificationNeeded):
                self.open([], new=tab, wait=0, endpoint="http://127.0.0.1:9222")
        solve.assert_not_called()

    def test_click_solver_failure_falls_back_without_raising(self):
        async def boom(_endpoint, _url):
            raise RuntimeError("no checkbox")

        with patch("voz_knowledge_mcp.live._click_solve_async", boom), self.assertLogs("voz_knowledge_mcp.live", "WARNING") as logs:
            self.assertFalse(BrowserSession(self.crawler, 1)._try_click_solve("http://127.0.0.1:9222", "https://voz.vn/t/a.1/"))
        self.assertIn("no checkbox", logs.output[0])

    def test_forum_error_page_is_not_an_empty_result(self):
        html = '<html id="XF" data-template="error"><div class="p-body-pageContent"><div class="blockMessage">Quá tải</div></div></html>'
        with self.assertRaisesRegex(VerificationNeeded, "Quá tải"):
            self.open([], new=FakePage("about:blank", html))


class SourceRuleTest(unittest.TestCase):
    def test_voz_dates_are_not_parsed_with_fromisoformat(self):
        # Python 3.10 rejects VOZ's "+0700" offset there, which silently breaks the ranking of active threads.
        for path in (Path(__file__).parents[1] / "voz_knowledge_mcp").glob("*.py"):
            self.assertNotIn(".fromisoformat(", path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
