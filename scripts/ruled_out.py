"""Dry run: price the props the depth-chart / sanity checks skipped. Places nothing."""
import datetime as dt, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nfai import odds, picks as P, slate
from nfai.kalshi import Kalshi
from nfai.model import Model
NAMES = {"Xavier Smith", "Tutu Atwell", "Kyren Williams", "Blake Corum", "Emmett Johnson", "Kenneth Walker III", "Travis Kelce"}
date = dt.date.fromisoformat(sys.argv[1])
k = Kalshi()
games = slate.games_on(date, k)
m = Model(week=max((g.week for g in games if g.week), default=None))
m.depth_problem = lambda pl: None
P.SANITY_REL = 99.0
P.SANITY_ABS = {s: 1e9 for s in list(getattr(P, "SANITY_ABS", {}))}
for g in games:
    c, f = P.game_candidates(m, g, slate.prop_markets(g, k), odds.game_lines(g.away, g.home) if odds.available() else None)
    c = [x for x in c if x.player in NAMES]
    print(f"{g.code}: {len(c)} priced sides for the skipped players")
    for x in sorted(c, key=lambda x: -x.ev):
        if x.ev < -0.03: continue
        bk = f"books {x.p_book:.2f}" if x.p_book is not None else "no books"
        print(f"  {x.title:48} {x.outcome.upper():3} @{x.price*100:3.0f}c  p={x.p:.2f}  EV {x.ev*100:5.1f}c  model {x.p_model:.2f}  {bk}")
