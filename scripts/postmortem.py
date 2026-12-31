"""Nightly post-mortem and self-tuning (user's request, 2026-12-28).

After every bet of a day has settled it:
1. records each single's result, cost, payout and Kalshi's price at kickoff (ledger table `results`);
2. writes learning/daily/<day>.md and emails it: results by wave and bet, hedges inside a wave,
   orders that barely filled, how much went into loosened bets and extreme prices, and the
   rolling record of each kind of bet;
3. tunes the dials in data/tuning.json on its own, within hard limits (nfai/tuning.py), and writes
   what it learned and what it changed to learning/LEARNING_LOG.md.

One night is mostly luck, so the tuner only acts on a kind of bet with enough settled bets AND
two signs agreeing: it lost money, and Kalshi's price moved against it by kickoff (the quickest
honest test of an edge). Each dial waits COOLDOWN_DAYS after a change, and judges only bets placed
since that change. Blocks and price limits lapse after a while so the tuner can retest them.

Usage: postmortem.py --auto            (betting runs: every settled day not yet done, then push)
       postmortem.py --day YYYY-MM-DD  [--dry]   (one day; --dry: no email, no push, dials unchanged)
       postmortem.py --history [--dry] (all bets so far: report + tune as of today)"""

import argparse
import datetime as dt
import html
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from nfai import report, tuning  # noqa: E402
from nfai.picks import fee, is_hedge  # noqa: E402
from nfai.slate import K2N, PROP_SERIES  # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
LEDGER = ROOT / "ledger" / "ledger.db"
LEARN = ROOT / "learning"
LOG = LEARN / "LEARNING_LOG.md"

WINDOW_DAYS = 60       # the rolling record the tuner reads
MIN_BETS = 20          # settled bets a kind needs before the tuner judges it
MIN_BETS_SINCE = 15    # ... or, after a change, settled bets placed since that change
COOLDOWN_DAYS = 7      # a dial is left alone this long after it changes
BLOCK_DAYS = 28        # a blocked kind comes back (on probation, top extra bar) after this
PRICE_RETEST_DAYS = 42 # a tightened price limit steps back once after this, to retest
MAX_CHANGES = 3        # per night
MAX_PER_RUN = 150      # bets looked up per run (the first runs work through the season's history)
BAD_ROI, GOOD_ROI = -0.10, 0.05
EV_STEP_UP, EV_STEP_DOWN = 0.01, 0.005
PRICE_STEP = 0.03


# ---- data ------------------------------------------------------------------------------------

