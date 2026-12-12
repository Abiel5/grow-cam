#!/usr/bin/env python3
"""Score how sharp photos are, to pick the best focus setting.

    sharpness.py [--crop x0,y0,x1,y1] [--best] photo.jpg [photo.jpg ...]

The score is the variance of a Laplacian-filtered grayscale copy over a crop (the middle half
of the photo unless --crop gives fractions of the width and height). Higher is sharper.
Only compare photos of the same scene, taken the same size and under the same light.
"""

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageFilter, ImageStat

LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)
DEFAULT_CROP = (0.25, 0.25, 0.75, 0.75)


def parse_crop(text):
    parts = [float(p) for p in text.split(",")]
    if len(parts) != 4 or not (0 <= parts[0] < parts[2] <= 1 and 0 <= parts[1] < parts[3] <= 1):
        raise ValueError("crop must be x0,y0,x1,y1 as fractions, for example 0.25,0.25,0.75,0.75")
    return tuple(parts)


def score_image(img, crop=DEFAULT_CROP):
    """Sharpness score of an opened image. Higher is sharper."""
    w, h = img.size
    box = (int(crop[0] * w), int(crop[1] * h), int(crop[2] * w), int(crop[3] * h))
    # Filter the whole photo, then measure the crop: Pillow leaves the outermost pixel row and
    # column of a filtered image unprocessed, and that border must not count as detail.
    filtered = img.convert("L").filter(LAPLACIAN)
    return ImageStat.Stat(filtered.crop(box)).var[0]


def score_file(path, crop=DEFAULT_CROP):
    with Image.open(path) as img:
        return score_image(img, crop)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("photos", nargs="+")
    ap.add_argument("--crop", default=",".join(str(c) for c in DEFAULT_CROP))
    ap.add_argument("--best", action="store_true", help="print only the sharpest photo")
    args = ap.parse_args(argv)
    try:
        crop = parse_crop(args.crop)
    except ValueError as exc:
        print("error:", exc, file=sys.stderr)
        return 2

    scores, sizes = [], set()
    for name in args.photos:
        try:
            with Image.open(name) as img:
                sizes.add(img.size)
                scores.append((score_image(img, crop), name))
        except OSError as exc:
            print(f"skipped {name}: {exc}", file=sys.stderr)
    if not scores:
        return 1
    if len(sizes) > 1:
        print("warning: photos have different sizes, so their scores are not comparable",
              file=sys.stderr)
    if args.best:
        print(max(scores)[1])
        return 0
    top = max(s for s, _ in scores)
    for score, name in scores:
        mark = "  <- sharpest" if score == top and len(scores) > 1 else ""
        print(f"{score:10.1f}  {Path(name).name}{mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
