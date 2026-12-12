#!/usr/bin/env python3
"""Keyboard-driven photo labeling page (PC).

    label_tool.py [--root D:\\grow-cam] [--port 8765] [--no-browser]

Serves one page on 127.0.0.1 only, plus photos from <root>\\archive\\ looked up by photo ID.
Labels go into dataset.db. Context data (sensors, doses, events) is read from the hydroponics
Pi with a read-only sqlite3 call, cached under <root>\\cache\\, and hidden until asked for.
Nothing is written to the Pi.
"""

import argparse
import json
import re
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dataset  # noqa: E402
import sync  # noqa: E402

HERE = Path(__file__).resolve().parent
PAGE = HERE / "label_tool.html"
GUIDE = HERE.parent / "docs" / "labeling-guide.md"
HOST = "127.0.0.1"
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PHOTO_ID = re.compile(r"^[A-Za-z0-9_-]+$")
SIZES = {"thumb": 320, "large": 1600}
COMPARE_DAYS = (1, 2, 3, 7)
COMPARE_TOLERANCE_S = 2 * 3600
PI_HOST = "doser"
PI_DB = "/opt/Mycodo/mycodo/databases/grow_history.db"


class ToolError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------ photo views

def photo_view(conn, row):
    """What the page needs to know about one photo."""
    labels = {r["kind"]: r["value"] for r in conn.execute(
        "SELECT kind, value FROM current_labels WHERE photo_id = ?", (row["photo_id"],))}
    return {
        "photo_id": row["photo_id"], "tent_id": row["tent_id"], "ts": row["ts"],
        "light_day": row["light_day"], "light_seen": row["light_seen"],
        "brightness": row["brightness"], "usable": row["usable"],
        "health": labels.get("health"), "stress_type": labels.get("stress_type"),
        "old_damage": labels.get("old_damage") == "yes", "note": labels.get("note"),
    }


def _get_row(conn, photo_id):
    row = conn.execute("SELECT * FROM photos WHERE photo_id = ?", (photo_id,)).fetchone()
    if row is None:
        raise ToolError("no such photo", 404)
    return row


# --------------------------------------------------------------- the app

