import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from tests.support import ArchiveTestCase, sample_page, sample_post
from voz_knowledge_mcp import cli
from voz_knowledge_mcp.storage import ArchiveStore


class CliTest(ArchiveTestCase):
    def run_cli(self, *args: str) -> str:
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252")  # What a legacy Windows console uses.
        argv = ["cli", "--archive-dir", str(self.root), "--reports-dir", str(self.root / "reports"), *args]
        with patch("sys.stdout", console), patch("sys.argv", argv):
            cli.main()
            console.flush()
        return raw.getvalue().decode("utf-8")

    def test_prints_vietnamese_on_a_legacy_windows_console(self):
        ArchiveStore(self.root / "voz_archive.sqlite").save_thread_page(sample_page(sample_post("1", "Điện thoại")), "public")
        self.assertIn("Điện thoại", self.run_cli("search-archive", "thoại"))

    def test_rejects_values_outside_the_allowed_ones(self):
        numbers = {
            "read-thread x": ["--max-pages"],
            "search-archive x": ["--limit"],
            "search-archive-grouped x": ["--limit-per-group", "--max-matches"],
            "build-thread-packet x": ["--max-posts"],
            "topic-digest x y": ["--max-posts"],
            "ask x": ["--max-threads"],
            "search x": ["--newer-than-days", "--limit"],
            "hot": ["--limit"],
            "read-pages x": ["--start-page"],
        }
        cases = [(command, option, bad, "1 or more") for command, options in numbers.items() for option in options for bad in ("0", "two")]
        cases += [
            (f"{command} x", "--mode", "cookie", "invalid choice: 'cookie'")
            for command in ("read-thread", "summarize-thread", "extract-links", "build-thread-packet", "topic-digest y")
        ]
        cases.append(("search x", "--sort", "views", "invalid choice: 'views'"))
        for command, option, value, message in cases:
            errors = io.StringIO()
            with self.subTest(command=command, option=option, value=value), redirect_stderr(errors):
                with self.assertRaises(SystemExit):
                    self.run_cli(*command.split(), option, value)
                self.assertIn(f"argument {option}: ", errors.getvalue())
                self.assertIn(message, errors.getvalue())


if __name__ == "__main__":
    unittest.main()
