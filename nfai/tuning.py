"""Self-tuned betting dials (user's choice, 2026-12-28): scripts/postmortem.py studies settled bets
every night and may change these on its own, within the hard limits below; each change and the
evidence for it is written to learning/LEARNING_LOG.md. picks.py reads them at the start of a wave.

The dials can only make betting stricter than the user's agreed rules (CLAUDE.md), or relax a
restriction the tuner itself added earlier: raise the edge needed for a kind of bet, block a kind
of bet for a while, or narrow the price range."""

import json
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "data" / "tuning.json"

DEFAULTS = {"price_floor": 0.40, "price_ceiling": 0.75, "loose_target": 0.50, "categories": {}}
LIMITS = {"price_floor": (0.40, 0.52), "price_ceiling": (0.66, 0.75),   # never inside the strict 52-66c range
          "loose_target": (0.20, 0.50)}   # share of the bankroll loosened bets may fill (the user's rule says 50%)
EV_BUMP_MAX = 0.03          # extra edge (dollars per contract) a kind of bet may be asked for
SEGMENTS = {"1H": "half", "2H": "half", "1Q": "quarter", "2Q": "quarter", "3Q": "quarter", "4Q": "quarter"}
PROPS = {"KXNFLRECYDS": "receiving yards", "KXNFLREC": "receptions", "KXNFLRSHYDS": "rushing yards",
         "KXNFLRSHATT": "carries", "KXNFLRRYDS": "rush+rec yards", "KXNFLPASSYDS": "passing yards",
         "KXNFLPASSATT": "pass attempts", "KXNFLPASSCOMP": "completions", "KXNFLPASSTDS": "passing TDs",
         "KXNFLPASSINT": "interceptions", "KXNFLTD": "anytime TD"}

_cache = None


def load(fresh=False):
    global _cache
    if _cache is None or fresh:
        t = json.loads(json.dumps(DEFAULTS))
        try:
            saved = json.loads(PATH.read_text())
            for k in LIMITS:
                if isinstance(saved.get(k), (int, float)):
                    lo, hi = LIMITS[k]
                    t[k] = min(max(float(saved[k]), lo), hi)
            for cat, v in (saved.get("categories") or {}).items():
                t["categories"][cat] = {"ev_bump": min(max(float(v.get("ev_bump", 0)), 0.0), EV_BUMP_MAX),
                                        "blocked_until": v.get("blocked_until") or "",
                                        "changed": v.get("changed") or ""}
            t["changed"] = saved.get("changed", {})
        except (OSError, ValueError, TypeError, AttributeError):
            pass                         # missing or damaged file: the user's rules as written
        _cache = t
    return _cache


def save(t):
    PATH.parent.mkdir(exist_ok=True)
    PATH.write_text(json.dumps(t, indent=1, sort_keys=True) + "\n")
    load(fresh=True)


def category(ticker):
    """Kind of bet from a Kalshi ticker: 'prop: rushing yards', 'line: quarter spread', ..."""
    series = (ticker or "").split("-")[0]
    if series in PROPS:
        return f"prop: {PROPS[series]}"
    rest = series[len("KXNFL"):] if series.startswith("KXNFL") else series
    seg = next((s for s in SEGMENTS if rest.startswith(s)), "")
    rest = rest[len(seg):]
    kind = {"SPREAD": "spread", "TOTAL": "total", "TEAMTOTAL": "team total", "GAME": "winner", "": "winner"}.get(rest, rest.lower())
    return f"line: {SEGMENTS.get(seg, 'full game')} {kind}"


def label(cat):
    """'prop: rushing yards' -> 'Rushing-yards props'; 'line: quarter spread' -> 'Quarter-spread lines'."""
    kind, _, what = cat.partition(": ")
    what = what.replace(" ", "-") if kind == "prop" else what
    return f"{what[:1].upper()}{what[1:]} {'props' if kind == 'prop' else 'bets'}"


def allows(ticker, price, ev, min_ev, today):
    """Whether the tuned dials let a bet through (on top of the user's own rules): price inside the
    tuned range, its kind not blocked, and its edge at least min_ev plus that kind's extra bar."""
    t = load()
    if not t["price_floor"] - 1e-9 <= price <= t["price_ceiling"] + 1e-9:
        return False
    c = t["categories"].get(category(ticker))
    if not c:
        return True
    if c["blocked_until"] and today <= c["blocked_until"]:
        return False
    return ev >= min_ev + c["ev_bump"] - 1e-9
