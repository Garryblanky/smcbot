"""Scanner: fetch 15M/1H/4H bars for all symbols, run strategy.analyze on latest bar,
dedupe signals, write state, send email on new signal."""
import time, traceback
import pandas as pd
from datafeed import DataFeed
import strategy as S
import state_store as ST
import notifier as N
from config import SYMBOLS, PARAMS

FEED = DataFeed(ST.STATE / "cache", ttl=240)


def _utc_epoch(s):
    """Parse a UTC 'YYYY-MM-DD HH:MM:SS' string to an epoch second."""
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


def _check_gap():
    """If the previous scan is much older than expected, alert once via Telegram."""
    try:
        from config import SCAN_INTERVAL_MIN
        prev = ST.get_scan_status().get("last_scan")
        if not prev:
            return
        gap_h = (time.time() - _utc_epoch(prev)) / 3600.0
        if gap_h >= 2.0 * SCAN_INTERVAL_MIN / 60.0:
            ST.append_log("GAP detected: %.1f h since last scan (%s)" % (gap_h, prev))
            ok, err = N.send_gap_tg(gap_h, prev)
            if ok:
                ST.append_log("telegram SENT | SMC bot gap detected |")
            else:
                N.send("SMC bot gap detected",
                       "<p>SMC bot resumed after %.1f h without scans "
                       "(last scan %s UTC).</p>" % (gap_h, prev))
    except Exception as e:
        ST.append_log("gap check error: %s" % str(e)[:120])


def _cap_state(signals):
    """Count signals already issued today (UTC) and this ISO week.

    Only real signals count. Rejected candidates carry status "capped" and
    are ignored here. A capped candidate keeps the same id as a normal
    signal but is stored so the dashboard can show what was skipped.
    """
    from collections import defaultdict
    now = time.gmtime()
    today = time.strftime("%Y-%m-%d", now)
    wk = time.strftime("%Y-%W", now)
    day_n = 0
    week_n = 0
    for x in signals:
        if x.get("status") == "capped":
            continue
        ct = x.get("created") or ""
        if ct[:10] == today:
            day_n += 1
        # week of the signal's creation date
        try:
            t = time.strptime(ct[:19], "%Y-%m-%d %H:%M:%S")
            if time.strftime("%Y-%W", t) == wk:
                week_n += 1
        except Exception:
            pass
    return day_n, week_n


