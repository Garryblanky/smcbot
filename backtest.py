"""Backtest the live strategy.py engine on the VM's fresh history.

Mirrors the research harness: next-open fills, stop-first on same-bar conflict,
hybrid target (A=5R, B=4R), 2/day + 10/week portfolio caps.
"""
import os, sys, glob
from collections import defaultdict
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.expanduser("~/smcbot"))
import strategy as S

HIST = os.path.expanduser("~/smcbot/state/history")


def load(sym):
    out = {}
    for label in ("4H", "1H", "15M"):
        p = os.path.join(HIST, "%s_%s.csv" % (sym, label))
        if not os.path.exists(p):
            return None
        out[label] = pd.read_csv(p, index_col=0, parse_dates=True).sort_index()
    return out


def sim_symbol(sym, cfg):
    d = load(sym)
    if d is None:
        return []
    htf = S.htf_full(d["4H"])
    mtf = S.mtf_full(d["1H"], htf)
    ltf = S.ltf_prepare(d["15M"])
    H, L, C, O, SH = ltf["h"], ltf["l"], ltf["c"], ltf["o"], ltf["shift"]
    n = len(C)
    ltf_times = d["15M"].index.values.astype("datetime64[ns]").astype("int64")
    mtf_times = np.array([e["close_time"] for e in mtf], dtype="int64")
    mi = np.searchsorted(mtf_times, ltf_times, side="right") - 1
    hi = np.searchsorted(htf["close_times"], ltf_times, side="right") - 1
    trades = []
    last_bar = -999
    min_sep = cfg["minSeparationBars"]
    daily = {}
    for i in range(60, n - 2):
        j, k = mi[i], hi[i]
        if j < 0 or k < 0:
            continue
        if i - last_bar < cfg["cooldownBars"]:
            continue
        day = str(d["15M"].index[i])[:10]
        if daily.get(day, 0) >= cfg["dailyCap"]:
            continue
        hr = d["15M"].index[i].hour
        if not (cfg["session_start"] <= hr < cfg["session_end"]) and not (cfg["allowCrypto"] and sym == "BTCUSD"):
            continue
        e = mtf[j]
        if e["adx"] < cfg["minAdx"]:
            continue
        bias = int(htf["bias"][k]); eq = float(htf["eq"][k]); hatr = float(htf["atr"][k])
        t = int(ltf_times[i])
        choices = []
        for sd in (1, -1):
            sw = e["sweep_by_dir"][sd]; bos = e["bos_by_dir"][sd]
            if not sw or not bos: continue
            if not (0 <= bos[1] - sw[1] <= cfg["sweepLookback"]): continue
            if t - bos[4] > cfg["entryWindowBars"] * S.QH * 4: continue
            if cfg["A_htf"] and bias != sd: continue
            if cfg["A_disc"] and np.isfinite(eq) and ((sd == 1 and C[i] >= eq) or (sd == -1 and C[i] <= eq)): continue
            zones = [z for z in e["obs"] + e["fvgs"] if z[0] == sd and z[3] == bos[4]]
            if not zones: zones = [z for z in e["obs"] + e["fvgs"] if z[0] == sd]
            tol = cfg["zoneTol"] * e["atr"]
            m = next((z for z in zones if L[i] <= z[2] + tol and H[i] >= z[1] - tol), None)
            if not m: continue
            shift_ok = any(SH[q] == sd for q in range(max(0, i - cfg["ltfShiftWindow"]), i + 1))
            rng = H[i] - L[i]
            conf = (C[i] > O[i] and C[i] > L[i] + 0.55 * rng) if sd == 1 else (C[i] < O[i] and C[i] < H[i] - 0.55 * rng)
            if not (shift_ok or conf): continue
            choices.append(("A", sd, float(sw[2]), float(e["atr"]), cfg["rrA"]))
        if cfg["enableB"]:
            for sd in (1, -1):
                if bias != sd: continue
                if e["trend"] != 0 and e["trend"] != sd: continue
                z = next((z for z in htf["zones"] if z[0] == sd and
                          0 <= t - z[3] <= cfg["B_zoneAgeBars"] * S.QH * 4 and
                          L[i] <= z[2] + cfg["B_tol"] * hatr and H[i] >= z[1] - cfg["B_tol"] * hatr), None)
                if not z: continue
                if not any(SH[q] == sd for q in range(max(0, i - cfg["B_shiftWindow"]), i + 1)): continue
                choices.append(("B", sd, float(min(L[max(0, i - 6):i + 1].min(), z[1])), float(e["atr"]), cfg["rrB"]))
        if not choices:
            continue
        prio = {"A": 0, "B": 1}
        choices.sort(key=lambda x: prio[x[0]])
        setup, sd, ref_ext, matf, rr = choices[0]
        entry = float(O[i + 1])
        kk = cfg["ltfStopLookback"]
        ltf_ext = float(L[i - kk + 1:i + 1].min()) if sd == 1 else float(H[i - kk + 1:i + 1].max())
        raw = (min(ltf_ext, ref_ext) - cfg["stopBuf"] * matf) if sd == 1 else (max(ltf_ext, ref_ext) + cfg["stopBuf"] * matf)
        risk = abs(entry - raw)
        if not (cfg["minRiskAtr"] * matf <= risk <= cfg["maxStopAtr"] * matf):
            continue
        tp = entry + sd * rr * risk
        hit = None; mfe = 0.0
        for q in range(i + 1, min(n, i + 400)):
            fav = ((H[q] - entry) / risk) if sd == 1 else ((entry - L[q]) / risk)
            if fav > mfe: mfe = fav
            if sd == 1:
                if L[q] <= raw: hit = "SL"; break
                if H[q] >= tp: hit = "TP"; break
            else:
                if H[q] >= raw: hit = "SL"; break
                if L[q] <= tp: hit = "TP"; break
        if hit is None:
            continue
        trades.append(dict(sym=sym, dir=sd, setup=setup, time=str(d["15M"].index[i]),
                           r=(rr if hit == "TP" else -1.0), hit=hit, mfe=mfe,
                           risk_atr=risk / matf))
        last_bar = i
        daily[day] = daily.get(day, 0) + 1
        last_bar = max(last_bar, i)
        # separation: skip the next min_sep bars
        last_bar = i + min_sep - cfg["cooldownBars"] if min_sep > cfg["cooldownBars"] else i
    return trades