def db():
    c = sqlite3.connect(LEDGER)
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS results (bet_id INTEGER PRIMARY KEY, day TEXT, wave TEXT, category TEXT, "
              "tier TEXT, price REAL, p REAL, filled REAL, cost REAL, payout REAL, result TEXT, close_price REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    return c


def tier(wave, note):
    note = note or ""
    if "manual" in wave.lower():
        return "manual"
    if note.startswith("Loosened"):
        return "loose"
    if note.startswith("Books"):
        return "strict"
    return "other"


def _retry(fn, *a, tries=5):
    for i in range(tries):
        try:
            return fn(*a)
        except Exception as e:
            if "429" in str(e) or "too_many" in str(e).lower():
                time.sleep(2 + 2 * i)
                continue
            raise
    return fn(*a)


def market(k, ticker):
    """A market's details; markets settled long ago are only in Kalshi's historical archive."""
    try:
        return k.market(ticker)
    except Exception as e:
        if "404" not in str(e):
            raise
        m = k._request("GET", f"/historical/markets/{ticker}", auth=False)["market"]
        return dict(m, archived=True)


def update_results(k, c, log=print, limit=None):
    """Add every settled single not yet in `results`. Fill counts and prices come from Kalshi's fills
    when the key is there, else from the ledger."""
    rows = c.execute("SELECT b.* FROM bets b LEFT JOIN results r ON r.bet_id = b.id WHERE r.bet_id IS NULL "
                     "AND b.kind = 'single' AND b.status NOT IN ('error', 'skipped') ORDER BY b.id DESC LIMIT ?",
                     (limit or MAX_PER_RUN,)).fetchall()       # newest first; older history fills in over later runs
    if not rows:
        return 0
    fills = None
    try:
        fills = {}
        for x in k.fills():
            fills.setdefault(x["order_id"], []).append(x)
    except Exception:
        fills = None                      # no key here: ledger fill counts
    sched, markets, added = None, {}, 0
    for b in rows:
        if b["ticker"] not in markets:
            try:
                markets[b["ticker"]] = _retry(market, k, b["ticker"])
                time.sleep(0.15)
            except Exception as e:
                log(f"  no market data for {b['ticker']}: {e}")
                markets[b["ticker"]] = {}
            if len(markets) % 25 == 0:
                log(f"  looked up {len(markets)} markets")
        m = markets[b["ticker"]]
        if m.get("status") not in ("settled", "finalized") or m.get("result") not in ("yes", "no"):
            continue
        price = b["limit_price"] or 0
        filled = float(b["filled"] or 0)
        cost = filled * (price + fee(price))
        if fills is not None and fills.get(b["order_id"]):     # older fills are not listed: keep the ledger's
            fs = fills[b["order_id"]]
            filled = sum(float(x.get("count_fp") or 0) for x in fs)
            if filled:
                pk = "yes_price_dollars" if b["outcome"] == "yes" else "no_price_dollars"
                spent = sum(float(x.get("count_fp") or 0) * float(x.get(pk) or price) for x in fs)
                price = spent / filled
                cost = spent + sum(float(x.get("fee_cost") or 0) for x in fs)
            else:
                cost = 0.0
        won = m["result"] == b["outcome"]
        close = None
        if filled > 0 and not m.get("archived"):        # archived markets have no price history to read
            try:
                import clv
                from nfai import data as D
                sched = D.schedule() if sched is None else sched
                ko = clv.kickoff(b["ticker"].split("-")[1], sched)
                mid = ko and _retry(clv.kickoff_mid, k, b["ticker"], ko)
                if mid is not None:
                    close = mid if b["outcome"] == "yes" else 1 - mid
                time.sleep(0.15)
            except Exception:
                close = None
        c.execute("INSERT OR REPLACE INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (b["id"], b["wave"][:10], b["wave"], tuning.category(b["ticker"]), tier(b["wave"], b["note"]),
                   price, b["p"], filled, cost, filled if won else 0.0,
                   ("won" if won else "lost") if filled > 0 else "unfilled", close))
        added += 1
    c.commit()
    return added


def update_shadow(k, c, log=print):
    """Results for the shadow test's would-be bets (unders on small-role players, never placed)."""
    c.execute("CREATE TABLE IF NOT EXISTS shadow (id INTEGER PRIMARY KEY, wave TEXT, created_at TEXT, ticker TEXT, "
              "title TEXT, outcome TEXT, price REAL, p REAL, p_book REAL, ev REAL, rule TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS shadow_results (shadow_id INTEGER PRIMARY KEY, day TEXT, result TEXT, close_price REAL)")
    rows = c.execute("SELECT s.* FROM shadow s LEFT JOIN shadow_results r ON r.shadow_id = s.id "
                     "WHERE r.shadow_id IS NULL ORDER BY s.id DESC LIMIT ?", (MAX_PER_RUN,)).fetchall()
    sched, added = None, 0
    for b in rows:
        try:
            m = _retry(market, k, b["ticker"])
            time.sleep(0.15)
        except Exception as e:
            log(f"  no market data for shadow {b['ticker']}: {e}")
            continue
        if m.get("status") not in ("settled", "finalized") or m.get("result") not in ("yes", "no"):
            continue
        close = None
        try:
            import clv
            from nfai import data as D
            sched = D.schedule() if sched is None else sched
            ko = clv.kickoff(b["ticker"].split("-")[1], sched)
            mid = ko and _retry(clv.kickoff_mid, k, b["ticker"], ko)
            if mid is not None:
                close = mid if b["outcome"] == "yes" else 1 - mid
        except Exception:
            pass
        c.execute("INSERT OR REPLACE INTO shadow_results VALUES (?,?,?,?)",
                  (b["id"], b["wave"][:10], "won" if m["result"] == b["outcome"] else "lost", close))
        added += 1
    c.commit()
    return added