class LabelApp:
    """All the tool's behaviour, separate from HTTP so it can be tested directly."""

    def __init__(self, root, context_runner=None, remote_factory=None):
        self.root = dataset.check_root(root)
        self.undo_stack = []
        self.lock = threading.Lock()
        self.sync_lock = threading.Lock()
        self.context_runner = context_runner or run_pi_query
        self.remote_factory = remote_factory or sync.SshRemote
        (self.root / "cache" / "thumbs").mkdir(parents=True, exist_ok=True)

    def conn(self):
        return dataset.connect(self.root)

    # -- listing
    def photos(self, filter_="needs", day=None):
        if day is not None and not DAY.match(day):
            raise ToolError("bad day")
        conn = self.conn()
        try:
            if filter_ == "needs":
                rows = dataset.queue(conn, light_day=day)
            elif filter_ == "dark":
                rows = dataset.queue(conn, light_day=day, dark_only=True)
            elif filter_ == "all":
                sql, args = "SELECT * FROM photos WHERE status = 'ok'", []
                if day:
                    sql += " AND light_day = ?"
                    args.append(day)
                rows = conn.execute(sql + " ORDER BY ts", args).fetchall()
            else:
                raise ToolError("unknown filter")
            left = len(dataset.queue(conn, light_day=day))
            return {"photos": [photo_view(conn, r) for r in rows], "left": left}
        finally:
            conn.close()

    def days(self):
        conn = self.conn()
        try:
            return dataset.stats(conn)
        finally:
            conn.close()

    def photo(self, photo_id):
        conn = self.conn()
        try:
            view = photo_view(conn, _get_row(conn, photo_id))
            view["compare"] = self._compare(conn, _get_row(conn, photo_id))
            return view
        finally:
            conn.close()

    @staticmethod
    def _compare(conn, row):
        """The same time slot on earlier days, to judge whether damage is new or spreading."""
        out = []
        for n in COMPARE_DAYS:
            target = row["ts"] - n * 86400
            near = conn.execute(
                "SELECT photo_id, ts, light_day FROM photos WHERE tent_id = ? AND status = 'ok' "
                "AND ABS(ts - ?) <= ? ORDER BY ABS(ts - ?) LIMIT 1",
                (row["tent_id"], target, COMPARE_TOLERANCE_S, target)).fetchone()
            if near:
                out.append({"days_back": n, "photo_id": near["photo_id"],
                            "light_day": near["light_day"], "ts": near["ts"]})
        return out

    # -- labeling
    def label(self, photo_id, kind, value):
        conn = self.conn()
        try:
            _get_row(conn, photo_id)
            if kind not in ("health", "stress_type", "old_damage", "note"):
                raise ToolError("unknown label kind")
            try:
                label_id = dataset.add_label(conn, photo_id, kind, value, "single")
            except dataset.DatasetError as exc:
                raise ToolError(str(exc))
            self._push({"type": "labels", "ids": [label_id], "photo_ids": [photo_id]})
            return photo_view(conn, _get_row(conn, photo_id))
        finally:
            conn.close()

    def set_usable(self, photo_id, value):
        conn = self.conn()
        try:
            previous = _get_row(conn, photo_id)["usable"]
            try:
                dataset.set_usable(conn, photo_id, value)
            except dataset.DatasetError as exc:
                raise ToolError(str(exc))
            self._push({"type": "usable", "photo_id": photo_id, "previous": previous,
                        "photo_ids": [photo_id]})
            return photo_view(conn, _get_row(conn, photo_id))
        finally:
            conn.close()

    def _bulk_rows(self, conn, day):
        if not DAY.match(day or ""):
            raise ToolError("bad day")
        # Likely-dark photos are never labeled in bulk.
        return [r for r in dataset.queue(conn, light_day=day) if r["light_seen"] != 0]

    def bulk_preview(self, day):
        conn = self.conn()
        try:
            return {"count": len(self._bulk_rows(conn, day))}
        finally:
            conn.close()

    def bulk(self, day, value, expected_count):
        if value not in dataset.HEALTH_VALUES:
            raise ToolError("unknown health value")
        conn = self.conn()
        try:
            rows = self._bulk_rows(conn, day)
            if len(rows) != expected_count:
                raise ToolError(f"the count changed from {expected_count} to {len(rows)}; "
                                "nothing was labeled", 409)
            ids = [dataset.add_label(conn, r["photo_id"], "health", value, "bulk_day")
                   for r in rows]
            if ids:
                self._push({"type": "labels", "ids": ids,
                            "photo_ids": [r["photo_id"] for r in rows]})
            return {"labeled": len(ids)}
        finally:
            conn.close()

    def _push(self, action):
        with self.lock:
            self.undo_stack.append(action)

    def undo(self):
        with self.lock:
            if not self.undo_stack:
                raise ToolError("nothing to undo", 409)
            action = self.undo_stack.pop()
        conn = self.conn()
        try:
            with conn:
                if action["type"] == "labels":
                    conn.executemany("DELETE FROM labels WHERE label_id = ?",
                                     [(i,) for i in action["ids"]])
                else:
                    conn.execute("UPDATE photos SET usable = ? WHERE photo_id = ?",
                                 (action["previous"], action["photo_id"]))
            return {"photo_ids": action["photo_ids"]}
        finally:
            conn.close()

    # -- images
    def image_path(self, photo_id, size):
        conn = self.conn()
        try:
            row = _get_row(conn, photo_id)
        finally:
            conn.close()
        if not row["file"]:
            raise ToolError("no photo file", 404)
        source = (self.root / "archive" / row["file"]).resolve()
        if (self.root / "archive").resolve() not in source.parents or not source.is_file():
            raise ToolError("no photo file", 404)
        if size == "full":
            return source
        if size not in SIZES:
            raise ToolError("unknown size")
        cached = self.root / "cache" / "thumbs" / f"{photo_id}-{size}.jpg"
        if not cached.exists():
            from PIL import Image
            with Image.open(source) as im:
                im.draft("RGB", (SIZES[size] * 2, SIZES[size] * 2))
                im = im.convert("RGB")
                im.thumbnail((SIZES[size], SIZES[size]))
                part = cached.with_name(cached.name + ".part")
                im.save(part, format="JPEG", quality=85)
            part.replace(cached)
        return cached

    # -- context
    def context(self, day):
        if not DAY.match(day or ""):
            raise ToolError("bad day")
        cache = self.root / "cache" / f"context-{day}.json"
        fresh_enough = (datetime.now() - datetime.fromisoformat(day)) > timedelta(days=2)
        if cache.exists() and (fresh_enough or time.time() - cache.stat().st_mtime < 3600):
            return json.loads(cache.read_text(encoding="utf-8"))
        data = fetch_context(day, self.context_runner)
        part = cache.with_name(cache.name + ".part")
        part.write_text(json.dumps(data), encoding="utf-8")
        part.replace(cache)
        return data

    # -- sync from the camera Pi
    def _do_sync(self, dry_run):
        """Run the verified sync. Every failure becomes a ToolError the page can show."""
        log = []
        try:
            summary = sync.sync(self.remote_factory(), self.root, dry_run=dry_run, log=log.append)
        except sync.ConflictError as exc:
            raise ToolError(str(exc), 409)
        except dataset.DatasetError as exc:
            raise ToolError(str(exc), 409)
        except sync.SyncError as exc:
            raise ToolError(str(exc), 502)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ToolError(f"could not reach the camera Pi: {exc}", 502)
        return summary, log

    def sync_preview(self):
        """What a sync would do. Changes nothing."""
        if not self.sync_lock.acquire(blocking=False):
            raise ToolError("a sync is already running", 409)
        try:
            summary, _ = self._do_sync(dry_run=True)
            return {"waiting": summary["waiting"], "would": summary["would"], "errors": summary["errors"]}
        finally:
            self.sync_lock.release()

    def run_sync(self):
        """Copy, verify, delete from the Pi, then ingest, back up and report gaps."""
        if not self.sync_lock.acquire(blocking=False):
            raise ToolError("a sync is already running", 409)
        try:
            summary, log = self._do_sync(dry_run=False)
            dataset.init(self.root).close()
            ingest = dataset.ingest(self.root)
            backup = dataset.backup(self.root)
            return {"summary": {k: summary[k] for k in ("waiting", "copied", "verified", "deleted", "skipped")},
                    "errors": summary["errors"], "log": log[-200:], "ingest": ingest,
                    "backup": str(backup), "gaps": sync.gap_report(self.root)}
        finally:
            self.sync_lock.release()

    def guide(self):
        try:
            return {"text": GUIDE.read_text(encoding="utf-8")}
        except OSError:
            return {"text": "(docs/labeling-guide.md not found)"}


