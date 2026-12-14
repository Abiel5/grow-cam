# grow-cam

A plant-health camera for a hydroponic grow. A Raspberry Pi 4 with an Arducam IMX519 16 MP
camera photographs the canopy several times per light period. The photos are synced to a PC,
labeled there, and used to train a small plant-health classifier that later runs on the Pi.

This repo holds the camera Pi's capture and status code. The PC side (sync, dataset, labeling app) is
[grow-cam-desktop](https://github.com/Abiel5/grow-cam-desktop). The grow records
tables that give the photos context live in the `grow-ui` repo, and the sensor history lives in
the shared hydroponics database.

## Pieces

| Folder | Runs on | What it does |
|---|---|---|
| `pi/` | camera Pi | `capture.py` takes one photo and writes its JSON record. `status.py` publishes a heartbeat over MQTT. `live.py` serves a live view that stays out of the photos' way. Systemd user units and tests. |
| `pc/` | PC | Retired Python versions of the PC tools, kept for reference. See `pc/README.md`. |
| `docs/` | | Data model, MQTT contract, runbook, labeling guide. |

## How a photo travels

1. A systemd timer on the Pi runs `capture.py`, which writes `<photo_id>.jpg` and
   `<photo_id>.json` to `~/grow-cam-data/outbox/` and publishes a `capture_event`.
2. `growcam sync` (or the sync button in the app) copies each pair to the PC, checks its SHA-256 against
   the Pi, and only then deletes the Pi's copy.
3. The records are loaded into `dataset.db`.
4. The photos are labeled by keyboard in the desktop app.
5. `growcam export` produces the training list.

Nothing is scheduled by default. The units are installed disabled, and every script has a
dry-run or test mode.

## Data and storage

The Pi keeps no database, only photo and JSON pairs. All PC-side data (archive, `dataset.db`,
backups, models) lives on an external drive, never in this repo. See `docs/data-model.md` for
the tables, the photo record and the folder layout.

## Requirements

- Camera Pi: Raspberry Pi OS (Debian 13), Python 3.13, `picamera2` and `rpicam-still`,
  Pillow, numpy, `python3-paho-mqtt`.
- PC: see [grow-cam-desktop](https://github.com/Abiel5/grow-cam-desktop).
- Tests use `unittest`. Training uses its own separate environment.

## Tests

```
cd pi/tests && python3 -m unittest discover -s . -t .    # camera Pi
```

See `docs/runbook.md` for everyday use.
