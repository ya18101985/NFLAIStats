import sys, numpy as np
from pathlib import Path as _P
sys.path.insert(0, str(_P(__file__).resolve().parents[1]))
from nfai.picks import Candidate, is_hedge, _select_conservative
def C(ticker, stat, team, outcome, player="", hit=None, game="JACDAL", price=0.55, ev=0.02, pb=0.60):
    return Candidate(ticker, "", ticker, player or f"{game} FULL", team, stat, outcome, price, pb, price+0.03, ev, 999, hit, game, pb, -1)
# Dec 27 real case: JAC full-game spread YES vs JAC 2H spread NO
a = C("KXNFLSPREAD-26DEC27JACDAL-JAC4", "side", "JAC", "yes")
b = C("KXNFL2HSPREAD-26DEC27JACDAL-JAC3", "side", "JAC", "no", player="JACDAL 2H")
assert is_hedge(b, [a]), "JAC cover vs JAC not cover"
assert not is_hedge(C("KXNFL1HSPREAD-x-JAC3", "side", "JAC", "yes", player="JACDAL 1H"), [a]), "same direction is fine"
assert is_hedge(C("KXNFLSPREAD-x-DAL3", "side", "DAL", "yes"), [a]), "JAC cover vs DAL cover"
assert not is_hedge(C("KXNFLSPREAD-x-DAL3", "side", "DAL", "no"), [a]), "JAC cover + DAL not cover agree"
# totals
o = C("KXNFLTOTAL-x-45", "total", "", "yes"); u = C("KXNFL1HTOTAL-x-21", "total", "", "no", player="JACDAL 1H")
assert is_hedge(u, [o])
tt_over = C("KXNFLTEAMTOTAL-x-JAC24", "tt JAC", "JAC", "yes")
assert is_hedge(tt_over, [u]), "team over vs game under"
assert not is_hedge(C("KXNFL1HTEAMTOTAL-x-DAL13", "tt DAL", "DAL", "no"), [tt_over]), "JAC over, DAL under: not a hedge"
assert is_hedge(C("KXNFLTEAMTOTAL-x-JAC27", "tt JAC", "JAC", "no"), [tt_over])
# other game never conflicts
assert not is_hedge(C("KXNFLSPREAD-x-DAL3", "side", "DAL", "yes", game="SFKC"), [a])
# props: same player opposite, and simulation correlation
rng = np.random.default_rng(1); carries = rng.normal(15, 4, 20000); yds = carries * 4.3 + rng.normal(0, 8, 20000)
p1 = C("KXNFLRSHATT-x-P-15", "carries", "JAC", "yes", player="Travis Etienne", hit=carries > 14.5)
p2 = C("KXNFLRSHYDS-x-P-60", "rushing_yards", "JAC", "no", player="Travis Etienne", hit=~(yds > 59.5))
p3 = C("KXNFLRSHYDS-x-P-60", "rushing_yards", "JAC", "yes", player="Travis Etienne", hit=yds > 59.5)
assert is_hedge(p2, [p1]) and not is_hedge(p3, [p1])
qb = C("KXNFLRSHYDS-x-Q-10", "rushing_yards", "JAC", "no", player="Trevor Lawrence", hit=~(carries > 16))  # strongly anti-correlated via shared sim
assert is_hedge(qb, [p1]), "sim correlation catches cross-player hedge"
indep = C("KXNFLRECYDS-x-R-40", "receiving_yards", "JAC", "yes", player="Brian Thomas", hit=rng.random(20000) > 0.5)
assert not is_hedge(indep, [p1])
# selection: the hedge is skipped, the better-EV side kept
picks = _select_conservative([C(a.ticker, "side", "JAC", "yes", ev=0.03), C(b.ticker, "side", "JAC", "no", player="JACDAL 2H", ev=0.02),
                              C("KXNFLRSHYDS-26DEC27JACDAL-JACTLAWRENCE16-10", "rushing_yards", "JAC", "yes", player="Trevor Lawrence", hit=carries>15)], 1000, 800)
names = [c.ticker for c, n, s in picks]
print(names)
assert a.ticker in names and b.ticker not in names
print("hedge tests passed")

# no loosened game lines (user's rule, 2026-12-31): a line that only passes a loosened step is skipped,
# a prop at the same step is kept, and a strict line is kept
strict_line = C("KXNFLTOTAL-26JAN03AAABBB-45", "total", "", "yes", game="AAABBB", price=0.55, ev=0.02, pb=0.60)
loose_line = C("KXNFLSPREAD-26JAN03CCCDDD-CCC3", "side", "CCC", "yes", game="CCCDDD", price=0.47, ev=0.005, pb=0.49)
loose_prop = C("KXNFLRSHYDS-26JAN03CCCDDD-CCCX1-50", "rushing_yards", "CCC", "yes", player="X One", game="CCCDDD", price=0.47, ev=0.005, pb=0.49)
names = [c.ticker for c, n, s in _select_conservative([strict_line, loose_line, loose_prop], 1000, 800)]
print(names)
assert strict_line.ticker in names and loose_prop.ticker in names and loose_line.ticker not in names
print("loose game line rule passed")