def shadow_section(c, since="0000", until="9999", title="Shadow test: unders on small-role players (recorded, not bet)"):
    """Markdown lines on the shadow test, as if each pick had been one $1 contract."""
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT s.*, r.result, r.close_price FROM shadow s JOIN shadow_results r ON r.shadow_id = s.id "
            "WHERE r.day >= ? AND r.day <= ? ORDER BY s.id", (since, until))]
    except sqlite3.OperationalError:
        return []
    if not rows:
        return []
    md = [f"## {title}", "",
          "As if each had been one contract. These players miss only the role rule (RB under 12 touches, "
          "WR/TE under 5 targets over their last 4 games).", "",
          "| Rule it would pass | Would-be bets | Return | Kickoff price moved | Won vs expected |", "|---|---|---|---|---|"]
    for rule in ("strict", "loose", "all"):
        rs = [r for r in rows if rule == "all" or r["rule"] == rule]
        if not rs:
            continue
        cost = sum(r["price"] + fee(r["price"]) for r in rs)
        pnl = sum((1.0 if r["result"] == "won" else 0.0) - r["price"] - fee(r["price"]) for r in rs)
        cl = [r["close_price"] - r["price"] for r in rs if r["close_price"] is not None]
        clv = f"{100 * sum(cl) / len(cl):+.1f}¢" if cl else ""
        won = sum(r["result"] == "won" for r in rs) / len(rs)
        md.append(f"| {rule} | {len(rs)} | {pct(pnl / cost)} | {clv} | {100 * won:.0f}% vs "
                  f"{100 * sum(r['p'] for r in rs) / len(rs):.0f}% |")
    md.append("")
    return md


def settled_days(c):
    """Days whose every single has a result (bets that are not settled yet hold the day back)."""
    pending = {r[0] for r in c.execute(
        "SELECT DISTINCT substr(b.wave, 1, 10) FROM bets b LEFT JOIN results r ON r.bet_id = b.id "
        "WHERE r.bet_id IS NULL AND b.kind = 'single' AND b.status NOT IN ('error', 'skipped')")}
    have = {r[0] for r in c.execute("SELECT DISTINCT day FROM results")}
    return sorted(have - pending)


def results(c, since="0000", until="9999", program_only=True):
    q = ("SELECT r.*, b.title, b.ticker, b.outcome, b.contracts, b.created_at FROM results r JOIN bets b ON b.id = r.bet_id "
         "WHERE r.day >= ? AND r.day <= ? AND r.result != 'unfilled'")
    if program_only:
        q += " AND r.tier IN ('strict', 'loose')"
    return [dict(r) for r in c.execute(q + " ORDER BY r.bet_id", (since, until))]


# ---- measures --------------------------------------------------------------------------------

def stats(rows):
    n = len(rows)
    cost = sum(r["cost"] for r in rows)
    pnl = sum(r["payout"] - r["cost"] for r in rows)
    cl = [r for r in rows if r["close_price"] is not None]
    w = sum(r["filled"] for r in cl)
    return dict(n=n, cost=cost, pnl=pnl, roi=pnl / cost if cost else 0.0,
                clv=(sum((r["close_price"] - r["price"]) * r["filled"] for r in cl) / w) if w else None, n_clv=len(cl),
                win=sum(r["result"] == "won" for r in rows) / n if n else 0.0,
                expected=sum(r["p"] or 0 for r in rows) / n if n else 0.0)


def verdict(s, need):
    """'bad' only when it lost money AND the kickoff price moved against it (or, without kickoff
    prices, lost heavily); 'good' when both point the other way."""
    if s["n"] < need:
        return None
    if s["clv"] is not None and s["n_clv"] >= need // 2:
        if s["roi"] < BAD_ROI and s["clv"] < 0:
            return "bad"
        if s["roi"] > GOOD_ROI and s["clv"] > 0.005:
            return "good"
        return None
    return "bad" if s["roi"] < 2 * BAD_ROI else None


def describe(s):
    clv = "" if s["clv"] is None else f", kickoff price moved {100 * s['clv']:+.1f}¢ for us"
    return (f"{s['n']} bets, ${s['cost']:,.0f} staked, {100 * s['roi']:+.0f}% return{clv}, "
            f"won {100 * s['win']:.0f}% vs {100 * s['expected']:.0f}% expected")


