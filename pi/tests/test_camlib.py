import json
import os
import re
import tempfile
import unittest
from datetime import timezone
from pathlib import Path
from unittest import mock

from helpers import MST, local_ts, make_cfg

import camlib


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(self.tmp.name)

    def test_default_schedule_is_the_five_planned_times(self):
        self.assertEqual(camlib.photo_times_text(self.cfg),
                         ["20:00", "23:00", "02:00", "05:00", "08:00"])

    def test_window_past_midnight_without_margin(self):
        cfg = make_cfg(self.tmp.name, light={"edge_margin_min": 0})
        # 16 hours cut into five parts of 3 h 12 min, centers 1 h 36 min in.
        self.assertEqual(camlib.photo_times_text(cfg),
                         ["19:36", "22:48", "02:00", "05:12", "08:24"])

    def test_same_day_window_with_margin(self):
        cfg = make_cfg(self.tmp.name, light={"on": "06:00", "off": "22:00",
                                             "photos_per_period": 4, "edge_margin_min": 60})
        self.assertEqual(camlib.photo_times_text(cfg), ["08:45", "12:15", "15:45", "19:15"])

    def test_equal_on_and_off_means_all_day(self):
        cfg = make_cfg(self.tmp.name, light={"on": "00:00", "off": "00:00",
                                             "photos_per_period": 2, "edge_margin_min": 0})
        self.assertEqual(camlib.photo_times_text(cfg), ["06:00", "18:00"])

    def test_margins_that_leave_no_window_are_rejected(self):
        with self.assertRaises(ValueError):
            make_cfg(self.tmp.name, light={"on": "18:00", "off": "19:00", "edge_margin_min": 30})

    def test_bad_values_are_rejected(self):
        for bad in ({"on": "25:00"}, {"off": "9"}, {"photos_per_period": 0}):
            with self.assertRaises((ValueError, TypeError), msg=str(bad)):
                make_cfg(self.tmp.name, light=bad)
        with self.assertRaises(ValueError):
            make_cfg(self.tmp.name, camera={"focus": 5000})
        with self.assertRaises(ValueError):
            make_cfg(self.tmp.name, camera={"exposure_mode": "manual"})

    def test_timer_lines(self):
        self.assertEqual(camlib.timer_calendar_lines(self.cfg), [
            "OnCalendar=*-*-* 20:00:00", "OnCalendar=*-*-* 23:00:00",
            "OnCalendar=*-*-* 02:00:00", "OnCalendar=*-*-* 05:00:00",
            "OnCalendar=*-*-* 08:00:00"])

    def test_next_photo(self):
        def local(ts):
            from datetime import datetime
            return datetime.fromtimestamp(ts, MST).strftime("%m-%d %H:%M")
        cases = [((12, 3, 1, 0), "12-03 02:00"), ((12, 3, 8, 30), "12-03 20:00"),
                 ((12, 3, 20, 0), "12-03 23:00"), ((12, 3, 23, 30), "12-04 02:00")]
        for (mo, d, h, mi), want in cases:
            got = camlib.next_photo_ts(self.cfg, local_ts(2026, mo, d, h, mi), MST)
            self.assertEqual(local(got), want, (mo, d, h, mi))


class LightDayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(self.tmp.name)

    def day(self, d, h, m=0):
        return camlib.light_day(self.cfg, local_ts(2026, 12, d, h, m), MST)

    def test_evening_photos_belong_to_that_date(self):
        self.assertEqual(self.day(2, 20), "2026-12-02")
        self.assertEqual(self.day(2, 23), "2026-12-02")

    def test_after_midnight_belongs_to_the_day_before(self):
        self.assertEqual(self.day(3, 2), "2026-12-02")
        self.assertEqual(self.day(3, 8), "2026-12-02")

    def test_boundaries(self):
        self.assertEqual(self.day(2, 18, 0), "2026-12-02")
        self.assertEqual(self.day(2, 17, 59), "2026-12-01")
        self.assertEqual(self.day(3, 0, 0), "2026-12-02")

    def test_lights_off_belongs_to_the_period_that_just_ended(self):
        self.assertEqual(self.day(3, 12), "2026-12-02")

    def test_month_and_year_end(self):
        ts = local_ts(2027, 1, 1, 2)
        self.assertEqual(camlib.light_day(self.cfg, ts, MST), "2026-12-31")

    def test_daylight_saving_zone_if_available(self):
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo("America/Denver")
        except Exception:
            self.skipTest("no time zone database on this machine")
        from datetime import datetime
        ts = datetime(2026, 11, 1, 5, 0, tzinfo=tz).timestamp()  # the night clocks go back
        self.assertEqual(camlib.light_day(self.cfg, ts, tz), "2026-10-31")


