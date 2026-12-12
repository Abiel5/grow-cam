"""Shared code for the camera Pi: config, schedule math, IDs, records and state.

Standard library plus Pillow (brightness only). Nothing here talks to the camera or the broker,
so everything can be tested on any machine.
"""

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

SCHEMA_VERSION = 1

DEFAULTS = {
    "tent_id": "big",
    "camera_id": "growcam-imx519-1",
    "timezone": "America/Denver",
    "light": {"on": "18:00", "off": "10:00", "photos_per_period": 5, "edge_margin_min": 30},
    "camera": {
        "focus": 1000,
        "focus_device": "/dev/v4l-subdev1",
        "focus_delay_s": 1.5,
        "settle_ms": 4000,
        "width": 4656,
        "height": 3496,
        "jpeg_quality": 93,
        "exposure_mode": "auto",
        "shutter_us": 0,
        "gain": 1.0,
        "awb_mode": "auto",
        "awb_gains": [0.0, 0.0],
        "timeout_s": 60,
    },
    "storage": {"data_dir": "~/grow-cam-data", "min_free_gb": 2.0},
    "light_seen": {"brightness_threshold": 20.0},
    "mqtt": {"host": "", "port": 1883, "topic": "growcam/status"},
}


# ---------------------------------------------------------------- config

def _merge(base, over):
    out = dict(base)
    for key, val in over.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], val)
        else:
            out[key] = val
    return out


def load_config(path):
    """Read a TOML config, fill in defaults, return (config dict, config_hash)."""
    raw = Path(path).expanduser().read_bytes()
    cfg = _merge(DEFAULTS, tomllib.loads(raw.decode("utf-8")))
    validate_config(cfg)
    return cfg, hashlib.sha256(raw).hexdigest()[:12]


def validate_config(cfg):
    parse_hhmm(cfg["light"]["on"])
    parse_hhmm(cfg["light"]["off"])
    n = cfg["light"]["photos_per_period"]
    if not isinstance(n, int) or n < 1:
        raise ValueError("light.photos_per_period must be a whole number of at least 1")
    if cfg["light"]["edge_margin_min"] < 0:
        raise ValueError("light.edge_margin_min cannot be negative")
    if cfg["camera"]["exposure_mode"] not in ("auto", "fixed"):
        raise ValueError("camera.exposure_mode must be 'auto' or 'fixed'")
    if not 0 <= int(cfg["camera"]["focus"]) <= 4095:
        raise ValueError("camera.focus must be 0 to 4095")
    # A window must be left once the edge margins are removed.
    period_minutes(cfg)


def data_dir(cfg):
    return Path(cfg["storage"]["data_dir"]).expanduser()


def get_tz(cfg):
    """The configured time zone. Falls back to the system zone if the name is unknown."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(cfg["timezone"])
    except Exception:
        return datetime.now().astimezone().tzinfo


# ------------------------------------------------------------- schedule

def parse_hhmm(text):
    hh, mm = str(text).split(":")
    hh, mm = int(hh), int(mm)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"bad time {text!r}, expected HH:MM")
    return hh * 60 + mm


def period_minutes(cfg):
    """Minutes the light is on. Equal on and off times mean 24 hours."""
    on = parse_hhmm(cfg["light"]["on"])
    off = parse_hhmm(cfg["light"]["off"])
    length = (off - on) % 1440 or 1440
    usable = length - 2 * cfg["light"]["edge_margin_min"]
    if usable <= 0:
        raise ValueError("edge margins leave no photo window")
    return length


def photo_minutes(cfg):
    """Times of day (minutes since midnight) at which photos are taken.

    The window runs from light-on plus the margin to light-off minus the margin, past midnight
    if need be. It is cut into equal parts and a photo is taken at the center of each.
    """
    on = parse_hhmm(cfg["light"]["on"])
    margin = cfg["light"]["edge_margin_min"]
    count = cfg["light"]["photos_per_period"]
    window = period_minutes(cfg) - 2 * margin
    start = on + margin
    out = []
    for i in range(count):
        centre = start + (i + 0.5) * window / count
        out.append(int(round(centre)) % 1440)
    return out


def photo_times_text(cfg):
    return [f"{m // 60:02d}:{m % 60:02d}" for m in photo_minutes(cfg)]


def next_photo_ts(cfg, now_ts, tz):
    """Epoch seconds of the next scheduled photo after now_ts, or None."""
    now = datetime.fromtimestamp(now_ts, tz)
    best = None
    for day in (0, 1):
        for m in photo_minutes(cfg):
            cand = (now + timedelta(days=day)).replace(
                hour=m // 60, minute=m % 60, second=0, microsecond=0)
            if cand > now and (best is None or cand < best):
                best = cand
    return best.timestamp() if best else None


def light_day(cfg, ts, tz):
    """The local date on which the light period containing ts started.

    This is the date of the most recent light-on time at or before ts, so a photo taken at
    02:00 belongs to the day before it. A photo taken while the lights are off belongs to the
    period that just ended.
    """
    local = datetime.fromtimestamp(ts, tz)
    on = parse_hhmm(cfg["light"]["on"])
    start = local.replace(hour=on // 60, minute=on % 60, second=0, microsecond=0)
    if start > local:
        start -= timedelta(days=1)
    return start.date().isoformat()


def timer_calendar_lines(cfg):
    """`OnCalendar=` lines for the capture timer, in the system's local time."""
    return [f"OnCalendar=*-*-* {m // 60:02d}:{m % 60:02d}:00" for m in photo_minutes(cfg)]


