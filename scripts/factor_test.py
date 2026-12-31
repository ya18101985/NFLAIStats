"""Usage: factor_test.py   (about 15 minutes the first time; results in the 2026-12-31 commit message)

Do rain, snow, cold or rest days make the model's prop predictions more accurate?
1. Walk-forward predictions (same as scripts/backtest.py, now also with each game's real wind) for
   2024-25 weeks 5-18 and 2026 weeks 5-17, saved with each game's weather and rest.
2. For each factor and stat group, fit a small adjustment logit(p') = logit(p) + b*factor on 2024-25
   only, then score it on 2026 (never seen). A factor earns its place only if 2026 gets more accurate."""
import sys, pickle, os
from pathlib import Path
import numpy as np, pandas as pd
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from nfai import data as D
from nfai.model import GameContext, Model
OUT = str(ROOT / "data" / "factor_preds.pkl")   # cached predictions; delete to rebuild
TH = {"receptions": [2, 3, 4, 5, 6, 7], "receiving_yards": [20, 30, 40, 50, 60, 70, 80, 90],
      "rushing_yards": [30, 40, 50, 60, 70, 80, 90], "carries": [10, 12, 15, 18],
      "passing_yards": [175, 200, 225, 250, 275, 300], "attempts": [28, 31, 34, 37, 40],
      "completions": [18, 20, 22, 24, 26], "passing_tds": [1, 2, 3]}
if not os.path.exists(OUT):
    sched = D.schedule()
    rows = []
    for season, weeks in ((2024, range(5, 19)), (2025, range(5, 19)), (2026, range(5, 18))):
        D.refresh(season=season, names=["stats", "pbp", "snaps"])
        wx = D.plays(season)[["game_id", "weather"]].drop_duplicates("game_id").set_index("game_id").weather.fillna("").str.lower()
        actual_all = D.player_weeks(season)
        for week in weeks:
            games = sched[(sched.season == season) & (sched.game_type == "REG") & (sched.week == week)]
            if games.empty or games.result.isna().all():
                continue
            m = Model(season, before_week=week)
            actual = actual_all[actual_all.week == week]
            for g in games.itertuples():
                dome = g.roof in ("dome", "closed")
                w = "" if dome else wx.get(g.game_id, "")
                rain = int(any(x in w for x in ("rain", "shower", "drizzle", "storm")))
                snow = int(any(x in w for x in ("snow", "flurr", "sleet")))
                temp = np.nan if dome or pd.isna(g.temp) else float(g.temp)
                wind = 0.0 if dome or pd.isna(g.wind) else float(g.wind)
                for team, opp, sign, rest, orest in ((g.home_team, g.away_team, 1, g.home_rest, g.away_rest),
                                                     (g.away_team, g.home_team, -1, g.away_rest, g.home_rest)):
                    ctx = GameContext(team, opp, spread=sign * g.spread_line, total=g.total_line, wind_mph=wind, dome=dome)
                    players = [m.player(n, team) for n in actual[actual.team == team].player_display_name]
                    players = [p for p in players if m.eligible(p)]
                    if not players:
                        continue
                    sims = m.simulate(ctx, players, n=4000, seed=week)
                    for pl in players:
                        a = actual[(actual.player_display_name == pl.name) & (actual.team == team)].iloc[0]
                        for stat, draws in sims[pl.name].items():
                            for t in TH.get(stat, []):
                                rows.append((season, week, pl.pos, stat, t, (draws >= t).mean(), float(a[stat] >= t),
                                             rain, snow, temp, wind, dome, rest, orest))
            print(season, week, len(rows), flush=True)
    pickle.dump(pd.DataFrame(rows, columns=["season", "week", "pos", "stat", "thr", "p", "hit", "rain", "snow", "temp",
                                            "wind", "dome", "rest", "orest"]), open(OUT, "wb"))
r = pickle.load(open(OUT, "rb"))
r = r[(r.p > 0.05) & (r.p < 0.95)].copy()
group = {"receptions": "catching", "receiving_yards": "catching", "rushing_yards": "running", "carries": "running",
         "passing_yards": "passing", "attempts": "passing", "completions": "passing", "passing_tds": "passing"}
r["grp"] = r.stat.map(group)
r["lp"] = np.log(r.p / (1 - r.p))
r["cold"] = ((r.temp < 32) & r.temp.notna()).astype(int)
r["short_week"] = (r.rest <= 5).astype(int)
r["off_bye"] = (r.rest >= 10).astype(int)
r["rest_edge"] = np.clip(r.rest - r.orest, -7, 7) / 7
train, test = r[r.season < 2026], r[r.season == 2026]
def brier(p, y): return float(((p - y) ** 2).mean())
def fit_b(d, f):
    best, bb = 1e9, 0.0
    for b in np.linspace(-0.6, 0.6, 121):
        s = brier(1 / (1 + np.exp(-(d.lp + b * d[f]))), d.hit)
        if s < best: best, bb = s, b
    return bb
print(f"\n{len(train)} training predictions (2024-25), {len(test)} test predictions (2026)")
print(f"games with rain: {r.drop_duplicates(['season','week','rain','temp','wind']).rain.sum()} rows-level rain share {r.rain.mean():.3f}, "
      f"snow {r.snow.mean():.3f}, below freezing {r.cold.mean():.3f}, short week {r.short_week.mean():.3f}, off bye {r.off_bye.mean():.3f}")
print(f"\nBaseline Brier on 2026: {brier(test.p, test.hit):.5f} (lower is better)\n")
print(f"{'factor':12} {'group':9} {'n factor (train/test)':>22} {'b (fit 24-25)':>14} {'2026 Brier change':>18}  in-sample hit-p gap")
for f in ("rain", "snow", "cold", "short_week", "off_bye", "rest_edge"):
    for gname in ("passing", "catching", "running"):
        tr, te = train[train.grp == gname], test[test.grp == gname]
        nf_tr, nf_te = int((tr[f] != 0).sum()), int((te[f] != 0).sum())
        if nf_tr < 200:
            print(f"{f:12} {gname:9} {nf_tr:>10}/{nf_te:<11} {'too few':>14}")
            continue
        b = fit_b(tr, f)
        base = brier(te.p, te.hit)
        new = brier(1 / (1 + np.exp(-(te.lp + b * te[f]))), te.hit)
        gap = (tr[tr[f] != 0].hit - tr[tr[f] != 0].p).mean()
        print(f"{f:12} {gname:9} {nf_tr:>10}/{nf_te:<11} {b:>+14.2f} {new - base:>+18.6f}  {gap:+.3f}")
