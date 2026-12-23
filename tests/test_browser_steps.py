import asyncio
import unittest

from voz_knowledge_mcp import server
from voz_knowledge_mcp.crawler import NEEDS_BROWSER
from voz_knowledge_mcp.live import SEARCH_STEPS


class BrowserStepsTest(unittest.TestCase):
    """Every text that sends the AI client to a browser: it may read only one of them."""

    def setUp(self) -> None:
        described = {tool.name: tool.description or "" for tool in asyncio.run(server.mcp.list_tools())}
        self.texts = {name: text for name, text in described.items() if "Claude in Chrome" in text}
        self.texts |= {"instructions": server.mcp.instructions or "", "SEARCH_STEPS": SEARCH_STEPS, "NEEDS_BROWSER": NEEDS_BROWSER}
        self.assertIn("search_voz", self.texts)

    def test_deferred_chrome_tools_are_loaded_first(self):
        # Told only "if you have the tools", clients took tools that were not loaded yet as missing and searched the web.
        for name, text in self.texts.items():
            with self.subTest(name):
                self.assertRegex(text, r"Claude in Chrome[\s\S]*\bload[\s\S]*\bdeferred|Claude in Chrome[\s\S]*\bdeferred[\s\S]*\bload")
                self.assertNotIn("If you have the Claude in Chrome tools", text)

    def test_the_built_in_browser_is_ruled_out(self):
        # The Claude app also has its own browser, which VOZ's Cloudflare check blocks. Clients opened it instead of Chrome.
        for name, text in self.texts.items():
            with self.subTest(name):
                self.assertRegex(text, r"(?i)\b(?:not|never)\b[^.]*\bbuilt-in browser\b")


if __name__ == "__main__":
    unittest.main()
