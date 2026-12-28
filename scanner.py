"""Scanner: fetch 15M/1H/4H bars for all symbols, run strategy.analyze on latest bar,
dedupe signals, write state, queue alerts on new signals / closes.

Hardening for live use:
  - freshness guard: all three timeframes must be recent (MAX_BAR_AGE_MIN) or
    the symbol is skipped with a logged reason - never alert on stale data;
  - alerts go through notifier.deliver() and survive Telegram/network outages;
  - a close is committed to state BEFORE its alert is sent, and the alert is
    queued with the signal id, so a crash between "closed" and "alerted" is
    healed on the next cycle by reconcile_closed_alerts().
"""
import time, traceback
import pandas as pd
from datafeed import DataFeed
import strategy as S
import state_store as ST
import notifier as N
from config import SYMBOLS, PARAMS, MAX_BAR_AGE_MIN

FEED = DataFeed(ST.STATE / "cache", ttl=240)

TF_MINUTES = {"15": 15, "1H": 60, "240": 240}


def _utc_epoch(s):
    """Parse a UTC 'YYYY-MM-DD HH:MM:SS' string to an epoch second."""
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


def _utc_str_from_epoch(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts))


def _now_utc():
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _progress_hb(note):
    """Mid-scan heartbeat so the watchdog can distinguish 'slow' from 'hung'."""
    try:
        ST.set_heartbeat({"time": _now_utc(), "ts": time.time(),
                          "pid": __import__("os").getpid(),
                          "last_tick_ok": False, "note": note[:200]})
    except Exception:
        pass


def _bar_age_min(df, interval=None):
    """How stale a timeframe is, in minutes.

    Bars are stamped with their OPEN time and the newest one is still forming
    (its close is in the future).  So "staleness" is measured to the newest
    bar's OPEN time: a 4H bar stamped 04:00 at 07:59 is 239 min "old" but is
    the current, normal bar - which is why the threshold must be at least a
    full bar interval, not less.  Returns None if unknown.
    """
    try:
        last_open = df.index[-1].to_pydatetime().timestamp()
        return (time.time() - last_open) / 60.0
    except Exception:
        return None


def _check_gap():
    """If the previous scan is much older than expected, alert via the queue
    (survives a Telegram outage)."""
    try:
        from config import SCAN_INTERVAL_MIN
        prev = ST.get_scan_status().get("last_scan")
        if not prev:
            return
        gap_h = (time.time() - _utc_epoch(prev)) / 3600.0
        if gap_h >= 2.0 * SCAN_INTERVAL_MIN / 60.0:
            ST.append_log("GAP detected: %.1f h since last scan (%s)" % (gap_h, prev))
            subj, html = "SMC bot gap detected", "<p>SMC bot resumed after %.1f h without scans (last scan %s UTC).</p>" % (gap_h, prev)
            rec = {"kind": "gap", "hours": gap_h, "last_scan": prev,
                   "subject": subj, "html": html, "attempts": 0, "first_ts": time.time()}
            N.deliver(rec)
    except Exception as e:
        ST.append_log("gap check error: %s" % str(e)[:120])


def _cap_state(signals):
    """Count signals already issued today (UTC) and this ISO week.

    Only real signals count. Rejected candidates carry status "capped" and
    are ignored here.
    """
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
        try:
            t = time.strptime(ct[:19], "%Y-%m-%d %H:%M:%S")
            if time.strftime("%Y-%W", t) == wk:
                week_n += 1
        except Exception:
            pass
    return day_n, week_n


def _fresh(dfs):
    """True if every timeframe has a current bar.

    Staleness is measured to the newest bar's OPEN time (see _bar_age_min), so
    the limit for each timeframe is  interval + MAX_BAR_AGE_MIN  minutes: a
    newly opened bar is never "stale", a feed that stopped updating is.
    MAX_BAR_AGE_MIN = 0 disables the check.
    """
    if not MAX_BAR_AGE_MIN:
        return True
    for df, iv in dfs:
        if df is None or df.empty:
            return False
        age = _bar_age_min(df, iv)
        if age is None or age > MAX_BAR_AGE_MIN + TF_MINUTES.get(iv, 0):
            return False
    return True


