#!/usr/bin/env python3
"""Grow cam live view: a small web server that streams the camera while someone is watching.

    GET  /status    whether a stream may start now, and how long it may run
    GET  /stream    the video (multipart MJPEG); refused when a photo is too close
    POST /stop      end the running stream

Photos come first. A stream does not start close to a photo time, and it ends before one:
rpicam-vid is given the allowed run time, so it exits by itself even if this server hangs.
Nothing is saved to disk. Only the broker host (which runs grow-ui), this Pi and any
address given with --allow may connect.
"""

import argparse
import json
import logging
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import camlib  # noqa: E402
import capture  # noqa: E402
import mqttutil  # noqa: E402

log = logging.getLogger("grow-cam")

PORT = 8000

WARN_S = 600          # a photo this close gets a warning
BLOCK_S = 120         # a photo this close refuses the stream
STOP_BEFORE_S = 60    # a running stream ends this long before a photo
MAX_STREAM_S = 600    # and never runs longer than this
CAPTURE_GRACE_S = 150  # how long after its time a scheduled photo is waited for

# The full sensor area, binned, so the live view frames the same scene as the photos.
SENSOR_MODE = "2328:1748"
WIDTH, HEIGHT, FPS, QUALITY = 1280, 960, 5, 60

BOUNDARY = "frame"


# ------------------------------------------------------------- the rules

def previous_photo_ts(cfg, now_ts, tz):
    """Epoch seconds of the latest scheduled photo time at or before now_ts, or None."""
    now = datetime.fromtimestamp(now_ts, tz)
    best = None
    for day in (0, 1):
        for m in camlib.photo_minutes(cfg):
            cand = (now - timedelta(days=day)).replace(
                hour=m // 60, minute=m % 60, second=0, microsecond=0)
            if cand <= now and (best is None or cand > best):
                best = cand
    return best.timestamp() if best else None


def availability(cfg, now_ts, tz, last_capture_ts=None):
    """Whether a stream may start now.

    state is "ready", "warn" (allowed, a photo is coming soon) or "blocked". run_s is how long
    a stream started now may run; retry_in_s is when to try again after "blocked".
    """
    nxt = camlib.next_photo_ts(cfg, now_ts, tz)
    left = nxt - now_ts
    out = {"state": "ready", "next_photo": datetime.fromtimestamp(nxt, tz).strftime("%H:%M"),
           "next_photo_in_s": int(left), "run_s": 0, "retry_in_s": None, "reason": None}

    prev = previous_photo_ts(cfg, now_ts, tz)
    done = prev is not None and last_capture_ts is not None and last_capture_ts >= prev
    if prev is not None and now_ts - prev < CAPTURE_GRACE_S and not done:
        out.update(state="blocked", reason="A photo is being taken.",
                   retry_in_s=int(prev + CAPTURE_GRACE_S - now_ts) + 1)
    elif left < BLOCK_S:
        out.update(state="blocked", reason=f"A photo is due at {out['next_photo']}.",
                   retry_in_s=int(left) + 30)
    else:
        out["run_s"] = int(min(MAX_STREAM_S, left - STOP_BEFORE_S))
        if left < WARN_S:
            out.update(state="warn", reason=f"A photo is due at {out['next_photo']}.")
    return out


# --------------------------------------------------------------- camera

def build_stream_cmd(cfg, run_s):
    cam = cfg["camera"]
    cmd = ["rpicam-vid", "-n", "-t", str(int(run_s * 1000)), "--codec", "mjpeg",
           "--mode", SENSOR_MODE, "--width", str(WIDTH), "--height", str(HEIGHT),
           "--framerate", str(FPS), "-q", str(QUALITY), "--flush", "-o", "-"]
    if cam["exposure_mode"] == "fixed":
        cmd += ["--shutter", str(int(cam["shutter_us"])), "--gain", str(cam["gain"])]
    gains = cam["awb_gains"]
    if gains and gains[0] > 0 and gains[1] > 0:
        cmd += ["--awbgains", f"{gains[0]},{gains[1]}"]
    else:
        cmd += ["--awb", cam["awb_mode"]]
    return cmd


def read_frames(pipe, chunk=65536):
    """Yield whole JPEG images from a stream of JPEGs written back to back."""
    buf = bytearray()
    while True:
        data = pipe.read1(chunk)
        if not data:
            return
        buf += data
        while True:
            start = buf.find(b"\xff\xd8")
            if start < 0:
                del buf[:-1]  # keep a possible first half of the marker
                break
            end = buf.find(b"\xff\xd9", start + 2)
            if end < 0:
                del buf[:start]
                break
            yield bytes(buf[start:end + 2])
            del buf[:end + 2]


class Camera:
    """At most one running stream. Starting another ends the one before."""

    def __init__(self, popen=subprocess.Popen):
        self._popen = popen
        self._lock = threading.Lock()
        self._proc = None
        self._ends = 0.0
        self._stream_id = None

    def start(self, cmd, run_s, stream_id=None, errors=subprocess.DEVNULL):
        with self._lock:
            self._end()
            self._proc = self._popen(cmd, stdout=subprocess.PIPE, stderr=errors)
            self._ends = time.monotonic() + run_s
            self._stream_id = stream_id
            return self._proc

    def stop(self, proc=None):
        """End the stream. With proc, only if that one is still the running stream."""
        with self._lock:
            if proc is None or proc is self._proc:
                self._end()

    def state(self):
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            return {"streaming": running,
                    "stops_in_s": max(0, int(self._ends - time.monotonic())) if running else None,
                    "stream_id": self._stream_id if running else None}

    def _end(self):
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


# --------------------------------------------------------------- server

class LiveServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, config_path, allowed, camera=None):
        super().__init__(address, Handler)
        self.config_path = config_path
        self.allowed = set(allowed)
        self.camera = camera or Camera()

    def current(self):
        """Read the config each time, so new light times apply without a restart."""
        cfg, _ = camlib.load_config(self.config_path)
        state = camlib.load_state(cfg)
        avail = availability(cfg, camlib.time_now(), camlib.get_tz(cfg),
                             state.get("last_capture_ts"))
        return cfg, avail