# ------------------------------------------------------------------ IDs

def new_photo_id(tent_id, ts=None, rand=None):
    """`<tent>_<YYYYMMDDTHHMMSSZ>_<4 hex>`. The ID is a name only."""
    when = datetime.fromtimestamp(time_now() if ts is None else ts, timezone.utc)
    return f"{tent_id}_{when:%Y%m%dT%H%M%SZ}_{rand or secrets.token_hex(2)}"


def time_now():
    return datetime.now(timezone.utc).timestamp()


# ---------------------------------------------------------------- files

def atomic_write_bytes(path, data):
    """Write under a temporary name in the same folder, then rename."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def atomic_write_json(path, obj):
    atomic_write_bytes(path, (json.dumps(obj, indent=2, sort_keys=False) + "\n").encode("utf-8"))


def free_disk_gb(path):
    return shutil.disk_usage(path).free / (1024 ** 3)


def outbox_dir(cfg):
    return data_dir(cfg) / "outbox"


def outbox_count(cfg):
    """Number of photo records waiting (JSON files; a pair is complete once its JSON exists)."""
    box = outbox_dir(cfg)
    return len(list(box.glob("*.json"))) if box.is_dir() else 0


# ------------------------------------------------------------ brightness

def measure_brightness(jpg_path):
    """Mean luminance (0 to 255) of a small grayscale copy of the photo."""
    from PIL import Image
    with Image.open(jpg_path) as im:
        im.draft("L", (im.width // 8, im.height // 8))
        small = im.convert("L")
        small.thumbnail((400, 400))
        data = small.tobytes()
    return sum(data) / len(data)


# ---------------------------------------------------------------- state

def load_state_in(folder):
    try:
        return json.loads((Path(folder) / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def save_state_in(folder, state):
    Path(folder).mkdir(parents=True, exist_ok=True)
    atomic_write_json(Path(folder) / "state.json", state)


def load_state(cfg):
    return load_state_in(data_dir(cfg))


def update_dark_streak(previous, record):
    """Consecutive dark photos. A failed capture leaves the streak alone."""
    if record["status"] != "ok":
        return previous
    return previous + 1 if record["light_seen"] == 0 else 0


DARK_WARN_AT = 2


# ------------------------------------------------------------ system info

def run_text(args, timeout=10):
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def clock_synced():
    return run_text(["timedatectl", "show", "-p", "NTPSynchronized", "--value"]) == "yes"


def software_version(repo_dir=None):
    repo_dir = repo_dir or Path(__file__).resolve().parent.parent
    return run_text(["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"]) or "unknown"


# --------------------------------------------------------------- records

def make_record(cfg, config_hash, photo_id, ts, tz, status, error=None, meta=None,
                width=None, height=None, brightness=None, light_seen=None, version=None):
    """The JSON record kept next to each photo. See docs/data-model.md."""
    meta = meta or {}
    ok = status == "ok"
    gains = cfg["camera"]["awb_gains"]
    # What was really used: fixed gains when both are set, otherwise the white balance mode.
    awb = f"fixed:{gains[0]},{gains[1]}" if gains and gains[0] > 0 and gains[1] > 0 else cfg["camera"]["awb_mode"]
    return {
        "v": SCHEMA_VERSION,
        "photo_id": photo_id,
        "tent_id": cfg["tent_id"],
        "camera_id": cfg["camera_id"],
        "ts": round(ts, 1),
        "light_day": light_day(cfg, ts, tz),
        "file": f"{photo_id}.jpg" if ok else None,
        "status": status,
        "error": error,
        "focus": int(cfg["camera"]["focus"]),
        "exposure_us": meta.get("exposure_us"),
        "gain": meta.get("gain"),
        "awb": awb,
        "width": width,
        "height": height,
        "brightness": None if brightness is None else round(brightness, 1),
        "light_seen": light_seen,
        "config_hash": config_hash,
        "software_version": version or software_version(),
    }
