#!/usr/bin/env python3
"""Grow cam dataset database (PC).

    dataset.py [--root D:\\grow-cam] init | ingest | rebuild | backup | stats | export

The root is the external drive folder that holds everything. It must already exist: this
tool never creates it, so nothing can land on the internal disk by accident.
"""

import argparse
import csv
import json
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

DEFAULT_ROOT = r"D:\grow-cam"
SCHEMA_VERSION = 1
KEEP_BACKUPS = 30
SUBFOLDERS = ("archive", "backups", "cache", "models", "logs")

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
    photo_id    TEXT PRIMARY KEY,
    tent_id     TEXT NOT NULL,
    camera_id   TEXT,
    ts          REAL NOT NULL,
    light_day   TEXT NOT NULL,
    file        TEXT,
    status      TEXT NOT NULL,
    error       TEXT,
    focus       INTEGER,
    exposure_us INTEGER,
    gain        REAL,
    width       INTEGER,
    height      INTEGER,
    brightness  REAL,
    light_seen  INTEGER,
    usable      TEXT,
    raw_json    TEXT NOT NULL,
    ingested_ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS labels (
    label_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id   TEXT NOT NULL REFERENCES photos(photo_id),
    kind       TEXT NOT NULL,
    value      TEXT NOT NULL,
    labeled_ts REAL NOT NULL,
    source     TEXT NOT NULL
);

CREATE VIEW IF NOT EXISTS current_labels AS
    SELECT l.* FROM labels l
    WHERE l.label_id = (SELECT MAX(label_id) FROM labels
                        WHERE photo_id = l.photo_id AND kind = l.kind);

