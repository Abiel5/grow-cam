import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from helpers import make_record, put_in_archive

import dataset


class DatasetTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "grow-cam"
        self.root.mkdir()
        dataset.init(self.root).close()

    def conn(self):
        c = dataset.connect(self.root)
        self.addCleanup(c.close)
        return c

    def add(self, photo_id, **kw):
        put_in_archive(self.root, make_record(photo_id, **kw))

    def count(self, table="photos"):
        c = self.conn()
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class InitTests(DatasetTestCase):
    def test_init_is_repeatable_and_sets_version(self):
        dataset.init(self.root).close()
        c = self.conn()
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], dataset.SCHEMA_VERSION)
        for name in dataset.SUBFOLDERS:
            self.assertTrue((self.root / name).is_dir())

    def test_missing_root_is_refused_and_nothing_is_created(self):
        gone = Path(self.tmp.name) / "no-drive" / "grow-cam"
        for fn in (dataset.init, dataset.ingest, dataset.backup, dataset.rebuild):
            with self.assertRaises(dataset.DatasetError):
                fn(gone)
        self.assertFalse(gone.parent.exists())

    def test_other_commands_need_init_first(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        with self.assertRaises(dataset.DatasetError):
            dataset.connect(empty)


class IngestTests(DatasetTestCase):
    def test_ingest_twice_gives_no_duplicates(self):
        self.add("big_a")
        self.add("big_b", status="failed")
        first = dataset.ingest(self.root)
        second = dataset.ingest(self.root)
        self.assertEqual((first["added"], first["updated"]), (2, 0))
        self.assertEqual((second["added"], second["updated"]), (0, 2))
        self.assertEqual(self.count(), 2)

    def test_fields_and_relative_paths(self):
        self.add("big_a")
        dataset.ingest(self.root)
        row = self.conn().execute("SELECT * FROM photos").fetchone()
        self.assertEqual(row["file"], "big/2026-12-02/big_a.jpg")
        self.assertEqual((row["status"], row["focus"], row["light_seen"]), ("ok", 1000, 1))
        self.assertIn('"photo_id": "big_a"', row["raw_json"])

    def test_failed_record_has_no_file(self):
        self.add("big_f", status="failed")
        dataset.ingest(self.root)
        row = self.conn().execute("SELECT * FROM photos").fetchone()
        self.assertEqual((row["status"], row["file"], row["error"]), ("failed", None, "boom"))

    def test_bad_json_is_reported_and_skipped(self):
        self.add("big_a")
        folder = put_in_archive(self.root, make_record("big_b"))
        (folder / "big_b.json").write_text("{not json")
        (folder / "big_c.json").write_text('{"photo_id": "big_c"}')
        result = dataset.ingest(self.root)
        self.assertEqual((result["added"], result["bad"]), (1, 2))
        self.assertEqual(len(result["problems"]), 2)
        self.assertEqual(self.count(), 1)

    def test_record_whose_photo_is_missing_is_reported(self):
        folder = put_in_archive(self.root, make_record("big_a"))
        (folder / "big_a.jpg").unlink()
        result = dataset.ingest(self.root)
        self.assertEqual((result["added"], result["bad"]), (0, 1))
        self.assertIn("missing", result["problems"][0])

    def test_reviewed_usable_mark_survives_reingest(self):
        self.add("big_a")
        dataset.ingest(self.root)
        c = self.conn()
        dataset.set_usable(c, "big_a", "bad")
        dataset.ingest(self.root)
        self.assertEqual(c.execute("SELECT usable FROM photos").fetchone()[0], "bad")


class LabelTests(DatasetTestCase):
    def setUp(self):
        super().setUp()
        for n in "abc":
            self.add(f"big_{n}", ts=1796263204.2 + ord(n))
        dataset.ingest(self.root)
        self.c = self.conn()

    def current(self, pid, kind="health"):
        r = self.c.execute("SELECT value FROM current_labels WHERE photo_id=? AND kind=?",
                           (pid, kind)).fetchone()
        return r[0] if r else None

    def test_latest_label_wins_and_history_is_kept(self):
        dataset.add_label(self.c, "big_a", "health", "healthy")
        dataset.add_label(self.c, "big_a", "health", "stressed")
        self.assertEqual(self.current("big_a"), "stressed")
        self.assertEqual(self.count("labels"), 2)

    def test_kinds_are_independent(self):
        dataset.add_label(self.c, "big_a", "health", "stressed")
        dataset.add_label(self.c, "big_a", "stress_type", "nutrient")
        self.assertEqual(self.current("big_a"), "stressed")
        self.assertEqual(self.current("big_a", "stress_type"), "nutrient")

    def test_invalid_labels_are_rejected(self):
        for args in (("health", "sick"), ("stress_type", "boredom"), ("mood", "x")):
            with self.assertRaises(dataset.DatasetError):
                dataset.add_label(self.c, "big_a", *args)
        with self.assertRaises(dataset.DatasetError):
            dataset.add_label(self.c, "big_a", "health", "healthy", source="robot")

    def test_unknown_photo_is_rejected_by_foreign_key(self):
        with self.assertRaises(sqlite3.IntegrityError):
            dataset.add_label(self.c, "nope", "health", "healthy")

    def test_queue_skips_labeled_bad_and_failed(self):
        self.add("big_x", status="failed")
        self.add("big_d", ts=1796263204.2 + 500)
        dataset.ingest(self.root)
        self.assertEqual([r["photo_id"] for r in dataset.queue(self.c)],
                         ["big_a", "big_b", "big_c", "big_d"])
        dataset.add_label(self.c, "big_a", "health", "unsure")  # unsure is still a decision
        dataset.set_usable(self.c, "big_b", "bad")
        self.assertEqual([r["photo_id"] for r in dataset.queue(self.c)], ["big_c", "big_d"])

    def test_queue_filters(self):
        self.add("big_n", light_day="2026-12-03", light_seen=0, ts=1796263204.2 + 99999)
        dataset.ingest(self.root)
        self.assertEqual([r["photo_id"] for r in dataset.queue(self.c, light_day="2026-12-03")],
                         ["big_n"])
        self.assertEqual([r["photo_id"] for r in dataset.queue(self.c, dark_only=True)], ["big_n"])

    def test_rebuild_keeps_labels_and_marks(self):
        dataset.add_label(self.c, "big_a", "health", "healthy")
        dataset.set_usable(self.c, "big_b", "bad")
        result = dataset.rebuild(self.root)
        self.assertEqual((result["added"], result["bad"]), (3, 0))
        c = self.conn()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM labels").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT usable FROM photos WHERE photo_id='big_b'").fetchone()[0],
                         "bad")
        self.assertEqual(c.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_rebuild_reports_labels_whose_photo_left_the_archive(self):
        dataset.add_label(self.c, "big_a", "health", "healthy")
        folder = self.root / "archive" / "big" / "2026-12-02"
        (folder / "big_a.json").unlink()
        (folder / "big_a.jpg").unlink()
        result = dataset.rebuild(self.root)
        self.assertTrue(any("not in the archive" in p for p in result["problems"]))
        self.assertEqual(self.conn().execute("SELECT COUNT(*) FROM labels").fetchone()[0], 1)


class BackupTests(DatasetTestCase):
    def test_backup_is_a_readable_copy(self):
        self.add("big_a")
        dataset.ingest(self.root)
        path = dataset.backup(self.root, today=date(2026, 12, 3))
        self.assertEqual(path.name, "dataset-2026-12-03.db")
        copy = sqlite3.connect(path)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM photos").fetchone()[0], 1)
        copy.close()
        self.assertEqual(list((self.root / "backups").glob("*.part")), [])

    def test_only_the_newest_thirty_are_kept(self):
        for day in range(1, 29):
            dataset.backup(self.root, today=date(2026, 11, day))
        for day in range(1, 6):
            dataset.backup(self.root, today=date(2026, 12, day))
        names = sorted(p.name for p in (self.root / "backups").glob("dataset-*.db"))
        self.assertEqual(len(names), 30)
        self.assertEqual(names[0], "dataset-2026-11-04.db")
        self.assertEqual(names[-1], "dataset-2026-12-05.db")

    def test_same_day_backup_replaces_the_copy(self):
        dataset.backup(self.root, today=date(2026, 12, 3))
        dataset.backup(self.root, today=date(2026, 12, 3))
        self.assertEqual(len(list((self.root / "backups").glob("dataset-*.db"))), 1)


class StatsExportTests(DatasetTestCase):
    def setUp(self):
        super().setUp()
        for i, (pid, day) in enumerate([("big_a", "2026-12-02"), ("big_b", "2026-12-02"),
                                        ("big_c", "2026-12-03")]):
            self.add(pid, light_day=day, ts=1796263204.2 + i)
        self.add("big_f", light_day="2026-12-03", status="failed", ts=1796263204.2 + 9)
        dataset.ingest(self.root)
        self.c = self.conn()

    def test_stats(self):
        dataset.add_label(self.c, "big_a", "health", "healthy")
        dataset.set_usable(self.c, "big_b", "bad")
        rows = {r["light_day"]: r for r in dataset.stats(self.c)}
        self.assertEqual((rows["2026-12-02"]["photos"], rows["2026-12-02"]["labeled"],
                          rows["2026-12-02"]["unlabeled"], rows["2026-12-02"]["bad"]), (2, 1, 0, 1))
        self.assertEqual((rows["2026-12-03"]["photos"], rows["2026-12-03"]["failed"],
                          rows["2026-12-03"]["unlabeled"]), (1, 1, 1))
        self.assertIn("total", dataset.stats_text(self.c))

    def test_stats_with_no_marks_at_all(self):
        # Every count must be a number even when no photo has a usable mark or a label.
        rows = dataset.stats(self.c)
        self.assertTrue(all(isinstance(r[k], int) for r in rows
                            for k in ("photos", "failed", "bad", "labeled", "unlabeled")))
        self.assertIn("2026-12-02", dataset.stats_text(self.c))

    def test_stats_on_an_empty_dataset(self):
        empty = Path(self.tmp.name) / "e"
        empty.mkdir()
        dataset.init(empty).close()
        c = dataset.connect(empty)
        self.addCleanup(c.close)
        self.assertEqual(dataset.stats_text(c), "no photos in the dataset")

    def test_export_has_only_decided_usable_photos(self):
        dataset.add_label(self.c, "big_a", "health", "healthy")
        dataset.add_label(self.c, "big_b", "health", "stressed")
        dataset.add_label(self.c, "big_c", "health", "unsure")
        dataset.set_usable(self.c, "big_b", "bad")
        dataset.add_label(self.c, "big_a", "health", "stressed")  # relabeled
        rows = dataset.export_rows(self.c, self.root)
        self.assertEqual([(Path(p).name, label, day) for p, label, day in rows],
                         [("big_a.jpg", "stressed", "2026-12-02")])

    def test_export_csv(self):
        dataset.add_label(self.c, "big_a", "health", "healthy")
        out = Path(self.tmp.name) / "list.csv"
        self.assertEqual(dataset.write_export(self.c, self.root, out), 1)
        lines = out.read_text().splitlines()
        self.assertEqual(lines[0], "path,label,light_day")
        self.assertTrue(lines[1].endswith(",healthy,2026-12-02"))


if __name__ == "__main__":
    unittest.main()
