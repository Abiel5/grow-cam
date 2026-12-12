# grow-cam

A plant-health camera for a hydroponic grow. A Raspberry Pi 4 with an Arducam IMX519 16 MP
camera photographs the canopy several times per light period. The photos are synced to a PC,
labeled there, and used to train a small plant-health classifier that later runs on the Pi.

This repo holds the camera Pi's capture and status code and the PC-side tools. The grow records
tables that give the photos context live in the `grow-ui` repo, and the sensor history lives in
the shared hydroponics database.

## Pieces

| Folder | Runs on | What it does |
|---|---|---|
| `pi/` | camera Pi | `capture.py` takes one photo and writes its JSON record. `status.py` publishes a heartbeat over MQTT. Systemd user units and tests. |
| `pc/` | PC | `sync.py` moves photos from the Pi and verifies them. `dataset.py` keeps the dataset database. `label_tool.py` is a local labeling page. `tools/sharpness.py` scores focus. |
| `docs/` | | Data model, MQTT contract, runbook, labeling guide. |

## How a photo travels

1. A systemd timer on the Pi runs `capture.py`, which writes `<photo_id>.jpg` and
   `<photo_id>.json` to `~/grow-cam-data/outbox/` and publishes a `capture_event`.
2. `pc/sync.py` (or the sync button in the labeling tool) copies each pair to the PC, checks size and SHA-256 against the Pi, and only
   then deletes the Pi's copy.
3. `pc/dataset.py ingest` loads the JSON records into `dataset.db`.
4. `pc/label_tool.py` is used to label photos by keyboard.
5. `pc/dataset.py export` produces the training list.

Nothing is scheduled by default. The units are installed disabled, and every script has a
dry-run or test mode.

## Data and storage

The Pi keeps no database, only photo and JSON pairs. All PC-side data (archive, `dataset.db`,
backups, models) lives on an external drive, never in this repo. See `docs/data-model.md` for
the tables, the photo record and the folder layout.

## Requirements

- Camera Pi: Raspberry Pi OS (Debian 13), Python 3.13, `picamera2` and `rpicam-still`,
  Pillow, numpy, `python3-paho-mqtt`.
- PC: Python 3 with Pillow. Standard library otherwise.
- Tests use `unittest`. Training uses its own separate environment.

## Tests

```
cd pc/tests && py -3 -m unittest discover -s . -t .      # PC
cd pi/tests && python3 -m unittest discover -s . -t .    # camera Pi
```

The PC side is also available as a C# library, command line and desktop app:
[grow-cam-desktop](https://github.com/Abiel5/grow-cam-desktop).

See `docs/runbook.md` for everyday use.
