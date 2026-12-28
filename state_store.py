"""Persistent state: signals, outcomes, alert queue, scan log, heartbeat."""
import json, os, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state"
LOCK = threading.Lock()
SIGNALS_FILE = STATE / "signals.json"
OPEN_FILE = STATE / "open_trades.json"
SCAN_FILE = STATE / "scan_status.json"
HEARTBEAT_FILE = STATE / "heartbeat.json"
ALERTS_FILE = STATE / "alerts_pending.json"
DEAD_FILE = STATE / "alerts_dead.json"
API_TOKEN_FILE = STATE / "api_token"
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
    """Merge incoming sigs with what is on disk; a closed record never reverts.

    Precedence per id:
      - closed beats open (either side);
      - two closed records: the on-disk one wins, unless it has no outcome
        (then the incoming one fills in the outcome/close data);
      - two open records: the incoming one wins (it is newer);
      - a record only on one side is kept.
    """
    disk_list = disk if isinstance(disk, list) else []
    disk_by_id = {x.get("id"): x for x in disk_list if x.get("id")}
    seen, out = set(), []
    for rec in sigs:                      # incoming first, keeps order
        rid = rec.get("id")
        if not rid:
            out.append(rec)
            continue
        if rid in seen:
            continue
        seen.add(rid)
        d = disk_by_id.get(rid)
        if d is not None:
            d_closed, r_closed = d.get("status") == "closed", rec.get("status") == "closed"
            if d_closed:
                if r_closed and not d.get("outcome") and rec.get("outcome"):
                    rec = dict(d, **{k: v for k, v in rec.items() if v is not None})
                    rec["status"] = "closed"
                else:
                    rec = d
            # d open + rec closed -> rec (close wins)
            # d open + rec open  -> rec (newer)
        out.append(rec)
    for rec in disk_list:                 # disk-only records
        rid = rec.get("id")
        if not rid or rid in seen:
            continue
        seen.add(rid)
        out.append(rec)
    return out


def save_signals(sigs):
    """Atomic write + backup; guards against a stale scan overwriting a close."""
    with LOCK:
        disk = _read(SIGNALS_FILE, None)
        final = _merge(disk, sigs)
        _backup_signals()
        _write(SIGNALS_FILE, final)
        return final


# ------------------------------------------------------------------ signals
def update_signal(sid, fields):
    """Atomically update one record (by id) in signals.json and return it."""
    with LOCK:
        sigs = _read(SIGNALS_FILE, [])
        for x in sigs:
            if x.get("id") == sid:
                x.update(fields)
                _backup_signals()
                _write(SIGNALS_FILE, sigs)
                return x
    return None


def load_open():
    return _read(OPEN_FILE, {})


def save_open(d):
    _write(OPEN_FILE, d)


def set_scan_status(d):
    _write(SCAN_FILE, d)


def get_scan_status():
    return _read(SCAN_FILE, {"last_scan": None, "symbols": {}, "errors": {}})


def set_heartbeat(data):
    try:
        _write(HEARTBEAT_FILE, data)
    except Exception:
        pass


def get_heartbeat():
    return _read(HEARTBEAT_FILE, {})


# ------------------------------------------------------------------ alerts
def load_alerts():
    """Pending alert records. Shape:
    {kind: "signal"|"outcome"|"gap", sig: {...}, outcome: str|None,
     subject: str, html: str, attempts: int, first_ts: float, last_err: str}"""
    data = _read(ALERTS_FILE, [])
    return data if isinstance(data, list) else []


def save_alerts(alerts):
    with LOCK:
        _write(ALERTS_FILE, alerts)


def load_dead():
    data = _read(DEAD_FILE, [])
    return data if isinstance(data, list) else []


def save_dead(dead):
    with LOCK:
        _write(DEAD_FILE, dead)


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
