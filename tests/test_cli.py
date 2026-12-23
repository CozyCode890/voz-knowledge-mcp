import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voz_knowledge_mcp import cli
from voz_knowledge_mcp.models import ParsedPost, ThreadPage
from voz_knowledge_mcp.storage import ArchiveStore


class CliTest(unittest.TestCase):
    def test_prints_vietnamese_on_a_legacy_windows_console(self):
        with tempfile.TemporaryDirectory() as tmp:
            post = ParsedPost(post_id="1", username="an", timestamp="", body_text="Điện thoại")
            ArchiveStore(Path(tmp) / "voz_archive.sqlite").save_thread_page(ThreadPage("https://voz.vn/t/a.1/", "a", 1, [post]), "public")
            raw = io.BytesIO()
            console = io.TextIOWrapper(raw, encoding="cp1252")
            argv = ["cli", "--archive-dir", tmp, "--reports-dir", f"{tmp}/reports", "search-archive", "thoại"]
            with patch("sys.stdout", console), patch("sys.argv", argv):
                cli.main()
                console.flush()
            self.assertIn("Điện thoại", raw.getvalue().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
