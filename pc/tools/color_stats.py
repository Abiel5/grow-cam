#!/usr/bin/env python3
"""Show how steady the color and brightness of a set of photos are.

    color_stats.py [--crop x0,y0,x1,y1] photo.jpg [photo.jpg ...]

For each photo: mean luminance and the red and blue share of the total (R/(R+G+B) and
B/(R+G+B)), over a crop (the whole photo by default). Then the mean and the spread (max minus
min) of each across the set. Use it to check that white balance and exposure stay steady over a
light period. Only compare photos taken the same size and with the same camera settings.
"""

import argparse
import statistics
import sys
from pathlib import Path

from PIL import Image, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sharpness import parse_crop  # noqa: E402


def measure(img, crop=(0, 0, 1, 1)):
    """Luminance and red/blue chromaticity of an opened image over a crop."""
    w, h = img.size
    box = (int(crop[0] * w), int(crop[1] * h), int(crop[2] * w), int(crop[3] * h))
    r, g, b = ImageStat.Stat(img.convert("RGB").crop(box)).mean
    total = (r + g + b) or 1.0
    return {"luma": 0.299 * r + 0.587 * g + 0.114 * b, "red": r / total, "blue": b / total}


def summarize(rows):
    """Mean and spread per value across the photos."""
    out = {}
    for key in ("luma", "red", "blue"):
        vals = [row[key] for row in rows]
        out[key] = {"mean": statistics.mean(vals), "spread": max(vals) - min(vals)}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("photos", nargs="+")
    ap.add_argument("--crop", default="0,0,1,1")
    args = ap.parse_args(argv)
    try:
        crop = parse_crop(args.crop)
    except ValueError as exc:
        print("error:", exc, file=sys.stderr)
        return 2
    rows, names = [], []
    for name in args.photos:
        try:
            with Image.open(name) as img:
                rows.append(measure(img, crop))
                names.append(Path(name).name)
        except OSError as exc:
            print(f"skipped {name}: {exc}", file=sys.stderr)
    if not rows:
        return 1
    print(f"{'photo':40s} {'luma':>8s} {'R share':>8s} {'B share':>8s}")
    for name, row in zip(names, rows):
        print(f"{name[:40]:40s} {row['luma']:8.2f} {row['red']:8.4f} {row['blue']:8.4f}")
    if len(rows) > 1:
        s = summarize(rows)
        print(f"{'mean':40s} {s['luma']['mean']:8.2f} {s['red']['mean']:8.4f} {s['blue']['mean']:8.4f}")
        print(f"{'spread (max - min)':40s} {s['luma']['spread']:8.2f} {s['red']['spread']:8.4f} {s['blue']['spread']:8.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
