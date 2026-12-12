# MQTT contract: growcam

The camera Pi publishes one topic. It follows the shared message conventions used by the ESP32
controllers: every message is a JSON object with `"v": 1`, and `type` selects the handler.

| Topic | Publisher | Subscriber | Purpose |
|---|---|---|---|
| `growcam/status` | camera Pi | grow-ui | heartbeat and capture events |

The camera has no command topic. It subscribes to nothing and accepts no requests. It connects with
the shared broker login `mqttclient`, like every other client. A separate `growcam` login limited to
writing under `growcam/` is prepared in the grow-ui repo (`deploy/mosquitto/`) but is not in use.

## `controller_status`

Sent by `status.py`.

| `state` | When | Retained |
|---|---|---|
| `online` | when the service connects to the broker | yes |
| `alive` | every 60 seconds | no |
| `offline` | the broker publishes it as the last will when the connection drops | yes |

The `offline` message carries only `v`, `type`, `controller_id` and `state`.

Fields of `online` and `alive`:

| Field | Type | Meaning |
|---|---|---|
| `controller_id` | string | always `growcam` |
| `state` | string | `online` or `alive` |
| `ts` | number | UTC epoch seconds when the message was made |
| `ip` | string | the Pi's first IP address |
| `uptime_sec` | number | seconds since boot |
| `chip_temp` | number | CPU temperature in degrees Fahrenheit, like the ESP32 controllers |
| `wifi_rssi` | number | Wi-Fi signal in dBm |
| `disk_free_mb` | number | free space where photos are kept |
| `outbox_count` | number | photo records waiting to be synced |
| `last_capture_ts` | number or null | UTC epoch seconds of the last capture attempt |
| `last_capture_status` | string or null | `ok` or `failed` |
| `next_capture_ts` | number or null | UTC epoch seconds of the next scheduled photo |
| `clock_synced` | boolean or null | the system clock is NTP-synced; no photo is taken when it is not |
| `throttled` | boolean or null | the Pi is under-voltage, frequency-capped or throttled right now |
| `timer_enabled` | boolean | the systemd timer that takes the scheduled photos is enabled |
| `dark_streak` | number | consecutive photos that looked dark |

A reading that could not be taken is `null`. `next_capture_ts` follows the schedule in the camera's
config even while `timer_enabled` is false, so a client must not treat a passed `next_capture_ts` as a
missed photo unless `timer_enabled` is true.

```json
{ "v": 1, "type": "controller_status", "controller_id": "growcam", "state": "alive",
  "ts": 1797040168.9, "ip": "10.0.0.198", "uptime_sec": 4755, "chip_temp": 126.6, "wifi_rssi": -36,
  "disk_free_mb": 19515, "outbox_count": 0, "last_capture_ts": null, "last_capture_status": null,
  "next_capture_ts": 1797044400.0, "clock_synced": true, "throttled": false,
  "timer_enabled": false, "dark_streak": 0 }
```

## `capture_event`

Sent by `capture.py` after each capture attempt, when the broker is reachable. Not retained. A failed
publish never fails the capture.

| Field | Type | Meaning |
|---|---|---|
| `controller_id` | string | `growcam` |
| `photo_id` | string | the photo's name, for example `big_20261203T020004Z_a3f9` |
| `ts` | number | UTC epoch seconds of the capture |
| `status` | string | `ok` or `failed` |
| `light_seen` | number or null | `1` if the photo was bright enough to count as lit, `0` if it looked dark, null when no photo was taken |
| `error` | string or null | the reason for a failure |
| `model` | object | added later: `{"version": "v1", "label": "healthy", "score": 0.92}` |

```json
{ "v": 1, "type": "capture_event", "controller_id": "growcam",
  "photo_id": "big_20261203T020004Z_a3f9", "ts": 1796263204.2, "status": "ok",
  "light_seen": 1, "error": null }
```

## Client rules

- Branch on `type`: the topic carries both message kinds.
- A retained message is the broker's memory of the last connection, not proof that the camera is alive.
  Judge liveness from live heartbeats only.
- Treat the camera as down when it reports `offline`, or when no heartbeat has arrived for 10 minutes.
