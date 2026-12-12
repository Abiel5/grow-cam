import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from helpers import make_record, put_in_archive

import dataset
import label_tool
import sync
from test_sync import FakeRemote

DAY1, DAY2 = "2026-12-02", "2026-12-03"
H = 3600


def jpeg_bytes(level=120):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (level, level, level)).save(buf, format="JPEG")
    return buf.getvalue()


class ToolTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "grow-cam"
        self.root.mkdir()
        dataset.init(self.root).close()
        self.base = 1796263204.0

    def add(self, pid, day=DAY1, hours=0, **kw):
        put_in_archive(self.root, make_record(pid, light_day=day, ts=self.base + hours * H, **kw),
                       photo_bytes=jpeg_bytes())

    def start(self, runner=None):
        dataset.ingest(self.root)
        self.app = label_tool.LabelApp(self.root, context_runner=runner)
        return self.app

    def ids(self, **kw):
        return [p["photo_id"] for p in self.app.photos(**kw)["photos"]]

    def health(self, pid):
        return self.app.photo(pid)["health"]


class ListingTests(ToolTestCase):
    def test_needs_label_is_the_default_and_shrinks_as_labels_are_added(self):
        for i, pid in enumerate(("a", "b", "c")):
            self.add(pid, hours=i)
        app = self.start()
        self.assertEqual(self.ids(), ["a", "b", "c"])
        self.assertEqual(app.photos()["left"], 3)
        app.label("a", "health", "healthy")
        self.assertEqual(self.ids(), ["b", "c"])
        self.assertEqual(self.ids(filter_="all"), ["a", "b", "c"])
        self.assertEqual(app.photos()["left"], 2)

    def test_light_day_grouping_and_filter(self):
        self.add("a", DAY1, 0)
        self.add("b", DAY1, 1)
        self.add("c", DAY2, 24)
        app = self.start()
        self.assertEqual(self.ids(day=DAY2), ["c"])
        rows = {d["light_day"]: d for d in app.days()}
        self.assertEqual((rows[DAY1]["photos"], rows[DAY1]["unlabeled"]), (2, 2))
        self.assertEqual(rows[DAY2]["photos"], 1)
        app.label("a", "health", "stressed")
        self.assertEqual({d["light_day"]: d["unlabeled"] for d in app.days()}, {DAY1: 1, DAY2: 1})

    def test_dark_filter(self):
        self.add("lit", hours=0)
        self.add("dark", hours=1, light_seen=0)
        self.start()
        self.assertEqual(self.ids(filter_="dark"), ["dark"])

    def test_failed_and_bad_photos_are_not_queued(self):
        self.add("a", hours=0)
        self.add("f", hours=1, status="failed")
        self.add("b", hours=2)
        app = self.start()
        app.set_usable("b", "bad")
        self.assertEqual(self.ids(), ["a"])

    def test_bad_arguments(self):
        self.start()
        with self.assertRaises(label_tool.ToolError):
            self.app.photos(filter_="nope")
        with self.assertRaises(label_tool.ToolError):
            self.app.photos(day="yesterday")


class LabelTests(ToolTestCase):
    def setUp(self):
        super().setUp()
        for i, pid in enumerate(("a", "b", "c", "d")):
            self.add(pid, hours=i)
        self.start()

    def test_single_labels_and_types(self):
        v = self.app.label("a", "health", "stressed")
        self.assertEqual(v["health"], "stressed")
        v = self.app.label("a", "stress_type", "light")
        self.assertEqual((v["health"], v["stress_type"]), ("stressed", "light"))
        v = self.app.label("a", "old_damage", "yes")
        self.assertTrue(v["old_damage"])
        v = self.app.label("a", "old_damage", "no")
        self.assertFalse(v["old_damage"])
        self.assertEqual(self.app.label("a", "note", "tip burn on the left")["note"],
                         "tip burn on the left")

    def test_invalid_input(self):
        for args in (("a", "health", "sick"), ("a", "mood", "x"), ("nope", "health", "healthy")):
            with self.assertRaises(label_tool.ToolError):
                self.app.label(*args)

    def test_bulk_labels_only_unlabeled_lit_usable_photos(self):
        self.add("e", hours=4, light_seen=0)       # dark, never bulk labeled
        self.add("g", hours=5, day=DAY2)           # another day
        self.start()
        self.app.label("a", "health", "stressed")  # a single label must survive
        self.app.set_usable("b", "bad")
        preview = self.app.bulk_preview(DAY1)["count"]
        self.assertEqual(preview, 2)               # c and d only
        out = self.app.bulk(DAY1, "healthy", preview)
        self.assertEqual(out["labeled"], 2)
        self.assertEqual([self.health(p) for p in "abcde"], ["stressed", None, "healthy", "healthy", None])
        self.assertIsNone(self.health("g"))
        conn = dataset.connect(self.root)
        sources = {r[0]: r[1] for r in conn.execute("SELECT photo_id, source FROM current_labels")}
        conn.close()
        self.assertEqual((sources["a"], sources["c"], sources["d"]), ("single", "bulk_day", "bulk_day"))

    def test_bulk_refuses_when_the_count_is_stale(self):
        count = self.app.bulk_preview(DAY1)["count"]
        self.app.label("a", "health", "healthy")
        with self.assertRaises(label_tool.ToolError) as ctx:
            self.app.bulk(DAY1, "healthy", count)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual([self.health(p) for p in "bcd"], [None, None, None])

    def test_bulk_rejects_bad_value_and_day(self):
        with self.assertRaises(label_tool.ToolError):
            self.app.bulk(DAY1, "fine", 4)
        with self.assertRaises(label_tool.ToolError):
            self.app.bulk_preview("whenever")


