import asyncio
import os
import threading
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from tests.support import CrawlerTestCase, search_page
from voz_knowledge_mcp.live import BrowserSession, VerificationNeeded, _click_solve_async, page_state


class FakePage:
    """A browser tab that shows the given pages in turn, one per content() call."""

    def __init__(self, url, *htmls):
        self.url, self.htmls, self.closed = url, list(htmls), False
        self.visits: list[str] = []
        self.waits = 0
        self.after_wait: list[str] | None = None  # What the tab shows once the user has had time to act.

    def content(self):
        return self.htmls.pop(0) if len(self.htmls) > 1 else self.htmls[0]

    def goto(self, url, **_kwargs):
        self.url = url
        self.visits.append(url)

    def bring_to_front(self):
        pass

    def wait_for_timeout(self, _milliseconds):
        self.waits += 1
        self.htmls = self.after_wait or self.htmls

    def close(self):
        self.closed = True


class PageStateTest(unittest.TestCase):
    def test_page_state(self):
        self.assertEqual(page_state(search_page()), "ready")
        self.assertEqual(page_state('<html id="XF" data-template="login"></html>'), "login")
        self.assertEqual(page_state("<html><script>window._cf_chl_opt={}</script></html>"), "challenge")
        self.assertEqual(page_state("<html></html>"), "challenge")

    def test_two_step_login_and_error_pages(self):
        self.assertEqual(page_state('<html id="XF" data-template="login_two_step"></html>'), "login")
        self.assertEqual(page_state('<html id="XF" data-template="error"></html>'), "error")


class SharedWindowTest(CrawlerTestCase):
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
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((max(peak), len(calls), errors), (1, 1, ["chờ"] * 3))


class BrowserTabTest(CrawlerTestCase):
    CHECK = "<html><script>window._cf_chl_opt={}</script></html>"

    def open(self, pages, new=None, wait=5, endpoint=""):
        context: Any = SimpleNamespace(pages=pages, new_page=lambda: new or self.fail("opened another tab"))
        return BrowserSession(self.crawler, wait)._open(context, "https://voz.vn/t/a.1/", RuntimeError, endpoint)

    def test_another_servers_blocked_tab_is_left_alone(self):
        other, own = FakePage("https://voz.vn/t/cu.9/", self.CHECK), FakePage("about:blank", self.CHECK)
        with self.assertRaises(VerificationNeeded):
            self.open([other], new=own, wait=0)
        self.assertEqual((other.visits, other.closed, own.closed), ([], False, True))

    def test_window_is_shown_only_when_the_user_is_needed(self):
        login = '<html id="XF" data-template="login"></html>'
        cases: tuple[tuple[str, int, list[str], list[str]], ...] = (
            ("passes by itself", 5, [self.CHECK, search_page()], []),
            ("login", 5, [login, search_page()], ["reveal", "conceal"]),
            ("nobody comes", 0, [self.CHECK], ["reveal", "conceal"]),
        )
        for name, seconds, htmls, expected in cases:
            calls: list[str] = []
            manager = self.crawler.cdp_manager
            with (
                self.subTest(name),
                patch.object(manager, "reveal", side_effect=lambda _url, calls=calls: calls.append("reveal")),
                patch.object(manager, "conceal", side_effect=lambda _url, calls=calls: calls.append("conceal")),
            ):
                try:
                    self.open([], new=FakePage("about:blank", *htmls), wait=seconds)
                except VerificationNeeded:
                    self.assertEqual(name, "nobody comes")
                self.assertEqual(calls, expected)

    def test_two_step_login_is_not_interrupted(self):
        code = '<html id="XF" data-template="login_two_step"></html>'
        tab = FakePage("about:blank", code, code, code, search_page())
        self.open([], new=tab)
        self.assertEqual(len(tab.visits), 2)  # The first load, then one reload after the login is complete.

    def test_click_solver_waits_for_a_real_check_that_does_not_pass_by_itself(self):
        opted_in = patch.dict(os.environ, {"VOZ_CAPTCHA_SOLVER": "click"})
        with opted_in, patch.object(BrowserSession, "_try_click_solve") as solve:
            self.open([], new=FakePage("about:blank", self.CHECK, search_page()), endpoint="http://127.0.0.1:9222")
            with patch("voz_knowledge_mcp.live.AUTO_PASS_SECONDS", 0):  # Still loading, so not a Cloudflare page.
                self.open([], new=FakePage("about:blank", "<html></html>", search_page()), endpoint="http://127.0.0.1:9222")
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
        ready, blocked = tab(url, search_page()), tab(url, self.CHECK)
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
        tab = FakePage("about:blank", self.CHECK, search_page())
        with patch.dict(os.environ, {"VOZ_CAPTCHA_SOLVER": "click"}), patch("voz_knowledge_mcp.live.AUTO_PASS_SECONDS", 0), patch.object(
            BrowserSession, "_try_click_solve", return_value=True
        ) as solve:
            html = self.open([], new=tab, endpoint="http://127.0.0.1:9222")
        solve.assert_called_once_with("http://127.0.0.1:9222", "https://voz.vn/t/a.1/")
        self.assertEqual(page_state(html), "ready")
        self.assertEqual(len(tab.visits), 2)  # Passing the check can land elsewhere, so the page is loaded again.

    def test_slow_click_solver_leaves_the_full_manual_wait(self):
        tab = FakePage("about:blank", self.CHECK)
        tab.after_wait = [search_page()]
        with patch.dict(os.environ, {"VOZ_CAPTCHA_SOLVER": "click"}), patch("voz_knowledge_mcp.live.AUTO_PASS_SECONDS", 0), patch.object(
            BrowserSession, "_try_click_solve", side_effect=lambda *_: time.sleep(0.6)
        ):
            html = self.open([], new=tab, wait=0.5, endpoint="http://127.0.0.1:9222")
        self.assertEqual(page_state(html), "ready")
        self.assertEqual(tab.waits, 1)

    def test_click_solver_is_cut_off_when_it_hangs(self):
        cancelled = threading.Event()

        async def hang(_endpoint, _url):
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()

        with (
            patch("voz_knowledge_mcp.live._click_solve_async", hang),
            patch("voz_knowledge_mcp.live.CLICK_SOLVE_SECONDS", 0.1),
            self.assertLogs("voz_knowledge_mcp.live", "WARNING"),
        ):
            self.assertFalse(BrowserSession(self.crawler, 1)._try_click_solve("http://127.0.0.1:9222", "https://voz.vn/t/a.1/"))
        self.assertTrue(cancelled.is_set())

    def test_click_solver_stays_off_by_default(self):
        tab = FakePage("about:blank", self.CHECK)
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(BrowserSession, "_try_click_solve") as solve,
            self.assertRaises(VerificationNeeded),
        ):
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


if __name__ == "__main__":
    unittest.main()
