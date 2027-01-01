"""Halftime live bets (user's request, 2026-12-31; experimental, runs only when the Bets workflow is
started with halftime=true). At halftime it reads the first-half box score, updates each player's
usage toward what he actually got in the first half (the "hot hand" that carries over is role, not
efficiency, so yards per catch/carry stay at the pregame level), sets the second-half game script
from the score (trailing teams throw more), simulates the second half, and prices Kalshi's full-game
props as first-half stat + second-half simulation. Small and capped: at most MAX_BETS bets, each at
most MAX_PER_BET, total at most min(BUDGET_SHARE of free cash, MAX_TOTAL). Orders expire in 8 minutes.

Usage: halftime.py [--live] [--now]   (--now: don't wait for halftime; testing only, never with --live)"""

import argparse
import datetime as dt
import os
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from nfai import picks as P, slate  # noqa: E402
from nfai.execute import Ledger, place_singles  # noqa: E402
from nfai.kalshi import Kalshi  # noqa: E402
from nfai.model import GameContext, Model  # noqa: E402
from nfai.slate import ESPN, K2N, N2K, norm_name  # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
BUDGET_SHARE, MAX_TOTAL, MAX_PER_BET, MAX_BETS = 0.15, 150.0, 50.0, 3
USAGE_WEIGHT = 0.35          # how far first-half usage moves a player's share
MIN_EV_MODEL, MIN_EV_BOOKS = 0.04, 0.005
PRICE_LO, PRICE_HI = 0.40, 0.70
WAIT_LIMIT = dt.timedelta(hours=3)
STAT_KEYS = {"receptions": ("receiving", "receptions"), "receiving_yards": ("receiving", "receivingYards"),
             "targets": ("receiving", "receivingTargets"), "carries": ("rushing", "rushingAttempts"),
             "rushing_yards": ("rushing", "rushingYards"), "passing_yards": ("passing", "passingYards"),
             "passing_tds": ("passing", "passingTouchdowns")}


def summary(eid):
    return requests.get(f"{ESPN}/summary", params={"event": eid}, timeout=30).json()


def status(d):
    st = d["header"]["competitions"][0]["status"]
    return st["type"]["name"], int(st.get("period") or 0), st["type"].get("detail", "")


def box(d):
    """{(team, normalized name): {stat: value}} and {team: {targets, carries, attempts}} for the first half."""
    players, teams = {}, {}
    for t in d["boxscore"].get("players", []):
        team = slate.ESPN2N.get(t["team"]["abbreviation"], t["team"]["abbreviation"])
        tot = teams.setdefault(team, {"targets": 0.0, "carries": 0.0, "attempts": 0.0})
        for s in t["statistics"]:
            keys = s.get("keys", [])
            for a in s.get("athletes", []):
                row = players.setdefault((team, norm_name(a["athlete"]["displayName"])), {})
                vals = dict(zip(keys, a.get("stats", [])))
                for stat, (grp, key) in STAT_KEYS.items():
                    if grp == s["name"] and key in vals:
                        try:
                            row[stat] = float(vals[key])
                        except ValueError:
                            pass
                if s["name"] == "passing" and "completions/passingAttempts" in vals:
                    c, att = vals["completions/passingAttempts"].split("/")
                    row["completions"], row["attempts"] = float(c), float(att)
                    tot["attempts"] += float(att)
            for a in s.get("athletes", []):
                vals = dict(zip(keys, a.get("stats", [])))
                if s["name"] == "receiving":
                    tot["targets"] += float(vals.get("receivingTargets", 0) or 0)
                if s["name"] == "rushing":
                    tot["carries"] += float(vals.get("rushingAttempts", 0) or 0)
    for row in players.values():
        if "rushing_yards" in row or "receiving_yards" in row:
            row["rr_yards"] = row.get("rushing_yards", 0.0) + row.get("receiving_yards", 0.0)
    return players, teams


