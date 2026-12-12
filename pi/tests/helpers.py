import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import datetime, timedelta, timezone  # noqa: E402

import camlib  # noqa: E402

MST = timezone(timedelta(hours=-7))  # fixed offset, so tests need no time zone database


def make_cfg(data_dir, **sections):
    """A default config pointed at a temporary folder. Section overrides are merged in."""
    cfg = camlib._merge(camlib.DEFAULTS, {"storage": {"data_dir": str(data_dir), "min_free_gb": 0.0}})
    for name, values in sections.items():
        cfg[name] = {**cfg[name], **values} if isinstance(cfg[name], dict) else values
    camlib.validate_config(cfg)
    return cfg


def local_ts(year, month, day, hour, minute=0, tz=MST):
    return datetime(year, month, day, hour, minute, tzinfo=tz).timestamp()
