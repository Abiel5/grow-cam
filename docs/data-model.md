# Data model

How the grow cam, the grow records and the camera heartbeat store and exchange data.

- Timestamps are epoch seconds (REAL) in UTC, the same as the existing history tables. Dates
  with no time are ISO text (`YYYY-MM-DD`).
- IDs are opaque strings. Never parse a time or a tent out of an ID.
- A "day" means one light period (lights on to lights off). It is recorded as `light_day`: the
  local date on which that light period started.

## 1. Grow records (`grow_history.db`, written only by grow-ui)

New tables in the shared hydroponics database. Existing tables are not changed. Enable
`PRAGMA foreign_keys = ON` on every connection.

```sql
CREATE TABLE IF NOT EXISTS tents (
    tent_id  TEXT PRIMARY KEY,          -- 'big', 'small'
    name     TEXT NOT NULL,
    kind     TEXT,                      -- 'veg', 'flower' or 'both' (big is 'both')
    notes    TEXT
);

CREATE TABLE IF NOT EXISTS grows (
    grow_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL,
    start_ts REAL,
    end_ts   REAL,                      -- null while active
    status   TEXT NOT NULL DEFAULT 'active',   -- 'active' or 'done'
    notes    TEXT
);

CREATE TABLE IF NOT EXISTS plant_batches (
    batch_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    grow_id       INTEGER NOT NULL REFERENCES grows(grow_id),
    strain        TEXT,
    source        TEXT,                 -- 'clone' or 'seed'
    plant_count   INTEGER NOT NULL,
    harvest_ts    REAL,
    wet_g         REAL,
    dry_g         REAL,
    quality_notes TEXT,
    notes         TEXT
);

CREATE TABLE IF NOT EXISTS placements (
    placement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id     INTEGER NOT NULL REFERENCES plant_batches(batch_id),
    tent_id      TEXT    NOT NULL REFERENCES tents(tent_id),
    start_ts     REAL    NOT NULL,
    end_ts       REAL                   -- null while the batch is there
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_placements_open
    ON placements (batch_id) WHERE end_ts IS NULL;

CREATE TABLE IF NOT EXISTS events (
    event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL NOT NULL,           -- when it happened (may be backdated)
    created_ts REAL NOT NULL,           -- when it was entered
    type       TEXT NOT NULL,
    tent_id    TEXT REFERENCES tents(tent_id),
    grow_id    INTEGER REFERENCES grows(grow_id),
    batch_id   INTEGER REFERENCES plant_batches(batch_id),
    data       TEXT,                    -- JSON, fields per type (below)
    note       TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts      ON events (ts);
CREATE INDEX IF NOT EXISTS idx_events_type_ts ON events (type, ts);

CREATE TABLE IF NOT EXISTS light_schedule (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    tent_id        TEXT NOT NULL REFERENCES tents(tent_id),
    effective_from REAL NOT NULL,
    on_time        TEXT NOT NULL,       -- 'HH:MM', local time
    off_time       TEXT NOT NULL,
    note           TEXT
);

-- Optional. Nothing depends on it.
CREATE TABLE IF NOT EXISTS equipment (
    equipment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    tent_id      TEXT REFERENCES tents(tent_id),
    kind         TEXT,                  -- 'light', 'ph_probe', 'ec_probe', 'camera', ...
    model        TEXT,
    watts        REAL,
    installed_ts REAL,
    removed_ts   REAL,
    notes        TEXT
);
```

### Event types

`events.type` and the fields kept in `data`. The server validates the fields per type, and new
types need no schema change.