CREATE INDEX IF NOT EXISTS idx_photos_day ON photos (light_day, ts);
CREATE INDEX IF NOT EXISTS idx_labels_photo ON labels (photo_id, kind);
"""

PHOTO_FIELDS = ("photo_id", "tent_id", "camera_id", "ts", "light_day", "status", "error",
                "focus", "exposure_us", "gain", "width", "height", "brightness", "light_seen")
REQUIRED = ("photo_id", "tent_id", "ts", "light_day", "status")

HEALTH_VALUES = ("healthy", "stressed", "unsure")
STRESS_TYPES = ("nutrient", "light", "heat", "pest", "other")
LABEL_KINDS = ("health", "stress_type", "old_damage", "note")


class DatasetError(Exception):
    pass


# ------------------------------------------------------------------ paths

def check_root(root):
    root = Path(root)
    if not root.is_dir():
        raise DatasetError(f"{root} does not exist. Is the external drive connected? "
                           "Nothing is created on another disk.")
    return root


def db_path(root):
    return Path(root) / "dataset.db"


def archive_dir(root):
    return Path(root) / "archive"


def connect(root, create=False):
    root = check_root(root)
    path = db_path(root)
    if not path.exists() and not create:
        raise DatasetError(f"{path} does not exist; run `dataset.py init` first")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# ------------------------------------------------------------------- init

def init(root):
    root = check_root(root)
    for name in SUBFOLDERS:
        (root / name).mkdir(exist_ok=True)
    conn = connect(root, create=True)
    with conn:
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return conn


# ----------------------------------------------------------------- ingest

def _read_records(root):
    """Yield (json_path, record or None, problem or None) for every archive record."""
    for jp in sorted(archive_dir(root).glob("*/*/*.json")):
        try:
            rec = json.loads(jp.read_text(encoding="utf-8"))
            if not isinstance(rec, dict):
                raise ValueError("not a JSON object")
            missing = [k for k in REQUIRED if rec.get(k) is None]
            if missing:
                raise ValueError("missing " + ", ".join(missing))
            if rec["status"] not in ("ok", "failed"):
                raise ValueError(f"unknown status {rec['status']!r}")
            yield jp, rec, None
        except (OSError, ValueError) as exc:
            yield jp, None, f"{exc}"


def ingest(root, conn=None):
    """Load every archive JSON into `photos`. Safe to run any number of times.

    Returns a dict of counts and a list of problems (bad JSON, missing photo file). Existing
    rows are updated from the JSON, but a reviewer's `usable` mark is never overwritten.
    """
    root = check_root(root)
    own = conn is None
    conn = conn or connect(root)
    result = {"added": 0, "updated": 0, "bad": 0, "problems": []}
    now = time.time()
    try:
        with conn:
            for jp, rec, problem in _read_records(root):
                rel_json = jp.relative_to(archive_dir(root)).as_posix()
                if problem:
                    result["bad"] += 1
                    result["problems"].append(f"{rel_json}: {problem}")
                    continue
                rel_file = None
                if rec["status"] == "ok":
                    rel_file = f"{jp.parent.relative_to(archive_dir(root)).as_posix()}/" \
                               f"{rec.get('file') or (rec['photo_id'] + '.jpg')}"
                    if not (archive_dir(root) / rel_file).is_file():
                        result["bad"] += 1
                        result["problems"].append(f"{rel_json}: photo file {rel_file} is missing")
                        continue
                existed = conn.execute("SELECT 1 FROM photos WHERE photo_id = ?",
                                       (rec["photo_id"],)).fetchone()
                values = {k: rec.get(k) for k in PHOTO_FIELDS}
                values.update(file=rel_file, raw_json=jp.read_text(encoding="utf-8"),
                              ingested_ts=now)
                cols = ", ".join(values)
                marks = ", ".join(":" + k for k in values)
                updates = ", ".join(f"{k} = excluded.{k}" for k in values
                                    if k not in ("photo_id", "ingested_ts"))
                conn.execute(f"INSERT INTO photos ({cols}) VALUES ({marks}) "
                             f"ON CONFLICT(photo_id) DO UPDATE SET {updates}", values)
                result["updated" if existed else "added"] += 1
    finally:
        if own:
            conn.close()
    return result


def rebuild(root):
    """Recreate `photos` from the archive. Labels and `usable` marks are kept."""
    root = check_root(root)
    conn = connect(root)
    try:
        usable = {r["photo_id"]: r["usable"] for r in
                  conn.execute("SELECT photo_id, usable FROM photos WHERE usable IS NOT NULL")}
        conn.execute("PRAGMA foreign_keys = OFF")  # labels briefly point at nothing
        with conn:
            conn.execute("DELETE FROM photos")
        result = ingest(root, conn)
        with conn:
            for pid, value in usable.items():
                conn.execute("UPDATE photos SET usable = ? WHERE photo_id = ?", (value, pid))
        orphans = [r["photo_id"] for r in conn.execute(
            "SELECT DISTINCT photo_id FROM labels WHERE photo_id NOT IN "
            "(SELECT photo_id FROM photos)")]
        if orphans:
            result["problems"].append(
                f"{len(orphans)} labeled photo(s) are not in the archive: " + ", ".join(orphans[:5]))
        conn.execute("PRAGMA foreign_keys = ON")
        return result
    finally:
        conn.close()


# ----------------------------------------------------------------- backup

def backup(root, today=None, keep=KEEP_BACKUPS):
    """Online backup to backups/dataset-<date>.db; keeps the newest `keep` copies."""
    root = check_root(root)
    folder = root / "backups"
    folder.mkdir(exist_ok=True)
    stamp = (today or date.today()).isoformat()
    dest = folder / f"dataset-{stamp}.db"
    tmp = folder / f"dataset-{stamp}.db.part"
    src = connect(root)
    try:
        out = sqlite3.connect(tmp)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    tmp.replace(dest)
    old = sorted(folder.glob("dataset-*.db"))
    for path in old[:-keep] if keep else []:
        path.unlink()
    return dest


# ------------------------------------------------------------------ queue

QUEUE_SQL = """
SELECT p.* FROM photos p
WHERE p.status = 'ok'
  AND (p.usable IS NULL OR p.usable != 'bad')
  AND NOT EXISTS (SELECT 1 FROM current_labels c
                  WHERE c.photo_id = p.photo_id AND c.kind = 'health')
