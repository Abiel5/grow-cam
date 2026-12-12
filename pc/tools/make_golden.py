#!/usr/bin/env python3
"""Write reference inputs and outputs of the PC tools, for checking another implementation.

    make_golden.py --out <empty folder>

Everything is synthetic. `archive/`, `outbox/`, `images/` and `operations.json` are inputs;
`expected/` holds what these tools answer for them. Absolute paths are written as `{root}`
with forward slashes, so the files do not depend on where they were made.
"""

import argparse
import contextlib
import io
import json
import random
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

from PIL import Image, ImageFilter

PC = Path(__file__).resolve().parents[1]
for folder in (PC, PC / "tools", PC / "tests"):
    sys.path.insert(0, str(folder))

import color_stats  # noqa: E402
import dataset  # noqa: E402
import label_tool  # noqa: E402
import sharpness  # noqa: E402
import sync  # noqa: E402
from helpers import make_record  # noqa: E402
from test_sync import FakeRemote  # noqa: E402

BASE = 1796263204.0
HOUR = 3600
DAY1, DAY2, DAY4 = "2026-12-02", "2026-12-03", "2026-12-05"   # 12-04 is a day with nothing
ROOT = "{root}"


# ----------------------------------------------------------------- writing

def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def write_json(path, value):
    write_text(path, json.dumps(value, indent=1) + "\n")


def portable(text, root):
    """Replace the temporary root in a string with a placeholder and use forward slashes."""
    return text.replace(str(root), ROOT).replace("\\", "/") if str(root) in text else text


# ------------------------------------------------------------------ inputs

def put(folder, stem, text, photo=True):
    """One record, as text, and optionally a stand-in photo beside it."""
    write_text(folder / f"{stem}.json", text)
    if photo:
        (folder / f"{stem}.jpg").write_bytes(f"photo {stem}".encode("ascii"))


def make_archive(out):
    arch = out / "archive"

    def add(pid, day, hours, tent="big", status="ok", photo=True, **extra):
        rec = make_record(pid, tent=tent, light_day=day, ts=BASE + hours * HOUR, status=status,
                          **extra)
        put(arch / tent / day, pid, json.dumps(rec), photo=photo and status == "ok")

    # Day 1: a full light period.
    for i in range(5):
        add(f"big_d1_{i}", DAY1, i * 3)
    # Day 2: one dark photo, one failed capture, one slot an hour off.
    add("big_d2_0", DAY2, 24)
    add("big_d2_1", DAY2, 24 + 3 + 1)
    add("big_d2_dark", DAY2, 24 + 6, light_seen=0)
    add("big_d2_fail", DAY2, 24 + 9, status="failed")
    # Day 4 (day 3 is missing entirely).
    add("big_d4_0", DAY4, 72)
    add("big_d4_1", DAY4, 75)
    # A second tent.
    add("small_d2_0", DAY2, 24, tent="small")
    # A record written over several lines: its text is stored unchanged.
    rec = make_record("big_d4_2", light_day=DAY4, ts=BASE + 78 * HOUR, note="line two é")
    put(arch / "big" / DAY4, "big_d4_2", json.dumps(rec, indent=2) + "\n")
    # Records that are skipped and reported.
    bad = arch / "big" / DAY1
    put(bad, "bad_syntax", "{not json", photo=False)
    put(bad, "bad_missing", '{"photo_id": "bad_missing"}', photo=False)
    status = make_record("bad_status", light_day=DAY1)
    status["status"] = "maybe"
    put(bad, "bad_status", json.dumps(status), photo=False)
    put(bad, "bad_nophoto", json.dumps(make_record("bad_nophoto", light_day=DAY1)), photo=False)


OPERATIONS = [
    {"op": "label", "photo_id": "big_d1_0", "kind": "health", "value": "healthy"},
    {"op": "label", "photo_id": "big_d1_1", "kind": "health", "value": "healthy"},
    {"op": "label", "photo_id": "big_d1_1", "kind": "health", "value": "stressed"},
    {"op": "label", "photo_id": "big_d1_1", "kind": "stress_type", "value": "nutrient"},
    {"op": "label", "photo_id": "big_d1_2", "kind": "health", "value": "unsure"},
    {"op": "usable", "photo_id": "big_d1_3", "value": "bad"},
    {"op": "label", "photo_id": "big_d1_3", "kind": "health", "value": "stressed"},
    {"op": "label", "photo_id": "big_d2_0", "kind": "old_damage", "value": "yes"},
    {"op": "label", "photo_id": "big_d2_0", "kind": "note", "value": "tip burn, \"left\" side"},
    {"op": "label", "photo_id": "big_d4_0", "kind": "health", "value": "stressed"},
    {"op": "usable", "photo_id": "big_d4_1", "value": "ok"},
    {"op": "label", "photo_id": "big_d4_1", "kind": "health", "value": "healthy"},
]


# ------------------------------------------------------------ dataset side

