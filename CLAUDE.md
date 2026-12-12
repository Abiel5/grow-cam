# CLAUDE.md

## Purpose

grow-cam photographs a tent canopy on a schedule, brings the photos to a PC for labeling, and
trains a small plant-health model that later runs on the camera Pi. Model results are shown to
the operator and never trigger anything automatically.

## Where it sits

- **Camera Pi (this repo's `pi/`):** takes photos and reports its health over MQTT on
  `growcam/status`. Has no database.
- **PC (this repo's `pc/`):** syncs, stores, labels and trains. Everything lives on an external
  drive.
- **Hydroponics Pi:** runs the broker, grow-ui and the shared `grow_history.db`. grow-ui shows
  the camera card and owns the grow records tables. This repo only reads that database.

The camera never publishes to any topic outside `growcam/`.

## Files

The PC side is also implemented in C#, in the separate `grow-cam-desktop` repo (`C:\code\grow-cam-desktop`),
which reads and writes the same `dataset.db`. A change to the schema, the sync rules or the labeling rules has
to be made in both until the Python `pc/` tools are retired.

- `pi/capture.py` — one run per photo; `schedule` prints or installs the photo times; `status`
  prints the last photo, errors, outbox, disk and next photo
- `pi/camlib.py` — config, schedule math, photo IDs, light day, records and state (no camera or
  broker, so it is testable anywhere)
- `pi/mqttutil.py` — broker login and the one-shot publisher; paho is imported only when used
- `pi/set_login.py` — saves the broker login to `mqtt.toml` (mode 600), asking for the password
  without echo
- `pi/status.py` — long-running heartbeat publisher
- `pi/config.example.toml` — template for `~/grow-cam-data/config.toml`
- `pi/systemd/` — user-level units, installed disabled
- `pc/sync.py` — Pi to PC copy with verification, then ingest and backup
- `pc/dataset.py` — `init`, `ingest`, `rebuild`, `backup`, `stats`, `export`
- `pc/label_tool.py`, `pc/label_tool.html` — local labeling page, served on 127.0.0.1 only, with a sync
  button that previews and then runs `sync.py`'s verified sync, ingest and backup
- `pc/tools/sharpness.py` — focus scoring
- `pc/tools/make_golden.py` — writes synthetic inputs and these tools' answers, as reference data
- `docs/data-model.md` — tables, photo record, folders
- `docs/mqtt_contract.md` — the `growcam/status` messages
- `docs/runbook.md` — everyday commands, what to do when settings change, go-live, troubleshooting
- `docs/labeling-guide.md` — what the health labels mean (a draft with open questions)
- `docs/camera-pi-runtimes.md` — which model runtimes install on the Pi

## Tests

```
cd pc/tests && py -3 -m unittest discover -s . -t .      # PC
cd pi/tests && python3 -m unittest discover -s . -t .    # camera Pi
```

## Rules

- **Nothing runs unattended by default.** Timers and services are installed disabled. Every
  script has a dry-run or test mode.
- **A photo is deleted from the Pi only after the PC copy is verified** by size and SHA-256.
- **A pair is complete only when its JSON exists.** Write the photo under a temporary name and
  rename it; write the JSON last the same way.
- **No catch-up photos.** A missed slot is a gap.
- **Never delete photos to free disk space.** Below the minimum free space, write a failed
  record and stop.
- Timestamps are epoch seconds (REAL) in UTC. Dates with no time are ISO text. IDs are opaque.
- Standard library plus Pillow for tools. `unittest` for tests.
- Secrets (`mqtt.toml`, real `config.toml`) are never committed. Broker passwords never appear
  in code, docs, logs or commit messages.
- Photos, databases and caches are never committed. `docs/implementation-plan.md` is a local
  working document and stays gitignored.

## Camera notes

- The IMX519 is set up with `camera_auto_detect=0` and `dtoverlay=imx519` in
  `/boot/firmware/config.txt`.
- **libcamera autofocus does not work with this module** (no AF algorithm in the tuning file).
  Set the lens through the VCM sub-device while `rpicam-still` is running, because the lens
  position resets each time the camera opens:

  ```bash
  rpicam-still -n -t 4000 --width 4656 --height 3496 -o out.jpg &
  sleep 1.5
  v4l2-ctl -d /dev/v4l-subdev1 --set-ctrl focus_absolute=<0-4095>   # higher is closer
  wait
  ```

- The focus value is a setting in the camera config, not a constant in code. It needs to be
  raised as the canopy grows toward the camera. The sharpness peak is narrow, so re-sweep when
  photos look soft, and record a `camera_change` event when it is changed.
- **Sharpness score:** grayscale, 3x3 Laplacian kernel `[0,1,0, 1,-4,1, 0,1,0]` with Pillow
  (`ImageFilter.Kernel`, offset 128), variance over a crop. Higher is sharper. Only compare
  photos of the same scene.
- The camera config holds its own copy of the light on and off times. Update it when the light
  timer changes.
- Model runtimes available on the Pi are listed in `docs/camera-pi-runtimes.md`.
