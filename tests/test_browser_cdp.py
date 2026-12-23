import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import ArchiveTestCase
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
            with self.subTest(browser), patch("voz_knowledge_mcp.browser_cdp.requests.get") as get:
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


if __name__ == "__main__":
    unittest.main()