| Type | Entered through | `data` fields |
|---|---|---|
| `calibration` | form | `probe` (`ph` or `ec`), `points`, `slope`, `result` |
| `camera_change` | form | `camera_id`, `change` (`moved`, `refocused`, `cleaned`, `exposure`, `started`, `other`), `focus` |
| `light_height` | form | `cm` (light to canopy) |
| `outage` | form | `kind` (`power`, `wifi`, `pump`, `probe`, `other`), `start_ts`, `duration_min` |
| `transfer` | Transfer button | `from_tent`, `to_tent` |
| `flip` | Flip button | `photoperiod`, `on_time`, `off_time` |
| `reservoir_change` | form | `volume_gal`, `start_ph`, `start_ec` |
| `topoff`, `flush` | form | `volume_gal` |
| `top`, `defoliate`, `trim` | form | `amount` |
| `pest_treatment` | form | `product`, `area` |
| `observation` | form | none (the note carries it) |

### Derived values

Computed by helpers, never stored:

- Which tent a batch was in at a time: from `placements`.
- Days in tent: from the open placement.
- Stage at a time: `veg` before the grow's latest `flip` event at or before that time, `flower`
  after.
- Which grow a sensor reading or dose belongs to: the grow with a batch placed in the big tent
  at that timestamp.

## 2. Photo record (camera Pi, one JSON file per photo)

File names are `<photo_id>.jpg` and `<photo_id>.json`, where `photo_id` is
`<tent>_<YYYYMMDDTHHMMSSZ>_<4 random hex>`, for example `big_20261203T020004Z_a3f9`. The ID is a
name only.

```json
{
  "v": 1,
  "photo_id": "big_20261203T020004Z_a3f9",
  "tent_id": "big",
  "camera_id": "growcam-imx519-1",
  "ts": 1796263204.2,
  "light_day": "2026-12-02",
  "file": "big_20261203T020004Z_a3f9.jpg",
  "status": "ok",
  "error": null,
  "focus": 1000,
  "exposure_us": 12000,
  "gain": 1.0,
  "awb": "auto",
  "width": 4656,
  "height": 3496,
  "brightness": 112.4,
  "light_seen": 1,
  "config_hash": "3c1f...",
  "software_version": "<git short hash>"
}
```

`awb` is `auto` (or another white balance mode), or `fixed:<red gain>,<blue gain>` when fixed gains are
configured, so each photo says what was really used.

A failed capture writes the JSON with `"status": "failed"`, an `error` message and no photo. A
pair is complete only once its JSON exists, so the JSON is written last, under a temporary name,
then renamed. Later, a `model` object is added:
`{"version": "v1", "label": "healthy", "score": 0.92}`.

## 3. PC dataset (`D:\grow-cam\dataset.db`)

