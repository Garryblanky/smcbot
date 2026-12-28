#!/usr/bin/env python3
"""Probe wrapper for cron (runs every 10 min).

Delegates to watchdog.py and writes a single line to logs/probe.log so the
cron job itself is auditable (a missing line means cron is not running, which
is what the external dead-man's check on the GitHub side is for).
"""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if not (ROOT / "config.py").exists():
    ROOT = ROOT.parent
PROBE_LOG = ROOT / "logs" / "probe.log"


def main():
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, str(ROOT / "watchdog.py")],
                           capture_output=True, text=True, timeout=120)
        code, out = r.returncode, (r.stdout + r.stderr)[-200:]
    except Exception as e:
        code, out = 1, str(e)[:200]
    PROBE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(PROBE_LOG, "a") as f:
        f.write("%s exit=%s %.1fs %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), code, time.time() - t0, out.replace("\n", " ")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
