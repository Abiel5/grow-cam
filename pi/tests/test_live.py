import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from helpers import MST, local_ts, make_cfg

import camlib
import live


class AvailabilityTests(unittest.TestCase):
    """Default schedule: lights 18:00 to 10:00, so one of the photo times is 02:00."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(Path(self.tmp.name))
        self.assertIn("02:00", camlib.photo_times_text(self.cfg))
        self.slot = local_ts(2026, 12, 3, 2, 0)

    def at(self, offset, last=None):
        return live.availability(self.cfg, self.slot + offset, MST, last)

    def test_far_from_a_photo_is_ready_for_the_full_time(self):
        out = self.at(-3600)
        self.assertEqual(out["state"], "ready")
        self.assertEqual(out["run_s"], live.MAX_STREAM_S)
        self.assertEqual(out["next_photo"], "02:00")

    def test_a_close_photo_warns_and_shortens_the_run(self):
        out = self.at(-300)
        self.assertEqual(out["state"], "warn")
        self.assertEqual(out["run_s"], 300 - live.STOP_BEFORE_S)

    def test_the_run_always_ends_before_the_photo(self):
        for left in range(live.BLOCK_S, live.MAX_STREAM_S + 200, 7):
            out = self.at(-left)
            self.assertNotEqual(out["state"], "blocked")
            self.assertLessEqual(out["run_s"], left - live.STOP_BEFORE_S)

    def test_very_close_is_blocked(self):
        out = self.at(-90)
        self.assertEqual(out["state"], "blocked")
        self.assertEqual(out["run_s"], 0)
        self.assertGreater(out["retry_in_s"], 90)

    def test_blocked_until_the_photo_is_recorded(self):
        self.assertEqual(self.at(20)["state"], "blocked")
        self.assertEqual(self.at(20, last=self.slot - 10800)["state"], "blocked")
        self.assertEqual(self.at(20, last=self.slot + 11)["state"], "ready")

    def test_a_missed_photo_does_not_block_forever(self):
        self.assertEqual(self.at(live.CAPTURE_GRACE_S + 1)["state"], "ready")


class FrameTests(unittest.TestCase):
    def frames(self, data, chunk):
        return list(live.read_frames(io.BufferedReader(io.BytesIO(data)), chunk))

    def test_splits_back_to_back_images_at_any_chunk_size(self):
        a, b = b"\xff\xd8first\xff\xd9", b"\xff\xd8second\xff\xd9"
        for chunk in (1, 3, 7, 1000):
            self.assertEqual(self.frames(a + b, chunk), [a, b])

    def test_drops_leading_noise_and_a_cut_off_image(self):
        a = b"\xff\xd8first\xff\xd9"
        self.assertEqual(self.frames(b"noise" + a + b"\xff\xd8half", 4), [a])


class CommandTests(unittest.TestCase):
    def test_uses_the_allowed_time_and_the_photo_white_balance(self):
        cfg = make_cfg("unused", camera={"awb_gains": [1.4, 2.7]})
        cmd = live.build_stream_cmd(cfg, 240)
        self.assertEqual(cmd[cmd.index("-t") + 1], "240000")
        self.assertEqual(cmd[cmd.index("--awbgains") + 1], "1.4,2.7")


class FakeProc:
    def __init__(self, cmd, stdout=None, stderr=None):
        self.stdout = io.BufferedReader(io.BytesIO(b"\xff\xd8one\xff\xd9\xff\xd8two\xff\xd9"))
        self.ended = False

    def poll(self):
        return 0 if self.ended else None

    def terminate(self):
        self.ended = True

    def wait(self, timeout=None):
        return 0


class CameraTests(unittest.TestCase):
    def test_a_new_stream_ends_the_old_one(self):
        cam = live.Camera(popen=FakeProc)
        first = cam.start(["x"], 60, "a")
        second = cam.start(["x"], 60, "b")
        self.assertTrue(first.ended)
        cam.stop(first)  # the old stream's cleanup must not end the new one
        self.assertFalse(second.ended)
        self.assertEqual(cam.state()["stream_id"], "b")
        cam.stop()
        self.assertTrue(second.ended)
        self.assertFalse(cam.state()["streaming"])


class ServerTests(unittest.TestCase):
    def serve(self, allowed, state="ready"):
        self.procs = []

        def popen(*args, **kwargs):
            self.procs.append(FakeProc(*args, **kwargs))
            return self.procs[-1]

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = make_cfg(Path(tmp.name))
        avail = {"state": state, "run_s": 60}
        server = live.LiveServer(("127.0.0.1", 0), "unused", allowed, live.Camera(popen=popen))
        server.current = lambda: (cfg, avail)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def status_code(self, url):
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code

    def test_streams_the_frames_and_frees_the_camera(self):
        base = self.serve({"127.0.0.1"})
        with mock.patch.object(live.subprocess, "run") as run:
            run.return_value.returncode = 0
            with urllib.request.urlopen(base + "/stream?id=a", timeout=5) as resp:
                self.assertIn("multipart/x-mixed-replace", resp.headers["Content-Type"])
                body = resp.read()
        self.assertIn(b"one", body)
        self.assertIn(b"two", body)
        with urllib.request.urlopen(base + "/status", timeout=5) as resp:
            self.assertFalse(json.load(resp)["streaming"])

    def test_refuses_near_a_photo_without_touching_the_camera(self):
        base = self.serve({"127.0.0.1"}, state="blocked")
        self.assertEqual(self.status_code(base + "/stream"), 409)
        self.assertEqual(self.procs, [])

    def test_refuses_an_unlisted_address(self):
        base = self.serve({"10.9.9.9"})
        self.assertEqual(self.status_code(base + "/stream"), 403)
        self.assertEqual(self.procs, [])


if __name__ == "__main__":
    unittest.main()
