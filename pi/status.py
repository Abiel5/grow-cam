#!/usr/bin/env python3
"""Grow cam heartbeat: publish `controller_status` on growcam/status every 60 seconds.

Sends a retained `online` when it connects, a retained `offline` as its last will, and an
`alive` every beat. Reads the broker login from ~/grow-cam-data/mqtt.toml. Run as a systemd
user service; it is installed disabled.
"""

import argparse
import json
import logging
import logging.handlers
import re
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import camlib  # noqa: E402
import mqttutil  # noqa: E402

log = logging.getLogger("grow-cam")

BEAT_SECONDS = 60
EX_CONFIG = 78  # the unit does not restart on this, so a missing login does not loop


def setup_logging(cfg):
    """Log to stderr and, when the folder exists, to ~/grow-cam-data/logs/status.log.

    The user journal keeps no history on this Pi, so the file is the only record of why the
    service stopped or could not connect.
    """
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    logs = camlib.data_dir(cfg) / "logs"
    if logs.is_dir():
        handler = logging.handlers.RotatingFileHandler(logs / "status.log", maxBytes=500_000, backupCount=3)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        return handler
    return None


# ------------------------------------------------------------ system facts

def read_uptime_sec():
    try:
        return int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def read_chip_temp_f():
    """CPU temperature in Fahrenheit, like the ESP32 controllers' `chip_temp`."""
    try:
        milli = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text())
    except (OSError, ValueError):
        return None
    return round(milli / 1000 * 9 / 5 + 32, 1)


def read_wifi_rssi(interface="wlan0"):
    try:
        for line in Path("/proc/net/wireless").read_text().splitlines():
            if line.strip().startswith(interface + ":"):
                return int(float(line.split()[3]))
    except (OSError, ValueError, IndexError):
        pass
    return None


def read_ip():
    out = camlib.run_text(["hostname", "-I"])
    return out.split()[0] if out else None


def read_throttled():
    """True if the Pi is under-voltage, frequency-capped or throttled right now."""
    out = camlib.run_text(["vcgencmd", "get_throttled"])
    match = re.search(r"0x([0-9a-fA-F]+)", out or "")
    return bool(int(match.group(1), 16) & 0xF) if match else None


def timer_enabled():
    return camlib.run_text(["systemctl", "--user", "is-enabled", "grow-cam-capture.timer"]) \
        == "enabled"


# ----------------------------------------------------------------- message

def build_status(cfg, tz, state_word, facts=None, now_ts=None):
    """The `controller_status` message. `facts` overrides the live system readings (tests)."""
    now_ts = camlib.time_now() if now_ts is None else now_ts
    state = camlib.load_state(cfg)
    box = camlib.outbox_dir(cfg)
    disk_path = box if box.is_dir() else camlib.data_dir(cfg)
    try:
        disk_mb = int(camlib.free_disk_gb(disk_path) * 1024)
    except OSError:
        disk_mb = None
    live = {
        "ip": read_ip(),
        "uptime_sec": read_uptime_sec(),
        "chip_temp": read_chip_temp_f(),
        "wifi_rssi": read_wifi_rssi(),
        "clock_synced": camlib.clock_synced(),
        "throttled": read_throttled(),
        "timer_enabled": timer_enabled(),
    } if facts is None else facts
    msg = {
        "v": 1,
        "type": "controller_status",
        "controller_id": mqttutil.CONTROLLER_ID,
        "state": state_word,
        "ts": round(now_ts, 1),
        "disk_free_mb": disk_mb,
        "outbox_count": camlib.outbox_count(cfg),
        "last_capture_ts": state.get("last_capture_ts"),
        "last_capture_status": state.get("last_capture_status"),
        "next_capture_ts": camlib.next_photo_ts(cfg, now_ts, tz),
        "dark_streak": state.get("dark_streak", 0),
    }
    msg.update(live)
    return msg


# --------------------------------------------------------------------- run

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default="~/grow-cam-data/config.toml")
    ap.add_argument("--once", action="store_true", help="print one message and exit")
    args = ap.parse_args(argv)

    cfg, _ = camlib.load_config(args.config)
    setup_logging(cfg)
    tz = camlib.get_tz(cfg)

    if args.once:
        print(json.dumps(build_status(cfg, tz, "alive"), indent=2))
        return 0

    login = mqttutil.load_login(camlib.data_dir(cfg) / "mqtt.toml")
    if not login:
        log.error("no broker login: create %s with username and password",
                  camlib.data_dir(cfg) / "mqtt.toml")
        return EX_CONFIG
    host, port = mqttutil.broker_address(cfg, login)
    if not host or host == "BROKER_HOST":
        log.error("no broker host: set [mqtt] host in the config")
        return EX_CONFIG
    topic = cfg["mqtt"]["topic"]

    client = mqttutil.new_client(mqttutil.CONTROLLER_ID)
    client.username_pw_set(login["username"], login["password"])
    client.will_set(topic, json.dumps({"v": 1, "type": "controller_status",
                                       "controller_id": mqttutil.CONTROLLER_ID,
                                       "state": "offline"}), qos=1, retain=True)
    client.reconnect_delay_set(min_delay=2, max_delay=60)

    def on_connect(cl, userdata, flags, reason, properties=None):
        if reason.is_failure:
            log.error("broker refused the connection: %s", reason)
            return
        log.info("connected to the broker")
        cl.publish(topic, json.dumps(build_status(cfg, tz, "online")), qos=1, retain=True)

    def on_disconnect(cl, userdata, flags, reason, properties=None):
        log.warning("disconnected from the broker (%s), retrying", reason)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.connect_async(host, port, keepalive=30)
    client.loop_start()
    try:
        while True:
            time.sleep(BEAT_SECONDS)
            if client.is_connected():
                client.publish(topic, json.dumps(build_status(cfg, tz, "alive")), qos=0)
    except KeyboardInterrupt:
        pass
    finally:
        client.publish(topic, json.dumps({"v": 1, "type": "controller_status",
                                          "controller_id": mqttutil.CONTROLLER_ID,
                                          "state": "offline"}), qos=1, retain=True).wait_for_publish(3)
        client.loop_stop()
        client.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
