import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def make_record(photo_id, tent="big", light_day="2026-12-02", ts=1796263204.2, status="ok",
                light_seen=1, **extra):
    rec = {
        "v": 1, "photo_id": photo_id, "tent_id": tent, "camera_id": "growcam-imx519-1",
        "ts": ts, "light_day": light_day, "file": f"{photo_id}.jpg" if status == "ok" else None,
        "status": status, "error": None if status == "ok" else "boom", "focus": 1000,
        "exposure_us": 9000, "gain": 1.2, "awb": "auto", "width": 4656, "height": 3496,
        "brightness": 110.0 if light_seen else 5.0, "light_seen": light_seen,
        "config_hash": "abc", "software_version": "test",
    }
    rec.update(extra)
    return rec


def put_in_archive(root, rec, photo_bytes=b"jpegdata"):
    """Write a record (and its photo when status is ok) the way the sync script files them."""
    folder = Path(root) / "archive" / rec["tent_id"] / rec["light_day"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{rec['photo_id']}.json").write_text(json.dumps(rec), encoding="utf-8")
    if rec["status"] == "ok":
        (folder / f"{rec['photo_id']}.jpg").write_bytes(photo_bytes)
    return folder
