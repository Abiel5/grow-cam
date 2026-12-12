#!/usr/bin/env python3
"""Grow cam: take one photo, or print and install the photo schedule.

    capture.py [shot]            take one photo (default)
    capture.py schedule --print  show the photo times and the timer lines
    capture.py schedule --install  write the systemd user units (installed, not enabled)
    capture.py status            last photo, last error, outbox, disk, next photo

Flags for `shot`:  --dry-run (no camera, no files)  --out DIR (write to a test folder)
"""

import argparse
import json
import logging
import logging.handlers
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: tests only, no locking
    fcntl = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
import camlib  # noqa: E402
import mqttutil  # noqa: E402

log = logging.getLogger("grow-cam")

EXIT_OK, EXIT_FAILED, EXIT_REFUSED = 0, 1, 2

DEFAULT_CONFIG = "~/grow-cam-data/config.toml"
UNIT_DIR = "~/.config/systemd/user"


class CaptureError(Exception):
    pass


# ----------------------------------------------------------------- camera

def build_camera_cmd(cfg, out_path, meta_path):
    cam = cfg["camera"]
    cmd = ["rpicam-still", "-n", "-t", str(int(cam["settle_ms"])),
           "--width", str(cam["width"]), "--height", str(cam["height"]),
           "-q", str(cam["jpeg_quality"]), "--encoding", "jpg",
           "--metadata", str(meta_path), "--metadata-format", "json",
           "-o", str(out_path)]
    if cam["exposure_mode"] == "fixed":
        cmd += ["--shutter", str(int(cam["shutter_us"])), "--gain", str(cam["gain"])]
    gains = cam["awb_gains"]
    if gains and gains[0] > 0 and gains[1] > 0:
        cmd += ["--awbgains", f"{gains[0]},{gains[1]}"]
    else:
        cmd += ["--awb", cam["awb_mode"]]
    return cmd


def build_focus_cmd(cfg):
    cam = cfg["camera"]
    return ["v4l2-ctl", "-d", cam["focus_device"],
            "--set-ctrl", f"focus_absolute={int(cam['focus'])}"]


