import contextlib
import io
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts pi/ on the path)

import mqttutil
import set_login


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "mqtt.toml"

    def test_round_trips_through_the_reader(self):
        set_login.write_login(self.path, "growcam", "s3cret")
        self.assertEqual(mqttutil.load_login(self.path), {"username": "growcam", "password": "s3cret"})

    def test_awkward_characters_survive(self):
        for password in ('pa"ss\\word', "quote'd", "ünïcode ✓", "has # hash", "a=b", "tab\\t"):
            set_login.write_login(self.path, "growcam", password)
            self.assertEqual(mqttutil.load_login(self.path)["password"], password, password)

    @unittest.skipIf(os.name == "nt", "file modes are not meaningful on Windows")
    def test_file_is_private_and_leaves_no_temp_file(self):
        set_login.write_login(self.path, "growcam", "s3cret")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["mqtt.toml"])

    def test_replacing_an_older_file(self):
        set_login.write_login(self.path, "growcam", "old")
        set_login.write_login(self.path, "growcam", "new")
        self.assertEqual(mqttutil.load_login(self.path)["password"], "new")

    def test_bad_input_is_refused_and_writes_nothing(self):
        for user, pw in (("", "x"), ("growcam", ""), ("growcam", "line\nbreak"), ("a\nb", "x")):
            with self.assertRaises(ValueError, msg=(user, pw)):
                set_login.write_login(self.path, user, pw)
        self.assertFalse(self.path.exists())


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_main(self, passwords, inputs=()):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("getpass.getpass", side_effect=list(passwords)), \
                mock.patch("builtins.input", side_effect=list(inputs)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = set_login.main(["--data-dir", self.tmp.name])
        return code, out.getvalue(), err.getvalue()

    def test_saves_when_both_entries_match_and_never_prints_the_password(self):
        code, out, err = self.run_main(["hunter2", "hunter2"])
        self.assertEqual(code, 0)
        self.assertNotIn("hunter2", out + err)
        self.assertEqual(mqttutil.load_login(Path(self.tmp.name) / "mqtt.toml")["password"], "hunter2")

    def test_mismatch_writes_nothing(self):
        code, _, err = self.run_main(["one", "two"])
        self.assertEqual(code, 1)
        self.assertNotIn("one", err)
        self.assertFalse((Path(self.tmp.name) / "mqtt.toml").exists())

    def test_existing_file_is_kept_unless_confirmed(self):
        set_login.write_login(Path(self.tmp.name) / "mqtt.toml", "growcam", "keep")
        code, out, _ = self.run_main([], inputs=["n"])
        self.assertEqual((code, mqttutil.load_login(Path(self.tmp.name) / "mqtt.toml")["password"]), (1, "keep"))
        code, _, _ = self.run_main(["new", "new"], inputs=["y"])
        self.assertEqual((code, mqttutil.load_login(Path(self.tmp.name) / "mqtt.toml")["password"]), (0, "new"))


if __name__ == "__main__":
    unittest.main()
