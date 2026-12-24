import itertools
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import ArchiveTestCase
from voz_knowledge_mcp import idle_close
from voz_knowledge_mcp.browser_cdp import BrowserCdpManager, BrowserUnavailable

OURS = "http://127.0.0.1:5000"


class BrowserCdpManagerTest(ArchiveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.manager = BrowserCdpManager(self.root)

    def write_port_file(self) -> Path:
        path = self.manager.profile / "DevToolsActivePort"
        path.parent.mkdir(parents=True)
        path.write_text("5000\n/devtools/browser/ours", encoding="utf-8")
        return path

    def test_a_foreign_browser_on_the_same_port_is_ignored(self):
        self.write_port_file()
        for browser, expected in (("ours", True), ("other", False)):
            with self.subTest(browser), patch("voz_knowledge_mcp.idle_close.requests.get") as get:
                get.return_value.json.return_value = {"webSocketDebuggerUrl": f"ws://127.0.0.1:5000/devtools/browser/{browser}"}
                self.assertEqual(idle_close.active_browser(self.manager.profile) is not None, expected)

    def launch(self, answers, hidden=False, exit_code=None):
        with (
            patch("voz_knowledge_mcp.browser_cdp.active_browser", side_effect=answers),
            patch("voz_knowledge_mcp.browser_cdp.LAUNCH_SECONDS", 1),
            patch.object(self.manager, "_binary", return_value="cloak.exe"),
            patch.object(self.manager, "_hiding_enabled", return_value=hidden),
            patch("voz_knowledge_mcp.browser_cdp.subprocess.Popen") as popen,
            patch("voz_knowledge_mcp.browser_cdp.has_windows", return_value=True),
            patch("voz_knowledge_mcp.browser_cdp.take_lock", return_value=None),
            patch("voz_knowledge_mcp.browser_cdp.hidden_pid", return_value=42),
            patch("cloakbrowser.license.build_launch_env", return_value={"KEY": "ours"}),  # Would read the license key of whoever runs the tests.
        ):
            popen.return_value.pid = 42
            popen.return_value.poll.return_value = exit_code
            self.process = popen.return_value
            return self.manager.endpoint(), popen

    def test_a_slow_browser_is_not_forgotten(self):
        port_file = self.write_port_file()
        active = (OURS, "/devtools/browser/ours")
        url, popen = self.launch([None, None, active, active])
        self.assertEqual(url, OURS)
        self.assertEqual(popen.call_args.kwargs["env"], {"KEY": "ours"})  # The browser cannot find every license key by itself.
        self.assertTrue(port_file.exists())

    def test_running_browser_is_reused(self):
        self.launch([(OURS, "/devtools/browser/ours")])[1].assert_not_called()

    def test_a_browser_that_never_answers_is_reported(self):
        with self.assertRaisesRegex(BrowserUnavailable, "không phản hồi"):
            self.launch(itertools.repeat(None))
        self.process.terminate.assert_called_once()  # Nothing could show or close it later.

    def test_a_browser_that_exits_is_reported_at_once(self):
        with self.assertRaisesRegex(BrowserUnavailable, "mã lỗi 3"):
            self.launch(itertools.repeat(None), exit_code=3)

    def test_only_the_server_that_started_the_browser_hides_it(self):
        active = (OURS, "/devtools/browser/ours")
        for exit_code, ours in ((0, False), (None, True)):  # Code 0: another server's browser took over.
            with self.subTest(exit_code):
                _url, popen = self.launch([None, active, active], hidden=True, exit_code=exit_code)
                self.assertIn("--no-startup-window", popen.call_args.args[0])
                marker = self.manager.profile / idle_close.MARKER
                self.assertEqual(marker.exists() and json.loads(marker.read_text(encoding="utf-8")), ours and {"id": active[1], "pid": 42})

    def test_an_unusable_profile_folder_is_reported(self):
        with patch.object(self.manager, "_command", side_effect=PermissionError("denied")), self.assertRaisesRegex(BrowserUnavailable, "denied"):
            self.launch([None])

    def test_status_with_an_own_browser_needs_no_supported_platform(self):
        with patch.dict("os.environ", {"CLOAKBROWSER_BINARY_PATH": "missing.exe"}), patch("cloakbrowser.binary_info", side_effect=RuntimeError):
            self.assertFalse(self.manager.status()["ok"])

    def test_status_reports_an_unsupported_platform(self):
        unsupported = patch("cloakbrowser.binary_info", side_effect=RuntimeError("Windows ARM64"))
        with patch.dict("os.environ", {}, clear=True), unsupported, self.assertRaisesRegex(BrowserUnavailable, "ARM64"):
            self.manager.status()

    def test_a_failed_download_is_reported(self):
        with patch("cloakbrowser.ensure_binary", side_effect=OSError("offline")), self.assertRaisesRegex(BrowserUnavailable, "offline"):
            self.manager.install()

    def test_launch_command(self):
        for system, sandboxed in (("Windows", True), ("Darwin", True), ("Linux", False)):
            with self.subTest(system), patch("voz_knowledge_mcp.browser_cdp.platform.system", return_value=system):
                command = self.manager._command("cloak.exe")
            self.assertEqual("--no-sandbox" not in command, sandboxed)
            self.assertIn("--remote-debugging-address=127.0.0.1", command)
            self.assertIn("--fingerprint-timezone=Asia/Ho_Chi_Minh", command)
            self.assertIn("--lang=vi-VN", command)

    def test_the_browser_looks_like_the_same_computer_every_time(self):
        def seed():
            return [arg for arg in self.manager._command("cloak.exe") if arg.startswith("--fingerprint=")]

        self.assertEqual((len(seed()), seed()), (1, seed()))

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
        self.profile = self.manager.profile
        self.start("voz_knowledge_mcp.browser_cdp.platform.system", return_value="Windows")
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
        self.assertEqual(self.manager.endpoint(), OURS)
        self.assertLess(idle_close.idle_seconds(self.profile), 60)
        self.hide.assert_not_called()

    def test_a_window_the_user_closed_is_replaced_by_a_hidden_one(self):
        self.has_windows.return_value = False
        self.manager.endpoint()
        self.assertTrue(self.send.call_args.args[2]["background"])  # A foreground tab would take the keyboard.
        self.hide.assert_called_once_with(42)

    def test_only_one_watcher_is_started(self):
        self.manager.endpoint()
        self.lock.return_value = None  # Another watcher holds the lock.
        self.manager.endpoint()
        self.popen.assert_called_once()

    def test_login_hands_the_hidden_browser_to_the_user_for_good(self):
        self.manager.hand_to_user()
        self.show.assert_called_once_with(42)
        self.manager.endpoint()
        self.manager.conceal()
        self.hide.assert_not_called()
        self.popen.assert_not_called()

    def test_reveal_ignores_a_browser_we_did_not_hide(self):
        self.manager.reveal()
        self.show.assert_called_once_with(42)
        self.running = (OURS, "/devtools/browser/restarted-by-the-user")
        self.manager.reveal()
        self.show.assert_called_once()

    def test_window_can_be_kept_visible_by_setting(self):
        for value, hidden in (("", True), ("1", False)):
            with self.subTest(value), patch.dict("os.environ", {"VOZ_SHOW_BROWSER": value}):
                self.assertEqual(self.manager._hiding_enabled(), hidden)

    def test_a_hidden_browser_is_shown_once_the_setting_changes(self):
        with patch.dict("os.environ", {"VOZ_SHOW_BROWSER": "1"}):
            self.manager.endpoint()
        self.show.assert_called_once_with(42)
        self.manager.conceal()
        self.hide.assert_not_called()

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