def make_dataset_outputs(out, work):
    root = work / "grow-cam"
    root.mkdir()
    dataset.init(root).close()
    shutil.copytree(out / "archive", root / "archive", dirs_exist_ok=True)
    expected = out / "expected"

    first = dataset.ingest(root)
    second = dataset.ingest(root)
    write_json(expected / "ingest.json", {"first": first, "second": second})

    conn = dataset.connect(root)
    try:
        for op in OPERATIONS:
            if op["op"] == "label":
                dataset.add_label(conn, op["photo_id"], op["kind"], op["value"])
            else:
                dataset.set_usable(conn, op["photo_id"], op["value"])
        write_json(out / "operations.json", OPERATIONS)

        photos = [{k: r[k] for k in r.keys() if k != "ingested_ts"} for r in
                  conn.execute("SELECT * FROM photos ORDER BY photo_id")]
        write_json(expected / "photos.json", photos)

        ids = lambda rows: [r["photo_id"] for r in rows]
        write_json(expected / "queue.json", {
            "all": ids(dataset.queue(conn)),
            "dark": ids(dataset.queue(conn, dark_only=True)),
            "days": {d: ids(dataset.queue(conn, light_day=d)) for d in (DAY1, DAY2, DAY4)},
        })
        write_json(expected / "stats.json", dataset.stats(conn))
        write_text(expected / "stats.txt", dataset.stats_text(conn) + "\n")

        csv_path = work / "export.csv"
        dataset.write_export(conn, root, csv_path)
        lines = csv_path.read_bytes().decode("utf-8").split("\n")
        write_text(expected / "export.csv", "\n".join(portable(line, root) for line in lines))
    finally:
        conn.close()

    app = label_tool.LabelApp(root, context_runner=context_runner([]))
    views = {p["photo_id"]: app.photo(p["photo_id"]) for p in app.photos("all")["photos"]}
    write_json(expected / "views.json", views)
    write_json(expected / "bulk.json", {d: app.bulk_preview(d)["count"] for d in (DAY1, DAY2, DAY4)})
    write_json(expected / "gaps.json", {"5": sync.gap_report(root), "2": sync.gap_report(root, 2)})


# --------------------------------------------------------------- the context

def context_runner(calls, tables=("sensor_readings", "dosing_events", "events")):
    """Stands in for the hydroponics Pi and records the queries."""
    def run(sql):
        calls.append(sql)
        if "sqlite_master" in sql:
            return [{"name": t} for t in tables]
        if "FROM sensor_readings" in sql:
            return [{"ts": 1796299200, "ph": 6.0, "ec": 900.0, "water_temp_f": 68.5,
                     "air_temp_f": 75.0, "air_humidity": None}]
        if "FROM dosing_events" in sql:
            return [{"ts": 1796299300.5, "pump_id": "micro", "volume_ml": 4.0,
                     "grow_stage": "veg", "ph_before": None}]
        return [{"ts": 1796299400.0, "type": "flip", "tent_id": "big", "data": "{}", "note": None}]
    return run


def make_context_outputs(out):
    calls = []
    data = label_tool.fetch_context(DAY1, context_runner(calls))
    t0, t1 = (int(t) for t in label_tool.day_window(DAY1))
    # The bounds depend on the time zone of the machine, so they are written as placeholders.
    queries = [q.replace(str(t0 - 86400), "{t0_prev}").replace(str(t0), "{t0}")
               .replace(str(t1), "{t1}") for q in calls]
    write_json(out / "expected" / "context.json", data)
    write_json(out / "expected" / "context-sql.json", {"queries": queries, "window_seconds": t1 - t0})


# ------------------------------------------------------------------ the sync

def make_outbox(folder):
    pi = FakeRemote(folder)
    pi.add_pair("big_a", photo=b"AAA", light_day=DAY1)
    pi.add_pair("big_b", photo=b"BBB", light_day=DAY2)
    pi.add_pair("big_f", status="failed", light_day=DAY1)
    pi.add_pair("small_a", photo=b"SSS", tent="small", light_day=DAY1)
    pi.add_pair("big_same", photo=b"SAME", light_day=DAY1)
    pi.add_pair("big_nophoto", light_day=DAY1)
    (folder / "big_nophoto.jpg").unlink()
    (folder / "big_syntax.json").write_bytes(b"{nope")
    (folder / "big_evil.json").write_bytes(json.dumps(make_record("big_evil", tent="..")).encode())
    (folder / "big_mismatch.json").write_bytes(json.dumps(make_record("big_other")).encode())
    (folder / "big_left.jpg").write_bytes(b"LEFT")      # archived already, record deleted
    (folder / "big_lonely.jpg").write_bytes(b"LONELY")  # no record, not archived
    (folder / "odd name.json").write_bytes(b"{}")
    (folder / "big_x.jpg.part").write_bytes(b"in progress")
    (folder / "big_y.json.tmp").write_bytes(b"{}")


