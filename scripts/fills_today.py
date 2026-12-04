"""Read-only: today's Kalshi fills and resting orders, to compare with the dashboard."""
import datetime as dt, sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nfai.kalshi import Kalshi
k = Kalshi()
PT = ZoneInfo("America/Los_Angeles")
start = dt.datetime.now(PT).replace(hour=0, minute=0, second=0, microsecond=0)
agg = defaultdict(lambda: [0.0, 0.0, set()])
for x in k.fills(min_ts=int(start.timestamp())):
    key = (x["ticker"], x["side"], x.get("action", "buy"))
    n = float(x["count_fp"]); p = float(x[f"{x['side']}_price_dollars"])
    agg[key][0] += n; agg[key][1] += n * p; agg[key][2].add(x["created_time"][11:16])
print(f"FILLS since {start:%Y-%m-%d} PT: {len(agg)} ticker/side groups")
for (t, s, a), (n, c, ts) in sorted(agg.items()):
    print(f"  {a:4} {s:3} {n:8.2f} @ {c/n:.3f}  {t}  (UTC {min(ts)})")
print("RESTING ORDERS")
for o in k.orders(status="resting"):
    print(f"  {o.get('action')} {o.get('side')} {o.get('remaining_count_fp', o.get('remaining_count'))} @ {o.get('yes_price_dollars')} {o['ticker']}")