def score(d):
    out = {}
    for c in d["header"]["competitions"][0]["competitors"]:
        t = c["team"]["abbreviation"]
        out[slate.ESPN2N.get(t, t)] = float(c.get("score") or 0)
    return out


def candidates(model, g, d, k, log):
    players_1h, team_1h = box(d)
    pts = score(d)
    props = slate.prop_markets(g, k)
    out, hot = [], []
    for team, opp in ((g.home, g.away), (g.away, g.home)):
        tp = props[props.team == team] if len(props) else props
        if tp is None or tp.empty:
            continue
        nfl_names = {norm_name(n): n for n in model.weeks[model.weeks.team == team].player_display_name.dropna().unique()}
        chosen = {}
        for kname in tp.name.unique():
            nn = norm_name(kname)
            if nn in g.out_players or nn not in nfl_names:
                continue
            pl = model.player(nfl_names[nn], team)
            if not model.eligible(pl):
                continue
            got = players_1h.get((team, nn), {})
            tt = team_1h.get(team, {})
            if tt.get("targets", 0) >= 8 and pl.tgt_share > 0:
                obs = got.get("targets", 0) / tt["targets"]
                if obs > 1.5 * pl.tgt_share and got.get("targets", 0) >= 4:
                    hot.append(f"{kname} {got.get('targets', 0):.0f} targets ({100 * obs:.0f}% share vs {100 * pl.tgt_share:.0f}% usual)")
                pl.tgt_share = (1 - USAGE_WEIGHT) * pl.tgt_share + USAGE_WEIGHT * obs
            if tt.get("carries", 0) >= 6 and pl.carry_share > 0.05 and pl.pos != "QB":
                obs = got.get("carries", 0) / tt["carries"]
                if obs > 1.5 * pl.carry_share and got.get("carries", 0) >= 6:
                    hot.append(f"{kname} {got.get('carries', 0):.0f} carries ({100 * obs:.0f}% share vs {100 * pl.carry_share:.0f}% usual)")
                pl.carry_share = (1 - USAGE_WEIGHT) * pl.carry_share + USAGE_WEIGHT * obs
            chosen[kname] = (pl, got)
        if not chosen:
            continue
        lead = pts.get(team, 0) - pts.get(opp, 0)
        ctx = GameContext(team, opp, spread=float(np.clip(lead, -17, 17)), total=g.total, wind_mph=g.wind_mph, dome=g.dome)
        sims = model.simulate(ctx, [pl for pl, _ in chosen.values()], n=20000, seed=int(time.time()) % 100000, frac=0.5)
        for (kname, stat), ladder in tp[tp.name.isin(chosen)].groupby(["name", "stat"]):
            pl, got = chosen[kname]
            draws = sims[pl.name].get(stat)
            if draws is None:
                continue
            have = got.get(stat, 0.0)
            for m in ladder.itertuples():
                if have > m.thr or not (0 < m.yes_bid < m.yes_ask < 1) or m.yes_ask - m.yes_bid > P.MAX_SPREAD:
                    continue
                p_model = float(P.calibrate(np.clip((have + draws > m.thr).mean(), 1e-4, 1 - 1e-4)))
                mid = (m.yes_bid + m.yes_ask) / 2
                if abs(p_model - mid) > P.MAX_DISAGREEMENT:
                    continue
                p_yes = P.MODEL_WEIGHT * p_model + (1 - P.MODEL_WEIGHT) * mid
                for outcome, price, p, pm, size in (("yes", m.yes_ask, p_yes, p_model, m.yes_ask_size),
                                                    ("no", m.no_ask, 1 - p_yes, 1 - p_model, m.no_ask_size)):
                    c = P.Candidate(m.ticker, m.event_ticker,
                                    f"{kname} {stat} {'over' if outcome == 'yes' else 'under'} {m.thr} (has {have:.0f} at half)",
                                    kname, team, stat, outcome, price, pm, p, p - price - P.fee(price), size,
                                    None, g.code, None, p - price - P.fee(price))
                    out.append(c)
    for h in hot:
        log(f"  hot hand (usage): {h}")
    return out


