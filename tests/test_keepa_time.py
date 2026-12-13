"""Keepa Time minutes の変換テスト"""
import unittest
from datetime import timezone


class TestKeepaTime(unittest.TestCase):
    def test_converts_to_utc(self):
        from keepa_cli.client import keepa_time_to_datetime

        # (keepa_minutes + 21564000) * 60 秒
        dt = keepa_time_to_datetime(2711319)
        self.assertEqual(dt.tzinfo, timezone.utc)
        self.assertEqual(dt.isoformat(), "2016-02-26T20:39:00+00:00")

    def test_zero_and_negative_are_unavailable(self):
        from keepa_cli.client import keepa_time_to_datetime

        self.assertIsNone(keepa_time_to_datetime(0))
        self.assertIsNone(keepa_time_to_datetime(-1))
        self.assertIsNone(keepa_time_to_datetime(None))

    def test_iso_string(self):
        from keepa_cli.client import keepa_time_to_iso

        self.assertEqual(keepa_time_to_iso(2705011), "2016-02-22T11:31:00+00:00")
        self.assertIsNone(keepa_time_to_iso(0))


if __name__ == "__main__":
    unittest.main()
