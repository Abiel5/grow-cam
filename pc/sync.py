#!/usr/bin/env python3
"""Move photos from the camera Pi to the PC, verify them, then delete the Pi's copies.

    sync.py [--root D:\\grow-cam] [--host growcam] [--dry-run] [--no-ingest]

For each complete pair in the Pi's outbox (and each failed record, which has no photo) the
files are copied into <root>\\archive\\<tent>\\<light_day>\\ under a temporary name, checked
against a SHA-256 computed on the Pi, and renamed. The Pi's copy is deleted only after both
files are verified in the archive. Safe to interrupt and re-run.
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dataset  # noqa: E402

DEFAULT_HOST = "growcam"
REMOTE_OUTBOX = "grow-cam-data/outbox"
EXPECTED_PER_DAY = 5
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_PART = re.compile(r"^[A-Za-z0-9_-]+$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FREE_MARGIN = 1 << 30  # keep 1 GB free on the drive


class SyncError(Exception):
    pass


class ConflictError(SyncError):
    """A file already in the archive differs from the Pi's. Nothing more is touched."""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------ the Pi side

class SshRemote:
    """The camera Pi's outbox, reached with ssh and scp."""

    def __init__(self, host=DEFAULT_HOST, outbox=REMOTE_OUTBOX):
        self.host, self.outbox = host, outbox

    def _ssh(self, command, text=True):
        out = subprocess.run(["ssh", "-o", "BatchMode=yes", self.host, command],
                             capture_output=True, text=text, timeout=300)
        if out.returncode != 0:
            err = out.stderr if text else out.stderr.decode(errors="replace")
            raise SyncError(f"ssh failed: {err.strip()[:300]}")
        return out.stdout

    def list_files(self):
        """name -> size, for regular files in the outbox."""
        out = self._ssh(f"cd {self.outbox} && find . -maxdepth 1 -type f -printf '%f\\t%s\\n'")
        files = {}
        for line in out.splitlines():
            name, _, size = line.partition("\t")
            if name and size.isdigit():
                files[name] = int(size)
        return files

    def sha256(self, names):
        """name -> hex digest, computed on the Pi."""
        out = {}
        for i in range(0, len(names), 40):
            chunk = " ".join(shlex.quote(n) for n in names[i:i + 40])
            text = self._ssh(f"cd {self.outbox} && sha256sum -- {chunk}")
            for line in text.splitlines():
                digest, _, name = line.partition("  ")
                out[name.strip()] = digest
        return out

    def read(self, name):
        return self._ssh(f"cat {self.outbox}/{shlex.quote(name)}", text=False)

    def fetch(self, name, dest_path):
        """Copy one file. Runs from the destination folder so a drive letter in the path is
        never mistaken by scp for a host name."""
        dest_path = Path(dest_path)
        out = subprocess.run(["scp", "-q", "-o", "BatchMode=yes",
                              f"{self.host}:{self.outbox}/{name}", dest_path.name],
                             cwd=dest_path.parent, capture_output=True, text=True, timeout=600)
        if out.returncode != 0:
            raise SyncError(f"scp failed for {name}: {out.stderr.strip()[:300]}")

    def delete(self, names):
        chunk = " ".join(shlex.quote(n) for n in names)
        self._ssh(f"cd {self.outbox} && rm -f -- {chunk}")


# --------------------------------------------------------------- planning

def _archive_folder(root, rec):
    return Path(root) / "archive" / rec["tent_id"] / rec["light_day"]


def parse_record(stem, raw):
    """Validate a record read from the Pi. Returns the dict or raises SyncError.

    The record chooses the archive path, so its parts are checked before use.
    """
    try:
        rec = json.loads(raw)
    except ValueError as exc:
        raise SyncError(f"{stem}.json is not valid JSON ({exc})")
    if not isinstance(rec, dict):
        raise SyncError(f"{stem}.json is not a JSON object")
    for key in ("photo_id", "tent_id", "light_day", "status"):
        if not isinstance(rec.get(key), str):
            raise SyncError(f"{stem}.json is missing {key}")
    if rec["photo_id"] != stem:
        raise SyncError(f"{stem}.json has photo_id {rec['photo_id']!r}")
    if not SAFE_PART.match(rec["tent_id"]) or not DAY.match(rec["light_day"]):
        raise SyncError(f"{stem}.json has an unusable tent_id or light_day")
    if rec["status"] == "ok" and rec.get("file") != f"{stem}.jpg":
        raise SyncError(f"{stem}.json names the wrong photo file {rec.get('file')!r}")
    return rec


