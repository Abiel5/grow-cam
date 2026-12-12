import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import make_record

import dataset
import sync


class FakeRemote:
    """A folder standing in for the Pi's outbox, with switches for things going wrong."""

    def __init__(self, folder):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.corrupt = set()       # names whose copy arrives damaged
        self.die_on_fetch = None   # raise on the Nth fetch (1-based)
        self.fetches = 0
        self.deleted = []

    def add_pair(self, photo_id, photo=b"jpeg-bytes", **kw):
        rec = make_record(photo_id, **kw)
        (self.dir / f"{photo_id}.json").write_text(json.dumps(rec))
        if rec["status"] == "ok":
            (self.dir / f"{photo_id}.jpg").write_bytes(photo)
        return rec

    # the interface sync.py uses
    def list_files(self):
        return {p.name: p.stat().st_size for p in self.dir.iterdir() if p.is_file()}

    def sha256(self, names):
        return {n: hashlib.sha256((self.dir / n).read_bytes()).hexdigest() for n in names}

    def read(self, name):
        return (self.dir / name).read_bytes()

    def fetch(self, name, dest_path):
        self.fetches += 1
        if self.die_on_fetch == self.fetches:
            Path(dest_path).write_bytes(b"half")
            raise KeyboardInterrupt("connection dropped")
        data = (self.dir / name).read_bytes()
        Path(dest_path).write_bytes(b"damaged" if name in self.corrupt else data)

    def delete(self, names):
        for n in names:
            (self.dir / n).unlink(missing_ok=True)
            self.deleted.append(n)


class SyncTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "grow-cam"
        self.root.mkdir()
        self.pi = FakeRemote(self.base / "pi-outbox")

    def run_sync(self, **kw):
        return sync.sync(self.pi, self.root, log=lambda *_: None, **kw)

    def archived(self):
        return sorted(p.relative_to(self.root / "archive").as_posix()
                      for p in (self.root / "archive").rglob("*") if p.is_file())

    def on_pi(self):
        return sorted(self.pi.list_files())


class BasicSyncTests(SyncTestCase):
    def test_pairs_are_copied_verified_and_removed_from_the_pi(self):
        self.pi.add_pair("big_a", photo=b"AAA")
        self.pi.add_pair("big_b", light_day="2026-12-03", photo=b"BBB")
        s = self.run_sync()
        self.assertEqual((s["copied"], s["verified"], s["deleted"], s["errors"]), (4, 4, 2, []))
        self.assertEqual(self.archived(), [
            "big/2026-12-02/big_a.jpg", "big/2026-12-02/big_a.json",
            "big/2026-12-03/big_b.jpg", "big/2026-12-03/big_b.json"])
        self.assertEqual((self.root / "archive/big/2026-12-02/big_a.jpg").read_bytes(), b"AAA")
        self.assertEqual(self.on_pi(), [])

    def test_failed_record_has_no_photo_and_still_moves(self):
        self.pi.add_pair("big_f", status="failed")
        s = self.run_sync()
        self.assertEqual((s["copied"], s["deleted"]), (1, 1))
        self.assertEqual(self.archived(), ["big/2026-12-02/big_f.json"])

    def test_json_is_deleted_before_the_photo(self):
        self.pi.add_pair("big_a")
        self.run_sync()
        self.assertEqual(self.pi.deleted, ["big_a.json", "big_a.jpg"])

    def test_rerun_is_a_no_op(self):
        self.pi.add_pair("big_a")
        self.run_sync()
        before = self.archived()
        s = self.run_sync()
        self.assertEqual((s["copied"], s["deleted"], s["errors"]), (0, 0, []))
        self.assertEqual(self.archived(), before)

    def test_unfinished_files_on_the_pi_are_never_touched(self):
        self.pi.add_pair("big_a")
        (self.pi.dir / "big_x.jpg.part").write_bytes(b"in progress")
        (self.pi.dir / "big_y.json.tmp").write_bytes(b"{}")
        self.run_sync()
        self.assertEqual(self.on_pi(), ["big_x.jpg.part", "big_y.json.tmp"])