class Handler(BaseHTTPRequestHandler):
    timeout = 15  # a viewer that stops reading is dropped, which frees the camera

    def log_message(self, fmt, *args):
        pass

    def _allowed(self):
        if self.client_address[0] in self.server.allowed:
            return True
        self._json(403, {"reason": "not allowed"})
        return False

    def _json(self, code, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._allowed():
            return
        url = urlsplit(self.path)
        if url.path == "/status":
            _, avail = self.server.current()
            self._json(200, {**avail, **self.server.camera.state()})
        elif url.path == "/stream":
            self._stream(parse_qs(url.query).get("id", [None])[0])
        else:
            self._json(404, {"reason": "not found"})

    def do_POST(self):
        if not self._allowed():
            return
        if urlsplit(self.path).path != "/stop":
            self._json(404, {"reason": "not found"})
            return
        self.server.camera.stop()
        self._json(200, {"ok": True})

    def _stream(self, stream_id):
        cfg, avail = self.server.current()
        if avail["state"] == "blocked":
            self._json(409, avail)
            return
        logs = camlib.data_dir(cfg) / "logs"
        errors = open(logs / "live-camera.log", "w") if logs.is_dir() else subprocess.DEVNULL
        proc = None
        try:
            proc = self.server.camera.start(build_stream_cmd(cfg, avail["run_s"]),
                                            avail["run_s"], stream_id, errors)
            frames = read_frames(proc.stdout)
            frame = next(frames, None)
            if frame is None:
                log.error("live view: the camera did not start")
                self._json(503, {"reason": "The camera did not start."})
                return
            # The lens position resets whenever the camera opens.
            focus = subprocess.run(capture.build_focus_cmd(cfg), capture_output=True, timeout=10)
            if focus.returncode != 0:
                log.warning("live view: could not set the focus")
            log.info("live view started, may run %d s", avail["run_s"])
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while frame is not None:
                self.wfile.write(b"--%s\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                                 % (BOUNDARY.encode(), len(frame)))
                self.wfile.write(frame + b"\r\n")
                frame = next(frames, None)
        except (BrokenPipeError, ConnectionError, TimeoutError, ValueError, OSError) as exc:
            log.info("live view ended: %s", type(exc).__name__)
        finally:
            if proc is not None:
                self.server.camera.stop(proc)
                log.info("live view stopped")
            if errors is not subprocess.DEVNULL:
                errors.close()
            self.close_connection = True


def allowed_addresses(cfg, extra=()):
    """This Pi, the broker host (where grow-ui runs) and any extra address."""
    allowed = {"127.0.0.1", *extra}
    login = mqttutil.load_login(camlib.data_dir(cfg) / "mqtt.toml") or {}
    host, _ = mqttutil.broker_address(cfg, login)
    if host:
        try:
            allowed.add(socket.gethostbyname(host))
        except OSError:
            log.warning("could not look up the broker host; only listed addresses may connect")
    return allowed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=capture.DEFAULT_CONFIG)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--allow", action="append", default=[], help="another address that may connect")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg, _ = camlib.load_config(args.config)
    logs = camlib.data_dir(cfg) / "logs"
    if logs.is_dir():
        handler = logging.FileHandler(logs / "live.log")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)

    server = LiveServer(("0.0.0.0", args.port), args.config, allowed_addresses(cfg, args.allow))
    log.info("live view listening on port %d for %s", args.port, ", ".join(sorted(server.allowed)))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.camera.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
