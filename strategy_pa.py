"""Price-action + multi-indicator confluence strategy (PA3).

Requirement: 1:3 R:R, ~40% win rate. Backtested on 10 symbols, 15M bars.

Confluence stack (every layer must agree):
  4H  trend filter : ADX(14) >= 28 AND RSI(14) >= 56 AND EMA50 slope >= 0.2 ATR/3 bars
  1H  alignment    : EMA20 > EMA50 AND RSI(14) >= 55 AND ADX(14) >= 25
  15M trigger      : EMA9 > EMA21, bullish candle, RSI(14) >= 45,
                     MACD(12,26,9) histogram rising, price within 2 ATR of EMA9,
                     volume >= 1.0 x 20-bar average
  entry            : next 15M bar open
  stop             : swing low/high of last 6 bars - 0.15 ATR
  target           : entry + 3 x risk
  management       : stop moves to breakeven once +1R is seen (optional, on by default)
  time exit        : close at market after 168 bars (42 h) if neither level hit

No lookahead: higher-timeframe values are read only from bars that have CLOSED
at or before the 15M signal bar.
"""
import numpy as np
import pandas as pd

DEFAULTS = dict(
    # 4H
    h_adx_min=28.0, h_rsi_long=56.0, h_slope_min=0.2,
    # 1H
    m_rsi_long=55.0, m_adx_min=25.0,
    # 15M trigger
    t_rsi_long=45.0, t_pullback=2.0, vol_ratio_min=1.0,
    # risk / exits
    rr=3.0, stop_lookback=6, swing_buf=0.15, min_stop_atr=0.35, max_stop_atr=2.5,
    be_at=1.0, max_hold=168, cooldown_bars=8,
    # session (UTC)
    session_start=7, session_end=17, allow_crypto_24h=True,
)


def _ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def _rma(x, n):
    return pd.Series(x).ewm(alpha=1.0 / n, adjust=False).mean().to_numpy()


def _atr(h, l, c, n=14):
    pc = np.concatenate(([c[0]], c[:-1]))
    tr = np.maximum(np.maximum(h - l, np.abs(h - pc)), np.abs(l - pc))
    return _rma(tr, n)


def _rsi(c, n=14):
    d = np.diff(c, prepend=c[0])
    ag = _rma(np.where(d > 0, d, 0.0), n)
    al = _rma(np.where(d < 0, -d, 0.0), n)
    rs = np.where(al > 0, ag / np.where(al > 0, al, 1.0), 1e9)
    return 100.0 - 100.0 / (1.0 + rs)


def _adx(h, l, c, n=14):
    up = np.diff(h, prepend=h[0])
    dn = -np.diff(l, prepend=l[0])
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    pc = np.concatenate(([c[0]], c[:-1]))
    tr = np.maximum(np.maximum(h - l, np.abs(h - pc)), np.abs(l - pc))
    a = _rma(tr, n)
    pdi = 100.0 * _rma(pdm, n) / np.where(a > 0, a, 1e9)
    mdi = 100.0 * _rma(mdm, n) / np.where(a > 0, a, 1e9)
    dx = 100.0 * np.abs(pdi - mdi) / np.where((pdi + mdi) > 0, pdi + mdi, 1e9)
    return _rma(dx, n)


def _macd(c, f=12, s=26, sig=9):
    line = _ema(c, f) - _ema(c, s)
    return line - _ema(line, sig)


def prepare(dfs):
    """dfs: {"4H": df, "1H": df, "15M": df} (OHLCV, UTC-indexed). Returns arrays."""
    d4, d1, d15 = dfs["4H"], dfs["1H"], dfs["15M"]
    out = {}
    h4, l4, c4 = d4["high"].to_numpy(), d4["low"].to_numpy(), d4["close"].to_numpy()
    a4 = _atr(h4, l4, c4)
    e50 = _ema(c4, 50)
    slope4 = np.zeros(len(c4))
    for i in range(3, len(c4)):
        slope4[i] = (e50[i] - e50[i - 3]) / a4[i] if a4[i] > 0 else 0.0
    out["4H"] = dict(adx=_adx(h4, l4, c4), rsi=_rsi(c4), slope=slope4)
    h1, l1, c1 = d1["high"].to_numpy(), d1["low"].to_numpy(), d1["close"].to_numpy()
    out["1H"] = dict(adx=_adx(h1, l1, c1), rsi=_rsi(c1),
                     ema20=_ema(c1, 20), ema50=_ema(c1, 50))
    h, l, c = d15["high"].to_numpy(), d15["low"].to_numpy(), d15["close"].to_numpy()
    v = d15["volume"].to_numpy() if "volume" in d15 else np.zeros(len(c))
    a = _atr(h, l, c)
    hist = _macd(c)
    vol_n = pd.Series(v).rolling(20).mean().to_numpy()
    out["15M"] = dict(h=h, l=l, c=c, o=d15["open"].to_numpy(), atr=a,
                      ema9=_ema(c, 9), ema21=_ema(c, 21), rsi=_rsi(c), hist=hist,
                      vratio=v / np.where(vol_n > 0, vol_n, 1e9),
                      sw_lo=pd.Series(l).rolling(6).min().to_numpy(),
                      sw_hi=pd.Series(h).rolling(6).max().to_numpy())
    # bar-closed index maps
    t15 = d15.index.values.astype("datetime64[ns]").astype("int64")
    for tf, key in (("4H", "i4"), ("1H", "i1")):
        th = dfs[tf].index.values.astype("datetime64[ns]").astype("int64")
        step = int(np.median(np.diff(th))) if len(th) > 1 else 0
        out[key] = np.searchsorted(th + step, t15, side="right") - 1
    return out


