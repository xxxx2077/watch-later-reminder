import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import remind
import summarizer


class TestRemindBugFixes(unittest.TestCase):
    def test_normalize_bark_url(self):
        self.assertEqual(remind.normalize_bark_url("AbCdEf"), "https://api.day.app/AbCdEf")
        self.assertEqual(remind.normalize_bark_url("/AbCdEf/"), "https://api.day.app/AbCdEf")
        self.assertEqual(
            remind.normalize_bark_url("https://api.day.app/AbCdEf/"),
            "https://api.day.app/AbCdEf",
        )
        self.assertEqual(
            remind.normalize_bark_url("https://bark.example.com/mykey/"),
            "https://bark.example.com/mykey",
        )
        self.assertEqual(remind.normalize_bark_url("   "), "")

    def test_normalize_bili_media_id(self):
        self.assertEqual(remind.normalize_bili_media_id("12345678"), "12345678")
        self.assertEqual(
            remind.normalize_bili_media_id("https://space.bilibili.com/999/favlist?fid=34567890&ftype=create"),
            "34567890",
        )
        self.assertEqual(
            remind.normalize_bili_media_id("https://api.bilibili.com/x/v3/fav/resource/list?media_id=98765432"),
            "98765432",
        )

    def test_push_notifications_does_not_crash_on_bark_error(self):
        videos = [{
            "bvid": "BV1xx411c7mD",
            "summary_key": "bili:BV1xx411c7mD",
            "title": "测试视频",
            "up": "测试UP",
            "duration_str": "05:20",
            "app_url": "bilibili://video/BV1xx411c7mD",
        }]
        articles = [{
            "number": 1,
            "summary_key": "url:1234567890ab",
            "title": "测试文章",
            "domain": "example.com",
            "url": "https://example.com/post",
        }]
        with mock.patch.object(remind, "send_bark", side_effect=RuntimeError("HTTP 404")):
            # Should catch and warn instead of raising
            remind.push_notifications("bad_key", videos, articles)

    def test_fetch_bili_videos_parses_and_filters(self):
        fake_resp = {
            "code": 0,
            "data": {
                "has_more": False,
                "medias": [
                    {
                        "bvid": "BV1ab411c7mD",
                        "title": "有效视频",
                        "attr": 0,
                        "duration": 125,
                        "fav_time": 1700000000,
                        "cover": "http://i0.hdslb.com/test.jpg",
                        "upper": {"name": "UP主A"},
                    },
                    {
                        "bvid": "BV1invalid00",
                        "title": "已失效视频",
                        "attr": 9,
                        "duration": 0,
                    },
                ],
            },
        }
        with mock.patch.object(remind, "http_get_json", return_value=fake_resp):
            videos = remind.fetch_bili_videos("https://space.bilibili.com/1/favlist?fid=123456")
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]["bvid"], "BV1ab411c7mD")
        self.assertEqual(videos[0]["summary_key"], "bili:BV1ab411c7mD")
        self.assertEqual(videos[0]["duration_str"], "02:05")
        self.assertEqual(videos[0]["cover"], "https://i0.hdslb.com/test.jpg")


class TestSummarizer(unittest.TestCase):
    def test_make_summary_key_and_url_normalization(self):
        self.assertEqual(
            summarizer.make_summary_key("https://www.bilibili.com/video/BV1xx411c7mD/?spm_id_from=333"),
            "bili:BV1xx411c7mD",
        )
        self.assertEqual(
            summarizer.make_summary_key("https://youtu.be/dQw4w9WgXcQ?si=123"),
            "yt:dQw4w9WgXcQ",
        )
        k1 = summarizer.make_summary_key("https://example.com/post?id=42&utm_source=twitter")
        k2 = summarizer.make_summary_key("https://example.com/post?id=42")
        self.assertEqual(k1, k2)
        self.assertTrue(k1.startswith("url:"))

    def test_html_parser(self):
        parser = summarizer._ReadableHTMLParser()
        parser.feed(
            "<html><head><title>测试标题</title><script>var x=1;</script></head>"
            "<body><nav>导航</nav><main><h1>章节</h1><p>正文段落内容。</p></main></body></html>"
        )
        self.assertEqual(parser.title.strip(), "测试标题")
        text = parser.get_text()
        self.assertIn("正文段落内容。", text)
        self.assertNotIn("var x=1", text)
        self.assertNotIn("导航", text)

    def test_parse_llm_json_fenced(self):
        raw = '```json\n{"tldr": "一句话总结", "rating": 5, "tags": ["AI"]}\n```'
        parsed = summarizer._parse_llm_json(raw)
        self.assertEqual(parsed["tldr"], "一句话总结")
        self.assertEqual(parsed["rating"], 5)

    def test_summarize_url_and_cache(self):
        fake_extracted = {
            "key": "url:abcdef123456",
            "url": "https://example.com/article",
            "title": "深入理解 Agent",
            "author": "example.com",
            "cover": "",
            "duration": 0,
            "duration_str": "",
            "source_type": "article",
            "content_basis": "article_text",
            "content": "文章正文内容...",
        }
        fake_llm_resp = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "tldr": "系统拆解了 Agent 的记忆、规划与工具调用架构。",
                        "rating": 5,
                        "rating_reason": "干货密度高，适合精读",
                        "tags": ["Agent", "LLM"],
                        "key_points": ["要点1：规划循环", "要点2：工具抽象"],
                        "detailed_summary": "## 核心架构\n- 规划与执行分离",
                        "takeaways": ["在项目中先跑通最小闭环"],
                    }, ensure_ascii=False)
                }
            }]
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = Path(tmpdir) / "summaries.json"
            with mock.patch.object(summarizer, "extract_content", return_value=fake_extracted) as m_ext, \
                 mock.patch.object(
                     summarizer,
                     "http_request",
                     return_value=(json.dumps(fake_llm_resp).encode("utf-8"), "https://api.example.com/v1/chat/completions"),
                 ) as m_http:
                rec1 = summarizer.summarize_url(
                    "https://example.com/article",
                    store_path=store_path,
                    api_key="test-key",
                    base_url="https://api.example.com/v1",
                    model="test-model",
                )
                self.assertEqual(rec1["rating"], 5)
                self.assertEqual(m_ext.call_count, 1)
                self.assertEqual(m_http.call_count, 1)

                # Second call should hit cache without calling LLM again
                rec2 = summarizer.summarize_url(
                    "https://example.com/article",
                    store_path=store_path,
                    api_key="test-key",
                    base_url="https://api.example.com/v1",
                    model="test-model",
                )
                self.assertEqual(rec2["tldr"], rec1["tldr"])
                self.assertEqual(m_http.call_count, 1)

            md = summarizer.format_markdown_report(rec1)
            self.assertIn("# 深入理解 Agent", md)
            self.assertIn("★★★★★", md)
            self.assertIn("要点1：规划循环", md)


if __name__ == "__main__":
    unittest.main()
