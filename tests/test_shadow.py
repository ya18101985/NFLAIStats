"""Shadow test: would-be unders are picked by the same rules, recorded, never placed, and reported."""
import sys, tempfile, sqlite3
from pathlib import Path
M = str(Path(__file__).resolve().parents[1]); sys.path[:0] = [M, M + "/scripts"]
from nfai.picks import Candidate, shadow_picks
import run_day as R, postmortem as P
from nfai.execute import Ledger

def C(t, player, stat, price, p, pb):
    return Candidate(t, "", f"{player} {stat} under", player, "AAA", stat, "no", price, p, p, p - price - 0.07 * price * (1 - price), 99, None, "AAABBB", pb, 0)
cands = [C("KXNFLRECYDS-x-A-20", "Al", "receiving_yards", 0.55, 0.60, 0.60),    # strict
         C("KXNFLRECYDS-x-A-25", "Al", "receiving_yards", 0.60, 0.66, 0.66),    # same player-stat: one only
         C("KXNFLREC-x-A-3", "Al", "receptions", 0.50, 0.53, 0.53),             # Al's third-best: dropped (2 a player)
         C("KXNFLRSHYDS-x-A-4", "Al", "rushing_yards", 0.56, 0.60, 0.60),       # Al's second-best
         C("KXNFLREC-x-D-3", "Dee", "receptions", 0.50, 0.53, 0.53),            # loose (price under 52c)
         C("KXNFLRSHYDS-x-B-30", "Bo", "rushing_yards", 0.58, 0.57, 0.55),      # books below price: dropped
         C("KXNFLRSHYDS-x-C-30", "Cy", "rushing_yards", 0.56, 0.62, None)]      # no book price: dropped
picks = shadow_picks(cands)
got = [(c.ticker, r) for c, r in picks]
print(got)
assert got == [("KXNFLRECYDS-x-A-25", "strict"), ("KXNFLRSHYDS-x-A-4", "strict"), ("KXNFLREC-x-D-3", "loose")], got
tmp = Path(tempfile.mkdtemp()); led = Ledger(tmp / "l.db"); logs = []
R.record_shadow(led, "2027-01-03 1000 AAABBB", cands, logs.append); R.record_shadow(led, "2027-01-03 1000 AAABBB", cands, logs.append)
assert led.db.execute("SELECT COUNT(*) FROM shadow").fetchone()[0] == 3, "recorded once, no repeats"
assert led.db.execute("SELECT COUNT(*) FROM bets").fetchone()[0] == 0, "nothing placed"
P.LEDGER = tmp / "l.db"; c = P.db(); P.update_shadow.__defaults__  # tables exist
c.execute("CREATE TABLE IF NOT EXISTS shadow_results (shadow_id INTEGER PRIMARY KEY, day TEXT, result TEXT, close_price REAL)")
c.execute("INSERT INTO shadow_results VALUES (1, '2027-01-03', 'won', 0.58)"); c.execute("INSERT INTO shadow_results VALUES (2, '2027-01-03', 'lost', NULL)")
c.execute("INSERT INTO shadow_results VALUES (3, '2027-01-03', 'won', 0.52)"); c.commit()
md = P.shadow_section(c, "2027-01-03", "2027-01-03")
print("\n".join(md)); assert any(l.startswith("| all | 3 |") for l in md)
print("shadow tests passed")
