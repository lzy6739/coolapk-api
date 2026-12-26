"""Unit tests for Stage 3: days filter, image extension validation, and download_feed_pics."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from coolapk_lib import CoolapkClient, filter_by_days
from coolapk_lib.client import _safe_image_ext


class _FakeResp:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestStage3Helpers(unittest.TestCase):
    def test_filter_by_days(self) -> None:
        now = 1_800_000_000.0
        items = [
            {"id": "recent", "dateline": int(now - 2 * 86400)},
            {"id": "old", "dateline": int(now - 10 * 86400)},
            {"id": "missing", "dateline": 0},
        ]
        self.assertEqual(len(filter_by_days(items, None, now=now)), 3)
        self.assertEqual(len(filter_by_days(items, 0, now=now)), 3)
        kept = filter_by_days(items, 7, now=now)
        self.assertEqual([x["id"] for x in kept], ["recent"])

    def test_safe_image_ext(self) -> None:
        self.assertEqual(_safe_image_ext("http://image.coolapk.com/feed/a@720x324.jpg?x=1"), ".jpg")
        self.assertEqual(_safe_image_ext("https://image.coolapk.com/feed/b.PNG"), ".png")
        self.assertEqual(_safe_image_ext("https://image.coolapk.com/feed/c.webp"), ".webp")
        self.assertEqual(_safe_image_ext("https://image.coolapk.com/feed/d.exe"), ".jpg")
        self.assertEqual(_safe_image_ext("https://image.coolapk.com/feed/noext"), ".jpg")

    def test_download_feed_pics_and_skip_existing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "pics"
            client = CoolapkClient(
                device_file=Path(td) / "dev.json",
                session_file=Path(td) / "sess.json",
                token_file=Path(td) / "tok.json",
                auto_load_session=False,
                min_interval=0.0,
            )
            fake_detail = {
                "id": "100",
                "entityType": "feed",
                "picArr": [
                    "http://image.coolapk.com/feed/1@720x324.jpg",
                    "https://image.coolapk.com/feed/2.png",
                ],
            }
            payloads = {
                "http://image.coolapk.com/feed/1@720x324.jpg": b"JPGDATA",
                "https://image.coolapk.com/feed/2.png": b"PNGDATA",
            }

            def fake_open(req, timeout=15):
                return _FakeResp(payloads[req.full_url])

            with mock.patch.object(client, "feed_detail", return_value=fake_detail):
                with mock.patch.object(client._opener, "open", side_effect=fake_open) as m_open:
                    res1 = client.download_feed_pics("100", out_dir)
                    self.assertEqual(res1["total"], 2)
                    self.assertEqual(len(res1["failed"]), 0)
                    self.assertEqual(m_open.call_count, 2)
                    self.assertEqual((out_dir / "100_01.jpg").read_bytes(), b"JPGDATA")
                    self.assertEqual((out_dir / "100_02.png").read_bytes(), b"PNGDATA")
                    self.assertTrue(all(not x["skipped"] for x in res1["downloaded"]))

                    # Second call skips existing files by default
                    res2 = client.download_feed_pics("100", out_dir)
                    self.assertEqual(m_open.call_count, 2)
                    self.assertTrue(all(x["skipped"] for x in res2["downloaded"]))


if __name__ == "__main__":
    unittest.main()
