"""SMC 3TF strategy engine (HTF 4H, MTF 1H, LTF 15M).

Ported from the validated research harness (smt_multisetup.py):
  - Setup A: 1H liquidity sweep -> same-direction BOS -> OB/FVG retest + LTF confirm -> target 5R
  - Setup B: 4H unmitigated zone retest + MTF trend intact + LTF CHoCH -> target 4R
No lookahead: a higher-TF bar only becomes visible at/after its close time.
"""
import numpy as np
import pandas as pd

NS = 3600_000_000_000
QH = 900_000_000_000

DEFAULTS = dict(
    sweepLookback=30, entryWindowBars=40, zoneTol=0.10, A_htf=True, A_disc=False,
    enableB=True, B_zoneAgeBars=240, B_tol=0.15, B_shiftWindow=8,
    ltfShiftWindow=8, ltfStopLookback=6, stopBuf=0.05, minRiskAtr=0.35, maxStopAtr=2.5,
    rrA=5.0, rrB=4.0, cooldownBars=8, minSeparationBars=8, minAdx=18.0,
    session_start=7, session_end=17, allowCrypto=True,
)


def ema(s, n):
    return pd.Series(s).ewm(span=n, adjust=False).mean().values


def atr_wilder(h, l, c, n=14):
    pc = np.concatenate(([c[0]], c[:-1]))
    tr = np.maximum(np.maximum(h - l, np.abs(h - pc)), np.abs(l - pc))
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().values


def adx_wilder(h, l, c, n=14):
    up = np.concatenate(([0.0], np.diff(h)))
    dn = np.concatenate(([0.0], -np.diff(l)))
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    a = atr_wilder(h, l, c, n)
    pdi = 100 * pd.Series(pdm).ewm(alpha=1 / n, adjust=False).mean().values / np.where(a > 0, a, np.nan)
    mdi = 100 * pd.Series(mdm).ewm(alpha=1 / n, adjust=False).mean().values / np.where(a > 0, a, np.nan)
    dx = 100 * np.abs(pdi - mdi) / np.where((pdi + mdi) > 0, pdi + mdi, np.nan)
    return pd.Series(dx).ewm(alpha=1 / n, adjust=False).mean().values


def pivots(h, l, pl=3, pr=3):
    n = len(h)
    out = {}
    for i in range(pl + pr, n - 1):
        ev = []
        if np.all(h[i] >= h[i - pr:i]) and np.all(h[i] > h[i + 1:i + pr + 1]):
            ev.append(('H', float(h[i]), i - pr))
        if np.all(l[i] <= l[i - pr:i]) and np.all(l[i] < l[i + 1:i + pr + 1]):
            ev.append(('L', float(l[i]), i - pr))
        if ev:
            out[i] = ev
    return out


def htf_full(df):
    """4H context: bias, ADX direction, dealing-range equilibrium, zones."""
    h, l, c, o = (df[k].values for k in ('high', 'low', 'close', 'open'))
    a = atr_wilder(h, l, c, 14)
    adx = adx_wilder(h, l, c, 14)
    e50, e200 = ema(c, 50), ema(c, 200)
    bias = np.where(e50 > e200, 1, -1)
    direction = np.where((e50 > e200) & (adx >= 18), 1, np.where((e50 < e200) & (adx >= 18), -1, 0))
    hi = pd.Series(h).rolling(50, min_periods=20).max().values
    lo = pd.Series(l).rolling(50, min_periods=20).min().values
    eq = (hi + lo) / 2
    pc = pivots(h, l, 3, 3)
    last_ph = last_pl = None
    hb = lb = False
    trend = 0
    zones = []
    recent_h, recent_l = [], []
    times = df.index.values.astype('datetime64[ns]').astype('int64')
    close_times = times + 4 * NS
    for i in range(60, len(c)):
        for kind, price, pbar in pc.get(i, []):
            if kind == 'H':
                if last_ph is None or pbar >= last_ph[0]:
                    last_ph = (pbar, price); hb = False
                recent_h.append((pbar, price))
            else:
                if last_pl is None or pbar >= last_pl[0]:
                    last_pl = (pbar, price); lb = False
                recent_l.append((pbar, price))
        recent_h = [x for x in recent_h if i - x[0] <= 60]
        recent_l = [x for x in recent_l if i - x[0] <= 60]
        bb = be = False
        if last_ph and not hb and c[i] > last_ph[1] and last_ph[0] < i:
            bb = trend != 1; trend = 1; hb = True; lb = False
        elif last_pl and not lb and c[i] < last_pl[1] and last_pl[0] < i:
            be = trend != -1; trend = -1; lb = True; hb = False
        if bb or be:
            d = 1 if bb else -1
            for j in range(i - 1, max(i - 10, 60), -1):
                if (d == 1 and c[j] < o[j]) or (d == -1 and c[j] > o[j]):
                    zones.append((d, float(l[j]), float(h[j]), times[i]))
                    break
        if i >= 2:
            if l[i] > h[i - 2] and l[i] - h[i - 2] <= 2.5 * a[i]:
                zones.append((1, float(h[i - 2]), float(l[i]), times[i]))
            if h[i] < l[i - 2] and l[i - 2] - h[i] <= 2.5 * a[i]:
                zones.append((-1, float(h[i]), float(l[i - 2]), times[i]))
    return dict(close_times=close_times, bias=bias, dir=direction, eq=eq, atr=a,
                adx=adx, zones=zones, times=times, e50=e50, e200=e200, trend=trend)