The schema is owned by [grow-cam-desktop](https://github.com/Abiel5/grow-cam-desktop); the copy below describes
it for this repo's readers.

```sql
CREATE TABLE IF NOT EXISTS photos (
    photo_id    TEXT PRIMARY KEY,
    tent_id     TEXT NOT NULL,
    camera_id   TEXT,
    ts          REAL NOT NULL,
    light_day   TEXT NOT NULL,
    file        TEXT,                   -- relative to the archive folder; null if failed
    status      TEXT NOT NULL,          -- 'ok' or 'failed'
    error       TEXT,
    focus       INTEGER,
    exposure_us INTEGER,
    gain        REAL,
    width       INTEGER,
    height      INTEGER,
    brightness  REAL,
    light_seen  INTEGER,
    usable      TEXT,                   -- null until reviewed, then 'ok' or 'bad'
    raw_json    TEXT NOT NULL,          -- the original JSON, unchanged
    ingested_ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS labels (
    label_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id   TEXT NOT NULL REFERENCES photos(photo_id),
    kind       TEXT NOT NULL,           -- 'health', 'stress_type', 'old_damage', 'note'
    value      TEXT NOT NULL,
    labeled_ts REAL NOT NULL,
    source     TEXT NOT NULL            -- 'single' or 'bulk_day'
);

CREATE VIEW IF NOT EXISTS current_labels AS
    SELECT l.* FROM labels l
    WHERE l.label_id = (SELECT MAX(label_id) FROM labels
                        WHERE photo_id = l.photo_id AND kind = l.kind);

CREATE TABLE IF NOT EXISTS boxes (
    box_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id   TEXT NOT NULL REFERENCES photos(photo_id),
    kind       TEXT NOT NULL,           -- 'stressed' or 'old_damage'
    x          INTEGER NOT NULL,        -- pixels of the full photo, from the top left
    y          INTEGER NOT NULL,
    width      INTEGER NOT NULL,
    height     INTEGER NOT NULL,
    created_ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS plant_areas (
    area_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    tent_id    TEXT NOT NULL,
    name       TEXT NOT NULL,           -- 'Plant 1', 'Plant 2', ...
    x          INTEGER NOT NULL,        -- pixels of the full photo, from the top left
    y          INTEGER NOT NULL,
    width      INTEGER NOT NULL,
    height     INTEGER NOT NULL,
    from_ts    REAL NOT NULL,           -- the set applies to photos taken from this time on
    created_ts REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS measurements (
    photo_id    TEXT NOT NULL REFERENCES photos(photo_id),
    area_id     INTEGER NOT NULL REFERENCES plant_areas(area_id),
    canopy      REAL NOT NULL,          -- share of the area's pixels that are leaf, 0 to 1
    yellow      REAL NOT NULL,          -- share of the leaf pixels that are yellow, 0 to 1
    method      INTEGER NOT NULL,       -- version of the color rules
    measured_ts REAL NOT NULL,
    PRIMARY KEY (photo_id, area_id)
);
```

Relabeling adds a row, and the latest row per photo and kind is the current one. The schema
version is tracked with `PRAGMA user_version`.

Labels:

- Health values: `healthy`, `stressed`, `unsure`. `unsure` is left out of training.
- Optional stress types: `nutrient`, `light`, `heat`, `pest`, `other`.
- Optional `old_damage` mark, separate from health.
- Optional boxes showing where stress or old damage is (schema version 2).
- Plant areas and what was measured in them on each photo: the share of the area that is leaf and
  the share of the leaf that is yellow (schema version 3). These are made from the photos and can
  be made again; the desktop app's `docs/data-model.md` has the color rules and the trend flags.
- The labeling queue is photos with `status = 'ok'`, `usable` not `bad`, and no current
  `health` label.

## 4. Folder layout

```
Camera Pi
  ~/grow-cam/                 git checkout of this repo
  ~/grow-cam-data/
    config.toml               camera config (not in git)
    mqtt.toml                 broker login for the status service (chmod 600, not in git)
    outbox/                   photo + JSON pairs waiting for sync
    logs/

PC
  C:\code\grow-cam\           this repo
  D:\grow-cam\                everything else, with no copy on the internal disk
    dataset.db
    archive\<tent>\<light_day>\<photo_id>.jpg and .json
    backups\                  dated copies of dataset.db, last 30 kept
    cache\                    thumbnails and cached sensor and event data for the labeling tool
    models\                   trained models, each with a short note
    logs\
```

The camera Pi has no database. A photo is deleted from the Pi only after the PC copy is
verified by size and SHA-256.

## 5. MQTT

A new topic, `growcam/status`, published by the camera Pi only. Every message carries
`"v": 1`, and `type` selects the handler.

- `controller_status`, every 60 s. Retained `state: "online"` on connect, last-will
  `state: "offline"` (retained), `state: "alive"` on each beat. Fields: `controller_id`
  (`growcam`), `ip`, `uptime_sec`, `chip_temp`, `wifi_rssi`, `disk_free_mb`, `outbox_count`,
  `last_capture_ts`, `last_capture_status`, `next_capture_ts`, `clock_synced`, `throttled`,
  `timer_enabled`, `dark_streak`.
- `capture_event`, after each capture, not retained. Fields: `controller_id`, `photo_id`, `ts`,
  `status`, `light_seen`, `error`, and later `model`.