def plan(remote, root):
    """Work out what is on the Pi. Returns (items, orphans, problems, files).

    items: dicts with stem, record, raw, names (the files to move, photo first, JSON last)
    orphans: photos with no JSON record
    problems: strings for things that are left alone
    """
    files = remote.list_files()
    names = {n: s for n, s in files.items() if SAFE_NAME.match(n)
             and not n.endswith((".part", ".tmp"))}
    problems = [f"{n}: odd file name, left alone" for n in files
                if not SAFE_NAME.match(n)]
    items, claimed = [], set()
    for jname in sorted(n for n in names if n.endswith(".json")):
        stem = jname[:-5]
        try:
            raw = remote.read(jname)
            rec = parse_record(stem, raw)
        except SyncError as exc:
            problems.append(f"{jname}: {exc}; left on the Pi")
            continue
        move = [jname]
        if rec["status"] == "ok":
            if f"{stem}.jpg" not in names:
                problems.append(f"{jname}: its photo is not on the Pi; left alone")
                continue
            move.insert(0, f"{stem}.jpg")
            claimed.add(f"{stem}.jpg")
        items.append({"stem": stem, "record": rec, "raw": raw, "names": move})
    orphans = sorted(n for n in names if n.endswith(".jpg") and n not in claimed)
    return items, orphans, problems, names


def _find_in_archive(root, name):
    return next(iter(sorted((Path(root) / "archive").glob(f"*/*/{name}"))), None)


# ------------------------------------------------------------------ sync

def sync(remote, root, dry_run=False, log=print):
    """Run one sync. Returns a summary dict. Raises ConflictError if a different file with the
    same name is already archived (nothing further is deleted)."""
    root = dataset.check_root(root)
    summary = {"copied": 0, "verified": 0, "deleted": 0, "skipped": 0,
               "errors": [], "would": [], "waiting": 0}
    items, orphans, problems, sizes = plan(remote, root)
    summary["errors"].extend(problems)
    summary["waiting"] = len(items)

    needed = sum(sizes.get(n, 0) for it in items for n in it["names"])
    free = shutil.disk_usage(root).free
    if not dry_run and needed + FREE_MARGIN > free:
        raise SyncError(f"not enough space on the drive: need {needed / 2**20:.0f} MB plus a "
                        f"1 GB margin, {free / 2**20:.0f} MB free")

    if not dry_run:
        for stale in (root / "archive").glob("*/*/*.part"):
            stale.unlink()  # left by an interrupted run; the Pi still has the original

    want = [n for it in items for n in it["names"]] + orphans
    hashes = remote.sha256(want) if want else {}

    for it in items:
        rec, stem = it["record"], it["stem"]
        folder = _archive_folder(root, rec)
        try:
            for name in it["names"]:
                _bring_over(remote, folder, name, hashes[name], summary, dry_run, log)
        except ConflictError:
            raise
        except (SyncError, OSError, KeyError) as exc:
            summary["errors"].append(f"{stem}: {exc}; left on the Pi")
            continue
        # Both files are in the archive with matching hashes: now the Pi's copy can go.
        # JSON first, so an interruption leaves a harmless orphan photo, never a record
        # pointing at a photo that is gone.
        if dry_run:
            summary["would"].append(f"delete {', '.join(it['names'])} from the Pi")
        else:
            remote.delete(it["names"][::-1])
            summary["deleted"] += 1
            log(f"  deleted from the Pi: {stem}")

    for name in orphans:
        found = _find_in_archive(root, name)
        if found and sha256_file(found) == hashes.get(name):
            if dry_run:
                summary["would"].append(f"delete {name} from the Pi (already archived)")
            else:
                remote.delete([name])
                summary["deleted"] += 1
                log(f"  deleted leftover photo from the Pi: {name}")
        else:
            summary["errors"].append(f"{name}: photo without a record and not archived; "
                                     "left on the Pi")
    return summary


