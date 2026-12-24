import contextlib
import itertools
import os
import threading
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from playwright.sync_api import Error as PlaywrightError

from tests.support import CrawlerTestCase, search_page
from voz_knowledge_mcp import live as live_module
from voz_knowledge_mcp.browser_cdp import BrowserUnavailable
from voz_knowledge_mcp.live import BrowserSession, UserAway, VerificationNeeded, VozError, click_check, page_state


class FakePage:
    """A browser tab that shows the given pages in turn, one per content() call. Its clock moves only while it waits."""

    def __init__(self, url, *htmls):
        self.url, self.htmls, self.closed = url, list(htmls), False
        self.visits: list[str] = []
        self.frames: list[Any] = []
        self.seconds = 0.0

    def content(self):
        return self.htmls.pop(0) if len(self.htmls) > 1 else self.htmls[0]

    def goto(self, url, **_kwargs):
        self.url = url
        self.visits.append(url)

    def bring_to_front(self):
        pass

    def wait_for_timeout(self, milliseconds):
        self.seconds += milliseconds / 1000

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
    def setUp(self) -> None:
        super().setUp()
        pause = patch.object(BrowserSession, "_pause", (0.0, ""))
        pause.start()
        self.addCleanup(pause.stop)
        self.manager = self.crawler.cdp_manager = MagicMock()  # No real browser.
        for name in ("playwright.sync_api.sync_playwright", "voz_knowledge_mcp.live.BrowserSession._connect"):
            patcher = patch(name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_nobody_is_asked_again_right_after_a_check_nobody_passed(self):
        session = BrowserSession(self.crawler)
        with patch.object(session, "_open", side_effect=UserAway("chờ bạn")) as opened:
            for _ in range(2):
                with self.assertRaisesRegex(VerificationNeeded, "chờ bạn"):
                    session.fetch("https://voz.vn/search/")
            opened.assert_called_once()
            with patch.dict(os.environ, {"VOZ_COOLDOWN_SECONDS": "0"}), patch.object(BrowserSession, "_pause", (0.0, "")):
                for _ in range(2):
                    with self.assertRaises(VerificationNeeded):
                        session.fetch("https://voz.vn/search/")
            self.assertEqual(opened.call_count, 3)

    def test_a_waiting_call_is_not_refused_for_another_pages_error(self):
        session, opened, results = BrowserSession(self.crawler), [], []
        first_is_open = threading.Event()

        def open_page(_context, url, _error_type):
            opened.append(url)
            if url == "vip":
                first_is_open.set()
                time.sleep(0.2)
                raise VozError("không có quyền")
            return "ok"

        def search():
            first_is_open.wait(5)
            results.append(session.fetch("tim"))

        with patch.object(session, "_open", side_effect=open_page):
            waiting = threading.Thread(target=search)
            waiting.start()
            with self.assertRaises(VozError):
                session.fetch("vip")
            waiting.join(5)
        self.assertEqual((opened, results), (["vip", "tim"], ["ok"]))

    def test_calls_give_up_on_a_browser_that_stays_busy(self):
        session = BrowserSession(self.crawler)
        with patch("voz_knowledge_mcp.live.BUSY_SECONDS", 0.05), patch.object(session, "_in_browser", return_value="ok"):
            with live_module._browser_lock:
                for use in (lambda: session.fetch("https://voz.vn/"), session.login):
                    with self.assertRaisesRegex(VerificationNeeded, "đang bận"):
                        use()
            self.assertEqual(session.fetch("https://voz.vn/"), "ok")

    def test_other_failures_do_not_pause_later_calls(self):
        session = BrowserSession(self.crawler)
        for error in (VerificationNeeded("VOZ báo lỗi: Quá tải"), PlaywrightError("closed"), BrowserUnavailable("offline")):
            with self.subTest(error), patch.object(session, "_open", side_effect=[error, "html"]):
                with self.assertRaises(VerificationNeeded):
                    session.fetch("https://voz.vn/search/")
                self.assertEqual(session.fetch("https://voz.vn/search/"), "html")

    def login(self, *htmls):
        session, tab = BrowserSession(self.crawler), FakePage("about:blank", *htmls)
        context: Any = SimpleNamespace(new_page=lambda: tab)
        self.manager.reset_mock()
        with patch.object(session, "_open"), patch("voz_knowledge_mcp.live.time.monotonic", side_effect=lambda: tab.seconds):
            result = session._login(context, RuntimeError)
        self.assertTrue(result["voz_open"])  # Search works again, whether or not the user logged in.
        return result["ok"], tab.closed, [call[0] for call in self.manager.method_calls]

    def test_login(self):
        guest, member = (f'<html id="XF" data-template="login" data-logged-in="{value}"></html>' for value in ("false", "true"))
        self.assertEqual(self.login(member), (True, True, []))
        self.assertEqual(self.login(guest, guest, member), (True, True, ["reveal", "conceal"]))
        self.assertEqual(self.login(guest), (False, False, ["reveal", "hand_to_user"]))  # Never hidden from someone still typing.

    def test_a_failed_login_keeps_the_pause_and_closes_its_tab(self):
        BrowserSession._pause = pause = (time.monotonic() + 100, "chờ")
        session = BrowserSession(self.crawler)
        with patch.object(session, "_open", side_effect=PlaywrightError("closed")), self.assertRaises(VerificationNeeded):
            session.login()
        self.assertEqual(BrowserSession._pause, pause)
        tab = MagicMock()
        tab.goto.side_effect = RuntimeError("offline")
        context: Any = SimpleNamespace(new_page=lambda: tab)
        with patch.object(session, "_open", side_effect=VozError("Quá tải")), self.assertRaisesRegex(RuntimeError, "offline"):
            session._login(context, RuntimeError)  # VOZ's own error page does not stop the login.
        tab.close.assert_called_once()

    def test_login_ends_the_pause_only_once_voz_opens(self):
        BrowserSession._pause = (time.monotonic() + 100, "chờ")
        session = BrowserSession(self.crawler)
        with patch.object(session, "_open", side_effect=UserAway("vẫn chặn")), self.assertRaises(UserAway):
            session.login()
        self.assertGreater(BrowserSession._pause[0], time.monotonic())
        self.login('<html id="XF" data-logged-in="true"></html>')
        self.assertEqual(BrowserSession._pause, (0.0, ""))

    def test_parallel_calls_share_one_wait_and_never_overlap(self):
        active, peak, calls = [], [], []

        def fetch(_self, _context, url, _error_type):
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

        with patch.object(BrowserSession, "_open", fetch):
            threads = [threading.Thread(target=run) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((max(peak), len(calls), errors), (1, 1, ["chờ"] * 3))


class BrowserTabTest(CrawlerTestCase):
    CHECK = "<html><script>window._cf_chl_opt={}</script></html>"

    def open(self, pages, new, wait=5):
        context: Any = SimpleNamespace(pages=pages, new_page=lambda: new)
        with patch("voz_knowledge_mcp.live.time.monotonic", side_effect=lambda: sum(tab.seconds for tab in [*pages, new])):
            return BrowserSession(self.crawler, wait)._open(context, "https://voz.vn/t/a.1/", RuntimeError)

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
                patch.object(manager, "reveal", side_effect=lambda calls=calls: calls.append("reveal")),
                patch.object(manager, "conceal", side_effect=lambda calls=calls: calls.append("conceal")),
            ):
                try:
                    self.open([], new=FakePage("about:blank", *htmls), wait=seconds)
                except VerificationNeeded:
                    self.assertEqual(name, "nobody comes")
                self.assertEqual(calls, expected)

    def test_endless_checks_give_up(self):
        with self.assertRaisesRegex(UserAway, "liên tục"):
            self.open([], new=FakePage("about:blank", *[self.CHECK, search_page()] * 50))

    def test_two_step_login_is_not_interrupted(self):
        code = '<html id="XF" data-template="login_two_step"></html>'
        tab = FakePage("about:blank", code, code, code, search_page())
        self.open([], new=tab, wait=60)
        self.assertEqual(len(tab.visits), 2)  # The first load, then one reload after the login is complete.

    def click(self, *htmls, clicks=None, env=None, wait=5):
        """Open a tab and return how often the check was clicked and how often the window was shown."""
        tab = FakePage("about:blank", *htmls)
        manager = self.crawler.cdp_manager
        with (
            patch.dict(os.environ, env or {}, clear=True),
            patch("voz_knowledge_mcp.live.click_check", side_effect=clicks, return_value=True) as clicked,
            patch.object(manager, "reveal") as reveal,
            patch.object(manager, "conceal"),
            contextlib.suppress(UserAway),
        ):
            self.open([], new=tab, wait=wait)
        return clicked.call_count, reveal.call_count

    def test_a_check_that_passes_by_itself_is_not_clicked(self):
        for seconds in (1, 7):  # On VOZ, CloakBrowser took up to 7 seconds. Anything earlier flashed the window for nothing.
            with self.subTest(seconds):
                self.assertEqual(self.click(*[self.CHECK] * seconds, search_page()), (0, 0))

    def test_only_a_cloudflare_check_is_clicked(self):
        self.assertEqual(self.click("<html></html>"), (0, 1))  # Still loading, so not a Cloudflare page.

    def test_the_user_is_asked_only_after_the_clicks_failed(self):
        self.assertEqual(self.click(self.CHECK), (2, 1))

    def test_a_click_that_works_never_shows_the_window(self):
        self.assertEqual(self.click(*[self.CHECK] * 12, search_page()), (1, 0))

    def test_a_missing_checkbox_does_not_block_forever(self):
        clicked, revealed = self.click(self.CHECK, clicks=itertools.repeat(False))
        self.assertGreater(clicked, 2)
        self.assertEqual(revealed, 1)

    def test_a_failed_click_falls_back_without_raising(self):
        with self.assertLogs("voz_knowledge_mcp.live", "WARNING"):
            self.assertEqual(self.click(self.CHECK, clicks=RuntimeError("frame was detached"))[1], 1)

    def test_clicking_can_be_turned_off(self):
        self.assertEqual(self.click(self.CHECK, env={"VOZ_CAPTCHA_SOLVER": "off"}), (0, 1))

    def test_click_lands_on_the_checkbox(self):
        def frame(url, box):
            return SimpleNamespace(url=url, frame_element=lambda: SimpleNamespace(bounding_box=lambda: box))

        box = {"x": 100, "y": 200, "width": 300, "height": 60}
        mouse = MagicMock()
        page: Any = SimpleNamespace(_original=True, mouse=mouse, frames=[frame("https://voz.vn/challenges.cloudflare.com", box)])
        self.assertFalse(click_check(page))
        page.frames.append(frame("https://challenges.cloudflare.com/turnstile", None))  # Not drawn yet.
        self.assertFalse(click_check(page))
        page.frames.append(frame("https://challenges.cloudflare.com/turnstile", box))
        self.assertTrue(click_check(page))
        mouse.click.assert_called_once_with(128, 230)

        del page._original  # A fresh tab gets the human-like mouse, once.
        with patch("cloakbrowser.human.patch_page", side_effect=lambda tab, _config: setattr(tab, "_original", True)) as humanize:
            click_check(page)
            click_check(page)
        humanize.assert_called_once()

    def test_forum_error_page_is_not_an_empty_result(self):
        html = '<html id="XF" data-template="error"><div class="p-body-pageContent"><div class="blockMessage">Quá tải</div></div></html>'
        with self.assertRaisesRegex(VerificationNeeded, "Quá tải"):
            self.open([], new=FakePage("about:blank", html))


if __name__ == "__main__":
    unittest.main()