def scan_all():
    """Scan all symbols. Returns (new_signals, status) and persists state.

    Portfolio caps are applied ACROSS symbols: when several symbols qualify in
    the same scan and the daily/weekly cap allows fewer, the highest-ranked
    candidates win (setup A before B, then tighter stop distance). Every
    qualifying candidate is stored - losers of the cap race get status
    "capped" so the dashboard can show them without alerting.
    """
    _check_gap()
    status = {"last_scan": _now_utc(), "symbols": {}, "errors": {},
              "stale": [], "skipped": {}}
    signals = ST.load_signals()
    seen = {(x["sym"], x["time"], x["setup"]) for x in signals}
    candidates = []
    for name, tv, market in SYMBOLS:
        try:
            # Progress heartbeat: written before each symbol and after analysis
            # so the watchdog can tell a slow-but-alive scan from a hung one
            # (the loop's final heartbeat only lands after scan_all returns).
            _progress_hb("scanning %s (%s)" % (name, len(status["symbols"])))
            df15 = FEED.bars(name, tv, "15", 500, force=True)
            df1h = FEED.bars(name, tv, "1H", 400, force=True)
            df4h = FEED.bars(name, tv, "240", 400, force=True)
            if df15.empty or df1h.empty or df4h.empty:
                status["errors"][name] = "no data"
                continue
            if not _fresh([(df15, "15"), (df1h, "1H"), (df4h, "240")]):
                status["stale"].append(name)
                status["skipped"][name] = "stale bars (> %d min)" % MAX_BAR_AGE_MIN
                ST.append_log("STALE %s: bars older than %d min - no signal taken" % (name, MAX_BAR_AGE_MIN))
                continue
            sig, ctx = S.analyze(df4h, df1h, df15, name, PARAMS)
            status["symbols"][name] = ctx or {}
            _progress_hb("scanned %s (%s/%s)" % (name, len(status["symbols"]), len(SYMBOLS)))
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
        sig["created"] = _now_utc()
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

    # Persist state BEFORE alerting: the signal exists for the monitor even if
    # the alert send later fails.
    ST.save_signals(signals)
    ST.set_scan_status(status)

    t_sig = time.time()
    for sig in new_sigs:
        d = "LONG" if sig["dir"] == 1 else "SHORT"
        subj, html = N.build_signal_email(sig)
        rec = {"kind": "signal", "sig": sig, "signal_id": sig["id"],
               "subject": subj, "html": html, "attempts": 0, "first_ts": t_sig}
        N.deliver(rec)
    try:
        N.flush_alerts()
    except Exception as e:
        ST.append_log("flush_alerts error: %s" % str(e)[:120])
    return new_sigs, status


def _latest_bars_for(sig):
    """15M bars for the signal's symbol, cached (force=False) - enough for the
    high/low path since the signal. Returns df or None."""
    item = next((x for x in SYMBOLS if x[0] == sig.get("sym")), None)
    if not item:
        return None
    try:
        return FEED.bars(item[0], item[1], "15", 500, force=False)
    except Exception:
        return None


def _path_hit(sig, df, quote):
    """Does the bar path since the signal touch TP or previously SL?

    Bars are 15M OHLC since the signal's trigger bar.  Any bar whose high/low
    crosses a level counts - this catches wicks between two 15-minute scans
    that a quote snapshot alone would miss.

    Returns (hit, price) with hit in {TP, SL, None}. If both levels are
    touched by the same bar, SL wins (stop-first fill, the conservative
    assumption used by the backtest).
    """
    if df is None or df.empty:
        return None, None
    try:
        # start after the trigger bar's close: the trigger bar itself was the
        # signal; entry is the next bar's open.
        t0 = pd.Timestamp(str(sig.get("time")))
        if t0.tzinfo is not None:
            t0 = t0.tz_convert("UTC").tz_localize(None)
        idx = df.index
        if idx.tz is not None:
            idx = idx.tz_convert("UTC").tz_localize(None)
        sub = df[idx > t0]
        if sub.empty:
            return None, None
        for _, row in sub.iterrows():
            b_hi, b_lo = float(row["high"]), float(row["low"])
            d = sig["dir"]
            if d == 1:
                if b_lo <= sig["stop"]: return "SL", float(sig["stop"])
                if b_hi >= sig["tp"]: return "TP", float(sig["tp"])
            else:
                if b_hi >= sig["stop"]: return "SL", float(sig["stop"])
                if b_lo <= sig["tp"]: return "TP", float(sig["tp"])
        return None, None
    except Exception:
        return None, None


