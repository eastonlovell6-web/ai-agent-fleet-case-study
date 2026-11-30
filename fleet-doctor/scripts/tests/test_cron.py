from __future__ import annotations

import unittest
from datetime import datetime, timezone

from fleet_lib.cron import cron_fires


def d(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


class CronTests(unittest.TestCase):
    def test_cron_hourly_17(self):
        got = cron_fires("17 * * * *", d("2026-11-23T10:00"), d("2026-11-23T13:00"))
        self.assertEqual(got, [d("2026-11-23T10:17"), d("2026-11-23T11:17"), d("2026-11-23T12:17")])

    def test_start_exclusive_end_inclusive(self):
        got = cron_fires("0 * * * *", d("2026-11-23T10:00"), d("2026-11-23T12:00"))
        self.assertEqual(got, [d("2026-11-23T11:00"), d("2026-11-23T12:00")])

    def test_cron_lists_and_dow(self):
        got = cron_fires("11 1,13,17,21 * * *", d("2026-11-23T00:00"), d("2026-11-24T00:00"))
        self.assertEqual(len(got), 4)
        got = cron_fires("0 2 * * 2,5", d("2026-11-23T00:00"), d("2026-11-28T00:00"))
        self.assertEqual(got, [d("2026-11-24T02:00"), d("2026-11-27T02:00")])

    def test_sunday_zero_and_ranges(self):
        got = cron_fires("0 9 * * 0", d("2026-11-23T00:00"), d("2026-11-30T00:00"))
        self.assertEqual(got, [d("2026-11-29T09:00")])
        got = cron_fires("30 8-10 * * 1", d("2026-11-23T00:00"), d("2026-11-24T00:00"))
        self.assertEqual(len(got), 3)

    def test_rejects_unsupported(self):
        for bad in ("*/5 * * * *", "1 2 3", "61 * * * *", "0 0 * * 1#2"):
            with self.assertRaises(ValueError, msg=bad):
                cron_fires(bad, d("2026-11-23T00:00"), d("2026-11-24T00:00"))

    def test_window_too_long(self):
        with self.assertRaises(ValueError):
            cron_fires("0 * * * *", d("2026-11-01T00:00"), d("2026-11-23T00:00"))


if __name__ == "__main__":
    unittest.main()