def pick(cands, budget):
    chosen, seen, per = [], set(), {}
    for c in sorted(cands, key=lambda c: -c.ev):
        if len(chosen) >= MAX_BETS:
            break
        if not (PRICE_LO <= c.price <= PRICE_HI) or c.ev < MIN_EV_MODEL or c.ask_size < 5:
            continue
        key = (c.player, c.stat)
        if key in seen or per.get(c.player, 0) >= P.MAX_BETS_PER_PLAYER or P.is_hedge(c, [x for x, _, _ in chosen]):
            continue
        cost = c.price + P.fee(c.price)
        stake = min(MAX_PER_BET, 0.5 * max(c.p - cost, 0) / (1 - cost) * budget * 4, budget - sum(s for *_, s in chosen))
        n = int(stake / cost)
        if n < 1:
            continue
        seen.add(key)
        per[c.player] = per.get(c.player, 0) + 1
        chosen.append((c, n, round(n * c.price, 2)))
    return chosen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--now", action="store_true")
    a = ap.parse_args()
    live = a.live and not a.now
    if (Path.home() / ".kalshi" / "STOP").exists() or (ROOT / "STOP").exists():
        print("STOP file present; no halftime bets")
        return
    log = lambda m: print(f"{dt.datetime.now(PT):%H:%M:%S} {m}", flush=True)  # noqa: E731
    k = Kalshi()
    today = dt.datetime.now(PT).date()
    games = [g for g in slate.games_on(today, k) if g.kickoff and g.kickoff < dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)]
    if not games:
        log("no game today to bet at halftime")
        return
    slate.refresh_injuries(games)
    model = Model(week=max((g.week for g in games if g.week), default=None))
    start = dt.datetime.now(dt.timezone.utc)
    done = set()
    while len(done) < len(games) and dt.datetime.now(dt.timezone.utc) - start < WAIT_LIMIT:
        for g in games:
            if g.code in done:
                continue
            d = summary(g.espn_id)
            name, period, detail = status(d)
            if name == "STATUS_FINAL" or period >= 3 and not a.now:
                log(f"{g.code}: {detail}; halftime passed, no bets")
                done.add(g.code)
                continue
            if name != "STATUS_HALFTIME" and not a.now:
                continue
            log(f"=== halftime {'LIVE' if live else 'DRY RUN'} {g.code}: {detail}, score {score(d)} ===")
            cands = candidates(model, g, d, k, log)
            cash = float(k.balance()) if live else 500.0
            budget = min(BUDGET_SHARE * cash, MAX_TOTAL)
            chosen = pick(cands, budget)
            log(f"{len(cands)} priced sides -> {len(chosen)} bets (${sum(s for *_, s in chosen):,.0f} of ${budget:,.0f} budget)")
            for c, n, s in chosen:
                log(f"  {'placing' if live else 'would place'} {c.title} {c.outcome.upper()} {n} @ {c.price:.2f} "
                    f"(model {100 * c.p_model:.0f}%, blend {100 * c.p:.0f}%, edge {100 * c.ev:+.1f}c)")
            if live and chosen:
                ledger = Ledger()
                wave = f"{today} HALFTIME {g.code}"
                k.max_order_cost = budget + 1
                k.live = True
                ledger.record_wave(wave, status="running", cash_after=cash)
                place_singles(k, ledger, wave, chosen, dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=9), log=log)
                ledger.record_wave(wave, status="done", cash_after=float(k.balance()))
                import cloud_tick
                cloud_tick.git_save(f"Halftime bets {g.code}")
                try:
                    import emails
                    emails.placed(wave, push=True)
                except Exception as e:
                    log(f"email FAILED: {e!r}")
            done.add(g.code)
        if len(done) < len(games):
            time.sleep(45)


if __name__ == "__main__":
    main()
