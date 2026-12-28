#!/usr/bin/env python3
"""Watchdog for the SMC bot.

Run by cron every 10 minutes. Independent of the bot process, so it still
works when the bot is dead or hung.

Checks, in order:
  1. heartbeat freshness: state/heartbeat.json must be younger than
     HEARTBEAT_STALE_MIN (default 45 min). A hung loop or a dead process shows
     up here.
  2. service state: `systemctl is-active smcbot` must be "active".
  3. HTTP health: GET http://127.0.0.1:8000/healthz must return 200.

If a check fails it sends ONE Telegram alert (throttled: at most one per
30 minutes, state stored in state/watchdog_state.json), and tries
`systemctl restart smcbot` if the service is not active. It never sends the
same alert repeatedly while the condition persists, and it sends a
"recovered" message once the bot is healthy again.

Exit code 0 always (cron); findings go to logs/watchdog.log and Telegram.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if not (ROOT / "config.py").exists():
    ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))

STATE = ROOT / "state"
WLOG = ROOT / "logs" / "watchdog.log"
WSTATE = STATE / "watchdog_state.json"
ALERT_GAP_S = 30 * 60


def log(line):
    WLOG.parent.mkdir(parents=True, exist_ok=True)
    with open(WLOG, "a") as f:
        f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), line))


def read_json(p, default):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return default


def write_json(p, data):
    tmp = str(p) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, p)


def send_tg(text):
    """Plain Telegram send (no queue: the watchdog must not depend on the bot)."""
    try:
        sys.path.insert(0, str(ROOT))
        from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
        import requests
        if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
            log("cannot alert: telegram not configured")
            return False
        r = requests.post("https://api.telegram.org/bot%s/sendMessage" % TELEGRAM_BOT_TOKEN,
                          json={"chat_id": TELEGRAM_CHAT_ID, "text": text[:4096],
                                "disable_web_page_preview": True}, timeout=20)
        ok = r.status_code == 200 and r.json().get("ok")
        if not ok:
            log("telegram alert failed: %s" % r.text[:200])
        return ok
    except Exception as e:
        log("telegram alert error: %s" % str(e)[:200])
        return False


def check_heartbeat():
    from config import HEARTBEAT_STALE_MIN
    hb = read_json(STATE / "heartbeat.json", {})
    ts = hb.get("ts")
    if not ts:
        return False, "heartbeat missing"
    age = (time.time() - float(ts)) / 60.0
    if age > HEARTBEAT_STALE_MIN:
        return False, "heartbeat %.0f min old (limit %d)" % (age, HEARTBEAT_STALE_MIN)
    return True, "heartbeat %.1f min old" % age


def check_scan():
    """Newest scan timestamp from scan_status.json. Catches a loop that still
    writes heartbeats but never completes a scan cycle."""
    from config import SCAN_STALE_MIN
    st = read_json(STATE / "scan_status.json", {})
    last = st.get("last_scan")
    if not last:
        return True, "scan unknown (no last_scan yet)"
    try:
        import calendar
        ts = calendar.timegm(time.strptime(last, "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return True, "scan unparseable: %s" % last
    age = (time.time() - ts) / 60.0
    if age > SCAN_STALE_MIN:
        return False, "last scan %.0f min old (limit %d)" % (age, SCAN_STALE_MIN)
    return True, "last scan %.1f min old" % age


def check_loop_stuck():
    """Heartbeat written at least once per symbol during a scan; if the newest
    heartbeat is older than LOOP_STUCK_MIN the loop is hung mid-cycle."""
    from config import LOOP_STUCK_MIN
    hb = read_json(STATE / "heartbeat.json", {})
    ts = hb.get("ts")
    if not ts:
        return False, "heartbeat missing"
    age = (time.time() - float(ts)) / 60.0
    if age > LOOP_STUCK_MIN:
        return False, "loop stuck: heartbeat %.0f min old (limit %d)" % (age, LOOP_STUCK_MIN)
    return True, "loop ok: heartbeat %.1f min old" % age


def check_service():
    try:
        r = subprocess.run(["systemctl", "is-active", "smcbot"], capture_output=True, text=True, timeout=15)
        out = (r.stdout or "").strip()
        return (out == "active"), "systemctl: %s" % (out or "no output")
    except Exception as e:
        return False, "systemctl error: %s" % str(e)[:120]


def check_http():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=10) as f:
            return (f.status == 200), "healthz %d" % f.status
    except Exception as e:
        return False, "healthz error: %s" % str(e)[:120]


def try_restart():
    try:
        # reset-failed clears the start-rate limit so a crash-looping unit can
        # be started again by the watchdog.
        subprocess.run(["sudo", "-n", "systemctl", "reset-failed", "smcbot"], capture_output=True, timeout=30)
        subprocess.run(["sudo", "-n", "systemctl", "restart", "smcbot"], capture_output=True, timeout=60)
        time.sleep(4)
        r = subprocess.run(["systemctl", "is-active", "smcbot"], capture_output=True, text=True, timeout=15)
        return (r.stdout or "").strip() == "active"
    except Exception as e:
        log("restart error: %s" % str(e)[:120])
        return False


def main():
    st = read_json(WSTATE, {"failing_since": None, "last_alert_ts": 0, "was_failing": False})
    ok_hb, msg_hb = check_heartbeat()
    ok_scan, msg_scan = check_scan()
    ok_loop, msg_loop = check_loop_stuck()
    ok_svc, msg_svc = check_service()
    ok_http, msg_http = check_http()
    healthy = ok_hb and ok_scan and ok_loop and ok_svc and ok_http
    log("checks: %s | %s | %s | %s | %s -> %s" % (
        msg_hb, msg_scan, msg_loop, msg_svc, msg_http, "OK" if healthy else "FAIL"))

    if not healthy:
        if not st.get("failing_since"):
            st["failing_since"] = time.time()
        restarted = False
        # Restart when the service is down OR the scan loop is stuck/stale.
        # A healthy loop sleeps between scans and always gets a fresh progress
        # heartbeat per symbol, so only a genuine hang trips these checks.
        if not ok_svc or not ok_loop or not ok_scan:
            restarted = try_restart()
            log("probe failed (service=%s loop=%s scan=%s) -> restart attempted: %s" % (
                ok_svc, ok_loop, ok_scan, "OK" if restarted else "FAILED"))
        now = time.time()
        if now - float(st.get("last_alert_ts") or 0) >= ALERT_GAP_S:
            lines = ["🚨 SMC BOT HEALTH CHECK FAILED", "━" * 32,
                     "heartbeat → %s" % ("OK" if ok_hb else "FAIL: " + msg_hb),
                     "loop      → %s" % ("OK" if ok_loop else "FAIL: " + msg_loop),
                     "last scan → %s" % ("OK" if ok_scan else "FAIL: " + msg_scan),
                     "service   → %s" % ("OK" if ok_svc else "FAIL: " + msg_svc),
                     "http      → %s" % ("OK" if ok_http else "FAIL: " + msg_http)]
            if not ok_svc or not ok_loop or not ok_scan:
                lines.append("restart   → %s" % ("done, now active" if restarted else "attempted, still down"))
            lines.append("failing since → %s UTC" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(st["failing_since"])))
            sent = send_tg("\n".join(lines))
            if sent:
                st["last_alert_ts"] = now
        st["was_failing"] = True
    else:
        if st.get("was_failing"):
            fail_h = (time.time() - float(st.get("failing_since") or time.time())) / 3600.0
            send_tg("✅ SMC BOT RECOVERED\n" + "━" * 32 +
                    "\nAll checks pass again after %.1f h.\nheartbeat: %s" % (fail_h, msg_hb))
            log("recovered after %.2f h" % fail_h)
        st["was_failing"] = False
        st["failing_since"] = None
        st["last_alert_ts"] = 0
    write_json(WSTATE, st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
