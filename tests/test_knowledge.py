import unittest
from pathlib import Path

from tests.support import SAMPLE_URL, ArchiveTestCase, CrawlerTestCase, sample_page, sample_post
from voz_knowledge_mcp.knowledge import classify_topics, clean_links, is_noise_post, is_noise_url


class ClassificationTest(unittest.TestCase):
    def test_clean_links_removes_forum_noise_but_keeps_real_resources(self):
        useful = [
            "https://voz.vn/attachments/file-webp.123/",
            "https://voz.vn/t/hoi-tao-anh-ai.1196613/post-40467635",
            "https://youtube.com/@example",
            "https://www.reddit.com/r/PartneredYoutube/comments/abc",
            "https://www.facebook.com/share/r/abc/",
            "https://vt.tiktok.com/abc/",
            "https://t.me/example",
        ]
        noise = [
            "https://voz.vn/goto/post?id=123",
            "https://voz.vn/u/975385/",
            "https://data.voz.vn/styles/next/xenforo/smilies/popopo/beauty.png",
            "data:image/gif;base64,AAAA",
        ]
        emoji = "https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/72x72/1f602.png"

        cleaned = clean_links([*noise, *useful], [emoji])

        self.assertEqual([item["url"] for item in cleaned["useful"]], useful)
        self.assertEqual([item["url"] for item in cleaned["removed"]], [*noise, emoji])

    def test_profile_links_are_noise_with_or_without_a_name(self):
        for url in ("https://voz.vn/u/123/", "https://voz.vn/u/ten-nguoi-dung.123/", "https://voz.vn/u/ten-nguoi-dung.123"):
            self.assertTrue(is_noise_url(url), url)
        self.assertFalse(is_noise_url("https://voz.vn/t/ten-thread.123/"))

    def test_noise_filter_keeps_short_real_questions(self):
        cases = {
            "đánh dấu": True,
            "Dạ e cám ơn bác": True,
            "Content dùng AI hay sao bác": False,
            "Bao nhiêu follow thì bật đc fb reel ạ": False,
        }
        self.assertEqual({text: is_noise_post({"body_text": text})[0] for text in cases}, cases)

    def test_classify_topics_covers_core_thread_families(self):
        cases = {
            "facebook_reels": "reels rpm page facebook view us",
            "ai_policy": "AI voice bị NDKTT nội dung sử dụng lại",
            "affiliate": "gắn giỏ shopee amazon affiliate",
            "copyright_music": "public domain nhạc cover suno bản quyền",
        }
        for topic, text in cases.items():
            with self.subTest(topic):
                self.assertIn(topic, classify_topics({"body_text": text}))


class GroupedSearchTest(ArchiveTestCase):
    def test_groups_matching_posts(self):
        texts = ("affiliate shopee gắn giỏ", "affiliate amazon market us", "youtube affiliate review")
        self.store.save_thread_page(sample_page(*(sample_post(str(n), text) for n, text in enumerate(texts, 1))), source_mode="public")

        grouped = self.store.search_archive_grouped("affiliate", limit_per_group=2)

        self.assertEqual((grouped["query"], grouped["total_matches"]), ("affiliate", 3))
        self.assertEqual(grouped["groups"]["affiliate"]["count"], 3)
        self.assertEqual(len(grouped["groups"]["affiliate"]["posts"]), 2)


class ThreadReportsTest(CrawlerTestCase):
    def test_build_thread_packet_and_topic_digest_use_full_thread(self):
        page = sample_page(
            sample_post("1", "đánh dấu"),
            sample_post("2", "AI voice dễ NDKTT nội dung sử dụng lại", links=["https://www.reddit.com/r/PartneredYoutube/comments/abc"]),
            sample_post("3", "facebook reels rpm view US nhiệm vụ", images=["https://voz.vn/attachments/a.webp.123/"]),
            sample_post("4", "affiliate shopee gắn giỏ link comment ít click"),
        )
        self.crawl_with(lambda _mode: page)
        packet = self.crawler.build_thread_packet(SAMPLE_URL, mode="public")
        digest = self.crawler.topic_digest(SAMPLE_URL, "affiliate", mode="public")

        self.assertEqual((packet["total_posts"], packet["clean_posts"]), (4, 3))
        self.assertTrue(Path(packet["packet_path"]).exists())
        self.assertLessEqual({"ai_policy", "facebook_reels"}, set(packet["topic_clusters"]))
        self.assertEqual((digest["topic"], [post["post_id"] for post in digest["posts"]]), ("affiliate", ["4"]))
        self.assertEqual(digest["matching_posts"], 1)

    def test_summarize_thread_writes_human_report_under_reports(self):
        self.crawl_with(lambda _mode: sample_page(sample_post("1", "kinh nghiệm làm youtube shorts")))
        result = self.crawler.summarize_thread(SAMPLE_URL, mode="public")

        report = Path(result["report_path"])
        self.assertTrue(report.exists())
        self.assertEqual(report.parent, self.reports / "summaries")
        self.assertNotIn("markdown_path", result)


if __name__ == "__main__":
    unittest.main()