class UndoTests(ToolTestCase):
    def setUp(self):
        super().setUp()
        for i, pid in enumerate(("a", "b", "c")):
            self.add(pid, hours=i)
        self.start()

    def test_undo_restores_the_previous_label(self):
        self.app.label("a", "health", "healthy")
        self.app.label("a", "health", "stressed")
        self.assertEqual(self.app.undo()["photo_ids"], ["a"])
        self.assertEqual(self.health("a"), "healthy")
        self.app.undo()
        self.assertIsNone(self.health("a"))

    def test_undo_a_bad_photo_mark(self):
        self.app.set_usable("a", "bad")
        self.app.undo()
        self.assertIn("a", self.ids())

    def test_undo_a_bulk_removes_the_whole_batch(self):
        self.app.label("a", "health", "stressed")
        n = self.app.bulk_preview(DAY1)["count"]
        self.app.bulk(DAY1, "healthy", n)
        self.assertEqual(sorted(self.app.undo()["photo_ids"]), ["b", "c"])
        self.assertEqual([self.health(p) for p in "abc"], ["stressed", None, None])

    def test_nothing_to_undo(self):
        with self.assertRaises(label_tool.ToolError) as ctx:
            self.app.undo()
        self.assertEqual(ctx.exception.status, 409)


class CompareTests(ToolTestCase):
    def test_same_time_slot_on_earlier_days(self):
        self.add("today", DAY2, 72)
        self.add("d1", DAY1, 72 - 24 + 1)    # one hour off, still the same slot
        self.add("d2", DAY1, 72 - 48)
        self.add("other_slot", DAY1, 72 - 24 + 10)   # ten hours off: not this slot
        self.add("tent_two", DAY1, 72 - 24, tent="small")
        self.start()
        found = {c["days_back"]: c["photo_id"] for c in self.app.photo("today")["compare"]}
        self.assertEqual(found, {1: "d1", 2: "d2"})

    def test_no_earlier_photos(self):
        self.add("only")
        self.start()
        self.assertEqual(self.app.photo("only")["compare"], [])


class ImageTests(ToolTestCase):
    def test_thumbnails_are_made_once_and_cached(self):
        self.add("a")
        self.start()
        thumb = self.app.image_path("a", "thumb")
        self.assertEqual(thumb.parent, self.root / "cache" / "thumbs")
        from PIL import Image
        with Image.open(thumb) as im:
            self.assertLessEqual(max(im.size), label_tool.SIZES["thumb"])
        stamp = thumb.stat().st_mtime_ns
        self.assertEqual(self.app.image_path("a", "thumb").stat().st_mtime_ns, stamp)
        self.assertEqual(self.app.image_path("a", "full").parent, self.root / "archive" / "big" / DAY1)

    def test_unknown_photo_size_and_failed_photo(self):
        self.add("a")
        self.add("f", status="failed", hours=1)
        self.start()
        for pid, size in (("nope", "thumb"), ("f", "thumb"), ("a", "huge")):
            with self.assertRaises(label_tool.ToolError):
                self.app.image_path(pid, size)

    def test_a_database_row_pointing_outside_the_archive_is_refused(self):
        self.add("a")
        self.start()
        secret = Path(self.tmp.name) / "secret.jpg"
        secret.write_bytes(jpeg_bytes())
        conn = dataset.connect(self.root)
        with conn:
            conn.execute("UPDATE photos SET file = ? WHERE photo_id = 'a'", ("../../secret.jpg",))
        conn.close()
        with self.assertRaises(label_tool.ToolError):
            self.app.image_path("a", "full")


