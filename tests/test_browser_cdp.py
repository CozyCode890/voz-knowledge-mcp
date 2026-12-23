import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voz_knowledge_mcp.browser_cdp import BrowserCdpManager
from voz_knowledge_mcp.crawler import VozCrawler
from voz_knowledge_mcp.storage import ArchiveStore


class BrowserCdpManagerTest(unittest.TestCase):
    def test_configured_urls_win_before_auto_launch_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = BrowserCdpManager(Path(tmp))
            env = {
                "VOZ_BROWSER_CDP_URLS": "http://127.0.0.1:9001,http://127.0.0.1:9002",
                "VOZ_CHROME_CDP_URL": "http://127.0.0.1:9003",
            }

            with patch.dict("os.environ", env, clear=True), patch.object(manager, "_is_installed", return_value=True):
                self.assertEqual(
                    manager.cdp_urls(auto_launch=False),
                    [
                        "http://127.0.0.1:9001",
                        "http://127.0.0.1:9002",
                        "http://127.0.0.1:9003",
                    ],
                )

    def test_auto_launch_adds_installed_browser_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = BrowserCdpManager(Path(tmp))

            def is_installed(spec):
                return spec.name in {"chrome", "brave"}

            with patch.dict("os.environ", {}, clear=True), patch.object(manager, "_is_installed", side_effect=is_installed), patch.object(manager, "_launch", return_value=True):
                self.assertEqual(
                    manager.cdp_urls(auto_launch=True),
                    ["http://127.0.0.1:9223", "http://127.0.0.1:9222"],
                )

    def test_auto_launch_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = BrowserCdpManager(Path(tmp))

            with patch.dict("os.environ", {"VOZ_AUTO_LAUNCH_BROWSERS": "0"}, clear=True), patch.object(manager, "_is_installed", return_value=True):
                self.assertEqual(manager.cdp_urls(auto_launch=True), [])

    def test_active_url_ignores_a_foreign_browser_on_the_same_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = BrowserCdpManager(Path(tmp))
            spec = manager.specs[0]
            profile = manager._profile_dir(spec)
            profile.mkdir(parents=True)
            (profile / "DevToolsActivePort").write_text("5000\n/devtools/browser/ours", encoding="utf-8")

            with patch("voz_knowledge_mcp.browser_cdp.requests.get") as get:
                get.return_value.json.return_value = {"webSocketDebuggerUrl": "ws://127.0.0.1:5000/devtools/browser/ours"}
                self.assertEqual(manager._active_url(spec), "http://127.0.0.1:5000")
                get.return_value.json.return_value = {"webSocketDebuggerUrl": "ws://127.0.0.1:5000/devtools/browser/other"}
                self.assertIsNone(manager._active_url(spec))

    def test_a_slow_browser_is_not_forgotten(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = BrowserCdpManager(Path(tmp))
            spec = manager.specs[0]
            port_file = manager._profile_dir(spec) / "DevToolsActivePort"
            port_file.parent.mkdir(parents=True)
            port_file.write_text("5000\n/devtools/browser/ours", encoding="utf-8")
            with patch.object(manager, "_active_url", side_effect=[None, "http://127.0.0.1:5000"]), patch.object(
                manager, "_windows_exe", return_value=Path("chrome.exe")
            ), patch("voz_knowledge_mcp.browser_cdp.platform.system", return_value="Windows"), patch(
                "voz_knowledge_mcp.browser_cdp.subprocess.Popen"
            ):
                self.assertTrue(manager._launch(spec))
            self.assertTrue(port_file.exists())

    def test_running_browser_is_reused_on_macos(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = BrowserCdpManager(Path(tmp))
            with patch.object(manager, "_active_url", return_value="http://127.0.0.1:5000"), patch(
                "voz_knowledge_mcp.browser_cdp.platform.system", return_value="Darwin"
            ), patch("voz_knowledge_mcp.browser_cdp.Path.exists", return_value=True), patch(
                "voz_knowledge_mcp.browser_cdp.subprocess.Popen"
            ) as popen:
                self.assertTrue(manager._launch(manager.specs[0]))
            popen.assert_not_called()

    def test_proxy_settings_do_not_capture_localhost(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HTTP_PROXY": "http://proxy:1", "NO_PROXY": "intranet"}
            with patch.dict("os.environ", env, clear=True):
                BrowserCdpManager(Path(tmp))
                self.assertEqual(os.environ["NO_PROXY"], "intranet,127.0.0.1")
            with patch.dict("os.environ", {}, clear=True):
                BrowserCdpManager(Path(tmp))
                self.assertNotIn("NO_PROXY", os.environ)

    def test_crawler_launches_one_browser_not_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawler = VozCrawler(ArchiveStore(Path(tmp) / "archive.sqlite"), Path(tmp) / "archive")
            manager = crawler.cdp_manager
            with patch.dict("os.environ", {"VOZ_BROWSER_CDP_LAUNCH_WAIT": "0"}, clear=True), patch.object(
                manager, "_is_installed", return_value=True
            ), patch.object(manager, "_launch", return_value=True) as launch:
                self.assertEqual(len(crawler._browser_cdp_urls()), 1)
            self.assertEqual(launch.call_count, 1)


if __name__ == "__main__":
    unittest.main()
