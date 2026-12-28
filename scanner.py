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
            N.send("SMC bot gap detected",
                   "<p>SMC bot resumed after %.1f h without scans "
                   "(last scan %s UTC).</p>" % (gap_h, prev))
    except Exception as e:
        ST.append_log("gap check error: %s" % str(e)[:120])


def scan_all():
    """Scan all symbols. Returns (new_signals, status) and persists state."""
    _check_gap()
    status = {"last_scan": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
              "symbols": {}, "errors": {}}
    signals = ST.load_signals()
    seen = {(x["sym"], x["time"], x["setup"]) for x in signals}
    new_sigs = []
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
                key = (sig["sym"], sig["time"], sig["setup"])
                if key not in seen:
                    sig["id"] = "%s-%s-%s" % (sig["sym"], sig["setup"], sig["time"])
                    sig["status"] = "open"
                    sig["created"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
                    signals.append(sig)
                    seen.add(key)
                    new_sigs.append(sig)
                    ST.append_log("SIGNAL %s %s %s @ %s SL %s TP %s (1:%s)" % (
                        name, sig["setup"], "LONG" if sig["dir"] == 1 else "SHORT",
                        sig["price"], sig["stop"], sig["tp"], sig["rr"]))
        except Exception as e:
            status["errors"][name] = str(e)[:120]
            ST.append_log("ERROR scan %s: %s" % (name, traceback.format_exc()[-300:]))
    ST.save_signals(signals)
    ST.set_scan_status(status)
    # send emails for new signals
    for sig in new_sigs:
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
            subj, html = N.build_outcome_email(sig, hit)
            N.send(subj, html)
    if closed:
        ST.save_signals(signals)
    return closed
