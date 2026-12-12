import contextlib
import io
import random
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageFilter

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import sharpness  # noqa: E402


def scene(size=(400, 300), seed=1):
    """A detailed test scene: random blocks of gray."""
    rnd = random.Random(seed)
    img = Image.new("L", size)
    for x in range(0, size[0], 8):
        for y in range(0, size[1], 8):
            img.paste(rnd.randrange(256), (x, y, x + 8, y + 8))
    return img.convert("RGB")


class ScoreTests(unittest.TestCase):
    def test_sharper_scores_higher_and_blur_lowers_the_score(self):
        sharp = scene()
        soft = sharp.filter(ImageFilter.GaussianBlur(2))
        softer = sharp.filter(ImageFilter.GaussianBlur(6))
        a, b, c = (sharpness.score_image(i) for i in (sharp, soft, softer))
        self.assertGreater(a, b)
        self.assertGreater(b, c)

    def test_a_flat_image_scores_near_zero(self):
        self.assertLess(sharpness.score_image(Image.new("RGB", (200, 200), (90, 90, 90))), 1.0)

    def test_the_crop_chooses_what_is_measured(self):
        img = Image.new("RGB", (400, 300), (100, 100, 100))
        img.paste(scene((200, 300)), (0, 0))           # detail only in the left half
        left = sharpness.score_image(img, (0.0, 0.0, 0.5, 1.0))
        right = sharpness.score_image(img, (0.5, 0.0, 1.0, 1.0))
        self.assertGreater(left, right * 10)

    def test_crop_parsing(self):
        self.assertEqual(sharpness.parse_crop("0.1,0.2,0.9,0.8"), (0.1, 0.2, 0.9, 0.8))
        for bad in ("0,0,1", "0.5,0,0.2,1", "0,0,1.5,1", "a,b,c,d"):
            with self.assertRaises(ValueError, msg=bad):
                sharpness.parse_crop(bad)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = scene()
        self.paths = {}
        for name, blur in (("focus_0900.jpg", 4), ("focus_1000.jpg", 0), ("focus_1100.jpg", 2)):
            p = Path(self.tmp.name) / name
            (base.filter(ImageFilter.GaussianBlur(blur)) if blur else base).save(p, quality=95)
            self.paths[name] = str(p)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sharpness.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_lists_every_photo_and_marks_the_sharpest(self):
        code, out, _ = self.run_main(*self.paths.values())
        self.assertEqual(code, 0)
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 3)
        marked = [l for l in lines if "sharpest" in l]
        self.assertEqual(len(marked), 1)
        self.assertIn("focus_1000.jpg", marked[0])

    def test_best_prints_only_the_winner(self):
        code, out, _ = self.run_main("--best", *self.paths.values())
        self.assertEqual((code, out.strip()), (0, self.paths["focus_1000.jpg"]))

    def test_unreadable_files_are_skipped_not_fatal(self):
        bad = Path(self.tmp.name) / "notes.jpg"
        bad.write_text("not an image")
        code, out, err = self.run_main(str(bad), self.paths["focus_1000.jpg"])
        self.assertEqual(code, 0)
        self.assertIn("skipped", err)
        self.assertIn("focus_1000.jpg", out)

    def test_nothing_readable_is_an_error(self):
        self.assertEqual(self.run_main(str(Path(self.tmp.name) / "missing.jpg"))[0], 1)

    def test_a_bad_crop_is_an_error(self):
        self.assertEqual(self.run_main("--crop", "1,1,0,0", self.paths["focus_1000.jpg"])[0], 2)

    def test_mixed_sizes_are_flagged(self):
        small = Path(self.tmp.name) / "small.jpg"
        scene((200, 150)).save(small)
        code, _, err = self.run_main(str(small), self.paths["focus_1000.jpg"])
        self.assertIn("different sizes", err)


if __name__ == "__main__":
    unittest.main()
