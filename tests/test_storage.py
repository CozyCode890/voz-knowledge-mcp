import sqlite3
import unittest

from tests.support import SAMPLE_URL, ArchiveTestCase, sample_page, sample_post
from voz_knowledge_mcp.models import AssetRow, FoundPost, PostRow, ThreadRow


class ArchiveStoreTest(ArchiveTestCase):
    def test_upserts_thread_posts_assets_and_searches_without_duplicates(self):
        link, image = "https://example.com/course", "https://voz.vn/data/attachments/1/1234-image.png"
        page = sample_page(sample_post("1001", "Làm content creator không reup với YouTube.", links=[link], images=[image]))

        for _ in range(2):
            self.assertEqual(self.store.save_thread_page(page, source_mode="public"), {"posts_saved": 1})

        self.assertEqual(self.store.count_posts(SAMPLE_URL), 1)
        self.assertEqual([row["post_id"] for row in self.store.search_archive("youtube")], ["1001"])
        self.assertEqual([(a["asset_type"], a["url"]) for a in self.store.list_assets(SAMPLE_URL)], [("image", image), ("link", link)])

    def test_search_archive_defaults_to_50_results(self):
        self.store.save_thread_page(sample_page(*(sample_post(str(1000 + n), f"youtube reup post {n}") for n in range(60))), source_mode="public")
        self.assertEqual(len(self.store.search_archive("youtube")), 50)

    def test_search_archive_matches_words_without_accents_across_title_author_and_text(self):
        posts = (sample_post("1", "Pin chai rồi, điện thoại cũ"), sample_post("2", "đánh giá", username="An Pin"), sample_post("3", "spinning thoai"))
        self.store.save_thread_page(sample_page(*posts, title="Máy Đức"), source_mode="live")

        def found(query: str) -> list[str]:
            return [post["post_id"] for post in self.store.search_archive(query)]

        self.assertEqual(found("dien thoai chai"), ["1"])
        self.assertEqual(found("ĐIỆN pin"), ["1"])
        self.assertEqual(found("pin"), ["1", "2"])  # Not "spinning". The word in the text ranks above the author's name.
        self.assertEqual(found("may duc danh gia"), ["2"])
        self.assertEqual(found("may duc tablet"), [])

    def test_the_later_post_comes_first_when_the_times_are_equal(self):
        self.store.save_thread_page(sample_page(sample_post("10", "pin"), sample_post("9", "pin")), source_mode="live")
        self.assertEqual([post["post_id"] for post in self.store.search_archive("pin")], ["10", "9"])

    def test_a_post_archived_under_two_addresses_is_found_once(self):
        for slug in ("cu.1", "moi.1"):
            self.store.save_thread_page(sample_page(sample_post("20", "camera"), url=f"https://voz.vn/t/{slug}/"), source_mode="live")
        self.assertEqual(len(self.store.search_archive("camera")), 1)
        self.assertEqual(self.store.search_archive_grouped("camera")["total_matches"], 1)

    def test_a_query_without_words_is_refused(self):
        # Nothing was searched, so an empty result would pass for "no match".
        with self.assertRaisesRegex(ValueError, "no words"):
            self.store.search_archive("%?")

    def test_rows_have_exactly_the_declared_fields(self):
        # The row types are cast from SQL results, so the type checker cannot see a column that is missing or misspelt.
        self.store.save_thread_page(sample_page(sample_post("1", "pin", links=["https://example.com/"])), source_mode="live")
        thread = self.store.get_thread(SAMPLE_URL)
        assert thread is not None
        rows = {
            ThreadRow: thread,
            PostRow: self.store.get_thread_posts(SAMPLE_URL)[0],
            FoundPost: self.store.search_archive("pin")[0],
            AssetRow: self.store.list_assets()[0],
        }
        for declared, row in rows.items():
            types = {name: int if name == "page_count" else str for name in declared.__annotations__}
            with self.subTest(declared.__name__):
                self.assertEqual({name: type(value) for name, value in row.items()}, types)

    def test_connections_are_closed_after_use(self):
        # An open handle locks the archive file on Windows.
        with self.store._connect() as conn:
            conn.execute("SELECT 1")
        self.addCleanup(conn.close)
        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
            conn.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