def mtf_full(df, htf):
    """1H structure: sweep / BOS / OB / FVG per direction."""
    h, l, c, o = (df[k].values for k in ('high', 'low', 'close', 'open'))
    n = len(c)
    a = atr_wilder(h, l, c, 14)
    adx = adx_wilder(h, l, c, 14)
    pc = pivots(h, l, 3, 3)
    times = df.index.values.astype('datetime64[ns]').astype('int64')
    close_times = times + NS
    hi = np.searchsorted(htf['close_times'], times, side='right') - 1
    h_bias = np.where(hi >= 0, htf['bias'][np.maximum(hi, 0)], 0)
    h_dir = np.where(hi >= 0, htf['dir'][np.maximum(hi, 0)], 0)
    h_eq = np.where(hi >= 0, htf['eq'][np.maximum(hi, 0)], np.nan)
    last_ph = last_pl = None
    hb = lb = False
    trend = 0
    recent_h, recent_l = [], []
    obs, fvgs = [], []
    last_bos_by_dir = {1: None, -1: None}
    last_sweep_by_dir = {1: None, -1: None}
    events = []
    for i in range(60, n - 1):
        ai = a[i]
        if not np.isfinite(ai) or ai <= 0:
            continue
        for kind, price, pbar in pc.get(i, []):
            if kind == 'H':
                if last_ph is None or pbar >= last_ph[0]:
                    last_ph = (pbar, price); hb = False
                recent_h.append((pbar, price))
            else:
                if last_pl is None or pbar >= last_pl[0]:
                    last_pl = (pbar, price); lb = False
                recent_l.append((pbar, price))
        recent_h = [x for x in recent_h if i - x[0] <= 80]
        recent_l = [x for x in recent_l if i - x[0] <= 80]
        bb = be = False
        if last_ph and not hb and c[i] > last_ph[1] and last_ph[0] < i:
            bb = trend != 1; trend = 1; hb = True; lb = False
        elif last_pl and not lb and c[i] < last_pl[1] and last_pl[0] < i:
            be = trend != -1; trend = -1; lb = True; hb = False
        if bb or be:
            d = 1 if bb else -1
            for j in range(i - 1, max(i - 12, 60), -1):
                if (d == 1 and c[j] < o[j]) or (d == -1 and c[j] > o[j]):
                    obs.append((d, float(l[j]), float(h[j]), times[i]))
                    last_bos_by_dir[d] = (d, i, float(l[j]), float(h[j]), times[i])
                    break
        if i >= 2:
            if l[i] > h[i - 2] and l[i] - h[i - 2] <= 3.0 * ai:
                fvgs.append((1, float(h[i - 2]), float(l[i]), times[i]))
            if h[i] < l[i - 2] and l[i - 2] - h[i] <= 3.0 * ai:
                fvgs.append((-1, float(h[i]), float(l[i - 2]), times[i]))

        def alive(z, _i=i, _c=c):
            d, b, t, born = z
            if times[_i] - born > 40 * NS: return False
            if d == 1 and _c[_i] < b: return False
            if d == -1 and _c[_i] > t: return False
            return True
        obs = [z for z in obs if alive(z)]
        fvgs = [z for z in fvgs if alive(z)]
        sw = None
        if recent_l:
            lvl = min(p[1] for p in recent_l[-3:])
            if l[i] < lvl - 0.05 * ai and c[i] > lvl:
                sw = (1, i, float(l[i]), 'swing', times[i])
        if recent_h and sw is None:
            lvl = max(p[1] for p in recent_h[-3:])
            if h[i] > lvl + 0.05 * ai and c[i] < lvl:
                sw = (-1, i, float(h[i]), 'swing', times[i])
        if sw:
            last_sweep_by_dir[sw[0]] = sw
        events.append(dict(
            i=i, time=times[i], close_time=close_times[i], atr=ai, adx=adx[i],
            h_bias=int(h_bias[i]), h_dir=int(h_dir[i]), h_eq=h_eq[i], trend=trend,
            sweep_by_dir=last_sweep_by_dir.copy(), bos_by_dir=last_bos_by_dir.copy(),
            obs=list(obs), fvgs=list(fvgs),
        ))
    return events


