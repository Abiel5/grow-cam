import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import MST, local_ts, make_cfg

import camlib
import capture
import status


def fake_camera(level):
    """A camera that writes a small gray JPEG and a metadata file."""
    from PIL import Image

    def run(cfg, out_path, meta_path):
        Image.new("RGB", (160, 120), (level, level, level)).save(out_path, format="JPEG")
        Path(meta_path).write_text(json.dumps({"ExposureTime": 8000, "AnalogueGain": 1.2}))
    return run


def broken_camera(cfg, out_path, meta_path):
    Path(out_path).write_bytes(b"half a photo")
    raise capture.CaptureError("camera_failed: no sensor")


class CaptureTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_cfg(self.root / "data")
        self.out = self.root / "data" / "outbox"
        self.state = self.root / "data"
        self.ts = local_ts(2026, 12, 3, 2, 0)

    def shot(self, camera, **kw):
        kw.setdefault("clock_ok", True)
        kw.setdefault("version", "test")
        return capture.capture_once(self.cfg, "hash", self.out, self.state, MST,
                                    now_ts=kw.pop("now_ts", self.ts), camera_fn=camera, **kw)

    def names(self):
        return sorted(p.name for p in self.out.iterdir())


class GoodCaptureTests(CaptureTestCase):
    def test_writes_a_complete_pair_and_no_leftovers(self):
        code, rec = self.shot(fake_camera(150))
        self.assertEqual(code, capture.EXIT_OK)
        self.assertEqual(self.names(), [rec["photo_id"] + ".jpg", rec["photo_id"] + ".json"])
        on_disk = json.loads((self.out / (rec["photo_id"] + ".json")).read_text())
        self.assertEqual(on_disk, rec)
        self.assertEqual((rec["status"], rec["file"], rec["light_seen"], rec["light_day"]),
                         ("ok", rec["photo_id"] + ".jpg", 1, "2026-12-02"))
        self.assertEqual((rec["width"], rec["height"]), (160, 120))
        self.assertEqual((rec["exposure_us"], rec["gain"]), (8000, 1.2))
        self.assertEqual((rec["focus"], rec["tent_id"], rec["config_hash"]), (1000, "big", "hash"))

    def test_photo_is_in_place_before_the_record_is_written(self):
        seen = {}
        real = camlib.atomic_write_json

        def spy(path, obj):
            if str(path).endswith(".json") and "state" not in Path(path).name:
                seen["jpg_there"] = (Path(path).with_suffix(".jpg")).exists()
                seen["part_there"] = (Path(path).with_suffix(".jpg.part")).exists()
            real(path, obj)

        with mock.patch.object(camlib, "atomic_write_json", spy):
            self.shot(fake_camera(150))
        self.assertTrue(seen["jpg_there"])
        self.assertFalse(seen["part_there"])

    def test_existing_id_is_never_reused(self):
        self.out.mkdir(parents=True)
        (self.out / "big_20261203T090000Z_aaaa.jpg").write_bytes(b"old")
        with mock.patch.object(camlib.secrets, "token_hex", side_effect=["aaaa", "bbbb"]):
            _, rec = self.shot(fake_camera(150))
        self.assertTrue(rec["photo_id"].endswith("_bbbb"))
        self.assertEqual((self.out / "big_20261203T090000Z_aaaa.jpg").read_bytes(), b"old")

    def test_state_is_updated(self):
        _, rec = self.shot(fake_camera(150))
        st = camlib.load_state_in(self.state)
        self.assertEqual((st["last_photo_id"], st["last_capture_status"], st["dark_streak"]),
                         (rec["photo_id"], "ok", 0))

    def test_publish_gets_the_record_and_cannot_fail_the_capture(self):
        got = []
        self.shot(fake_camera(150), publish=got.append)
        self.assertEqual(got[0]["status"], "ok")

        def boom(rec):
            raise RuntimeError("broker down")

        code, _ = self.shot(fake_camera(150), publish=boom)
        self.assertEqual(code, capture.EXIT_OK)


