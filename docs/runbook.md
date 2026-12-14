# Runbook

How to run and look after the grow cam. Commands starting with `ssh growcam` run from the PC.
The camera Pi keeps its code in `~/grow-cam` and its data in `~/grow-cam-data`.

## Where things stand

Photos are taken only when someone runs the capture script. The timer and the status service are
installed but **not enabled**, so nothing runs on its own until go-live (below).

## Everyday

**Look at the camera**

```bash
ssh growcam 'python3 ~/grow-cam/pi/capture.py status'
```

Shows the last photo, the last error, files waiting to sync, free disk, the next photo and the photo
times. The Camera card on grow-ui's Devices tab shows the same once the status service is running.

**Take a test photo** (goes to a test folder, not the outbox, so it is never synced by mistake)

```bash
ssh growcam 'python3 ~/grow-cam/pi/capture.py shot --out ~/grow-cam-test'
```

`--dry-run` prints what would happen and takes no photo. Copy a test photo to the PC with `scp`, check
its checksum against `sha256sum` on the Pi, then delete it on the Pi.

**Sync, label, summary and backup** are done on the PC with
[grow-cam-desktop](https://github.com/Abiel5/grow-cam-desktop); its runbook says how to start the app and
where the `growcam` command is. The drive must be connected.

In the app, **Y** shows how many photo records are waiting on the camera Pi and changes nothing; **Sync now**
copies and verifies them, deletes the Pi's copies, ingests, backs up the dataset and shows the gap report.
The command line does the same:

```bash
growcam sync --dry-run     # see what would move
growcam sync               # copy, verify, delete from the Pi, ingest, back up, gap report
growcam stats
growcam backup             # sync already does this; keeps the newest 30
```

A photo leaves the Pi only after its SHA-256 matches on the PC. Running it again is safe. A conflict (a
different file already archived under the same name) stops the run before anything is copied or deleted:
look at both files before doing anything else. The definition of stressed is in `docs/labeling-guide.md`.

## Live view

In grow-ui, click the grow camera on the Room tab, then **Start live view**. Nothing is saved.

| Time until the next photo | What happens |
|---|---|
| More than 10 minutes | It starts |
| 2 to 10 minutes | It asks first, and says how long it will run |
| Under 2 minutes, or a photo is being taken | It will not start |

It stops 1 minute before a photo, after 10 minutes, or when the page is closed. The lights have to be
on to see anything.

The camera Pi enforces these rules (`pi/live.py`). Only that Pi and the broker host, which runs
grow-ui, may connect. To install or update the service:

```bash
ssh growcam 'cp ~/grow-cam/pi/systemd/grow-cam-live.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now grow-cam-live.service && systemctl --user restart grow-cam-live.service'
```

Turn it off with `ssh growcam 'systemctl --user disable --now grow-cam-live.service'`. Stop the live
view before taking a test photo or a focus sweep by hand: only one program can use the camera.
Its log is `~/grow-cam-data/logs/live.log`.

## When something changes

**The light timer changes** (for example at a flip). The camera keeps its own copy of the light times.

1. Edit `on` and `off` under `[light]` in `~/grow-cam-data/config.toml` on the camera Pi.
2. `ssh growcam 'python3 ~/grow-cam/pi/capture.py schedule --install'` rewrites the timer.
3. If the timer is enabled, restart it: `ssh growcam 'systemctl --user restart grow-cam-capture.timer'`.
4. Record the new times in grow-ui's Grow tab (the Flip button does this for a flip).

Two dark photos in a row raise a warning on the Camera card: the usual cause is a light schedule that no
longer matches this config.

**Focus** is the `focus` value in the camera config (0 to 4095, higher is closer). It needs raising as the
canopy grows toward the camera, and the sharp range is narrow.

1. Take a sweep of test photos at different `focus` values (edit the config, or use a temporary config
   file with `--config`), each into a test folder.
2. Copy them to the PC and score them: `growcam sharpness photo1.jpg photo2.jpg ...`
3. Put the best value in `~/grow-cam-data/config.toml`.
4. Log a `camera_change` event (refocused) in the Grow tab.

Only compare photos of the same scene taken in the same light.

**White balance** is fixed in the camera config (`awb_gains` under `[camera]`, red then blue), so a photo's
color does not shift as the canopy fills more of the frame. Exposure is left on auto. The gains were measured
under the current light (red 1.413, blue 2.699, about 2960 K). If the light fixture or its color changes,
measure new gains: run `rpicam-still` with `--metadata meta.json --metadata-format json` and read `ColourGains`
from the result. To check that color stays steady over a light period, run
`growcam color-stats` on that day's photos and look at the spread.

**The camera is moved or cleaned.** Re-check focus and log a `camera_change` event.

**Update the camera's code**

```bash
ssh growcam 'cd ~/grow-cam && git pull'
```

If the status service is running, restart it so it picks up the change.

## Go-live checklist

Do this only when the operator says so.

1. Review `~/grow-cam-data/config.toml` together: tent, light times, focus, exposure, thresholds.
2. `capture.py schedule --print`, confirm the five times, then `capture.py schedule --install`.
3. Save the broker login on the camera Pi: `python3 ~/grow-cam/pi/set_login.py`. It asks for the shared
   `mqttclient` password without showing it and writes `~/grow-cam-data/mqtt.toml` with mode 600.
   `python3 ~/grow-cam/pi/status.py --once` should print a heartbeat.
4. `systemctl --user enable --now grow-cam-capture.timer grow-cam-status.service`
5. Check `systemctl --user list-timers` and the Camera card. After the first photo, look at the pair in
   the outbox.
6. After the first full light period: sync, check the gap report, and confirm a backup exists.
7. Log a `camera_change` event (started) in the Grow tab.
8. Remove the setup-time passwordless sudo: `sudo rm /etc/sudoers.d/growcam`.

**Stop taking photos** (nothing is deleted):

```bash
ssh growcam 'systemctl --user disable --now grow-cam-capture.timer'
```

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| Last photo `failed`, error `focus_failed` | the lens device is not at the configured path, or the camera did not start | check `focus_device` in the config; run `shot --out` by hand to see the message |
| `camera_failed` or `camera_timeout` | the camera is not detected or the ribbon cable is loose | `rpicam-still --list-cameras`; reseat the cable |
| `low_disk` | less free space than `min_free_gb` | sync to the PC (this deletes verified photos from the Pi); nothing is ever deleted to make room |
| "clock is not NTP-synced" in the log | no network time yet after boot | wait and check `timedatectl`; no photo is taken until it syncs |
| Dark photos in a row | lights off, or the config's light times are wrong | check the light timer, then `[light]` in the config |
| Camera card amber for a late photo | the timer is enabled and a photo is more than 15 minutes late | check `systemctl --user list-timers` and the capture log |
| Camera card red | no heartbeat for 10 minutes: the Pi is off, offline, or the status service stopped | check power and Wi-Fi; `systemctl --user status grow-cam-status.service` |
| Camera card says throttled | under-voltage or overheating | use a better power supply; check `vcgencmd get_throttled` |
| Sync stops with a conflict | the same photo name exists in the archive with different content | stop, compare the two files, resolve by hand |
| Sync says the drive is missing | the external drive is not connected | connect it; nothing is created on the internal disk |

Logs: `~/grow-cam-data/logs/capture.log` and `~/grow-cam-data/logs/status.log` on the Pi (the user
journal keeps no history there) and `D:\grow-cam\logs\` on the PC.

## What each piece is for

See `README.md` for how a photo travels, `docs/data-model.md` for the files and tables, and
`docs/mqtt_contract.md` for the heartbeat.
