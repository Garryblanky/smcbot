#!/usr/bin/env python3
"""Daily state snapshot. Run by cron at 00:10 UTC.

Copies the critical state files to state/backups/YYYYMMDD/ and rotates:
keeps the last 14 days. Cheap insurance against a bad write or an accidental
edit; restores are a plain file copy.
"""
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if not (ROOT / "config.py").exists():
    ROOT = ROOT.parent
STATE = ROOT / "state"
BACKUPS = STATE / "backups"
KEEP = 14
FILES = ["signals.json", "scan_status.json", "alerts_pending.json", "heartbeat.json"]


def main():
    day = time.strftime("%Y%m%d", time.gmtime())
    dest = BACKUPS / day
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for name in FILES:
        src = STATE / name
        if src.exists():
            shutil.copy2(src, dest / name)
            n += 1
    # rotate
    days = sorted([d for d in BACKUPS.iterdir() if d.is_dir()], key=lambda d: d.name)
    for old in days[:-KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    print("%s snapshot: %d files -> %s" % (day, n, dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
