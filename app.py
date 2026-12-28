"""SMC 3TF bot web dashboard + background scanner thread.

Run: .venv/bin/python app.py  (serves on 0.0.0.0:8000)
Routes:
  /            dashboard (chart, stats, signals)
  /api/data    JSON: signals, stats, status, symbol list
  /api/chart/<sym>  candlesticks 15M + signal zones for chart
  /api/log     recent log tail
"""
import threading, time, json
from flask import Flask, jsonify, render_template, request
import pandas as pd

import state_store as ST
import scanner as SC
import strategy as S
import notifier as N
from config import SYMBOLS, PARAMS, PORT, SCAN_INTERVAL_MIN

app = Flask(__name__)


def stats():
    sigs = ST.load_signals()
    # "capped" candidates were skipped by the daily/weekly cap: they are not
    # trades and must not count in any performance statistic.
    live = [x for x in sigs if x.get("status") != "capped"]
    closed = [x for x in live if x.get("status") == "closed"]
    open_ = [x for x in live if x.get("status") == "open"]
    wins = [x for x in closed if x.get("outcome") == "TP"]
    losses = [x for x in closed if x.get("outcome") == "SL"]
    net_r = sum(x.get("r_result", 0) for x in closed)
    gp = sum(x.get("r_result", 0) for x in wins)
    gl = -sum(x.get("r_result", 0) for x in losses)
    return dict(total=len(live), closed=len(closed), open=len(open_),
                wins=len(wins), losses=len(losses),
                win_rate=round(100 * len(wins) / len(closed), 1) if closed else 0.0,
                net_r=round(net_r, 1),
                pf=round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0),
                avg_r=round(net_r / len(closed), 2) if closed else 0.0)


@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/data")
def api_data():
    return jsonify(signals=ST.load_signals(), stats=stats(),
                   status=ST.get_scan_status(),
                   symbols=[{"name": n, "tv": t, "market": m} for n, t, m in SYMBOLS],
                   params=PARAMS)


@app.route("/api/chart/<sym>")
def api_chart(sym):
    item = next((x for x in SYMBOLS if x[0] == sym), None)
    if not item:
        return jsonify(error="unknown symbol"), 404
    try:
        df15 = SC.FEED.bars(sym, item[1], "15", 400, force=False)
        df1h = SC.FEED.bars(sym, item[1], "1H", 400, force=False)
        df4h = SC.FEED.bars(sym, item[1], "240", 400, force=False)
        candles = [{"t": str(df15.index[i]), "o": float(df15["open"].iloc[i]), "h": float(df15["high"].iloc[i]),
                    "l": float(df15["low"].iloc[i]), "c": float(df15["close"].iloc[i])}
                   for i in range(len(df15))]
        sig, ctx = S.analyze(df4h, df1h, df15, sym, PARAMS) if (len(df15) > 80 and not df1h.empty and not df4h.empty) else (None, None)
        sigs = [x for x in ST.load_signals() if x["sym"] == sym]
        return jsonify(candles=candles, ctx=ctx, current_signal=sig,
                       signals=sigs[-20:], symbol=sym)
    except Exception as e:
        return jsonify(error=str(e)[:200]), 500


@app.route("/api/log")
def api_log():
    return jsonify(log=ST.tail_log(120))


@app.route("/api/scan_now", methods=["POST"])
def api_scan_now():
    try:
        new, status = SC.scan_all()
        SC.monitor_open()
        return jsonify(new=new, status=status)
    except Exception as e:
        return jsonify(error=str(e)[:200]), 500


@app.route("/api/test_email", methods=["POST"])
def api_test_email():
    ok = N.send("SMC Bot test email", "<p>SMC 3TF bot email test. If you see this, email alerts work.</p>")
    return jsonify(ok=ok)


def background_loop():
    while True:
        try:
            SC.scan_all()
            SC.monitor_open()
        except Exception as e:
            ST.append_log("loop error: %s" % str(e)[:200])
        time.sleep(max(60, SCAN_INTERVAL_MIN * 60))


if __name__ == "__main__":
    import os
    if os.getenv("SMC_NO_LOOP") != "1":
        threading.Thread(target=background_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, debug=False, use_reloader=False)