def run_camera(cfg, out_path, meta_path):
    """Run rpicam-still and set the lens position while it runs.

    The lens position resets whenever the camera opens, so the focus is set about a second
    and a half after the camera starts and before the exposure is taken.
    """
    cam = cfg["camera"]
    proc = subprocess.Popen(build_camera_cmd(cfg, out_path, meta_path),
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(float(cam["focus_delay_s"]))
        focus = subprocess.run(build_focus_cmd(cfg), capture_output=True, text=True, timeout=10)
        if focus.returncode != 0:
            proc.kill()
            proc.wait()
            raise CaptureError(f"focus_failed: {focus.stderr.strip() or focus.returncode}")
        try:
            _, err = proc.communicate(timeout=float(cam["timeout_s"]))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise CaptureError("camera_timeout")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        raise
    if proc.returncode != 0:
        raise CaptureError(f"camera_failed: {(err or '').strip()[-200:]}")


def read_meta(meta_path):
    """Exposure and gain the camera reported for the frame, if available."""
    try:
        data = json.loads(Path(meta_path).read_text())
    except (OSError, ValueError):
        return {}
    return {"exposure_us": data.get("ExposureTime"), "gain": data.get("AnalogueGain")}


# ---------------------------------------------------------------- capture

def capture_once(cfg, config_hash, out_dir, state_dir, tz, now_ts=None, camera_fn=run_camera,
                 clock_ok=None, publish=None, version=None):
    """Take one photo and write its record. Returns (exit_code, record or None)."""
    out_dir, state_dir = Path(out_dir), Path(state_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    lock = open(state_dir / "capture.lock", "w")
    try:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error("another capture is running, exiting")
        lock.close()
        return EXIT_REFUSED, None
    try:
        if (camlib.clock_synced() if clock_ok is None else clock_ok) is not True:
            log.error("clock is not NTP-synced, no photo taken")
            return EXIT_REFUSED, None
        return _capture_locked(cfg, config_hash, out_dir, state_dir, tz, now_ts, camera_fn,
                               publish, version)
    finally:
        lock.close()


def _capture_locked(cfg, config_hash, out_dir, state_dir, tz, now_ts, camera_fn, publish,
                    version):
    ts = camlib.time_now() if now_ts is None else now_ts
    photo_id = camlib.new_photo_id(cfg["tent_id"], ts)
    while (out_dir / f"{photo_id}.json").exists() or (out_dir / f"{photo_id}.jpg").exists():
        photo_id = camlib.new_photo_id(cfg["tent_id"], ts)

    jpg = out_dir / f"{photo_id}.jpg"
    part = out_dir / f"{photo_id}.jpg.part"
    meta_path = out_dir / f"{photo_id}.meta.part"
    meta, width, height, brightness, light_seen = {}, None, None, None, None
    status, error = "ok", None

    def record():
        return camlib.make_record(cfg, config_hash, photo_id, ts, tz, status, error, meta,
                                  width, height, brightness, light_seen, version)

    free = camlib.free_disk_gb(out_dir)
    min_free = float(cfg["storage"]["min_free_gb"])
    if free < min_free:
        status, error = "failed", f"low_disk: {free:.2f} GB free, need {min_free:.2f}"
        log.warning(error)
    else:
        try:
            camera_fn(cfg, part, meta_path)
            if not part.exists() or part.stat().st_size == 0:
                raise CaptureError("no_photo_written")
            meta = read_meta(meta_path)
            from PIL import Image
            with Image.open(part) as im:
                width, height = im.size
            brightness = camlib.measure_brightness(part)
            light_seen = int(brightness >= float(cfg["light_seen"]["brightness_threshold"]))
            part.replace(jpg)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a failed record
            status, error = "failed", str(exc) or type(exc).__name__
            width = height = brightness = light_seen = None
            log.error("capture failed: %s", error)
            part.unlink(missing_ok=True)
        finally:
            meta_path.unlink(missing_ok=True)

    rec = record()
    camlib.atomic_write_json(out_dir / f"{photo_id}.json", rec)  # written last: pair is complete

    state = camlib.load_state_in(state_dir)
    state["dark_streak"] = camlib.update_dark_streak(state.get("dark_streak", 0), rec)
    state.update(last_capture_ts=rec["ts"], last_capture_status=status,
                 last_capture_error=error, last_photo_id=photo_id)
    camlib.save_state_in(state_dir, state)
    if state["dark_streak"] >= camlib.DARK_WARN_AT:
        log.warning("%d dark photos in a row: is the light on? is the config's light time right?",
                    state["dark_streak"])
    if publish:
        try:
            publish(rec)
        except Exception as exc:  # noqa: BLE001 - a publish failure never fails the capture
            log.warning("publish failed: %s", exc)
    log.info("%s %s brightness=%s light_seen=%s", status, photo_id, rec["brightness"], light_seen)
    return (EXIT_OK if status == "ok" else EXIT_FAILED), rec


# --------------------------------------------------------------- schedule

SERVICE_FILES = ("grow-cam-capture.service", "grow-cam-status.service")


def render_timer(cfg):
    lines = "\n".join(camlib.timer_calendar_lines(cfg))
    return ("[Unit]\nDescription=Grow cam photo times\n\n[Timer]\n"
            f"{lines}\nPersistent=false\nUnit=grow-cam-capture.service\n\n"
            "[Install]\nWantedBy=timers.target\n")


def install_units(cfg, unit_dir, daemon_reload=True):
    """Write the user units. Nothing is enabled or started."""
    unit_dir = Path(unit_dir).expanduser()
    unit_dir.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).resolve().parent / "systemd"
    for name in SERVICE_FILES:
        shutil.copyfile(src / name, unit_dir / name)
    (unit_dir / "grow-cam-capture.timer").write_text(render_timer(cfg))
    if daemon_reload:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    return unit_dir


# ----------------------------------------------------------------- status

def status_text(cfg, tz, now_ts=None):
    now_ts = camlib.time_now() if now_ts is None else now_ts
    state = camlib.load_state(cfg)
    box = camlib.outbox_dir(cfg)
    nxt = camlib.next_photo_ts(cfg, now_ts, tz)
    from datetime import datetime

    def fmt(ts):
        return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M") if ts else "none"

    lines = [
        f"last photo:   {fmt(state.get('last_capture_ts'))}  "
        f"{state.get('last_capture_status', 'none')}  {state.get('last_photo_id', '')}",
        f"last error:   {state.get('last_capture_error') or 'none'}",
        f"dark streak:  {state.get('dark_streak', 0)}",
        f"outbox:       {camlib.outbox_count(cfg)} photo records waiting",
        f"free disk:    {camlib.free_disk_gb(box if box.is_dir() else camlib.data_dir(cfg)):.1f} GB",
        f"next photo:   {fmt(nxt)}",
        f"photo times:  {', '.join(camlib.photo_times_text(cfg))} ({cfg['timezone']})",
    ]
    return "\n".join(lines)


# -------------------------------------------------------------------- CLI

def setup_logging(cfg, quiet_file=False):
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    logs = camlib.data_dir(cfg) / "logs"
    if not quiet_file and logs.is_dir():
        handler = logging.handlers.RotatingFileHandler(
            logs / "capture.log", maxBytes=1_000_000, backupCount=5)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="shot", choices=["shot", "schedule", "status"])
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--dry-run", action="store_true", help="shot: no camera, no files")
    ap.add_argument("--out", help="shot: write photo and record to this folder instead")
    ap.add_argument("--print", dest="show", action="store_true", help="schedule: show times")
    ap.add_argument("--install", action="store_true", help="schedule: write the units")
    ap.add_argument("--unit-dir", default=UNIT_DIR, help="schedule --install: where to write")
    args = ap.parse_args(argv)

    cfg, config_hash = camlib.load_config(args.config)
    tz = camlib.get_tz(cfg)
    setup_logging(cfg, quiet_file=args.dry_run or bool(args.out))

    if args.command == "schedule":
        if args.install:
            dest = install_units(cfg, args.unit_dir)
            print(f"units written to {dest} (not enabled)")
        print("photo times:", ", ".join(camlib.photo_times_text(cfg)), f"({cfg['timezone']})")
        print(render_timer(cfg) if args.show or not args.install else "", end="")
        return EXIT_OK

    if args.command == "status":
        print(status_text(cfg, tz))
        return EXIT_OK

    # shot
    out_dir = Path(args.out).expanduser() if args.out else camlib.outbox_dir(cfg)
    state_dir = out_dir / "_state" if args.out else camlib.data_dir(cfg)
    if args.dry_run:
        ts = camlib.time_now()
        pid = camlib.new_photo_id(cfg["tent_id"], ts)
        print(f"dry run, nothing written\n  photo id:  {pid}\n  folder:    {out_dir}")
        print(f"  light day: {camlib.light_day(cfg, ts, tz)}")
        print(f"  free disk: {camlib.free_disk_gb(out_dir if out_dir.is_dir() else Path.home()):.1f} GB")
        print("  camera:   ", " ".join(build_camera_cmd(cfg, out_dir / (pid + ".jpg.part"),
                                                        out_dir / (pid + ".meta.part"))))
        print("  focus:    ", " ".join(build_focus_cmd(cfg)))
        return EXIT_OK

    publish = None
    if not args.out:
        login = mqttutil.load_login(camlib.data_dir(cfg) / "mqtt.toml")
        if login:
            publish = lambda rec: mqttutil.publish_once(  # noqa: E731
                cfg, login, mqttutil.capture_event(rec))
    code, _ = capture_once(cfg, config_hash, out_dir, state_dir, tz, publish=publish,
                           version=camlib.software_version())
    return code


if __name__ == "__main__":
    sys.exit(main())
