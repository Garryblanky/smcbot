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
SIGNALS_BAK = STATE / "signals.json.bak"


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


def _backup_signals():
    """Append a small snapshot line before each overwrite of signals.json."""
    try:
        cur = _read(SIGNALS_FILE, None)
        if cur is None:
            return
        line = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) + " " + \
               json.dumps({"n": len(cur),
                           "ids": [x.get("id") for x in cur],
                           "status": [x.get("status") for x in cur]}) + "\n"
        with open(SIGNALS_BAK, "a") as f:
            f.write(line)
    except Exception:
        pass


def load_signals():
    return _read(SIGNALS_FILE, [])


def _merge(disk, sigs):
    """Merge incoming sigs with what is on disk; a closed record never reverts."""
    by_id, order = {}, []
    for rec in list(sigs) + (disk if isinstance(disk, list) else []):
        rid = rec.get("id")
        if not rid:
            order.append(rec)
            continue
        old = by_id.get(rid)
        if old is None:
            by_id[rid] = rec
            order.append(rid)
        else:
            if old.get("status") == "closed":
                if rec.get("status") == "closed" and not old.get("outcome") and rec.get("outcome"):
                    by_id[rid] = rec  # fill in a missing outcome
                # otherwise keep the closed one; never reopen
            elif rec.get("status") == "closed":
                by_id[rid] = rec
    out = []
    for item in order:
        if isinstance(item, str):
            out.append(by_id[item])
        else:
            out.append(item)
    return out


def save_signals(sigs):
    """Atomic write + backup; guards against a stale scan overwriting a close."""
    with LOCK:
        disk = _read(SIGNALS_FILE, None)
        final = _merge(disk, sigs)
        _backup_signals()
        _write(SIGNALS_FILE, final)
        return final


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
