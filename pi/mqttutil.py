"""Small MQTT helpers for the camera Pi. paho-mqtt is imported only when needed, so the rest
of the code (and its tests) runs where paho is not installed."""

import json
import logging
import time
import tomllib
from pathlib import Path

log = logging.getLogger("grow-cam")

CONTROLLER_ID = "growcam"


def load_login(path):
    """Read `mqtt.toml`: username, password and optionally host and port.

    Returns None if the file is missing or incomplete. The password is never logged.
    """
    try:
        data = tomllib.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not data.get("username") or not data.get("password"):
        return None
    return data


def broker_address(cfg, login):
    host = login.get("host") or cfg["mqtt"]["host"]
    port = int(login.get("port") or cfg["mqtt"]["port"])
    return host, port


def new_client(client_id):
    import paho.mqtt.client as mqtt
    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)


def publish_once(cfg, login, payload, topic=None, retain=False, timeout=6.0):
    """Connect, publish one JSON message, disconnect. Returns True if the broker took it.

    Never raises: callers treat a failed publish as a log line, not an error.
    """
    try:
        host, port = broker_address(cfg, login)
        if not host:
            log.warning("mqtt: no broker host configured, skipping publish")
            return False
        client = new_client(f"{CONTROLLER_ID}-event-{int(time.time())}")
        client.username_pw_set(login["username"], login["password"])
        client.connect(host, port, keepalive=20)
        client.loop_start()
        try:
            info = client.publish(topic or cfg["mqtt"]["topic"], json.dumps(payload),
                                  qos=1, retain=retain)
            info.wait_for_publish(timeout=timeout)
            return info.is_published()
        finally:
            client.loop_stop()
            client.disconnect()
    except Exception as exc:  # noqa: BLE001 - a publish failure must never fail a capture
        log.warning("mqtt: publish failed (%s: %s)", type(exc).__name__, exc)
        return False


def capture_event(record, model=None):
    """The `capture_event` message for a finished capture."""
    msg = {
        "v": 1,
        "type": "capture_event",
        "controller_id": CONTROLLER_ID,
        "photo_id": record["photo_id"],
        "ts": record["ts"],
        "status": record["status"],
        "light_seen": record["light_seen"],
        "error": record["error"],
    }
    if model is not None:
        msg["model"] = model
    return msg