def ltf_prepare(df):
    h, l, c, o = (df[k].values for k in ('high', 'low', 'close', 'open'))
    a = atr_wilder(h, l, c, 14)
    pc = pivots(h, l, 3, 3)
    last_ph = last_pl = None
    hb = lb = False
    trend = 0
    shift = np.zeros(len(c), dtype=int)
    for i in range(30, len(c)):
        for kind, price, pbar in pc.get(i, []):
            if kind == 'H':
                if last_ph is None or pbar >= last_ph[0]: last_ph = (pbar, price); hb = False
            else:
                if last_pl is None or pbar >= last_pl[0]: last_pl = (pbar, price); lb = False
        if last_ph and not hb and c[i] > last_ph[1] and last_ph[0] < i:
            if trend != 1: shift[i] = 1
            trend = 1; hb = True; lb = False
        elif last_pl and not lb and c[i] < last_pl[1] and last_pl[0] < i:
            if trend != -1: shift[i] = -1
            trend = -1; lb = True; hb = False
    return dict(h=h, l=l, c=c, o=o, atr=a, shift=shift, pivots=pc)


def _round(p):
    """Round price to a sensible tick size."""
    if p >= 1000: return round(p, 2)
    if p >= 100: return round(p, 3)
    if p >= 10: return round(p, 4)
    return round(p, 5)