def make_sync_archive(arch):
    """What the archive already holds before the sync."""
    day = arch / "big" / DAY1
    day.mkdir(parents=True)
    (day / "big_same.jpg").write_bytes(b"SAME")
    (day / "big_left.jpg").write_bytes(b"LEFT")
    (day / "stale.jpg.part").write_bytes(b"half")


def files_under(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def run_sync_once(out, work, name, dry_run):
    base = work / name
    root = base / "grow-cam"
    root.mkdir(parents=True)
    shutil.copytree(out / "outbox", base / "outbox")
    make_sync_archive(root / "archive")
    pi = FakeRemote(base / "outbox")
    log = []
    summary = sync.sync(pi, root, dry_run=dry_run, log=log.append)
    for key in ("would", "errors"):
        summary[key] = [portable(line, root) for line in summary[key]]
    return {"summary": summary, "log": log, "deleted": pi.deleted,
            "outbox": files_under(base / "outbox"), "archive": files_under(root / "archive")}


def make_sync_outputs(out, work):
    make_outbox(out / "outbox")
    make_sync_archive(out / "sync-archive")
    write_json(out / "expected" / "sync.json", {
        "dry_run": run_sync_once(out, work, "dry", True),
        "real": run_sync_once(out, work, "real", False),
    })


# ------------------------------------------------------------------- images

def blocks(size, seed, colored=False):
    rnd = random.Random(seed)
    img = Image.new("RGB", size)
    for x in range(0, size[0], 8):
        for y in range(0, size[1], 8):
            if colored:
                fill = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
            else:
                fill = (rnd.randrange(256),) * 3
            img.paste(fill, (x, y, x + 8, y + 8))
    return img


def make_images(folder):
    folder.mkdir(parents=True)
    gray = blocks((161, 121), 1)        # odd sizes, so crop edges must be truncated alike
    color = blocks((163, 119), 2, colored=True)
    images = {
        "gray.png": gray,
        "color.png": color,
        "soft.png": color.filter(ImageFilter.GaussianBlur(2)),
        "warm.png": Image.new("RGB", (64, 48), (180, 100, 40)),
        "flat.png": Image.new("RGB", (64, 48), (90, 90, 90)),
    }
    for name, img in images.items():
        img.save(folder / name)
    color.save(folder / "color.jpg", quality=90)
    blocks((320, 240), 3).save(folder / "gray.jpg", quality=90)


def command_output(main, args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(args)
    if code:
        raise RuntimeError(f"command failed: {err.getvalue()}")
    return out.getvalue()


def make_image_outputs(out, work):
    folder = out / "images"
    make_images(folder)
    crops = {"middle": sharpness.DEFAULT_CROP, "full": (0, 0, 1, 1), "corner": (0.1, 0.3, 0.45, 0.9)}
    scores = {}
    for path in sorted(folder.iterdir()):
        with Image.open(path) as img:
            scores[path.name] = {
                "sharpness": {k: sharpness.score_image(img, c) for k, c in crops.items()},
                "color": {k: color_stats.measure(img, c) for k, c in crops.items()},
            }
    write_json(out / "expected" / "scores.json", {"crops": crops, "images": scores})

    pngs = [str(folder / n) for n in ("gray.png", "color.png", "soft.png")]
    write_text(out / "expected" / "sharpness.txt", command_output(sharpness.main, pngs))
    write_text(out / "expected" / "color-stats.txt", command_output(color_stats.main, pngs))

    # Sizes of the two cached views for a few photo shapes.
    root = work / "thumbs"
    root.mkdir()
    dataset.init(root).close()
    shapes = [(4656, 3496), (640, 480), (1000, 3000), (200, 100), (1601, 901)]
    day = root / "archive" / "big" / DAY1
    day.mkdir(parents=True)
    for i, shape in enumerate(shapes):
        rec = make_record(f"big_{i}", light_day=DAY1, ts=BASE + i)
        (day / f"big_{i}.json").write_text(json.dumps(rec), encoding="utf-8")
        Image.new("RGB", shape, (90, 120, 60)).save(day / f"big_{i}.jpg", quality=80)
    dataset.ingest(root)
    app = label_tool.LabelApp(root)
    sizes = []
    for i, shape in enumerate(shapes):
        entry = {"source": list(shape)}
        for size in label_tool.SIZES:
            with Image.open(app.image_path(f"big_{i}", size)) as img:
                entry[size] = list(img.size)
        sizes.append(entry)
    write_json(out / "expected" / "thumb-sizes.json", sizes)


# --------------------------------------------------------------------- CLI

def make(out):
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"error: {out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        make_archive(out)
        make_dataset_outputs(out, work)
        make_context_outputs(out)
        make_sync_outputs(out, work)
        make_image_outputs(out, work)
    write_text(out / "expected" / "made.txt",
               f"made by pc/tools/make_golden.py on {date.today().isoformat()} "
               f"with Pillow {Image.__version__}\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="a new or empty folder")
    args = ap.parse_args(argv)
    make(args.out)
    print(f"golden files written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