class FailureTests(CaptureTestCase):
    def test_failed_camera_writes_a_failed_record_and_no_photo(self):
        code, rec = self.shot(broken_camera)
        self.assertEqual(code, capture.EXIT_FAILED)
        self.assertEqual(self.names(), [rec["photo_id"] + ".json"])
        self.assertEqual((rec["status"], rec["file"]), ("failed", None))
        self.assertIn("no sensor", rec["error"])
        self.assertIsNone(rec["light_seen"])

    def test_empty_photo_counts_as_failure(self):
        def empty(cfg, out_path, meta_path):
            Path(out_path).write_bytes(b"")
        code, rec = self.shot(empty)
        self.assertEqual((code, rec["error"]), (capture.EXIT_FAILED, "no_photo_written"))
        self.assertEqual(self.names(), [rec["photo_id"] + ".json"])

    def test_low_disk_writes_a_failed_record_and_skips_the_camera(self):
        self.cfg["storage"]["min_free_gb"] = 10 ** 9
        camera = mock.Mock()
        code, rec = self.shot(camera)
        camera.assert_not_called()
        self.assertEqual(code, capture.EXIT_FAILED)
        self.assertTrue(rec["error"].startswith("low_disk"))
        self.assertEqual(self.names(), [rec["photo_id"] + ".json"])

    def test_low_disk_never_deletes_anything(self):
        self.out.mkdir(parents=True)
        old = self.out / "old.jpg"
        old.write_bytes(b"keep me")
        self.cfg["storage"]["min_free_gb"] = 10 ** 9
        self.shot(fake_camera(150))
        self.assertEqual(old.read_bytes(), b"keep me")

    def test_unsynced_clock_takes_no_photo(self):
        camera = mock.Mock()
        code, rec = self.shot(camera, clock_ok=False)
        camera.assert_not_called()
        self.assertEqual((code, rec), (capture.EXIT_REFUSED, None))
        self.assertEqual(self.names(), [])

    @unittest.skipIf(capture.fcntl is None, "no file locking on this platform")
    def test_second_capture_is_refused_while_one_runs(self):
        import fcntl
        self.state.mkdir(parents=True, exist_ok=True)
        with open(self.state / "capture.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, rec = self.shot(fake_camera(150))
        self.assertEqual((code, rec), (capture.EXIT_REFUSED, None))


class DarkStreakTests(CaptureTestCase):
    def test_two_dark_photos_in_a_row_warn(self):
        self.cfg["light_seen"]["brightness_threshold"] = 40.0
        _, first = self.shot(fake_camera(5), now_ts=self.ts)
        self.assertEqual(first["light_seen"], 0)
        with self.assertLogs("grow-cam", level="WARNING") as logs:
            _, second = self.shot(fake_camera(5), now_ts=self.ts + 10800)
        self.assertEqual(camlib.load_state_in(self.state)["dark_streak"], 2)
        self.assertTrue(any("2 dark photos" in line for line in logs.output))

    def test_a_light_photo_resets_and_a_failure_keeps_the_streak(self):
        self.shot(fake_camera(5))
        self.shot(broken_camera, now_ts=self.ts + 1000)
        self.assertEqual(camlib.load_state_in(self.state)["dark_streak"], 1)
        self.shot(fake_camera(200), now_ts=self.ts + 2000)
        self.assertEqual(camlib.load_state_in(self.state)["dark_streak"], 0)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_default_command_uses_config_values(self):
        cmd = capture.build_camera_cmd(make_cfg(self.tmp.name), "o.jpg.part", "m.part")
        self.assertEqual(cmd[0], "rpicam-still")
        for pair in (["--width", "4656"], ["--height", "3496"], ["--awb", "auto"],
                     ["-o", "o.jpg.part"], ["--encoding", "jpg"]):
            i = cmd.index(pair[0])
            self.assertEqual(cmd[i:i + 2], pair)
        self.assertNotIn("--shutter", cmd)

    def test_fixed_exposure_and_white_balance(self):
        cfg = make_cfg(self.tmp.name, camera={"exposure_mode": "fixed", "shutter_us": 12000,
                                              "gain": 2.0, "awb_gains": [1.8, 1.5]})
        cmd = capture.build_camera_cmd(cfg, "o", "m")
        self.assertEqual(cmd[cmd.index("--shutter") + 1], "12000")
        self.assertEqual(cmd[cmd.index("--gain") + 1], "2.0")
        self.assertEqual(cmd[cmd.index("--awbgains") + 1], "1.8,1.5")
        self.assertNotIn("--awb", cmd)

    def test_focus_command_follows_the_config(self):
        cfg = make_cfg(self.tmp.name, camera={"focus": 1250})
        self.assertEqual(capture.build_focus_cmd(cfg), [
            "v4l2-ctl", "-d", "/dev/v4l-subdev1", "--set-ctrl", "focus_absolute=1250"])


class UnitTests(unittest.TestCase):
    def test_install_writes_units_and_enables_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            dest = capture.install_units(cfg, Path(tmp) / "units", daemon_reload=False)
            files = sorted(p.name for p in dest.iterdir())
            self.assertEqual(files, ["grow-cam-capture.service", "grow-cam-capture.timer",
                                     "grow-cam-status.service"])
            timer = (dest / "grow-cam-capture.timer").read_text()
            self.assertEqual(timer.count("OnCalendar="), 5)
            self.assertIn("Persistent=false", timer)
            # No wants/ links are created: installed, not enabled.
            self.assertFalse(any(p.is_dir() for p in dest.iterdir()))


class StatusLoggingTests(CaptureTestCase):
    def test_status_log_file_is_written_when_the_logs_folder_exists(self):
        import logging
        (self.root / "data" / "logs").mkdir(parents=True)
        handler = status.setup_logging(self.cfg)
        self.addCleanup(logging.getLogger("grow-cam").removeHandler, handler)
        self.addCleanup(handler.close)
        logging.getLogger("grow-cam").info("heartbeat test line")
        handler.flush()
        self.assertIn("heartbeat test line", (self.root / "data" / "logs" / "status.log").read_text())

    def test_no_logs_folder_means_no_file_handler(self):
        self.assertIsNone(status.setup_logging(self.cfg))


class StatusTests(CaptureTestCase):
    def test_status_text(self):
        self.shot(fake_camera(150))
        text = capture.status_text(self.cfg, MST, now_ts=self.ts + 60)
        self.assertIn("ok", text)
        self.assertIn("05:00", text)
        self.assertIn("1 photo records waiting", text)

    def test_heartbeat_message(self):
        _, rec = self.shot(fake_camera(150))
        facts = {"ip": "10.0.0.5", "uptime_sec": 5, "chip_temp": 120.0, "wifi_rssi": -60,
                 "clock_synced": True, "throttled": False, "timer_enabled": False}
        msg = status.build_status(self.cfg, MST, "alive", facts=facts, now_ts=self.ts + 60)
        self.assertEqual((msg["v"], msg["type"], msg["controller_id"], msg["state"]),
                         (1, "controller_status", "growcam", "alive"))
        self.assertEqual(msg["outbox_count"], 1)
        self.assertEqual(msg["last_capture_status"], "ok")
        self.assertEqual(msg["last_capture_ts"], rec["ts"])
        self.assertEqual(msg["dark_streak"], 0)
        self.assertEqual(msg["timer_enabled"], False)
        self.assertGreater(msg["next_capture_ts"], self.ts)
        json.dumps(msg)  # serializable


if __name__ == "__main__":
    unittest.main()
