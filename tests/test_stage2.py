"""Unit tests for Stage 2: session management, article parsing, client device code, and thread markdown."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from coolapk_lib import (
    CoolapkClient,
    clear_session,
    device_code_for_uid,
    extract_cookie_from_login,
    filter_coolapk_cookies,
    is_login_complete,
    load_session,
    normalize_feed,
    parse_article_raw_output,
    render_thread_markdown,
    sanitize_cookie,
    save_session,
)
from coolapk_lib.browser_login import _decode_frame_from_bytes, _encode_client_frame


class TestSessionHelpers(unittest.TestCase):
    def test_sanitize_and_extract_cookie(self) -> None:
        raw = " SESSID=abc123; uid=42 ; SESSID=dup; token=xyz; invalid_part "
        self.assertEqual(sanitize_cookie(raw), "SESSID=abc123; uid=42; token=xyz")

        cookie, uid, username = extract_cookie_from_login(
            {
                "SESSID": "sess999",
                "uid": 10086,
                "username": "tester",
                "token": "tok1",
                "displayVersion": "1",
            }
        )
        self.assertEqual(uid, "10086")
        self.assertEqual(username, "tester")
        self.assertIn("SESSID=sess999", cookie)
        self.assertIn("uid=10086", cookie)

    def test_save_load_clear_session_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / ".coolapk_session.json"
            save_session(sf, "SESSID=s1; uid=777", uid="777", username="u777")
            mode = stat.S_IMODE(os.stat(sf).st_mode)
            self.assertEqual(mode, 0o600)

            loaded = load_session(sf)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["uid"], "777")
            self.assertEqual(loaded["username"], "u777")
            self.assertIn("SESSID=s1", loaded["cookie"])

            self.assertTrue(clear_session(sf))
            self.assertIsNone(load_session(sf))
            self.assertFalse(clear_session(sf))


class TestArticleParsing(unittest.TestCase):
    def test_parse_raw_output_blocks(self) -> None:
        blocks = [
            {"type": "text", "message": "<p>第一步：备份分区</p><p>参考 <a href=\"https://example.com/guide\">文档</a></p>"},
            {"type": "image", "url": "https://image.coolapk.com/a.jpg", "description": "版本截图"},
            {"type": "shareUrl", "url": "https://www.coolapk.com/feed/75742825", "title": "前置说明帖"},
            {"type": "shareUrl", "url": "https://github.com/test/repo", "title": "开源仓库"},
        ]
        parsed = parse_article_raw_output(json.dumps(blocks, ensure_ascii=False))
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertIn("第一步：备份分区", parsed["text"])
        self.assertIn("[图1: 版本截图]", parsed["text"])
        self.assertIn("[前置说明帖](https://www.coolapk.com/feed/75742825)", parsed["text"])
        self.assertIn("https://image.coolapk.com/a.jpg", parsed["pics"])
        self.assertIn("https://example.com/guide", parsed["links"])
        self.assertIn("https://github.com/test/repo", parsed["links"])
        self.assertIn("75742825", parsed["referenced_feed_ids"])

    def test_normalize_feed_prefers_article_raw_output(self) -> None:
        raw_feed = {
            "id": "99999",
            "entityType": "feed",
            "feedType": "feedArticle",
            "dateline": "1798271789",
            "lastupdate": 1798271800,
            "username": "author",
            "uid": "123",
            "device_title": "一加Ace5",
            "likenum": "12",
            "replynum": "4",
            "title": "刷机教程",
            "message": "截断摘要...",
            "message_raw_output": json.dumps(
                [
                    {"type": "text", "message": "完整正文段落一"},
                    {"type": "image", "url": "https://image.coolapk.com/p1.jpg", "description": ""},
                    {"type": "shareUrl", "url": "https://www.coolapk.com/feed/88888", "title": "关联帖"},
                ],
                ensure_ascii=False,
            ),
        }
        norm = normalize_feed(raw_feed)
        self.assertIsNotNone(norm)
        assert norm is not None
        self.assertTrue(norm["is_article"])
        self.assertEqual(norm["likes"], 12)
        self.assertIn("完整正文段落一", norm["text"])
        self.assertIn("[图1]", norm["text"])
        self.assertEqual(norm["pics"], ["https://image.coolapk.com/p1.jpg"])
        self.assertEqual(norm["referenced_feed_ids"], ["88888"])


class TestClientAndThreadRender(unittest.TestCase):
    def test_device_code_priority(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "tok.json"
            df = Path(td) / "dev.json"
            sf = Path(td) / "sess.json"

            # 1. guest_random
            c_guest = CoolapkClient(device_file=df, session_file=sf, token_file=tf, auto_load_session=False)
            self.assertEqual(c_guest.device_code_source, "guest_random")

            # 2. uid_derived (logged in, no captured token file)
            c_uid = CoolapkClient(
                device_file=df,
                session_file=sf,
                token_file=tf,
                cookie="SESSID=abc; uid=54321",
                auto_load_session=False,
            )
            self.assertTrue(c_uid.logged_in)
            self.assertEqual(c_uid.device_code_source, "uid_derived")
            self.assertEqual(c_uid._get_device_code(), device_code_for_uid("54321"))

            # 3. captured_device takes priority over uid_derived
            tf.write_text(json.dumps({"headers": {"X-App-Device": "REAL_DEVICE_CODE"}}), encoding="utf-8")
            c_cap = CoolapkClient(
                device_file=df,
                session_file=sf,
                token_file=tf,
                cookie="SESSID=abc; uid=54321",
                auto_load_session=False,
            )
            self.assertEqual(c_cap.device_code_source, "captured_device")
            self.assertEqual(c_cap._get_device_code(), "REAL_DEVICE_CODE")

            # 4. explicit device_code has highest priority
            c_exp = CoolapkClient(
                device_file=df,
                session_file=sf,
                token_file=tf,
                device_code="EXPLICIT_CODE",
                cookie="SESSID=abc; uid=54321",
                auto_load_session=False,
            )
            self.assertEqual(c_exp.device_code_source, "explicit")
            self.assertEqual(c_exp._get_device_code(), "EXPLICIT_CODE")

    def test_render_thread_markdown_full_and_degraded(self) -> None:
        full_thread = {
            "feed_id": "100",
            "auth_mode": "logged_in",
            "degraded": False,
            "notices": [],
            "post": {
                "title": "完整教程",
                "author": "op",
                "uid": "1",
                "device": "一加12",
                "created_at": "2026-12-26 12:00",
                "likes": 10,
                "replies": 2,
                "tags": ["一加12"],
                "text": "正文内容",
                "links": ["https://github.com/a/b"],
                "referenced_feed_ids": ["75742825"],
                "pics": ["https://image.coolapk.com/1.jpg"],
            },
            "author_replies": [
                {
                    "id": "r1",
                    "author": "op",
                    "is_feed_author": True,
                    "created_at": "2026-12-26 12:30",
                    "likes": 3,
                    "text": "补充：不要升 501",
                    "sub_replies": [],
                }
            ],
            "hot_replies": [
                {
                    "id": "r1",
                    "author": "op",
                    "is_feed_author": True,
                    "created_at": "2026-12-26 12:30",
                    "likes": 3,
                    "text": "补充：不要升 501",
                    "sub_replies": [],
                },
                {
                    "id": "r2",
                    "author": "userB",
                    "is_feed_author": False,
                    "created_at": "2026-12-26 13:00",
                    "likes": 5,
                    "text": "实测可行",
                    "sub_replies": [
                        {
                            "id": "s1",
                            "author": "userC",
                            "created_at": "2026-12-26 13:10",
                            "likes": 1,
                            "text": "谢谢反馈",
                        }
                    ],
                },
            ],
            "latest_replies": [],
        }
        md = render_thread_markdown(full_thread)
        self.assertIn("# 完整教程", md)
        self.assertIn("## 楼主追评（1 条）", md)
        self.assertIn("## 热门评论（1 条）", md)  # r1 deduplicated
        self.assertIn("谢谢反馈", md)

        degraded_thread = {
            "feed_id": "200",
            "auth_mode": "guest",
            "degraded": True,
            "notices": ["当前为游客态"],
            "post": None,
            "author_replies": [],
            "hot_replies": [],
            "latest_replies": [],
        }
        md2 = render_thread_markdown(degraded_thread)
        self.assertIn("游客态（降级）", md2)
        self.assertIn("当前为游客态", md2)


class TestBrowserLoginHelpers(unittest.TestCase):
    def test_filter_coolapk_cookies_and_completeness(self) -> None:
        raw_cookies = [
            {"domain": ".other.com", "name": "SESSID", "value": "wrong"},
            {"domain": ".coolapk.com", "name": "SESSID", "value": "good_sess"},
            {"domain": "www.coolapk.com", "name": "uid", "value": "10000"},
            {"domain": "coolapk.com", "name": "token", "value": "tok_abc"},
        ]
        cstr, cmap = filter_coolapk_cookies(raw_cookies)
        self.assertEqual(cmap["SESSID"], "good_sess")
        self.assertNotIn("wrong", cstr)
        self.assertTrue(is_login_complete(cmap))
        self.assertFalse(is_login_complete({"SESSID": "only"}))
        self.assertFalse(is_login_complete({"SESSID": "s", "uid": "10000"}))
        self.assertFalse(is_login_complete({"SESSID": "deleted", "uid": "123456"}))
        self.assertFalse(is_login_complete({"SESSID": "EXPIRED", "token": "tok_abc"}))
        self.assertFalse(is_login_complete({"SESSID": "s", "token": "deleted"}))
        self.assertTrue(is_login_complete({"SESSID": "s", "uid": "123456"}))

    def test_websocket_frame_roundtrip_small_and_16bit(self) -> None:
        for payload in (
            b'{"id":1,"method":"Storage.getCookies"}',
            ("酷安测试-" * 40).encode("utf-8"),  # > 126 bytes (16-bit extended length)
        ):
            frame = _encode_client_frame(payload, opcode=0x1)
            fin, opcode, decoded, rest = _decode_frame_from_bytes(frame)
            self.assertTrue(fin)
            self.assertEqual(opcode, 0x1)
            self.assertEqual(decoded, payload)
            self.assertEqual(rest, b"")


if __name__ == "__main__":
    unittest.main()
