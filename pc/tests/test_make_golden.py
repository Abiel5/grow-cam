import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import make_golden  # noqa: E402


class MakeGoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "golden"
        with contextlib.redirect_stdout(io.StringIO()):
            make_golden.main(["--out", str(cls.out)])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def load(self, name):
        return json.loads((self.out / "expected" / name).read_text(encoding="utf-8"))

    def test_dataset_outputs(self):
        ingest = self.load("ingest.json")
        self.assertEqual((ingest["first"]["added"], ingest["first"]["bad"]), (13, 4))
        self.assertEqual((ingest["second"]["added"], ingest["second"]["updated"]), (0, 13))
        export = (self.out / "expected" / "export.csv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(export[0], "path,label,light_day")
        self.assertTrue(export[1].startswith("{root}/archive/big/"), export[1])
        self.assertEqual(len(export), 5)

    def test_the_sync_outputs_cover_every_outcome(self):
        result = self.load("sync.json")
        dry, real = result["dry_run"], result["real"]
        self.assertEqual((dry["deleted"], dry["summary"]["copied"]), ([], 0))
        self.assertGreater(real["summary"]["skipped"], 0)
        self.assertEqual(len(real["summary"]["errors"]), 6)
        self.assertNotIn("big/2026-12-02/stale.jpg.part", real["archive"])
        self.assertIn("big/2026-12-02/stale.jpg.part", dry["archive"])

    def test_no_machine_paths_are_written(self):
        for path in (self.out / "expected").iterdir():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(Path(self.tmp.name).name, text, path.name)

    def test_a_folder_with_files_in_it_is_refused(self):
        with self.assertRaises(SystemExit):
            make_golden.main(["--out", str(self.out)])


if __name__ == "__main__":
    unittest.main()