class IdTests(unittest.TestCase):
    def test_format(self):
        pid = camlib.new_photo_id("big", ts=1796263204.2, rand="a3f9")
        self.assertEqual(pid, "big_20261203T020004Z_a3f9")
        self.assertRegex(camlib.new_photo_id("big"), r"^big_\d{8}T\d{6}Z_[0-9a-f]{4}$")

    def test_random_part_varies(self):
        ids = {camlib.new_photo_id("big", ts=1796263204.2) for _ in range(6)}
        self.assertGreater(len(ids), 1)

    def test_time_is_utc(self):
        ts = local_ts(2026, 12, 2, 20)  # 20:00 at UTC-7 is 03:00 UTC next day
        self.assertIn("20261203T030000Z", camlib.new_photo_id("big", ts=ts, rand="0000"))


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_atomic_write_uses_temp_name_then_rename(self):
        target = self.dir / "a.json"
        seen = {}
        real = os.replace

        def spy(src, dst):
            seen["src"], seen["src_existed"], seen["dst_existed"] = src, Path(src).exists(), \
                Path(dst).exists()
            real(src, dst)

        with mock.patch.object(camlib.os, "replace", spy):
            camlib.atomic_write_json(target, {"a": 1})
        self.assertTrue(str(seen["src"]).endswith(".tmp"))
        self.assertTrue(seen["src_existed"])
        self.assertFalse(seen["dst_existed"])
        self.assertEqual(json.loads(target.read_text()), {"a": 1})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["a.json"])

    def test_outbox_count_counts_records_not_photos(self):
        cfg = make_cfg(self.dir)
        box = self.dir / "outbox"
        box.mkdir()
        (box / "x.jpg").write_bytes(b"1")
        (box / "x.json").write_text("{}")
        (box / "y.jpg.part").write_bytes(b"1")
        (box / "z.json").write_text("{}")
        self.assertEqual(camlib.outbox_count(cfg), 2)

    def test_brightness(self):
        from PIL import Image
        for level in (10, 200):
            p = self.dir / f"g{level}.jpg"
            Image.new("RGB", (160, 120), (level, level, level)).save(p, quality=95)
            self.assertAlmostEqual(camlib.measure_brightness(p), level, delta=4)


class DarkStreakTests(unittest.TestCase):
    def test_streak(self):
        dark = {"status": "ok", "light_seen": 0}
        light = {"status": "ok", "light_seen": 1}
        failed = {"status": "failed", "light_seen": None}
        self.assertEqual(camlib.update_dark_streak(0, dark), 1)
        self.assertEqual(camlib.update_dark_streak(1, dark), 2)
        self.assertEqual(camlib.update_dark_streak(2, failed), 2)
        self.assertEqual(camlib.update_dark_streak(2, light), 0)


class RecordTests(unittest.TestCase):
    def test_fields_match_the_documented_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            ts = local_ts(2026, 12, 2, 20)
            rec = camlib.make_record(cfg, "abc123", "big_x", ts, MST, "ok",
                                     meta={"exposure_us": 9000, "gain": 1.5}, width=4656,
                                     height=3496, brightness=112.44, light_seen=1, version="v")
        self.assertEqual(list(rec), [
            "v", "photo_id", "tent_id", "camera_id", "ts", "light_day", "file", "status", "error",
            "focus", "exposure_us", "gain", "awb", "width", "height", "brightness", "light_seen",
            "config_hash", "software_version"])
        self.assertEqual((rec["v"], rec["file"], rec["light_day"], rec["brightness"]),
                         (1, "big_x.jpg", "2026-12-02", 112.4))

    def test_awb_records_what_was_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            auto = camlib.make_record(make_cfg(tmp), "h", "big_x", 1.0, MST, "ok")
            fixed = camlib.make_record(make_cfg(tmp, camera={"awb_gains": [1.413, 2.699]}), "h", "big_x", 1.0, MST, "ok")
            one_zero = camlib.make_record(make_cfg(tmp, camera={"awb_gains": [1.4, 0.0]}), "h", "big_x", 1.0, MST, "ok")
        self.assertEqual((auto["awb"], fixed["awb"], one_zero["awb"]), ("auto", "fixed:1.413,2.699", "auto"))

    def test_failed_record_has_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            rec = camlib.make_record(cfg, "h", "big_x", 1.0, MST, "failed", error="boom")
        self.assertIsNone(rec["file"])
        self.assertEqual(rec["error"], "boom")


if __name__ == "__main__":
    unittest.main()
