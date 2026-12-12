import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import color_stats  # noqa: E402


class MeasureTests(unittest.TestCase):
    def test_gray_has_equal_shares_and_known_luma(self):
        m = color_stats.measure(Image.new("RGB", (40, 40), (100, 100, 100)))
        self.assertAlmostEqual(m["luma"], 100, places=3)
        self.assertAlmostEqual(m["red"], 1 / 3, places=4)
        self.assertAlmostEqual(m["blue"], 1 / 3, places=4)

    def test_a_warm_image_has_more_red_than_blue(self):
        m = color_stats.measure(Image.new("RGB", (40, 40), (180, 100, 40)))
        self.assertGreater(m["red"], m["blue"])
        self.assertAlmostEqual(m["red"], 180 / 320, places=4)

    def test_a_black_image_does_not_divide_by_zero(self):
        m = color_stats.measure(Image.new("RGB", (10, 10), (0, 0, 0)))
        self.assertEqual(m["luma"], 0)

    def test_crop_measures_only_that_part(self):
        img = Image.new("RGB", (40, 40), (50, 50, 50))
        img.paste((200, 200, 200), (20, 0, 40, 40))
        self.assertAlmostEqual(color_stats.measure(img, (0.5, 0, 1, 1))["luma"], 200, places=3)
        self.assertAlmostEqual(color_stats.measure(img, (0, 0, 0.5, 1))["luma"], 50, places=3)

    def test_summary_mean_and_spread(self):
        s = color_stats.summarize([{"luma": 100, "red": 0.30, "blue": 0.30},
                                   {"luma": 110, "red": 0.34, "blue": 0.30}])
        self.assertEqual(s["luma"], {"mean": 105, "spread": 10})
        self.assertAlmostEqual(s["red"]["spread"], 0.04)
        self.assertEqual(s["blue"]["spread"], 0)


class CommandTests(unittest.TestCase):
    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = color_stats.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_prints_each_photo_then_mean_and_spread(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, level in enumerate((100, 120)):
                p = Path(tmp) / f"p{i}.png"
                Image.new("RGB", (20, 20), (level, level, level)).save(p)
                paths.append(str(p))
            code, out, _ = self.run_main(*paths)
        self.assertEqual(code, 0)
        self.assertIn("p0.png", out)
        self.assertIn("spread", out)
        self.assertEqual(len(out.strip().splitlines()), 5)

    def test_bad_files_and_crops(self):
        self.assertEqual(self.run_main("missing.png")[0], 1)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.png"
            Image.new("RGB", (8, 8)).save(p)
            self.assertEqual(self.run_main("--crop", "2,2,1,1", str(p))[0], 2)


if __name__ == "__main__":
    unittest.main()
