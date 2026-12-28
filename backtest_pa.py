"""Backtest the PA3 price-action confluence strategy on the VM history CSVs.

Usage:
  python3 backtest_pa.py            # full report
  python3 backtest_pa.py --json     # machine-readable summary
"""
import glob
import json
import os
import sys
from collections import defaultdict

import numpy as np
import pandas as pd

import strategy_pa as S

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")


def load_all():
    out = {}
    for p in sorted(glob.glob(os.path.join(DATA, "*_15M.csv"))):
        sym = os.path.basename(p)[:-8]
        d = {}
        ok = True
        for tf in ("4H", "1H", "15M"):
            fp = os.path.join(DATA, "%s_%s.csv" % (sym, tf))
            if not os.path.exists(fp):
                ok = False
                break
            df = pd.read_csv(fp, index_col=0, parse_dates=True).sort_index()
            d[tf] = df[~df.index.duplicated(keep="last")]
        if ok:
            out[sym] = d
    return out


def simulate(sym, dfs, cfg):
    """Sequential single-position simulation, same rules as strategy_pa.analyze."""
    c = dict(S.DEFAULTS)
    c.update(cfg or {})
    P = S.prepare(dfs)
    I4, I1, I15 = P["4H"], P["1H"], P["15M"]
    h, l, o, c_, atr = I15["h"], I15["l"], I15["o"], I15["c"], I15["atr"]
    n = len(c_)
    t = dfs["15M"].index
    trades = []
    last_exit = -999
    for i in range(60, n - 2):
        if i <= last_exit + c["cooldown_bars"]:
            continue
        k4, k1 = int(P["i4"][i]), int(P["i1"][i])
        if k4 < 0 or k1 < 0 or not np.isfinite(atr[i]) or atr[i] <= 0:
            continue
        hr = t[i].hour
        if not (c["session_start"] <= hr < c["session_end"]):
            if not (c["allow_crypto_24h"] and sym == "BTCUSD"):
                continue
        if sym != "BTCUSD" and t[i].day_of_week >= 5:
            continue
        up4 = (I4["adx"][k4] >= c["h_adx_min"] and I4["rsi"][k4] >= c["h_rsi_long"]
               and I4["slope"][k4] >= c["h_slope_min"])
        dn4 = (I4["adx"][k4] >= c["h_adx_min"] and I4["rsi"][k4] <= 100 - c["h_rsi_long"]
               and I4["slope"][k4] <= -c["h_slope_min"])
        up1 = (I1["ema20"][k1] > I1["ema50"][k1] and I1["rsi"][k1] >= c["m_rsi_long"]
               and I1["adx"][k1] >= c["m_adx_min"])
        dn1 = (I1["ema20"][k1] < I1["ema50"][k1] and I1["rsi"][k1] <= 100 - c["m_rsi_long"]
               and I1["adx"][k1] >= c["m_adx_min"])
        ext = (c_[i] - I15["ema9"][i]) / atr[i]
        vol_ok = I15["vratio"][i] >= c["vol_ratio_min"]
        t_up = (I15["ema9"][i] > I15["ema21"][i] and c_[i] > o[i] and I15["rsi"][i] >= c["t_rsi_long"]
                and I15["hist"][i] > I15["hist"][i - 1] and -c["t_pullback"] <= ext <= c["t_pullback"] and vol_ok)
        t_dn = (I15["ema9"][i] < I15["ema21"][i] and c_[i] < o[i] and I15["rsi"][i] <= 100 - c["t_rsi_long"]
                and I15["hist"][i] < I15["hist"][i - 1] and -c["t_pullback"] <= -ext <= c["t_pullback"] and vol_ok)
        sd = 1 if (up4 and up1 and t_up) else (-1 if (dn4 and dn1 and t_dn) else 0)
        if sd == 0:
            continue
        entry = float(o[i + 1])
        stop = float(I15["sw_lo"][i] - c["swing_buf"] * atr[i]) if sd == 1 else float(I15["sw_hi"][i] + c["swing_buf"] * atr[i])
        risk = abs(entry - stop)
        if risk <= 0 or not (c["min_stop_atr"] * atr[i] <= risk <= c["max_stop_atr"] * atr[i]):
            continue
        target = entry + sd * c["rr"] * risk
        end = min(n, i + 1 + c["max_hold"])
        # scan raw bars for the first TP/SL touch
        hit = None
        exit_i = None
        for q in range(i + 1, end):
            if sd == 1:
                if l[q] <= stop:
                    hit, exit_i = "SL", q
                    break
                if h[q] >= target:
                    hit, exit_i = "TP", q
                    break
            else:
                if h[q] >= stop:
                    hit, exit_i = "SL", q
                    break
                if l[q] <= target:
                    hit, exit_i = "TP", q
                    break
        if hit is None:
            hit = "TIME"
            exit_i = end - 1
            r_out = ((c_[end - 1] - entry) / risk) if sd == 1 else ((entry - c_[end - 1]) / risk)
        elif hit == "TP":
            r_out = c["rr"]
        else:
            # breakeven: did price reach +be_at R BEFORE the stop-out bar?
            r_out = -1.0
            if c["be_at"] and exit_i is not None:
                pre = slice(i + 1, exit_i)
                if exit_i > i + 1:
                    fav = ((h[pre].max() - entry) if sd == 1 else (entry - l[pre].min())) / risk
                else:
                    fav = 0.0
                if fav >= c["be_at"]:
                    r_out = 0.0
        trades.append(dict(sym=sym, dir=sd, time=str(t[i]), exit_time=str(t[min(exit_i, n - 1)]),
                           entry=entry, stop=float(I15["sw_lo"][i] if sd == 1 else I15["sw_hi"][i]),
                           target=target, r=float(r_out), hit=(hit if hit != "TIME" else "TIME"),
                           be=(r_out == 0.0)))
        last_exit = exit_i
    return trades


