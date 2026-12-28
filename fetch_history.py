import sys, time, os
sys.path.insert(0, os.path.expanduser("~/smcbot"))
from datafeed import DataFeed
from config import SYMBOLS
df = DataFeed(os.path.expanduser("~/smcbot/state/cache"), ttl=0)
out = os.path.expanduser("~/smcbot/state/history")
os.makedirs(out, exist_ok=True)
for name, sym, market in SYMBOLS:
    for interval, label, n in [("15", "15M", 5000), ("1H", "1H", 2000), ("240", "4H", 1500)]:
        p = os.path.join(out, "%s_%s.csv" % (name, label))
        if os.path.exists(p) and os.path.getsize(p) > 1000:
            continue
        t0 = time.time()
        d = df.fetch_bars(sym, interval, n)
        if len(d):
            d.to_csv(p)
            print(name, label, len(d), "%.1fs" % (time.time() - t0), str(d.index[0])[:16], "->", str(d.index[-1])[:16], flush=True)
        else:
            print(name, label, "EMPTY", flush=True)
        time.sleep(0.3)