"""


def queue(conn, light_day=None, dark_only=False):
    """Photos still needing a health label, oldest first."""
    sql, args = QUEUE_SQL, []
    if light_day:
        sql += " AND p.light_day = ?"
        args.append(light_day)
    if dark_only:
        sql += " AND p.light_seen = 0"
    return conn.execute(sql + " ORDER BY p.ts", args).fetchall()


def add_label(conn, photo_id, kind, value, source="single"):
    if kind not in LABEL_KINDS:
        raise DatasetError(f"unknown label kind {kind!r}")
    if kind == "health" and value not in HEALTH_VALUES:
        raise DatasetError(f"unknown health value {value!r}")
    if kind == "stress_type" and value not in STRESS_TYPES:
        raise DatasetError(f"unknown stress type {value!r}")
    if source not in ("single", "bulk_day"):
        raise DatasetError(f"unknown label source {source!r}")
    with conn:
        cur = conn.execute("INSERT INTO labels (photo_id, kind, value, labeled_ts, source) "
                           "VALUES (?, ?, ?, ?, ?)", (photo_id, kind, value, time.time(), source))
    return cur.lastrowid


def set_usable(conn, photo_id, value):
    if value not in (None, "ok", "bad"):
        raise DatasetError(f"unknown usable value {value!r}")
    with conn:
        conn.execute("UPDATE photos SET usable = ? WHERE photo_id = ?", (value, photo_id))


# ------------------------------------------------------------------ stats

def stats(conn):
    """Per light day: photos, failed, labeled (health) and still to label."""
    rows = conn.execute("""
        SELECT p.light_day AS day,
               SUM(p.status = 'ok')                             AS photos,
               SUM(p.status = 'failed')                         AS failed,
               COALESCE(SUM(p.status = 'ok' AND COALESCE(p.usable, '') = 'bad'), 0) AS bad,
               COALESCE(SUM(EXISTS (SELECT 1 FROM current_labels c
                           WHERE c.photo_id = p.photo_id AND c.kind = 'health')), 0) AS labeled
        FROM photos p GROUP BY p.light_day ORDER BY p.light_day""").fetchall()
    queued = {}
    for r in queue(conn):
        queued[r["light_day"]] = queued.get(r["light_day"], 0) + 1
    return [{"light_day": r["day"], "photos": r["photos"], "failed": r["failed"],
             "bad": r["bad"], "labeled": r["labeled"], "unlabeled": queued.get(r["day"], 0)}
            for r in rows]


def stats_text(conn):
    rows = stats(conn)
    if not rows:
        return "no photos in the dataset"
    head = f"{'light day':<12}{'photos':>8}{'failed':>8}{'bad':>6}{'labeled':>9}{'to label':>10}"
    lines = [head]
    for r in rows:
        lines.append(f"{r['light_day']:<12}{r['photos']:>8}{r['failed']:>8}{r['bad']:>6}"
                     f"{r['labeled']:>9}{r['unlabeled']:>10}")
    tot = {k: sum(r[k] for r in rows) for k in ("photos", "failed", "bad", "labeled", "unlabeled")}
    lines.append(f"{'total':<12}{tot['photos']:>8}{tot['failed']:>8}{tot['bad']:>6}"
                 f"{tot['labeled']:>9}{tot['unlabeled']:>10}")
    return "\n".join(lines)


# ----------------------------------------------------------------- export

def export_rows(conn, root):
    """Training list: photo path, label, light_day. Only healthy and stressed, usable photos."""
    rows = conn.execute("""
        SELECT p.file, c.value AS label, p.light_day
        FROM photos p JOIN current_labels c ON c.photo_id = p.photo_id AND c.kind = 'health'
        WHERE p.status = 'ok' AND (p.usable IS NULL OR p.usable != 'bad')
          AND c.value IN ('healthy', 'stressed')
        ORDER BY p.ts""").fetchall()
    return [(str(archive_dir(root) / r["file"]), r["label"], r["light_day"]) for r in rows]


def write_export(conn, root, out):
    rows = export_rows(conn, root)
    handle = open(out, "w", newline="", encoding="utf-8") if out else sys.stdout
    try:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["path", "label", "light_day"])
        writer.writerows(rows)
    finally:
        if out:
            handle.close()
    return len(rows)


# -------------------------------------------------------------------- CLI

def _report(result):
    print(f"added {result['added']}, updated {result['updated']}, skipped {result['bad']}")
    for line in result["problems"]:
        print("  problem:", line)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["init", "ingest", "rebuild", "backup", "stats", "export"])
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--out", help="export: write CSV to this file instead of the screen")
    args = ap.parse_args(argv)
    try:
        if args.command == "init":
            init(args.root).close()
            print(f"dataset ready at {db_path(args.root)}")
        elif args.command == "ingest":
            _report(ingest(args.root))
        elif args.command == "rebuild":
            _report(rebuild(args.root))
        elif args.command == "backup":
            print("backup written to", backup(args.root))
        else:
            conn = connect(args.root)
            try:
                if args.command == "stats":
                    print(stats_text(conn))
                else:
                    n = write_export(conn, args.root, args.out)
                    print(f"{n} rows exported", file=sys.stderr)
            finally:
                conn.close()
    except DatasetError as exc:
        print("error:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
