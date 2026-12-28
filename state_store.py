"""Persistent state: signals, outcomes, open trades, scan log."""
import json, os, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state"
LOCK = threading.Lock()
SIGNALS_FILE = STATE / "signals.json"
OPEN_FILE = STATE / "open_trades.json"
SCAN_FILE = STATE / "scan_status.json"
LOG_FILE = ROOT / "logs" / "bot.log"


def _read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    tmp = str(path) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, default=str)
    os.replace(tmp, path)


def load_signals():
    return _read(SIGNALS_FILE, [])


def save_signals(sigs):
    _write(SIGNALS_FILE, sigs)


def load_open():
    return _read(OPEN_FILE, {})


def save_open(d):
    _write(OPEN_FILE, d)


def set_scan_status(d):
    _write(SCAN_FILE, d)


def get_scan_status():
    return _read(SCAN_FILE, {"last_scan": None, "symbols": {}, "errors": {}})


def append_log(line):
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOCK:
        with open(LOG_FILE, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), line))


def tail_log(n=80):
    try:
        with open(LOG_FILE) as f:
            return "".join(f.readlines()[-n:])
    except Exception:
        return ""
