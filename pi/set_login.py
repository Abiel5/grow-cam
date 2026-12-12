#!/usr/bin/env python3
"""Save the camera's broker login to ~/grow-cam-data/mqtt.toml.

    python3 set_login.py [--data-dir ~/grow-cam-data] [--username mqttclient]

Asks for the password twice without showing it, and writes the file readable by this user
only. The password is never printed, logged or taken from the command line.
"""

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mqttutil  # noqa: E402


def toml_string(value):
    """A TOML basic string. JSON string escaping is valid TOML for these characters."""
    return json.dumps(value, ensure_ascii=False)


def write_login(path, username, password):
    """Write the login with mode 600 from the first byte, replacing any older file."""
    if not username or not password:
        raise ValueError("username and password are both required")
    if any(ord(c) < 32 for c in username + password):
        raise ValueError("username and password cannot contain control characters")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    body = f"username = {toml_string(username)}\npassword = {toml_string(password)}\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default="~/grow-cam-data")
    ap.add_argument("--username", default="mqttclient")
    args = ap.parse_args(argv)

    path = Path(args.data_dir).expanduser() / "mqtt.toml"
    if path.exists():
        answer = input(f"{path} exists. Replace it? [y/N] ").strip().lower()
        if answer != "y":
            print("left unchanged")
            return 1
    password = getpass.getpass(f"Broker password for {args.username}: ")
    if password != getpass.getpass("Type it again: "):
        print("the two entries differ; nothing written", file=sys.stderr)
        return 1
    try:
        write_login(path, args.username, password)
    except ValueError as exc:
        print("error:", exc, file=sys.stderr)
        return 1
    saved = mqttutil.load_login(path)
    print(f"saved {path} (mode 600)" if saved else "written, but it could not be read back")
    return 0 if saved else 1


if __name__ == "__main__":
    sys.exit(main())
