import unittest

from tests.support import FIXTURE, SAMPLE_URL, parse_post
from voz_knowledge_mcp.parser import VozParser


class ThreadPageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.page = VozParser().parse_thread_page(FIXTURE.read_text(encoding="utf-8"), SAMPLE_URL)

    def test_parses_thread_title_page_count_and_posts(self):
        self.assertEqual(self.page.title, "Dành cho anh em làm Content Creator trên mọi nền tảng (No Reup)")
        self.assertEqual(self.page.page_count, 3)
        self.assertEqual(len(self.page.posts), 2)

        first = self.page.posts[0]
        self.assertEqual((first.post_id, first.username, first.timestamp), ("1001", "Dương Pi", "2026-01-18T08:30:00+0700"))
        self.assertIn("Chia sẻ cách làm content creator không reup.", first.body_text)
        self.assertNotIn("Quote này không nên lẫn vào body chính.", first.body_text)
        self.assertEqual(first.quotes, ["Quote này không nên lẫn vào body chính."])
        self.assertIn("https://example.com/course", first.links)
        self.assertIn("https://voz.vn/data/attachments/1/1234-image.png", first.images)

    def test_normalizes_obfuscated_telegram_links_in_text(self):
        self.assertIn("https://t.me/nghien_trick", self.page.posts[1].links)

    def test_page_count_ignores_links_to_other_threads(self):
        html = """<nav class="pageNav"><a href="/t/sample.123/page-2">2</a></nav><article class="message" data-content="post-5">
        <div class="bbWrapper">Xem <a href="https://voz.vn/t/khac.9/page-500">thread khác</a></div></article>"""
        self.assertEqual(VozParser().parse_thread_page(html, SAMPLE_URL).page_count, 2)


class PostTest(unittest.TestCase):
    def test_quoted_article_and_link_preview_are_kept_apart_from_replies(self):
        reply = '<blockquote class="bbCodeBlock" data-quote="an" data-source="post: 1">câu hỏi</blockquote>'
        preview = '<div class="bbCodeBlock bbCodeBlock--unfurl" data-url="https://example.com/x">Tiêu đề</div>'
        post = parse_post("Ý kiến" + reply + '<blockquote class="bbCodeBlock">bài báo</blockquote>' + preview)
        self.assertEqual(post.embeds, ["bài báo", "Tiêu đề https://example.com/x"])

    def test_a_link_belongs_to_the_person_who_posted_it(self):
        quoted = '<a href="https://drive.google.com/x">tải</a><img src="https://voz.vn/a.png">'
        reply = f'<blockquote class="bbCodeBlock" data-quote="an" data-source="post: 1">{quoted}</blockquote>'
        article = '<blockquote class="bbCodeBlock"><a href="https://example.com/bai">bài báo</a></blockquote>'
        post = parse_post(reply + "Link này lừa đảo" + article)
        self.assertEqual((post.links, post.images), (["https://example.com/bai"], []))

    def test_post_with_only_a_quoted_article_is_not_dropped(self):
        self.assertEqual(parse_post('<blockquote class="bbCodeBlock">bài báo</blockquote>').embeds, ["bài báo"])


if __name__ == "__main__":
    unittest.main()