def ticker_bet(r):
    """A placed bet in the shape picks.is_hedge() reads."""
    parts = r["ticker"].split("-")
    series, game = parts[0], (parts[1] if len(parts) > 1 else "")
    tail = parts[2] if len(parts) > 2 else ""
    team = K2N.get(tail.rstrip("0123456789"), tail.rstrip("0123456789"))
    cat = tuning.category(r["ticker"])
    seg = next((sg for sg in ("1H", "2H", "1Q", "2Q", "3Q", "4Q") if series[len("KXNFL"):].startswith(sg)), "FULL")
    if cat.startswith("prop"):
        stat, player = PROP_SERIES.get(series, cat), tail
    else:
        stat = f"tt {team}" if cat.endswith("team total") else ("total" if cat.endswith("total") else "side")
        player = f"{game} {seg}"
    return SimpleNamespace(ticker=r["ticker"], outcome=r["outcome"], game=game, team=team, stat=stat,
                           player=player, hit=None, title=r["title"])


def hedges(rows):
    out = []
    by_wave = {}
    for r in rows:
        by_wave.setdefault(r["wave"], []).append(ticker_bet(r))
    for bets in by_wave.values():
        for i, b in enumerate(bets):
            for d in bets[:i]:
                if is_hedge(b, [d]):
                    out.append((d.title, d.outcome, b.title, b.outcome))
    return out


# ---- tuning ----------------------------------------------------------------------------------