def analyze(df4h, df1h, df15, sym, cfg=None):
    """Run the full 3TF analysis and return (signals, context).

    Only the latest 15M bar can emit a signal (bar closes at most recent).
    Returns dict with signal info or None, plus context for dashboard/debug.
    """
    c = dict(DEFAULTS)
    if cfg:
        c.update(cfg)
    htf = htf_full(df4h)
    mtf = mtf_full(df1h, htf)
    ltf = ltf_prepare(df15)
    H, L, C, O, SH = ltf['h'], ltf['l'], ltf['c'], ltf['o'], ltf['shift']
    n = len(C)
    if n < 100 or not mtf:
        return None, None
    ltf_times = df15.index.values.astype('datetime64[ns]').astype('int64')
    mtf_times = np.array([e['close_time'] for e in mtf], dtype='int64')
    i = n - 1
    j = np.searchsorted(mtf_times, ltf_times[i], side='right') - 1
    k = np.searchsorted(htf['close_times'], ltf_times[i], side='right') - 1
    if j < 0 or k < 0:
        return None, None
    e = mtf[j]
    bias = int(htf['bias'][k])
    eq = float(htf['eq'][k])
    hatr = float(htf['atr'][k])
    t = int(ltf_times[i])
    ctx = dict(time=str(df15.index[i]), bias=bias, eq=_round(eq), atr=_round(e['atr']),
               adx=round(float(e['adx']), 1), mtf_trend=int(e['trend']),
               htf_dir=int(htf['dir'][k]))

    # session gate (UTC hour)
    hr = df15.index[i].hour
    in_session = (c['session_start'] <= hr < c['session_end']) or (c['allowCrypto'] and sym == 'BTCUSD')
    ctx['session_ok'] = bool(in_session)

    # MTF ADX gate
    if float(e['adx']) < c['minAdx']:
        ctx['reason'] = 'ADX below %s' % c['minAdx']
        return None, ctx
    if not in_session:
        ctx['reason'] = 'outside session (%02d-%02d UTC)' % (c['session_start'], c['session_end'])
        return None, ctx

    def ltf_shift_ok(sd):
        return any(SH[q] == sd for q in range(max(0, i - c['ltfShiftWindow']), i + 1))

    def conf_candle(sd):
        rng = H[i] - L[i]
        if sd == 1:
            return C[i] > O[i] and C[i] > L[i] + 0.55 * rng
        return C[i] < O[i] and C[i] < H[i] - 0.55 * rng

    choices = []

    # ---------------- Setup A: MTF sweep -> BOS -> OB/FVG retest ----------------
    for sd in (1, -1):
        sw = e['sweep_by_dir'][sd]; bos = e['bos_by_dir'][sd]
        if not sw or not bos:
            continue
        if not (0 <= bos[1] - sw[1] <= c['sweepLookback']):
            continue
        if t - bos[4] > c['entryWindowBars'] * QH * 4:
            continue
        if c['A_htf'] and bias != sd:
            continue
        if c['A_disc'] and np.isfinite(eq) and ((sd == 1 and C[i] >= eq) or (sd == -1 and C[i] <= eq)):
            continue
        zones = [z for z in e['obs'] + e['fvgs'] if z[0] == sd and z[3] == bos[4]]
        if not zones:
            zones = [z for z in e['obs'] + e['fvgs'] if z[0] == sd]
        tol = c['zoneTol'] * e['atr']
        m = next((z for z in zones if L[i] <= z[2] + tol and H[i] >= z[1] - tol), None)
        if not m:
            continue
        if not (ltf_shift_ok(sd) or conf_candle(sd)):
            continue
        choices.append(dict(setup='A', dir=sd, ref_ext=float(sw[2]), matf=float(e['atr']),
                            rr=c['rrA'], zone=[_round(m[1]), _round(m[2])],
                            sweep_price=_round(float(sw[2])), bos_time=str(pd.to_datetime(bos[4], unit='ns', utc=True))))

    # ---------------- Setup B: HTF zone retest + LTF CHoCH ----------------
    if c['enableB']:
        for sd in (1, -1):
            if bias != sd:
                continue
            if e['trend'] != 0 and e['trend'] != sd:
                continue
            z = next((z for z in htf['zones'] if z[0] == sd and
                      0 <= t - z[3] <= c['B_zoneAgeBars'] * QH * 4 and
                      L[i] <= z[2] + c['B_tol'] * hatr and H[i] >= z[1] - c['B_tol'] * hatr), None)
            if not z:
                continue
            if not ltf_shift_ok(sd):
                continue
            choices.append(dict(setup='B', dir=sd,
                                ref_ext=float(min(L[max(0, i - 6):i + 1].min(), z[1])),
                                matf=float(e['atr']), rr=c['rrB'],
                                zone=[_round(z[1]), _round(z[2])], sweep_price=None, bos_time=None))

    if not choices:
        ctx['reason'] = 'no qualified setup'
        return None, ctx

    prio = {'A': 0, 'B': 1}
    choices.sort(key=lambda x: prio[x['setup']])
    ch = choices[0]
    sd = ch['dir']; matf = ch['matf']
    entry = float(C[i])  # signal price = close of trigger bar; execution at next open
    kk = c['ltfStopLookback']
    ltf_ext = float(L[max(0, i - kk + 1):i + 1].min()) if sd == 1 else float(H[max(0, i - kk + 1):i + 1].max())
    raw = (min(ltf_ext, ch['ref_ext']) - c['stopBuf'] * matf) if sd == 1 else (max(ltf_ext, ch['ref_ext']) + c['stopBuf'] * matf)
    risk = abs(entry - raw)
    if not (c['minRiskAtr'] * matf <= risk <= c['maxStopAtr'] * matf):
        ctx['reason'] = 'stop distance %.2f ATR outside band' % (risk / matf if matf else 0)
        return None, ctx
    stop = raw
    tp = entry + sd * ch['rr'] * risk
    sig = dict(sym=sym, setup=ch['setup'], dir=sd, price=_round(entry), stop=_round(stop),
               tp=_round(tp), rr=ch['rr'], risk_atr=round(risk / matf, 2),
               risk=round(risk, 5), zone=ch['zone'], sweep_price=ch['sweep_price'],
               time=ctx['time'], signal_bar=int(i), adx=ctx['adx'], bias=bias,
               eq=ctx['eq'])
    return sig, ctx
