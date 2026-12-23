import asyncio
import unittest
from unittest.mock import patch

from mcp.server.mcpserver.exceptions import ToolError

from voz_knowledge_mcp import server
from voz_knowledge_mcp.crawler import VozCrawlerError


class ServerTest(unittest.TestCase):
    def test_server_loads_with_the_installed_mcp_version(self):
        tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
        self.assertIn("url", tools["read_thread"].input_schema["properties"])

    def test_expected_errors_reach_the_client(self):
        with patch.object(server, "_crawler") as crawler:
            crawler.return_value.read_thread.side_effect = VozCrawlerError("Login required")
            with self.assertRaisesRegex(ToolError, "Login required"):
                asyncio.run(server.mcp.call_tool("read_thread", {"url": "https://voz.vn/t/a.1/"}))


if __name__ == "__main__":
    unittest.main()