def _days(a, b):
    return (dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days


def tune(c, day):
    """Returns (changes, new dials). Each change: dict(what, learned, changed)."""
    t = json.loads(json.dumps(tuning.load(fresh=True)))
    t.setdefault("changed", {})
    since = (dt.date.fromisoformat(day) - dt.timedelta(days=WINDOW_DAYS)).isoformat()
    rows = results(c, since, day)
    proposals = []

    cats = sorted({r["category"] for r in rows} | set(t["categories"]))
    for cat in cats:
        st = t["categories"].get(cat, {"ev_bump": 0.0, "blocked_until": "", "changed": ""})
        last = st.get("changed") or ""
        if last and _days(day, last) < COOLDOWN_DAYS:
            continue
        if st["blocked_until"]:
            if day > st["blocked_until"]:
                new = dict(st, blocked_until="", ev_bump=tuning.EV_BUMP_MAX, changed=day)
                proposals.append((0, cat, new, dict(
                    what=cat, learned=f"The {BLOCK_DAYS}-day block on {tuning.label(cat)} has run out.",
                    changed=f"{tuning.label(cat)} are allowed again on probation: they need "
                            f"{100 * tuning.EV_BUMP_MAX:.1f}¢ more edge than usual until they prove themselves.")))
            continue
        mine = [r for r in rows if r["category"] == cat and (not last or r["day"] > last)]
        s = stats(mine)
        v = verdict(s, MIN_BETS_SINCE if last else MIN_BETS)
        bump = st["ev_bump"]
        if v == "bad" and bump < tuning.EV_BUMP_MAX - 1e-9:
            nb = round(min(tuning.EV_BUMP_MAX, bump + EV_STEP_UP), 4)
            proposals.append((s["pnl"], cat, dict(st, ev_bump=nb, changed=day), dict(
                what=cat, learned=f"{tuning.label(cat)}: {describe(s)}.",
                changed=f"{tuning.label(cat)} now need {100 * nb:.1f}¢ more edge than usual (was {100 * bump:.1f}¢).")))
        elif v == "bad":
            until = (dt.date.fromisoformat(day) + dt.timedelta(days=BLOCK_DAYS)).isoformat()
            proposals.append((s["pnl"], cat, dict(st, blocked_until=until, changed=day), dict(
                what=cat, learned=f"{tuning.label(cat)}: {describe(s)}, even with the top extra edge bar.",
                changed=f"{tuning.label(cat)} are blocked until {until}.")))
        elif v == "good" and bump > 0:
            nb = round(max(0.0, bump - EV_STEP_DOWN), 4)
            proposals.append((-s["pnl"] / 10, cat, dict(st, ev_bump=nb, changed=day), dict(
                what=cat, learned=f"{tuning.label(cat)} have done well since their bar was raised: {describe(s)}.",
                changed=f"{tuning.label(cat)}: extra edge bar eased to {100 * nb:.1f}¢ (was {100 * bump:.1f}¢).")))

    for key, edge, step, worse in (("price_floor", "cheapest", PRICE_STEP, "long shots"),
                                   ("price_ceiling", "dearest", -PRICE_STEP, "heavy favourites")):
        cur, default = t[key], tuning.DEFAULTS[key]
        lo, hi = tuning.LIMITS[key]
        last = t["changed"].get(key, "")
        if last and _days(day, last) < COOLDOWN_DAYS:
            continue
        if last and cur != default and _days(day, last) >= PRICE_RETEST_DAYS:
            new = round(min(max(cur - step, lo), hi), 2)
            proposals.append((0, key, new, dict(
                what=key, learned=f"The tighter price limit has been in place {PRICE_RETEST_DAYS} days with no bets "
                                  f"beyond it to learn from.",
                changed=f"Retesting: {edge} price allowed moves back from {100 * cur:.0f}¢ to {100 * new:.0f}¢.")))
            continue
        band = [r for r in rows if (not last or r["day"] > last)
                and (cur - 1e-9 <= r["price"] < cur + 0.05 if step > 0 else cur - 0.05 < r["price"] <= cur + 1e-9)]
        s = stats(band)
        new = round(min(max(cur + step, lo), hi), 2)
        if verdict(s, MIN_BETS_SINCE if last else MIN_BETS) == "bad" and new != cur:
            rng = f"{100 * cur:.0f}-{100 * (cur + 0.05):.0f}¢" if step > 0 else f"{100 * (cur - 0.05):.0f}-{100 * cur:.0f}¢"
            proposals.append((s["pnl"], key, new, dict(
                what=key, learned=f"Bets priced {rng} ({worse} end of what we buy): {describe(s)}.",
                changed=f"The {edge} contract the bot may buy moves from {100 * cur:.0f}¢ to {100 * new:.0f}¢.")))

    # loosened bets: the bot's fallback when too few bets pass the strict rule (user's "no empty waves")
    cur, last = t["loose_target"], t["changed"].get("loose_target", "")
    lo, hi = tuning.LIMITS["loose_target"]
    if not (last and _days(day, last) < COOLDOWN_DAYS):
        s = stats([r for r in rows if r["tier"] == "loose" and (not last or r["day"] > last)])
        v = verdict(s, MIN_BETS_SINCE if last else MIN_BETS)
        if v == "bad" and cur > lo + 1e-9:
            new = round(max(lo, cur - 0.10), 2)
            proposals.append((s["pnl"], "loose_target", new, dict(
                what="loose_target", learned=f"Loosened bets (taken only to keep a wave from being empty): {describe(s)}.",
                changed=f"Loosened bets may now fill at most {100 * new:.0f}% of a wave's bankroll (was {100 * cur:.0f}%); "
                        f"the rest stays as cash when too few bets pass the strict rule.")))
        elif v == "good" and cur < hi - 1e-9:
            new = round(min(hi, cur + 0.05), 2)
            proposals.append((-s["pnl"] / 10, "loose_target", new, dict(
                what="loose_target", learned=f"Loosened bets have done well lately: {describe(s)}.",
                changed=f"Loosened bets may fill up to {100 * new:.0f}% of a wave's bankroll again (was {100 * cur:.0f}%).")))

    changes = []
    for _, key, new, ch in sorted(proposals, key=lambda p: p[0])[:MAX_CHANGES]:
        if key in ("price_floor", "price_ceiling", "loose_target"):
            t[key] = new
            t["changed"][key] = day
        else:
            t["categories"][key] = new
        changes.append(ch)
    return changes, t


# ---- report ----------------------------------------------------------------------------------

def pct(x):
    return f"{100 * x:+.0f}%"


def build_report(c, day, history=False):
    """(markdown, html, summary dict) for one day (or every day so far)."""
    since, until = ("0000", day) if history else (day, day)
    rows = results(c, since, until, program_only=False)
    prog = [r for r in rows if r["tier"] in ("strict", "loose")]
    s = stats(prog)
    title = "All bets so far" if history else day
    md = [f"# Post-mortem: {title}", ""]
    md.append(f"**Program bets:** {describe(s)}; profit ${s['pnl']:+,.2f}." if s["n"] else "No settled program bets.")
    md.append("")

    findings = []
    hs = hedges(prog)
    if hs:
        findings.append(f"**Hedges inside a wave ({len(hs)}):** " + "; ".join(
            f"{a} {sa.upper()} vs {b} {sb.upper()}" for a, sa, b, sb in hs[:8]))
    thin = [r for r in prog if r["contracts"] and r["filled"] / r["contracts"] < 0.5]
    if thin:
        findings.append(f"**Orders under half filled ({len(thin)}):** " + "; ".join(
            f"{r['title']} {r['filled']:.0f}/{r['contracts']:.0f}" for r in thin[:8]))
    loose = stats([r for r in prog if r["tier"] == "loose"])
    strict = stats([r for r in prog if r["tier"] == "strict"])
    if s["cost"]:
        findings.append(f"**Strict vs loosened bets:** strict {describe(strict) if strict['n'] else 'none'}; "
                        f"loosened ({100 * loose['cost'] / s['cost']:.0f}% of money) "
                        f"{describe(loose) if loose['n'] else 'none'}.")
    ends = [r for r in prog if r["price"] < 0.45 or r["price"] > 0.70]
    if ends:
        findings.append(f"**Long shots and heavy favourites (under 45¢ or over 70¢):** {describe(stats(ends))}.")
    if findings:
        md += ["## What stood out", ""] + [f"- {f}" for f in findings] + [""]

    waves = {}
    for r in rows:
        waves.setdefault(r["wave"], []).append(r)
    md += ["## Waves", "", "| Wave | Bets | Staked | Returned | Profit |", "|---|---|---|---|---|"]
    for w, rs in waves.items():
        x = stats(rs)
        md.append(f"| {w} | {x['n']} | ${x['cost']:,.2f} | ${x['cost'] + x['pnl']:,.2f} | ${x['pnl']:+,.2f} |")
    md.append("")
    if not history:
        md += ["## Bets", "", "| Bet | Side | Kind | Rule | Paid | Kickoff price | Result | Profit |",
               "|---|---|---|---|---|---|---|---|"]
        for r in rows:
            close = "" if r["close_price"] is None else f"{100 * r['close_price']:.0f}¢"
            md.append(f"| {r['title']} | {r['outcome'].upper()} | {r['category']} | {r['tier']} | "
                      f"{100 * r['price']:.0f}¢ | {close} | {r['result']} | ${r['payout'] - r['cost']:+,.2f} |")
        md.append("")

    since60 = (dt.date.fromisoformat(day) - dt.timedelta(days=WINDOW_DAYS)).isoformat()
    roll = results(c, since60 if not history else "0000", day)
    md += [f"## Kinds of bet, {'all season' if history else f'last {WINDOW_DAYS} days'}", "",
           "| Kind | Bets | Staked | Return | Kickoff price moved | Won vs expected |", "|---|---|---|---|---|---|"]
    by_cat = {}
    for r in roll:
        by_cat.setdefault(r["category"], []).append(r)
    for cat, rs in sorted(by_cat.items(), key=lambda kv: stats(kv[1])["pnl"]):
        x = stats(rs)
        clv = "" if x["clv"] is None else f"{100 * x['clv']:+.1f}¢"
        md.append(f"| {cat} | {x['n']} | ${x['cost']:,.0f} | {pct(x['roi'])} | {clv} | "
                  f"{100 * x['win']:.0f}% vs {100 * x['expected']:.0f}% |")
    md.append("")
    bands = [(0.0, 0.45), (0.45, 0.52), (0.52, 0.59), (0.59, 0.66), (0.66, 0.71), (0.71, 1.0)]
    md += ["| Price paid | Bets | Return | Kickoff price moved | Won vs expected |", "|---|---|---|---|---|"]
    for lo, hi in bands:
        x = stats([r for r in roll if lo <= r["price"] < hi])
        if x["n"]:
            clv = "" if x["clv"] is None else f"{100 * x['clv']:+.1f}¢"
            md.append(f"| {100 * lo:.0f}-{100 * hi:.0f}¢ | {x['n']} | {pct(x['roi'])} | {clv} | "
                      f"{100 * x['win']:.0f}% vs {100 * x['expected']:.0f}% |")
    md.append("")
    md += shadow_section(c, since, until)
    if not history and md[-1:] == [""]:
        md += shadow_section(c, "0000", until, "Shadow test so far (all days)")
    return md, dict(s=s, findings=findings)


def md_to_html(md):
    """Small markdown subset (headings, bullets, tables, bold) to email HTML."""
    out, table = [], []

    def inline(x):
        x = html.escape(x)
        while "**" in x:
            x = x.replace("**", "<b>", 1).replace("**", "</b>", 1)
        return x

    def flush():
        if table:
            head, body = table[0], [r for r in table[2:]]
            out.append(report._table([inline(h) for h in head], [[inline(v) for v in r] for r in body]))
            table.clear()
    for line in md:
        if line.startswith("|"):
            table.append([v.strip() for v in line.strip("|").split("|")])
            continue
        flush()
        if line.startswith("# "):
            continue
        if line.startswith("## "):
            out.append(f"<h3 style='margin:18px 0 6px'>{inline(line[3:])}</h3>")
        elif line.startswith("- "):
            out.append(f"<p style='margin:4px 0'>• {inline(line[2:])}</p>")
        elif line:
            out.append(f"<p>{inline(line)}</p>")
    flush()
    return "".join(out)


def write_log(day, changes, header=None):
    LEARN.mkdir(exist_ok=True)
    if not LOG.exists():
        LOG.write_text("# What the bot learned and what it changed\n\nWritten by scripts/postmortem.py after each "
                       "settled betting day. Newest first. The dials live in data/tuning.json.\n\n")
    text = LOG.read_text()
    head, _, rest = text.partition("\n## ")
    entry = [f"## {day}{(' — ' + header) if header else ''}", ""]
    for ch in changes:
        entry += [f"- **Learned:** {ch['learned']}", f"  **Changed:** {ch['changed']}"]
    entry.append("")
    LOG.write_text(head.rstrip() + "\n\n" + "\n".join(entry) + ("\n## " + rest if rest else ""))


# ---- driver ----------------------------------------------------------------------------------

def run_day(c, day, dry, history=False, log=print):
    md, summ = build_report(c, day, history)
    changes, t = tune(c, day)
    md += ["## What the bot changed", ""]
    md += ([f"- **Learned:** {ch['learned']} **Changed:** {ch['changed']}" for ch in changes]
           or ["- Nothing: no kind of bet has enough settled bets showing both a loss and the price moving against it."])
    md.append("")
    name = "history" if history else day
    if dry:
        print("\n".join(md))
        return changes
    (LEARN / "daily").mkdir(parents=True, exist_ok=True)
    (LEARN / ("history.md" if history else f"daily/{day}.md")).write_text("\n".join(md) + "\n")
    if changes:
        tuning.save(t)
        write_log(day, changes, "first look at the whole season" if history else None)
    s = summ["s"]
    subj = (f"NFAI post-mortem {name}: {s['n']} bets, ${s['pnl']:+,.0f}"
            + (f", {len(changes)} change{'s' * (len(changes) != 1)}" if changes else ""))
    try:
        report.send(subj, report._page(f"Post-mortem: {html.escape(name)}",
                                       "What happened, what stood out, and what the bot changed", md_to_html(md)))
        log(f"emailed: {subj}")
    except Exception as e:
        log(f"postmortem email FAILED: {e!r}")
    return changes


def push(msg):
    run = lambda *a: subprocess.run(["git", *a], cwd=ROOT, capture_output=True).returncode  # noqa: E731
    run("add", "-f", "ledger/ledger.db", "data/tuning.json", "learning")
    if run("diff", "--cached", "--quiet") == 0:
        return True
    run("commit", "-qm", msg)
    for _ in range(3):
        if run("pull", "-q", "--rebase", "origin", "main") != 0:
            run("rebase", "--abort")
            break
        if run("push", "-q", "origin", "HEAD:main") == 0:
            return True
        time.sleep(5)
    print("PUSH FAILED: post-mortem results are only on this machine")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--day")
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    from nfai.kalshi import Kalshi
    k, c = Kalshi(), db()
    n = update_results(k, c, limit=100000 if a.history else None)
    print(f"post-mortem: {n} newly settled bet(s) recorded")
    ns = update_shadow(k, c)
    if ns:
        print(f"post-mortem: {ns} shadow-test pick(s) settled")
    n += ns
    today = dt.datetime.now(PT).date().isoformat()
    if a.history:
        run_day(c, today, a.dry, history=True)
        return
    if a.day:
        run_day(c, a.day, a.dry)
        return
    done = {r[0][len("postmortem:"):] for r in c.execute("SELECT key FROM meta WHERE key LIKE 'postmortem:%'")}
    recent = (dt.date.fromisoformat(today) - dt.timedelta(days=4)).isoformat()
    todo = [d for d in settled_days(c) if d not in done and recent <= d < today]
    for d in todo:
        run_day(c, d, a.dry)
        if not a.dry:
            c.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (f"postmortem:{d}", dt.datetime.now(PT).isoformat()))
            c.commit()
    if not a.dry and (n or todo):
        push(f"Post-mortem {', '.join(todo) or 'results'}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"POSTMORTEM FAILED: {e!r}")
        raise