def scan_all():
    """Scan all symbols. Returns (new_signals, status) and persists state.

    Portfolio caps are applied ACROSS symbols: when several symbols qualify in
    the same scan and the daily/weekly cap allows fewer, the highest-ranked
    candidates win (setup A before B, then tighter stop distance). Every
    qualifying candidate is stored - losers of the cap race get status
    "capped" so the dashboard can show them without alerting.
    """
    _check_gap()
    status = {"last_scan": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
              "symbols": {}, "errors": {}}
    signals = ST.load_signals()
    seen = {(x["sym"], x["time"], x["setup"]) for x in signals}
    candidates = []
    for name, tv, market in SYMBOLS:
        try:
            df15 = FEED.bars(name, tv, "15", 500, force=True)
            df1h = FEED.bars(name, tv, "1H", 400, force=True)
            df4h = FEED.bars(name, tv, "240", 400, force=True)
            if df15.empty or df1h.empty or df4h.empty:
                status["errors"][name] = "no data"
                continue
            sig, ctx = S.analyze(df4h, df1h, df15, name, PARAMS)
            status["symbols"][name] = ctx or {}
            if sig:
                sig["_rank"] = (2.0 if sig.get("setup") == "A" else 1.0) + \
                               (1.0 - float(sig.get("risk_atr", 2.5)) / 2.5)
                key = (sig["sym"], sig["time"], sig["setup"])
                if key not in seen:
                    candidates.append((sig, key))
        except Exception as e:
            status["errors"][name] = str(e)[:120]
            ST.append_log("ERROR scan %s: %s" % (name, traceback.format_exc()[-300:]))

    # ---- portfolio caps across the whole candidate pool ----
    day_cap = PARAMS.get("max_signals_day", 1)
    week_cap = PARAMS.get("max_signals_week", 5)
    day_n, week_n = _cap_state(signals)
    candidates.sort(key=lambda kv: -kv[0].get("_rank", 0))
    new_sigs = []
    for sig, key in candidates:
        sig.pop("_rank", None)
        sig["id"] = "%s-%s-%s" % (sig["sym"], sig["setup"], sig["time"])
        sig["created"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        if day_n >= day_cap or week_n >= week_cap:
            sig["status"] = "capped"
            signals.append(sig)
            seen.add(key)
            ST.append_log("CAPPED %s %s %s @ %s (daily/weekly cap reached)" % (
                sig["sym"], sig["setup"], "LONG" if sig["dir"] == 1 else "SHORT", sig["price"]))
            continue
        day_n += 1
        week_n += 1
        sig["status"] = "open"
        signals.append(sig)
        seen.add(key)
        new_sigs.append(sig)
        ST.append_log("SIGNAL %s %s %s @ %s SL %s TP %s (1:%s)" % (
            sig["sym"], sig["setup"], "LONG" if sig["dir"] == 1 else "SHORT",
            sig["price"], sig["stop"], sig["tp"], sig["rr"]))

    ST.save_signals(signals)
    ST.set_scan_status(status)
    for sig in new_sigs:
        ok, err = N.send_signal_tg(sig)
        if ok:
            ST.append_log("telegram SENT | SMC %s %s |" % (sig["sym"], "LONG" if sig["dir"] == 1 else "SHORT"))
        else:
            subj, html = N.build_signal_email(sig)
            N.send(subj, html)
    return new_sigs, status


def monitor_open():
    """Update open trades: check TP/SL against latest 15M bars via quotes."""
    signals = ST.load_signals()
    open_map = {x["id"]: x for x in signals if x.get("status") == "open"}
    if not open_map:
        return []
    quotes = FEED.quotes(SYMBOLS)
    closed = []
    for sid, sig in list(open_map.items()):
        px = quotes.get(sig["sym"])
        if not px:
            continue
        d = sig["dir"]
        hit = None
        if d == 1:
            if px >= sig["tp"]: hit = "TP"
            elif px <= sig["stop"]: hit = "SL"
        else:
            if px <= sig["tp"]: hit = "TP"
            elif px >= sig["stop"]: hit = "SL"
        # time exit: close after time_exit_hours with no TP/SL
        if hit is None:
            try:
                age_h = (time.time() - _utc_epoch(sig.get("created", ""))) / 3600.0
            except Exception:
                age_h = 0.0
            if age_h >= PARAMS.get("time_exit_hours", 72):
                sig["status"] = "closed"
                sig["outcome"] = "TIME"
                sig["closed_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
                sig["close_price"] = px
                sig["r_result"] = 0.0
                closed.append(sig)
                ST.append_log("CLOSED %s %s TIME @ %s (%.1f h) (%s)" % (
                    sig["sym"], sig["setup"], px, age_h, sid))
                ok, err = N.send_outcome_tg(sig, "TIME")
                if ok:
                    ST.append_log("telegram SENT | SMC %s %s TIME |" % (sig["sym"], "LONG" if sig["dir"] == 1 else "SHORT"))
                else:
                    subj, html = N.build_outcome_email(sig, "TIME")
                    N.send(subj, html)
                continue
        if hit:
            sig["status"] = "closed"
            sig["outcome"] = hit
            sig["closed_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
            sig["close_price"] = px
            sig["r_result"] = sig["rr"] if hit == "TP" else -1.0
            closed.append(sig)
            ST.append_log("CLOSED %s %s %s @ %s (%s)" % (sig["sym"], sig["setup"], hit, px, sid))
            ok, err = N.send_outcome_tg(sig, hit)
            if ok:
                ST.append_log("telegram SENT | SMC %s %s %s |" % (sig["sym"], "LONG" if sig["dir"] == 1 else "SHORT", hit))
            else:
                subj, html = N.build_outcome_email(sig, hit)
                N.send(subj, html)
    if closed:
        ST.save_signals(signals)
    return closed
