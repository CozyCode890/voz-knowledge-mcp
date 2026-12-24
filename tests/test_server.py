import asyncio
import json
import re
import unittest
from typing import Any, get_args
from unittest.mock import patch

from mcp.client.client import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.server.mcpserver.exceptions import ToolError

from tests.support import LiveTestCase, voz_page
from voz_knowledge_mcp import server
from voz_knowledge_mcp.crawler import VozCrawlerError
from voz_knowledge_mcp.models import SearchResult, SearchSort

THREAD = "https://voz.vn/t/a.1/"


def call(name: str, /, **arguments: Any) -> Any:
    return asyncio.run(server.mcp.call_tool(name, arguments))


class ToolSchemaTest(unittest.TestCase):
    """What an AI client is told it may send."""

    def setUp(self) -> None:
        self.tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}

    def allowed(self, tool: str, parameter: str) -> list[dict[str, Any]]:
        """The JSON types a parameter accepts, with 'or null' unwrapped."""
        schema = self.tools[tool].input_schema["properties"][parameter]
        options: list[dict[str, Any]] = schema.get("anyOf", [schema])
        return options

    def test_every_tool_is_registered(self):
        expected = {
            "ask_voz", "search_voz", "hot_threads", "read_voz_pages", "save_voz_report", "read_thread", "summarize_thread", "search_archive",
            "search_archive_grouped", "extract_links", "crawl_threads", "build_thread_packet", "topic_digest",
            "read_skill",
        }  # fmt: skip
        self.assertEqual(set(self.tools), expected)

    def test_every_number_must_be_positive(self):
        # SQLite reads LIMIT -1 as "everything", and max_pages=0 used to read the whole thread.
        checked = 0
        for name, tool in self.tools.items():
            for parameter in tool.input_schema["properties"]:
                for schema in self.allowed(name, parameter):
                    if schema.get("type") == "integer":
                        checked += 1
                        self.assertEqual(schema.get("exclusiveMinimum"), 0, f"{name}.{parameter}")
        self.assertGreater(checked, 0)

    def test_choices_are_listed(self):
        self.assertEqual(self.allowed("search_voz", "sort")[0]["enum"], list(get_args(SearchSort)))

    def test_no_tool_offers_a_browser_mode(self):
        self.assertEqual([name for name, tool in self.tools.items() if "mode" in tool.input_schema["properties"]], [])

    def test_results_are_not_sent_twice(self):
        # An output schema makes MCP send a structured copy next to the text, doubling the size.
        self.assertEqual([name for name, tool in self.tools.items() if tool.output_schema], [])


class SkillTest(unittest.TestCase):
    NAMES = ("diem-tin", "nghien-cuu-sau", "rut-kinh-nghiem", "tu-van-mua")

    def test_a_client_can_list_and_read_every_skill(self):
        async def fetch() -> dict[str, bytes]:
            async with Client(server.mcp, extensions=[SkillsClientExtension()]) as client:
                skills = client.extension(SkillsClientExtension)
                # read_file also checks the size and SHA-256 digest that the server listed.
                return {skill.name: (await skills.read_file(skill, skill.uri)).content for skill in (await skills.list_skills()).skills}

        served = asyncio.run(fetch())
        self.assertEqual(sorted(served), list(self.NAMES))
        for name, content in served.items():
            self.assertEqual(call("read_skill", name=name).content[0].text, content.decode("utf-8"))

    def test_clients_without_skills_are_told_when_to_read_one(self):
        tool = next(tool for tool in asyncio.run(server.mcp.list_tools()) if tool.name == "read_skill")
        self.assertEqual(sorted(tool.input_schema["properties"]["name"]["enum"]), list(self.NAMES))
        for name, description in server.SKILL_DESCRIPTIONS.items():
            self.assertIn(f"- {name}: {description}", tool.description or "")
            self.assertIn(name, server.mcp.instructions or "")

    def test_unknown_skill_lists_the_valid_ones(self):
        with self.assertRaisesRegex(ToolError, "tu-van-mua"):
            call("read_skill", name="../README")

    def test_skills_name_only_tools_and_fields_that_exist(self):
        tools = asyncio.run(server.mcp.list_tools())
        known = {tool.name for tool in tools} | {parameter for tool in tools for parameter in tool.input_schema["properties"]}
        # Fields of tool results.
        known |= set(SearchResult.__annotations__)
        known |= {"next_page", "pages_total", "report_path", "checked_at", "pages_read", "links_omitted"}
        for name in self.NAMES:
            text = str(server.SKILLS.files[f"{name}/SKILL.md"])
            self.assertEqual(set(re.findall(r"`([a-z]+(?:_[a-z]+)+)\b", text)) - known, set(), name)

    def test_skills_never_read_a_whole_thread_in_one_call(self):
        # On a long thread these take minutes, and the client gives up with nothing to show.
        for name in self.NAMES:
            text = str(server.SKILLS.files[f"{name}/SKILL.md"])
            for tool in ("topic_digest", "extract_links", "read_thread", "summarize_thread", "build_thread_packet", "crawl_threads"):
                self.assertNotIn(f"`{tool}`", text, name)


class ToolCallTest(LiveTestCase):
    def test_invalid_arguments_never_reach_the_crawler(self):
        with patch.object(server, "_crawler") as crawler:
            for bad in ({"max_pages": 0}, {"max_pages": -1}):
                with self.subTest(bad), self.assertRaisesRegex(ToolError, next(iter(bad))):
                    call("read_thread", url=THREAD, **bad)
        crawler.assert_not_called()

    def test_expected_errors_reach_the_client(self):
        with patch.object(server, "_crawler") as crawler:
            crawler.return_value.read_thread.side_effect = VozCrawlerError("Login required")
            with self.assertRaisesRegex(ToolError, "Login required"):
                call("read_thread", url=THREAD)

    def test_search_steps_reach_the_client_from_both_tools(self):
        with patch.object(server, "_live", return_value=self.live()):
            for name in ("search_voz", "ask_voz"):
                text = call(name, query="pin laptop").content[0].text
                self.assertIn("https://voz.vn/search/search?keywords=pin+laptop", text)
                self.assertIn("next_step", text)

    def test_links_and_page_numbers_are_passed_on(self):
        with patch.object(server, "_live", return_value=self.live(voz_page)):
            asked = json.loads(call("ask_voz", urls=[THREAD, "https://voz.vn/t/b.2/"], max_threads=1).content[0].text)
            read = json.loads(call("read_voz_pages", url=THREAD, start_page=2).content[0].text)
        self.assertEqual((asked["threads_read"], asked["threads_not_read"]), (1, ["https://voz.vn/t/b.2/"]))
        self.assertEqual(read["pages_read"], [2, 2])

    def test_live_tools_show_error_text(self):
        with patch.object(server, "_live", return_value=self.live()), self.assertRaisesRegex(ToolError, "Not a VOZ thread"):
            call("read_voz_pages", url="https://example.com/")


if __name__ == "__main__":
    unittest.main()