def summarize(trades, label=""):
    if not trades:
        return dict(label=label, n=0, wr=0.0, pf=0.0, netR=0.0, dd=0.0, perwk=0.0)
    r = np.array([t["r"] for t in trades], dtype=float)
    wins = r > 0
    gp, gl = r[wins].sum(), -r[~wins].sum()
    eq = np.cumsum(r)
    mdd = float((eq - np.maximum.accumulate(eq)).min())
    ts = pd.to_datetime([t["time"] for t in trades])
    span = max((ts.max() - ts.min()).total_seconds() / 86400.0, 1.0)
    return dict(label=label, n=len(r), wr=round(100.0 * wins.mean(), 1),
                pf=round(float(gp / gl), 2) if gl > 0 else 99.0,
                netR=round(float(r.sum()), 1), dd=round(mdd, 1),
                perwk=round(len(r) / max(span / 7.0, 1.0), 1))


def run(cfg=None):
    all_trades = []
    per = {}
    for sym, dfs in load_all().items():
        tr = simulate(sym, dfs, cfg)
        per[sym] = summarize(tr, sym) if tr else dict(label=sym, n=0)
        all_trades += tr
    all_trades.sort(key=lambda x: x["time"])
    return all_trades, per


if __name__ == "__main__":
    trades, per = run()
    s = summarize(trades, "ALL")
    print("== PA3 price-action confluence, 1:3 R:R, BE@1R ==")
    print(s)
    h = len(trades) // 2
    print("first half :", summarize(trades[:h], "H1"))
    print("second half:", summarize(trades[h:], "H2"))
    print("by symbol:")
    for k, v in sorted(per.items(), key=lambda kv: -kv[1].get("netR", 0)):
        if v.get("n"):
            print("  %-7s n=%-3d wr=%5.1f pf=%5.2f netR=%+6.1f" % (k, v["n"], v["wr"], v["pf"], v["netR"]))
    df = pd.DataFrame(trades)
    if len(df):
        df["ts"] = pd.to_datetime(df["time"])
        df["week"] = df["ts"].dt.isocalendar().week
        print("by week:")
        print(df.groupby("week").agg(n=("r", "size"), net=("r", "sum")).round(1).to_string())
    if "--json" in sys.argv:
        print(json.dumps(dict(summary=s, per_symbol=per), default=str))
