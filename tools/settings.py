#!/usr/bin/env python3
"""See or change Zwiesprache's settings from Terminal, with the app closed.

  python3 tools/settings.py                  every setting and its value
  python3 tools/settings.py fontSize 22      change one

What each one means and the values it takes: DEFAULT_SETTINGS, CHOICES and RANGES in backend/db.py.
Phone access is changed only in the app, which shows the code to scan, and API keys are typed only there."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.db import CHOICES, DB, RANGES, valid_setting  # noqa: E402
from backend.paths import DB_PATH  # noqa: E402


def main(args):
    if not DB_PATH.exists():
        sys.exit("There is no library yet. Open Zwiesprache once first.")
    if len(args) == 2 and not os.environ.get("ZW_DATA") and subprocess.run(["pgrep", "-x", "Zwiesprache"], capture_output=True).returncode == 0:
        sys.exit("Quit Zwiesprache first.")
    db = DB()
    now = {k: v for k, v in db.settings().items() if not k.startswith("phone")}
    if not args:
        for k, v in now.items():
            allowed = " | ".join(CHOICES[k]) if k in CHOICES else "{} to {}".format(*RANGES[k]) if k in RANGES else ""
            print(f"{k:<20} {json.dumps(v, ensure_ascii=False):<28} {allowed}".rstrip())
        return
    if len(args) != 2 or args[0] not in now:
        sys.exit(__doc__)
    key, value = args
    if not isinstance(now[key], str):
        try:
            value = json.loads(value.lower())
        except ValueError:
            pass
    if not valid_setting(key, value):
        sys.exit(f"{key} does not take {args[1]}.")
    db.update_settings({key: value})
    print(f"{key} is now {json.dumps(value, ensure_ascii=False)}")


if __name__ == "__main__":
    main(sys.argv[1:])
