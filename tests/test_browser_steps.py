import asyncio
import re
import unittest
from pathlib import Path

from voz_knowledge_mcp import server
from voz_knowledge_mcp.crawler import NEEDS_BROWSER
from voz_knowledge_mcp.live import ARCHIVE_STEPS, FOUND_STEPS, NOT_FOUND_STEPS, NOT_IN_BOX_STEPS, SEARCH_STEPS
from voz_knowledge_mcp.models import SearchResult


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

    def test_web_search_comes_before_chrome_everywhere(self):
        readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
        texts = {name: self.texts[name] for name in ("instructions", "search_voz", "SEARCH_STEPS")}
        texts["README"] = readme.partition("\n## Vì sao cần chỉ mục tiêu đề?\n")[2].partition("\n## ")[0]
        for name, text in texts.items():
            with self.subTest(name):
                self.assertLess(text.lower().index("web search"), text.index("Claude in Chrome"))

    def test_search_texts_name_only_fields_and_tools_that_exist(self):
        # A renamed field that a text still names sends the AI client looking for nothing.
        tools = asyncio.run(server.mcp.list_tools())
        known = {tool.name for tool in tools} | {name for tool in tools for name in tool.input_schema["properties"]} | set(SearchResult.__annotations__)
        known |= {"tabs_context_mcp"}  # Of Claude in Chrome.
        steps = {"steps": " ".join((ARCHIVE_STEPS, FOUND_STEPS, NOT_FOUND_STEPS, NOT_IN_BOX_STEPS))}
        for name, text in {**self.texts, **steps}.items():
            with self.subTest(name):
                self.assertEqual(set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", text)) - known, set())


if __name__ == "__main__":
    unittest.main()