class ContextTests(ToolTestCase):
    def runner(self, tables, calls):
        def run(sql):
            calls.append(sql)
            if "sqlite_master" in sql:
                return [{"name": t} for t in tables]
            if "sensor_readings" in sql:
                return [{"ts": 1, "ph": 6.0, "ec": 900, "water_temp_f": 68.0,
                         "air_temp_f": 75.0, "air_humidity": 50.0}]
            if "dosing_events" in sql:
                return [{"ts": 2, "pump_id": "micro", "volume_ml": 4.0, "grow_stage": "veg",
                         "ph_before": 6.1}]
            return [{"ts": 3, "type": "flip", "tent_id": "big", "data": "{}", "note": ""}]
        return run

    def test_all_sources(self):
        calls = []
        self.add("a")
        app = self.start(self.runner(["sensor_readings", "dosing_events", "events"], calls))
        data = app.context(DAY1)
        self.assertEqual((len(data["sensors"]), len(data["doses"]), len(data["events"])), (1, 1, 1))
        self.assertTrue(all(s.lstrip().upper().startswith("SELECT") for s in calls))

    def test_without_the_grow_tables_only_sensors_and_doses(self):
        self.add("a")
        app = self.start(self.runner(["sensor_readings", "dosing_events"], []))
        self.assertIsNone(app.context(DAY1)["events"])

    def test_results_are_cached(self):
        calls = []
        self.add("a")
        app = self.start(self.runner(["sensor_readings"], calls))
        app.context(DAY1)
        n = len(calls)
        app.context(DAY1)
        self.assertEqual(len(calls), n)
        self.assertTrue((self.root / "cache" / f"context-{DAY1}.json").exists())

    def test_bad_day(self):
        self.add("a")
        app = self.start(self.runner([], []))
        with self.assertRaises(label_tool.ToolError):
            app.context("1; DROP TABLE x")

    def test_queries_are_read_only_selects_with_numeric_bounds(self):
        calls = []
        self.add("a")
        app = self.start(self.runner(["sensor_readings", "dosing_events", "events"], calls))
        app.context(DAY1)
        for sql in calls:
            self.assertTrue(sql.startswith("SELECT"), sql)
            for word in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", ";"):
                self.assertNotIn(word, sql.upper())