def monitor_open():
    """Check open trades: TP/SL against the price path since the signal, the
    current quote, and the time exit.

    A close is committed to state first (ST.update_signal, atomic) and then
    its alert is queued.  If the process dies between the two, the next
    reconcile_closed_alerts() sends the alert exactly once.
    """
    signals = ST.load_signals()
    open_map = {x["id"]: x for x in signals if x.get("status") == "open"}
    if not open_map:
        return []
    quotes = FEED.quotes(SYMBOLS)
    closed = []
    now = time.time()
    for sid, sig in list(open_map.items()):
        px = quotes.get(sig["sym"])
        d = sig["dir"]
        hit = None
        hit_px = None
        # 1) the OHLC path since the signal (catches wicks between scans)
        df = _latest_bars_for(sig)
        hit, hit_px = _path_hit(sig, df, px)
        # 2) the current quote (catches a level crossed since the last 15M close)
        if hit is None and px:
            if d == 1:
                if px >= sig["tp"]: hit, hit_px = "TP", px
                elif px <= sig["stop"]: hit, hit_px = "SL", px
            else:
                if px <= sig["tp"]: hit, hit_px = "TP", px
                elif px >= sig["stop"]: hit, hit_px = "SL", px
        age_h = None
        if hit is None:
            try:
                # Age from the signal bar's OPEN time (sig["time"] is the
                # trigger bar, stamped with its open time).  This is when the
                # trade would actually have been taken.  Fall back to created.
                base = str(sig.get("time") or sig.get("created") or "")[:19]
                age_h = (now - _utc_epoch(base)) / 3600.0
            except Exception:
                age_h = 0.0
            if age_h >= PARAMS.get("time_exit_hours", 72):
                hit = "TIME"
                hit_px = px or sig.get("price")
        if hit is None:
            continue

        if hit == "TIME":
            upd = {"status": "closed", "outcome": "TIME", "closed_at": _now_utc(),
                   "close_price": hit_px, "r_result": 0.0, "close_alert_needed": True}
            ST.append_log("CLOSED %s %s TIME @ %s (%.1f h) (%s)" % (sig["sym"], sig["setup"], hit_px, age_h or 0, sid))
        else:
            upd = {"status": "closed", "outcome": hit, "closed_at": _now_utc(),
                   "close_price": hit_px, "r_result": sig["rr"] if hit == "TP" else -1.0,
                   "close_alert_needed": True}
            ST.append_log("CLOSED %s %s %s @ %s (%s)" % (sig["sym"], sig["setup"], hit, hit_px, sid))
        rec_sig = ST.update_signal(sid, upd)
        if rec_sig is None:
            continue
        closed.append(rec_sig)
        subj, html = N.build_outcome_email(rec_sig, hit)
        rec = {"kind": "outcome", "sig": rec_sig, "outcome": hit, "signal_id": sid,
               "subject": subj, "html": html, "attempts": 0, "first_ts": now}
        ok, _ = N.deliver(rec)
        if ok:
            # Alerted once: reconcile must never send it again.
            ST.update_signal(sid, {"outcome_alerted": True})
    try:
        N.flush_alerts()
    except Exception as e:
        ST.append_log("flush_alerts error: %s" % str(e)[:120])
    return closed


def reconcile_closed_alerts():
    """Send an outcome alert that was lost because the process died between
    committing a close and queueing its alert.

    Only records written by monitor_open can be recovered: it stamps
    `close_alert_needed: True` on the close update and `outcome_alerted`
    once the alert is delivered or queued.  Legacy closed records (written
    before this mechanism existed) are never touched - they were alerted by
    the old code path.

    Exactly-once: a signal is skipped if `outcome_alerted` is set, or if an
    outcome alert for it is already queued.  Returns the number sent.
    """
    signals = ST.load_signals()
    closed = [x for x in signals if x.get("status") == "closed" and x.get("outcome")]
    if not closed:
        return 0
    pending_ids = {p.get("signal_id") for p in ST.load_alerts() if p.get("kind") == "outcome"}
    sent = 0
    for sig in closed:
        sid = sig.get("id")
        if not sig.get("close_alert_needed"):
            continue                      # legacy record: old code already alerted it
        if sig.get("outcome_alerted") or sid in pending_ids:
            continue
        try:
            ct = str(sig.get("closed_at") or "")[:19]
            if (time.time() - _utc_epoch(ct)) > 7 * 86400:
                ST.update_signal(sid, {"outcome_alerted": True})
                continue
        except Exception:
            pass
        subj, html = N.build_outcome_email(sig, sig["outcome"])
        rec = {"kind": "outcome", "sig": sig, "outcome": sig["outcome"], "signal_id": sid,
               "subject": subj, "html": html, "attempts": 0, "first_ts": time.time()}
        ok, err = N.deliver(rec)
        if ok:
            ST.update_signal(sid, {"outcome_alerted": True})
            sent += 1
    return sent
