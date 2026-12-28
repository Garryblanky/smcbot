"""Market data: TradingView websocket bars + scanner quotes. No credentials."""
import json, random, string, time
from pathlib import Path
import pandas as pd, requests, websocket

WS_URL = "wss://data.tradingview.com/socket.io/websocket?from=chart&type=chrome"
SCANNER = {
    "forex": "https://scanner.tradingview.com/forex/scan",
    "cfd": "https://scanner.tradingview.com/cfd/scan",
    "crypto": "https://scanner.tradingview.com/crypto/scan",
}
HEADERS = ["Origin: https://www.tradingview.com",
           "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"]


def _sid(p):
    return p + "_" + "".join(random.choice(string.ascii_lowercase) for _ in range(8))


def _pack(method, params):
    raw = json.dumps({"m": method, "p": params}, separators=(",", ":"))
    return "~m~%d~m~%s" % (len(raw), raw)


def _frames(raw):
    for chunk in raw.split("~m~"):
        chunk = chunk.strip()
        if not chunk.startswith("{"):
            continue
        try:
            msg = json.loads(chunk)
        except Exception:
            continue
        if isinstance(msg, dict):
            yield msg


class DataFeed:
    def __init__(self, cache_dir, ttl=300):
        self.cache_dir = Path(cache_dir); self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl

    def fetch_bars(self, tv_symbol, interval, n_bars):
        # A TradingView reset mid-handshake (ConnectionResetError / OSError in
        # _send) used to escape and kill the caller's scan cycle, leaving the
        # scan loop stalled. Retry once on a fresh connection; if the second
        # attempt also fails the exception propagates and scanner.scan_all
        # records it as a per-symbol error.
        last = None
        for attempt in range(2):
            try:
                return self._fetch_bars_once(tv_symbol, interval, n_bars)
            except (ConnectionError, OSError) as e:
                last = e
                if attempt == 0:
                    time.sleep(1.5)
                    continue
        raise last

    def _fetch_bars_once(self, tv_symbol, interval, n_bars):
        ws = websocket.create_connection(WS_URL, timeout=25, header=HEADERS)
        cs, series = _sid("cs"), "s1"
        payloads = [
            ("set_auth_token", ["unauthorized_user_token"]),
            ("chart_create_session", [cs, ""]),
            ("resolve_symbol", [cs, "symbol_1",
              '={"symbol":"%s","adjustment":"splits","session":"regular"}' % tv_symbol]),
            ("create_series", [cs, series, series, "symbol_1", interval, n_bars]),
        ]
        # Note: the send loop stays inside the try so a reset socket is closed
        # by the finally below and never leaks a file descriptor.
        try:
            for m, p in payloads:
                ws.send(_pack(m, p)); time.sleep(0.12)
            collected = {}
            deadline = time.time() + 25
            while time.time() < deadline:
                try:
                    raw = ws.recv()
                except Exception:
                    break
                if raw.startswith("~h~"):
                    continue
                done = False
                for msg in _frames(raw):
                    if msg.get("m") == "timescale_update":
                        try:
                            node = msg["p"][1][series]
                            for item in node.get("s", []):
                                v = item.get("v")
                                if v and len(v) >= 6:
                                    collected[float(v[0])] = list(v[:6])
                        except Exception:
                            pass
                    elif msg.get("m") == "series_completed":
                        done = True
                if done and collected:
                    break
        finally:
            try: ws.close()
            except Exception: pass
        rows = [collected[k] for k in sorted(collected)]
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        if not df.empty:
            df["time"] = pd.to_datetime(df["ts"], unit="s", utc=True)
            df = df.set_index("time").drop(columns=["ts"])
        return df

    def bars(self, name, tv_symbol, interval, n_bars, force=False):
        path = self.cache_dir / ("%s_%s_%d.csv" % (name.strip(), interval, n_bars))
        if path.exists() and not force and (time.time() - path.stat().st_mtime) < self.ttl:
            df = pd.read_csv(path, index_col="time", parse_dates=True)
            if len(df) >= 20:
                return df
        df = self.fetch_bars(tv_symbol, interval, n_bars)
        if not df.empty:
            df.to_csv(path)
        return df

    def quotes(self, symbols):
        out = {}
        groups = {}
        for name, sym, market in symbols:
            groups.setdefault(market, []).append((name, sym))
        for market, members in groups.items():
            url = SCANNER.get(market)
            if not url:
                continue
            payload = {"symbols": {"tickers": [s for _, s in members], "query": {"types": []}},
                       "columns": ["close"]}
            try:
                r = requests.post(url, data=json.dumps(payload), timeout=15,
                    headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
                for row in r.json().get("data", []):
                    s, d = row.get("s"), row.get("d") or []
                    if d and d[0] is not None:
                        out[s] = float(d[0])
            except Exception:
                continue
        mapped = {}
        for name, sym, _ in symbols:
            if sym in out:
                mapped[name] = out[sym]
        return mapped