class HttpTests(ToolTestCase):
    def setUp(self):
        super().setUp()
        self.add("a")
        self.add("b", hours=1)
        self.start()
        self.server = label_tool.make_server(self.app, 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, host=None):
        headers = {"Content-Type": "application/json"}
        if host:
            headers["Host"] = host
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, res.headers.get("Content-Type"), res.read()
        except urllib.error.HTTPError as err:
            try:
                return err.code, err.headers.get("Content-Type"), err.read()
            finally:
                err.close()

    def test_binds_to_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_page_and_api(self):
        status, ctype, body = self.call("/")
        self.assertEqual((status, ctype), (200, "text/html; charset=utf-8"))
        self.assertIn(b"Grow cam labeling", body)
        status, _, body = self.call("/api/photos")
        self.assertEqual([p["photo_id"] for p in json.loads(body)["photos"]], ["a", "b"])

    def test_label_and_undo_over_http(self):
        status, _, body = self.call("/api/label", {"photo_id": "a", "kind": "health",
                                                    "value": "healthy"})
        self.assertEqual((status, json.loads(body)["health"]), (200, "healthy"))
        self.assertEqual(self.call("/api/undo", {})[0], 200)
        self.assertEqual(self.call("/api/undo", {})[0], 409)

    def test_images(self):
        status, ctype, body = self.call("/img/a/thumb")
        self.assertEqual((status, ctype), (200, "image/jpeg"))
        self.assertTrue(body.startswith(b"\xff\xd8"))

    def test_only_photos_by_id_can_be_fetched(self):
        for path in ("/img/..%2f..%2fdataset.db/full", "/img/a/../../dataset.db",
                     "/img/nope/thumb", "/dataset.db", "/archive/big/x.jpg",
                     "/api/../../etc/passwd"):
            self.assertIn(self.call(path)[0], (400, 404), path)

    def test_other_host_names_are_refused(self):
        self.assertEqual(self.call("/api/photos", host="evil.example.com")[0], 403)
        self.assertEqual(self.call("/api/photos", host=f"localhost:{self.port}")[0], 200)

    def test_bad_json_is_a_client_error(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/label", data=b"{nope",
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)


class SyncButtonTests(ToolTestCase):
    def setUp(self):
        super().setUp()
        self.pi = FakeRemote(Path(self.tmp.name) / "pi-outbox")
        self.app = label_tool.LabelApp(self.root, remote_factory=lambda: self.pi)

    def on_pi(self):
        return sorted(self.pi.list_files())

    def test_preview_reports_what_is_waiting_and_changes_nothing(self):
        self.pi.add_pair("big_a")
        self.pi.add_pair("big_f", status="failed")
        out = self.app.sync_preview()
        self.assertEqual(out["waiting"], 2)
        self.assertEqual(out["errors"], [])
        self.assertEqual(len(self.on_pi()), 3)
        self.assertEqual(list((self.root / "archive").rglob("*.jpg")), [])
        self.assertEqual(self.app.photos()["photos"], [])

    def test_preview_with_nothing_waiting(self):
        self.assertEqual(self.app.sync_preview()["waiting"], 0)

    def test_sync_moves_verifies_ingests_backs_up_and_reports(self):
        self.pi.add_pair("big_a", photo=jpeg_bytes())
        self.pi.add_pair("big_b", photo=jpeg_bytes(), ts=self.base + 3 * H)
        out = self.app.run_sync()
        self.assertEqual(out["summary"], {"waiting": 2, "copied": 4, "verified": 4, "deleted": 2, "skipped": 0})
        self.assertEqual((out["ingest"]["added"], out["errors"]), (2, []))
        self.assertTrue(Path(out["backup"]).is_file())
        self.assertEqual(self.on_pi(), [])
        self.assertEqual(sorted(p["photo_id"] for p in self.app.photos()["photos"]), ["big_a", "big_b"])
        self.assertEqual(self.app.photos()["left"], 2)
        self.assertEqual(len(out["gaps"]), 1)
        self.assertIn("2 of 5 photos", out["gaps"][0])

    def test_a_second_sync_is_a_no_op(self):
        self.pi.add_pair("big_a", photo=jpeg_bytes())
        self.app.run_sync()
        out = self.app.run_sync()
        self.assertEqual((out["summary"]["copied"], out["summary"]["deleted"], out["ingest"]["added"]), (0, 0, 0))

    def test_a_damaged_copy_is_reported_and_the_pi_keeps_its_files(self):
        self.pi.add_pair("big_a", photo=jpeg_bytes())
        self.pi.corrupt.add("big_a.jpg")
        out = self.app.run_sync()
        self.assertEqual(len(out["errors"]), 1)
        self.assertEqual(self.on_pi(), ["big_a.jpg", "big_a.json"])
        self.assertEqual(self.app.photos()["photos"], [])

    def test_a_conflict_stops_with_a_409_and_deletes_nothing(self):
        self.pi.add_pair("big_a", photo=jpeg_bytes(100))
        folder = self.root / "archive" / "big" / DAY1
        folder.mkdir(parents=True)
        (folder / "big_a.jpg").write_bytes(b"different")
        with self.assertRaises(label_tool.ToolError) as ctx:
            self.app.run_sync()
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(len(self.on_pi()), 2)

    def test_pi_unreachable_is_a_502_with_a_message(self):
        def broken():
            raise OSError("ssh not found")
        app = label_tool.LabelApp(self.root, remote_factory=broken)
        with self.assertRaises(label_tool.ToolError) as ctx:
            app.sync_preview()
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("camera Pi", str(ctx.exception))

    def test_a_ssh_failure_midway_is_a_502(self):
        class Failing(FakeRemote):
            def list_files(self):
                raise sync.SyncError("ssh failed: connection refused")
        app = label_tool.LabelApp(self.root, remote_factory=lambda: Failing(Path(self.tmp.name) / "x"))
        with self.assertRaises(label_tool.ToolError) as ctx:
            app.run_sync()
        self.assertEqual(ctx.exception.status, 502)

    def test_only_one_sync_runs_at_a_time(self):
        self.app.sync_lock.acquire()
        self.addCleanup(self.app.sync_lock.release)
        for call in (self.app.sync_preview, self.app.run_sync):
            with self.assertRaises(label_tool.ToolError) as ctx:
                call()
            self.assertEqual(ctx.exception.status, 409)

    def test_missing_drive_is_refused(self):
        gone = Path(self.tmp.name) / "no-drive" / "grow-cam"
        with self.assertRaises(dataset.DatasetError):
            label_tool.LabelApp(gone)

    def test_over_http(self):
        self.pi.add_pair("big_a", photo=jpeg_bytes())
        server = label_tool.make_server(self.app, 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def call(path, body=None, host=None):
            headers = {"Content-Type": "application/json"}
            if host:
                headers["Host"] = host
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers,
                                         data=json.dumps(body).encode() if body is not None else None)
            try:
                with urllib.request.urlopen(req, timeout=20) as res:
                    return res.status, json.loads(res.read())
            except urllib.error.HTTPError as err:
                try:
                    return err.code, json.loads(err.read())
                finally:
                    err.close()

        self.assertEqual(call("/api/sync_preview")[1]["waiting"], 1)
        self.assertEqual(call("/api/sync_preview", host="evil.example.com")[0], 403)
        self.assertEqual(call("/api/sync", host="evil.example.com", body={})[0], 403)
        status, data = call("/api/sync", body={})
        self.assertEqual((status, data["summary"]["deleted"]), (200, 1))
        self.assertEqual(call("/api/sync_preview")[1]["waiting"], 0)


if __name__ == "__main__":
    unittest.main()