# ------------------------------------------------------------ Pi context

def run_pi_query(sql, host=PI_HOST, db=PI_DB):
    """One read-only query on the hydroponics Pi. Returns a list of row dicts."""
    out = subprocess.run(["ssh", "-o", "BatchMode=yes", host, "sqlite3", "-readonly", "-json",
                          db, f"\"{sql}\""], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise ToolError(f"could not read the Pi: {out.stderr.strip()[:200]}", 502)
    return json.loads(out.stdout) if out.stdout.strip() else []


def day_window(day):
    """Epoch seconds from noon (local) on the light day to noon the next day."""
    start = datetime.fromisoformat(day).replace(hour=12).astimezone()
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def fetch_context(day, runner):
    """Sensors (30-minute averages), doses and events for one light day.

    The grow tables may not exist yet; then only sensors and doses are returned.
    """
    t0, t1 = day_window(day)
    t0, t1 = int(t0), int(t1)
    tables = {r["name"] for r in runner("SELECT name FROM sqlite_master WHERE type='table'")}
    data = {"day": day, "sensors": [], "doses": [], "events": None}
    if "sensor_readings" in tables:
        data["sensors"] = runner(
            "SELECT CAST(ts/1800 AS INTEGER)*1800 AS ts, ROUND(AVG(NULLIF(ph,-1)),2) AS ph, "
            "ROUND(AVG(NULLIF(ec,-1)),0) AS ec, ROUND(AVG(NULLIF(water_temp_f,-1)),1) AS water_temp_f, "
            "ROUND(AVG(NULLIF(air_temp_f,-1)),1) AS air_temp_f, "
            "ROUND(AVG(NULLIF(air_humidity,-1)),1) AS air_humidity "
            f"FROM sensor_readings WHERE ts >= {t0} AND ts < {t1} GROUP BY 1 ORDER BY 1")
    if "dosing_events" in tables:
        data["doses"] = runner(
            "SELECT ts, pump_id, volume_ml, grow_stage, ph_before FROM dosing_events "
            f"WHERE ts >= {t0} AND ts < {t1} ORDER BY ts")
    if "events" in tables:
        data["events"] = runner(
            "SELECT ts, type, tent_id, data, note FROM events "
            f"WHERE ts >= {t0 - 86400} AND ts < {t1} ORDER BY ts")
    return data


# ------------------------------------------------------------------ HTTP

def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "label-tool"

        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, status, body, ctype="application/json"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode("utf-8")
            elif isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _guard(self):
            """Only requests addressed to the loopback name are served (no DNS rebinding)."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                self._send(403, {"error": "forbidden"})
                return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                parts = [p for p in url.path.split("/") if p]
                if not parts:
                    return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                if parts[0] == "img" and len(parts) == 3 and PHOTO_ID.match(parts[1]):
                    path = app.image_path(parts[1], parts[2])
                    data = path.read_bytes()
                    return self._send(200, data, "image/jpeg")
                if parts[0] != "api":
                    return self._send(404, {"error": "not found"})
                route = parts[1:] if len(parts) > 1 else []
                if route == ["photos"]:
                    return self._send(200, app.photos(q.get("filter", "needs"), q.get("day")))
                if route == ["days"]:
                    return self._send(200, app.days())
                if len(route) == 2 and route[0] == "photo" and PHOTO_ID.match(route[1]):
                    return self._send(200, app.photo(route[1]))
                if route == ["bulk_preview"]:
                    return self._send(200, app.bulk_preview(q.get("day")))
                if route == ["context"]:
                    return self._send(200, app.context(q.get("day")))
                if route == ["guide"]:
                    return self._send(200, app.guide())
                if route == ["sync_preview"]:
                    return self._send(200, app.sync_preview())
                return self._send(404, {"error": "not found"})
            except ToolError as exc:
                return self._send(exc.status, {"error": str(exc)})

        def do_POST(self):
            if not self._guard():
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                route = self.path.split("?")[0]
                if route == "/api/label":
                    return self._send(200, app.label(body.get("photo_id"), body.get("kind"),
                                                     body.get("value")))
                if route == "/api/usable":
                    return self._send(200, app.set_usable(body.get("photo_id"), body.get("value")))
                if route == "/api/undo":
                    return self._send(200, app.undo())
                if route == "/api/sync":
                    return self._send(200, app.run_sync())
                if route == "/api/bulk":
                    return self._send(200, app.bulk(body.get("day"), body.get("value"),
                                                    body.get("expected_count")))
                return self._send(404, {"error": "not found"})
            except ValueError:
                return self._send(400, {"error": "bad request"})
            except ToolError as exc:
                return self._send(exc.status, {"error": str(exc)})

    return Handler


def make_server(app, port=8765):
    return ThreadingHTTPServer((HOST, port), make_handler(app))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=dataset.DEFAULT_ROOT)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    try:
        sync.refuse_internal_disk(dataset.check_root(args.root))
        app = LabelApp(args.root)
        dataset.init(app.root).close()
    except (dataset.DatasetError, sync.SyncError) as exc:
        print("error:", exc, file=sys.stderr)
        return 1
    server = make_server(app, args.port)
    url = f"http://{HOST}:{server.server_address[1]}/"
    print("labeling tool at", url, "(Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