def _bring_over(remote, folder, name, remote_hash, summary, dry_run, log):
    dest = folder / name
    if dest.exists():
        if sha256_file(dest) == remote_hash:
            summary["skipped"] += 1
            log(f"  already archived: {name}")
            return
        raise ConflictError(f"{dest} already exists with different content than the Pi's "
                            f"{name}. Stopping; nothing was deleted from the Pi.")
    if dry_run:
        summary["would"].append(f"copy {name} to {folder}")
        return
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / (name + ".part")
    remote.fetch(name, part)
    summary["copied"] += 1
    if sha256_file(part) != remote_hash:
        part.unlink(missing_ok=True)
        raise SyncError(f"{name} did not verify after copying")
    os.replace(part, dest)
    summary["verified"] += 1
    log(f"  copied and verified: {name}")


# -------------------------------------------------------------- gap report

def gap_report(root, expected=EXPECTED_PER_DAY):
    """Per tent and light day: photos received against the number expected.

    Days with no photos between the first and last day are listed too. The newest day may
    still be in progress, so it is marked rather than counted as a gap.
    """
    arch = Path(root) / "archive"
    got = {}  # tent -> {day: [ok, failed]}
    for jp in arch.glob("*/*/*.json"):
        try:
            rec = json.loads(jp.read_text(encoding="utf-8"))
            tent, day = jp.parent.parent.name, jp.parent.name
            slot = got.setdefault(tent, {}).setdefault(day, [0, 0])
            slot[0 if rec.get("status") == "ok" else 1] += 1
        except (OSError, ValueError):
            continue
    lines = []
    from datetime import date, timedelta
    for tent in sorted(got):
        days = sorted(got[tent])
        first, last = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
        d = first
        while d <= last:
            ok, failed = got[tent].get(d.isoformat(), [0, 0])
            if ok < expected:
                note = " (newest day, may still be in progress)" if d == last else ""
                extra = f", {failed} failed capture(s)" if failed else ""
                lines.append(f"{tent} {d}: {ok} of {expected} photos{extra}{note}")
            d += timedelta(days=1)
    return lines


# --------------------------------------------------------------------- CLI

def refuse_internal_disk(root):
    """Everything for this project belongs on the external drive, never the system disk."""
    system_drive = os.environ.get("SystemDrive", "C:").upper()
    if os.name == "nt" and Path(root).drive.upper() == system_drive:
        raise SyncError(f"{root} is on the internal disk ({system_drive}). "
                        "Everything for this project belongs on the external drive.")


def print_summary(summary, dry_run):
    print("\nSummary" + (" (dry run, nothing changed)" if dry_run else ""))
    if dry_run:
        for line in summary["would"]:
            print("  would", line)
    print(f"  copied {summary['copied']}, verified {summary['verified']}, "
          f"deleted from Pi {summary['deleted']}, already archived {summary['skipped']}, "
          f"errors {len(summary['errors'])}")
    for err in summary["errors"]:
        print("  error:", err)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=dataset.DEFAULT_ROOT)
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-ingest", action="store_true", help="skip the ingest and backup steps")
    ap.add_argument("--expected", type=int, default=EXPECTED_PER_DAY,
                    help="photos expected per light day, for the gap report")
    args = ap.parse_args(argv)

    try:
        root = dataset.check_root(args.root)
        refuse_internal_disk(root)
        summary = sync(SshRemote(args.host), root, dry_run=args.dry_run)
    except SyncError as exc:
        print("error:", exc, file=sys.stderr)
        return 1
    except dataset.DatasetError as exc:
        print("error:", exc, file=sys.stderr)
        return 1

    print_summary(summary, args.dry_run)
    if not args.dry_run and not args.no_ingest:
        dataset.init(root).close()
        print("\ningest:", end=" ")
        result = dataset.ingest(root)
        print(f"added {result['added']}, updated {result['updated']}, skipped {result['bad']}")
        for line in result["problems"]:
            print("  problem:", line)
        print("backup:", dataset.backup(root))
    gaps = gap_report(root, args.expected)
    print("\nGap report:" if gaps else "\nGap report: no gaps")
    for line in gaps:
        print(" ", line)
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
