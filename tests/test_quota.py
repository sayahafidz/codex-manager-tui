from unittest import TestCase

from codex_manager_tui.accounts import quota_reset_countdown, quota_sample_age, quota_windows, remaining


class QuotaWindowTests(TestCase):
    absent = (None, None, None)

    def test_explicit_duration_wins_over_the_free_plan_default(self):
        usage = {"usedPercent": 100, "resetsAt": 1000, "windowMinutes": 300}
        short, long = quota_windows(usage, "free")
        self.assertEqual(short, (100, 1000, 300))
        self.assertEqual(long, self.absent)
        self.assertEqual(remaining(short[0]), 0)
        self.assertIsNone(remaining(long[0]))

    def test_weekly_only_and_legacy_free_samples_are_long(self):
        for duration in (10080, None, 0, "unknown"):
            with self.subTest(duration=duration):
                usage = {"usedPercent": 25, "resetsAt": 1000, "windowMinutes": duration}
                short, long = quota_windows(usage, "free")
                self.assertEqual(short, self.absent)
                self.assertEqual(long, (25, 1000, 10080 if duration == 10080 else None))

    def test_an_existing_secondary_window_is_preserved(self):
        usage = {
            "usedPercent": 5,
            "resetsAt": 1000,
            "windowMinutes": 300,
            "secondaryUsedPercent": 40,
            "secondaryResetsAt": 2000,
            "secondaryWindowMinutes": 10080,
        }
        self.assertEqual(quota_windows(usage, "free"), ((5, 1000, 300), (40, 2000, 10080)))


class QuotaTimingTests(TestCase):
    now = 864000

    def test_reset_countdown_handles_minutes_days_and_expired_snapshots(self):
        samples = {
            84 * 60: "Reset in 1h 24m",
            60: "Reset in 1m",
            59: "Reset in <1m",
            2 * 86400 + 3600: "Reset in 2d 1h",
            0: "Reset due · refresh quota",
            -60: "Reset due · refresh quota",
        }
        for seconds, expected in samples.items():
            with self.subTest(seconds=seconds):
                self.assertEqual(quota_reset_countdown(self.now + seconds, self.now), expected)

    def test_sample_age_handles_fresh_old_and_future_samples(self):
        self.assertEqual(quota_sample_age(self.now, self.now), "Updated just now")
        self.assertEqual(quota_sample_age(self.now - 59, self.now), "Updated just now")
        self.assertEqual(quota_sample_age(self.now - 84 * 60, self.now), "Updated 1h 24m ago")
        self.assertEqual(quota_sample_age(self.now + 1, self.now), "Quota age unavailable")

    def test_missing_and_malformed_timestamps_do_not_become_due_or_fresh(self):
        for timestamp in (None, 0, -1, "unexpected", float("nan"), float("inf")):
            with self.subTest(timestamp=timestamp):
                self.assertEqual(quota_reset_countdown(timestamp, self.now), "Reset time unavailable")
                self.assertEqual(quota_sample_age(timestamp, self.now), "Quota age unavailable")