def analyze(dfs, sym="", cfg=None):
    """Return the latest-bar signal dict or None.

    dict(dir, entry, stop, target, rr, why, at) for the last closed 15M bar.
    """
    c = dict(DEFAULTS)
    if cfg:
        c.update(cfg)
    P = prepare(dfs)
    I4, I1, I15 = P["4H"], P["1H"], P["15M"]
    n = len(I15["c"])
    i = n - 1                      # last closed 15M bar (entry at the next open)
    k4, k1 = int(P["i4"][i]), int(P["i1"][i])
    if i < 60 or k4 < 0 or k1 < 0:
        return None
    t = dfs["15M"].index[i]
    hr = t.hour
    if not (c["session_start"] <= hr < c["session_end"]):
        if not (c["allow_crypto_24h"] and sym == "BTCUSD"):
            return None
    if sym != "BTCUSD" and t.dayofweek >= 5:
        return None
    atr = I15["atr"][i]
    if not np.isfinite(atr) or atr <= 0:
        return None

    # 4H trend
    up4 = (I4["adx"][k4] >= c["h_adx_min"] and I4["rsi"][k4] >= c["h_rsi_long"]
           and I4["slope"][k4] >= c["h_slope_min"])
    dn4 = (I4["adx"][k4] >= c["h_adx_min"] and I4["rsi"][k4] <= 100 - c["h_rsi_long"]
           and I4["slope"][k4] <= -c["h_slope_min"])
    # 1H alignment
    up1 = (I1["ema20"][k1] > I1["ema50"][k1] and I1["rsi"][k1] >= c["m_rsi_long"]
           and I1["adx"][k1] >= c["m_adx_min"])
    dn1 = (I1["ema20"][k1] < I1["ema50"][k1] and I1["rsi"][k1] <= 100 - c["m_rsi_long"]
           and I1["adx"][k1] >= c["m_adx_min"])
    # 15M trigger
    ext = (I15["c"][i] - I15["ema9"][i]) / atr
    vol_ok = I15["vratio"][i] >= c["vol_ratio_min"]
    t_up = (I15["ema9"][i] > I15["ema21"][i] and I15["c"][i] > I15["o"][i]
            and I15["rsi"][i] >= c["t_rsi_long"]
            and I15["hist"][i] > I15["hist"][i - 1]
            and -c["t_pullback"] <= ext <= c["t_pullback"] and vol_ok)
    t_dn = (I15["ema9"][i] < I15["ema21"][i] and I15["c"][i] < I15["o"][i]
            and I15["rsi"][i] <= 100 - c["t_rsi_long"]
            and I15["hist"][i] < I15["hist"][i - 1]
            and -c["t_pullback"] <= -ext <= c["t_pullback"] and vol_ok)
    sd = 1 if (up4 and up1 and t_up) else (-1 if (dn4 and dn1 and t_dn) else 0)
    if sd == 0:
        return None
    # entry references the signal-bar close; the live scanner fills at the next open
    entry = float(I15["c"][i])
    stop = float(I15["sw_lo"][i] - c["swing_buf"] * atr) if sd == 1 else float(I15["sw_hi"][i] + c["swing_buf"] * atr)
    risk = abs(entry - stop)
    if risk <= 0 or not (c["min_stop_atr"] * atr <= risk <= c["max_stop_atr"] * atr):
        return None
    target = entry + sd * c["rr"] * risk
    why = ("4H ADX %.0f RSI %.0f slope %.2f | 1H RSI %.0f ADX %.0f | 15M RSI %.0f MACD hist rising, "
           "vol %.1fx" % (I4["adx"][k4], I4["rsi"][k4], I4["slope"][k4], I1["rsi"][k1],
                          I1["adx"][k1], I15["rsi"][i], I15["vratio"][i]))
    return dict(dir=sd, entry=round(entry, 6), stop=round(stop, 6), target=round(target, 6),
                rr=c["rr"], risk=risk, atr=atr, why=why, at=str(t))