def summarize(trades, label=""):
    if not trades:
        return dict(label=label, n=0)
    n = len(trades)
    wins = [t for t in trades if t["r"] > 0]
    losses = [t for t in trades if t["r"] <= 0]
    gp = sum(t["r"] for t in wins); gl = -sum(t["r"] for t in losses)
    eq = 0; peak = 0; mdd = 0
    for t in trades:
        eq += t["r"]; peak = max(peak, eq); mdd = min(mdd, eq - peak)
    times = pd.to_datetime([t["time"] for t in trades])
    span = max((times.max() - times.min()).total_seconds() / 86400, 1)
    weeks = max(span / 7, 1)
    return dict(label=label, n=n, wr=round(100 * len(wins) / n, 1),
                pf=round(gp / gl, 2) if gl > 0 else 99.0,
                netR=round(sum(t["r"] for t in trades), 1), maxDD=round(mdd, 1),
                perWeek=round(n / weeks, 1),
                avgRiskAtr=round(np.mean([t["risk_atr"] for t in trades]), 2),
                days=round(span))


if __name__ == "__main__":
    cfg = dict(S.DEFAULTS)
    cfg.update(dailyCap=5, cooldownBars=8, minSeparationBars=8)
    allt = []
    per = {}
    for p in sorted(glob.glob(os.path.join(HIST, "*_15M.csv"))):
        sym = os.path.basename(p)[:-8]
        t = sim_symbol(sym, cfg)
        per[sym] = len(t)
        allt += t
    print("CANDIDATES:", summarize(allt, "raw"))
    print("per symbol:", {k: v for k, v in per.items() if v})

    # portfolio-level caps: 2/day, 10/week, rank A first then tighter stop
    def select(t):
        df = pd.DataFrame(t)
        df["ts"] = pd.to_datetime(df["time"])
        df["day"] = df["ts"].dt.date
        df["score"] = (df["setup"] == "A").astype(float) * 2 + (1.0 - df["risk_atr"] / 2.5)
        df = df.sort_values(["day", "score"], ascending=[True, False])
        sel = []; dc = defaultdict(int); wc = defaultdict(int)
        for _, r in df.iterrows():
            wk = r["ts"].isocalendar()[:2]
            if dc[r["day"]] >= 2 or wc[wk] >= 10:
                continue
            dc[r["day"]] += 1; wc[wk] += 1; sel.append(r.to_dict())
        return sel
    sel = select(allt)
    print("SELECTED 2/day 10/week:", summarize(sel, "selected"))
    by = defaultdict(list)
    for x in sel: by[x["setup"]].append(x)
    for k in sorted(by): print("  ", k, summarize(by[k], k))
    sel.sort(key=lambda x: x["time"])
    h = len(sel) // 2
    if h:
        print("H1:", summarize(sel[:h], "H1"))
        print("H2:", summarize(sel[h:], "H2"))
    # first-half / second-half per symbol by time midpoint
    if sel:
        tmin = pd.to_datetime(sel[0]["time"]); tmax = pd.to_datetime(sel[-1]["time"])
        mid = tmin + (tmax - tmin) / 2
        print("mid date:", mid)