class SafetyTests(SyncTestCase):
    def test_a_damaged_copy_keeps_the_pi_files(self):
        self.pi.add_pair("big_a")
        self.pi.add_pair("big_b")
        self.pi.corrupt.add("big_a.jpg")
        s = self.run_sync()
        self.assertEqual(s["deleted"], 1)
        self.assertEqual(len(s["errors"]), 1)
        self.assertIn("big_a", s["errors"][0])
        self.assertEqual(self.on_pi(), ["big_a.jpg", "big_a.json"])
        self.assertFalse(any(p.endswith(".part") or p.endswith("big_a.jpg")
                             for p in self.archived()))

    def test_interrupted_sync_resumes_without_loss_or_duplicates(self):
        self.pi.add_pair("big_a", photo=b"AAA")
        self.pi.add_pair("big_b", photo=b"BBB")
        self.pi.add_pair("big_c", photo=b"CCC")
        self.pi.die_on_fetch = 4  # drops while copying big_b's JSON... after big_a is done
        with self.assertRaises(KeyboardInterrupt):
            self.run_sync()
        self.assertEqual(len(self.pi.list_files()), 4)  # big_a is gone, the rest are safe
        self.pi.die_on_fetch = None
        s = self.run_sync()
        self.assertEqual(s["errors"], [])
        self.assertEqual(self.on_pi(), [])
        self.assertEqual(len(self.archived()), 6)
        self.assertFalse(any(p.endswith(".part") for p in self.archived()))
        for pid, data in (("a", b"AAA"), ("b", b"BBB"), ("c", b"CCC")):
            self.assertEqual((self.root / f"archive/big/2026-12-02/big_{pid}.jpg").read_bytes(), data)

    def test_interrupted_delete_is_cleaned_up_next_time(self):
        self.pi.add_pair("big_a")
        self.run_sync()
        self.pi.add_pair("big_a")  # as if the Pi still held a pair whose copy is archived
        (self.pi.dir / "big_a.json").unlink()  # JSON was deleted first, then it dropped
        s = self.run_sync()
        self.assertEqual((s["deleted"], s["errors"]), (1, []))
        self.assertEqual(self.on_pi(), [])

    def test_different_file_already_archived_stops_everything(self):
        self.pi.add_pair("big_a", photo=b"new")
        self.pi.add_pair("big_b")
        folder = self.root / "archive/big/2026-12-02"
        folder.mkdir(parents=True)
        (folder / "big_a.jpg").write_bytes(b"something else")
        with self.assertRaises(sync.ConflictError):
            self.run_sync()
        self.assertEqual(len(self.on_pi()), 4)
        self.assertEqual((folder / "big_a.jpg").read_bytes(), b"something else")

    def test_identical_file_already_archived_is_skipped_not_recopied(self):
        self.pi.add_pair("big_a", photo=b"same")
        folder = self.root / "archive/big/2026-12-02"
        folder.mkdir(parents=True)
        (folder / "big_a.jpg").write_bytes(b"same")
        s = self.run_sync()
        self.assertEqual((s["skipped"], s["copied"], s["deleted"]), (1, 1, 1))  # json copied

    def test_stale_part_files_from_an_earlier_run_are_cleared(self):
        self.pi.add_pair("big_a")
        folder = self.root / "archive/big/2026-12-02"
        folder.mkdir(parents=True)
        (folder / "old.jpg.part").write_bytes(b"x")
        self.run_sync()
        self.assertNotIn("big/2026-12-02/old.jpg.part", self.archived())

    def test_missing_drive_aborts_and_creates_nothing(self):
        gone = self.base / "unplugged" / "grow-cam"
        self.pi.add_pair("big_a")
        with self.assertRaises(dataset.DatasetError):
            sync.sync(self.pi, gone, log=lambda *_: None)
        self.assertFalse(gone.parent.exists())
        self.assertEqual(len(self.on_pi()), 2)

    def test_not_enough_space_aborts_before_copying(self):
        self.pi.add_pair("big_a")
        with mock.patch.object(sync.shutil, "disk_usage",
                               return_value=mock.Mock(free=sync.FREE_MARGIN)):
            with self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertEqual(len(self.on_pi()), 2)
        self.assertEqual(self.archived(), [])

    def test_bad_records_are_left_on_the_pi(self):
        self.pi.add_pair("big_a")
        (self.pi.dir / "big_bad.json").write_text("{nope")
        evil = make_record("big_evil", tent="..", light_day="2026-12-02")
        (self.pi.dir / "big_evil.json").write_text(json.dumps(evil))
        mismatch = make_record("big_other")
        (self.pi.dir / "big_mismatch.json").write_text(json.dumps(mismatch))
        (self.pi.dir / "big_lonely.jpg").write_bytes(b"no record")
        s = self.run_sync()
        self.assertEqual(s["deleted"], 1)
        self.assertEqual(len(s["errors"]), 4)
        self.assertEqual(self.on_pi(), ["big_bad.json", "big_evil.json", "big_lonely.jpg",
                                        "big_mismatch.json"])
        self.assertEqual(self.archived(), ["big/2026-12-02/big_a.jpg", "big/2026-12-02/big_a.json"])

    def test_record_whose_photo_is_missing_is_reported(self):
        self.pi.add_pair("big_a")
        (self.pi.dir / "big_a.jpg").unlink()
        s = self.run_sync()
        self.assertEqual((s["deleted"], len(s["errors"])), (0, 1))
        self.assertEqual(self.on_pi(), ["big_a.json"])


class DryRunTests(SyncTestCase):
    def test_dry_run_changes_nothing(self):
        self.pi.add_pair("big_a")
        self.pi.add_pair("big_f", status="failed")
        s = self.run_sync(dry_run=True)
        self.assertEqual((s["copied"], s["deleted"]), (0, 0))
        self.assertEqual(len(s["would"]), 5)
        self.assertEqual(len(self.on_pi()), 3)
        self.assertEqual(list(self.root.iterdir()), [])


class GapReportTests(SyncTestCase):
    def test_gaps_failed_captures_and_missing_days(self):
        def put(pid, day, status="ok"):
            rec = make_record(pid, light_day=day, status=status)
            folder = self.root / "archive/big" / day
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{pid}.json").write_text(json.dumps(rec))
        for i in range(5):
            put(f"d1_{i}", "2026-12-01")
        for i in range(4):
            put(f"d3_{i}", "2026-12-03")
        put("d3_f", "2026-12-03", status="failed")
        for i in range(2):
            put(f"d4_{i}", "2026-12-04")
        lines = sync.gap_report(self.root)
        self.assertEqual(lines, [
            "big 2026-12-02: 0 of 5 photos",
            "big 2026-12-03: 4 of 5 photos, 1 failed capture(s)",
            "big 2026-12-04: 2 of 5 photos (newest day, may still be in progress)"])

    def test_no_photos_no_report(self):
        self.assertEqual(sync.gap_report(self.root), [])


if __name__ == "__main__":
    unittest.main()
