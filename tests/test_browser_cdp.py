import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import ArchiveTestCase
from voz_knowledge_mcp import idle_close
from voz_knowledge_mcp.browser_cdp import BrowserCdpManager

OURS = "http://127.0.0.1:5000"


class BrowserCdpManagerTest(ArchiveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.manager = BrowserCdpManager(self.root)
        self.spec = self.manager.specs[0]

    def write_port_file(self) -> Path:
        path = self.manager._profile_dir(self.spec) / "DevToolsActivePort"
        path.parent.mkdir(parents=True)
        path.write_text("5000\n/devtools/browser/ours", encoding="utf-8")
        return path

    def test_configured_urls_win_before_auto_launch_defaults(self):
        env = {"VOZ_BROWSER_CDP_URLS": "http://127.0.0.1:9001,http://127.0.0.1:9002", "VOZ_CHROME_CDP_URL": "http://127.0.0.1:9003"}
        with patch.dict("os.environ", env, clear=True), patch.object(self.manager, "_is_installed", return_value=True):
            urls = self.manager.cdp_urls(auto_launch=False)
        self.assertEqual(urls, ["http://127.0.0.1:9001", "http://127.0.0.1:9002", "http://127.0.0.1:9003"])

    def test_auto_launch_adds_installed_browser_defaults(self):
        with (
            patch.dict("os.environ", {"VOZ_BROWSER_CDP_LAUNCH_WAIT": "0"}, clear=True),
            patch.object(self.manager, "_is_installed", side_effect=lambda spec: spec.name in {"chrome", "brave"}),
            patch.object(self.manager, "_launch", return_value=True),
        ):
            self.assertEqual(self.manager.cdp_urls(auto_launch=True), ["http://127.0.0.1:9223", "http://127.0.0.1:9222"])

    def test_auto_launch_can_be_disabled(self):
        with patch.dict("os.environ", {"VOZ_AUTO_LAUNCH_BROWSERS": "0"}, clear=True), patch.object(self.manager, "_is_installed", return_value=True):
            self.assertEqual(self.manager.cdp_urls(auto_launch=True), [])

    def test_active_url_ignores_a_foreign_browser_on_the_same_port(self):
        self.write_port_file()
        for browser, expected in (("ours", OURS), ("other", None)):
            with self.subTest(browser), patch("voz_knowledge_mcp.idle_close.requests.get") as get:
                get.return_value.json.return_value = {"webSocketDebuggerUrl": f"ws://127.0.0.1:5000/devtools/browser/{browser}"}
                self.assertEqual(self.manager._active_url(self.spec), expected)

    def test_a_slow_browser_is_not_forgotten(self):
        port_file = self.write_port_file()
        with (
            patch.object(self.manager, "_active_url", side_effect=[None, OURS]),
            patch.object(self.manager, "_windows_exe", return_value=Path("chrome.exe")),
            patch("voz_knowledge_mcp.browser_cdp.platform.system", return_value="Windows"),
            patch("voz_knowledge_mcp.browser_cdp.subprocess.Popen"),
        ):
            self.assertTrue(self.manager._launch(self.spec))
        self.assertTrue(port_file.exists())

    def test_a_browser_that_never_answers_is_not_left_running(self):
        with (
            patch.object(self.manager, "_active_url", return_value=None),
            patch.object(self.manager, "_windows_exe", return_value=Path("chrome.exe")),
            patch("voz_knowledge_mcp.browser_cdp.platform.system", return_value="Windows"),
            patch("voz_knowledge_mcp.browser_cdp.time.monotonic", side_effect=[0, 1, 99]),
            patch("voz_knowledge_mcp.browser_cdp.subprocess.Popen") as popen,
        ):
            popen.return_value.poll.return_value = None
            self.assertFalse(self.manager._launch(self.spec))
        popen.return_value.terminate.assert_called_once()

    def test_running_browser_is_reused_on_macos(self):
        with (
            patch.object(self.manager, "_active_url", return_value=OURS),
            patch("voz_knowledge_mcp.browser_cdp.platform.system", return_value="Darwin"),
            patch("voz_knowledge_mcp.browser_cdp.Path.exists", return_value=True),
            patch("voz_knowledge_mcp.browser_cdp.subprocess.Popen") as popen,
        ):
            self.assertTrue(self.manager._launch(self.spec))
        popen.assert_not_called()

    def test_proxy_settings_do_not_capture_localhost(self):
        with patch.dict("os.environ", {"HTTP_PROXY": "http://proxy:1", "NO_PROXY": "intranet"}, clear=True):
            BrowserCdpManager(self.root)
            self.assertEqual(os.environ["NO_PROXY"], "intranet,127.0.0.1")
        with patch.dict("os.environ", {}, clear=True):
            BrowserCdpManager(self.root)
            self.assertNotIn("NO_PROXY", os.environ)


class HiddenBrowserTest(ArchiveTestCase):
    """A running browser that we hid, with process id 42. No real window or process is touched."""

    def setUp(self) -> None:
        super().setUp()
        self.manager = BrowserCdpManager(self.root)
        self.spec = self.manager.specs[0]
        self.profile = self.manager._profile_dir(self.spec)
        self.profile.mkdir(parents=True)
        self.marker = self.profile / idle_close.MARKER
        self.marker.write_text(json.dumps({"id": "/devtools/browser/ours", "pid": 42}), encoding="utf-8")
        self.running: tuple[str, str] | None = (OURS, "/devtools/browser/ours")
        for name in ("idle_close.active_browser", "browser_cdp.active_browser"):
            self.start(f"voz_knowledge_mcp.{name}", side_effect=lambda _profile: self.running)
        self.hide = self.start("voz_knowledge_mcp.browser_cdp.hide_windows", return_value=1)
        self.show = self.start("voz_knowledge_mcp.browser_cdp.show_windows", return_value=1)
        self.has_windows = self.start("voz_knowledge_mcp.browser_cdp.has_windows", return_value=True)
        self.send = self.start("voz_knowledge_mcp.browser_cdp.send_command")
        self.popen = self.start("voz_knowledge_mcp.browser_cdp.subprocess.Popen")
        self.lock = self.start("voz_knowledge_mcp.browser_cdp.take_lock")

    def start(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def age(self, seconds):
        os.utime(self.marker, (time.time() - seconds,) * 2)

    def test_reuse_counts_as_use_and_never_hides_a_window_the_user_is_working_in(self):
        self.age(500)
        self.assertTrue(self.manager._launch(self.spec, hidden=True))
        self.assertLess(idle_close.idle_seconds(self.profile), 60)
        self.hide.assert_not_called()

    def test_a_window_the_user_closed_is_replaced_by_a_hidden_one(self):
        self.has_windows.return_value = False
        self.manager._launch(self.spec, hidden=True)
        self.assertTrue(self.send.call_args.args[2]["background"])  # A foreground tab would take the keyboard.
        self.hide.assert_called_once_with(42)

    def test_only_one_watcher_is_started(self):
        self.manager._launch(self.spec, hidden=True)
        self.lock.return_value = None  # Another watcher holds the lock.
        self.manager._launch(self.spec, hidden=True)
        self.popen.assert_called_once()

    def test_setup_hands_the_hidden_browser_to_the_user_for_good(self):
        self.manager._launch(self.spec)
        self.show.assert_called_once_with(42)
        self.manager._launch(self.spec, hidden=True)
        self.manager.conceal(OURS)
        self.hide.assert_not_called()
        self.popen.assert_not_called()

    def test_reveal_ignores_a_browser_we_did_not_hide(self):
        self.manager.reveal(OURS)
        self.show.assert_called_once_with(42)
        self.manager.reveal("http://127.0.0.1:9222")
        self.running = (OURS, "/devtools/browser/restarted-by-the-user")
        self.manager.reveal(OURS)
        self.show.assert_called_once()

    def test_window_can_be_kept_visible_by_setting(self):
        with patch("voz_knowledge_mcp.browser_cdp.platform.system", return_value="Windows"):
            for value, hidden in (("", True), ("1", False)):
                with self.subTest(value), patch.dict("os.environ", {"VOZ_SHOW_BROWSER": value}):
                    self.assertEqual(self.manager._hiding_enabled(), hidden)

    def test_browser_is_closed_only_when_idle(self):
        def close(_profile):
            self.running = None

        for idle, closed in ((500, 0), (700, 1)):
            self.running = (OURS, "/devtools/browser/ours")
            self.age(idle)
            waits = iter([None] * 5)

            def pause(_seconds, waits=waits):
                if next(waits, "end") == "end":
                    self.running = None

            with (
                self.subTest(idle),
                patch.object(idle_close, "close_browser", side_effect=close) as closing,
                patch("voz_knowledge_mcp.idle_close.time.sleep", pause),
            ):
                idle_close.watch(self.profile, 600)
            self.assertEqual(closing.call_count, closed)


if __name__ == "__main__":
    unittest.main()
