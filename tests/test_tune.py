import sys, tempfile, json, datetime as dt, sqlite3
from pathlib import Path
from pathlib import Path as _P
M = str(_P(__file__).resolve().parents[1])
sys.path[:0] = [M, M + "/scripts"]
import postmortem as P
from nfai import tuning
tmp = Path(tempfile.mkdtemp())
P.LEDGER = tmp / "l.db"; P.LEARN = tmp / "learning"; P.LOG = P.LEARN / "LEARNING_LOG.md"; tuning.PATH = tmp / "tuning.json"
c = P.db()
c.execute("CREATE TABLE bets (id INTEGER PRIMARY KEY, wave TEXT, kind TEXT, ticker TEXT, title TEXT, outcome TEXT, limit_price REAL, contracts REAL, filled REAL, status TEXT, note TEXT, p REAL, order_id TEXT, created_at TEXT)")
i = 0
def add(day, ticker, price, won, close, tier="loose", n=1):
    global i
    for _ in range(n):
        i += 1
        c.execute("INSERT INTO bets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (i, f"{day} 1300 AAABBB", "single", ticker, f"bet{i}", "yes", price, 100, 100, "filled", "", 0.55, "", ""))
        cost = 100 * (price + P.fee(price))
        c.execute("INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (i, day, f"{day} 1300 AAABBB", tuning.category(ticker), tier, price, 0.55, 100, cost, 100 if won else 0, "won" if won else "lost", close))
# quarter spreads: 22 bets, win 35%, price fell 2c -> bad
for j in range(22):
    add("2026-12-0%d" % (1 + j % 9), "KXNFL4QSPREAD-26DEC01AAABBB-AAA3", 0.48, j % 20 < 7, 0.46)
# rushing yards props: 25 bets, win 70% at 55c, price rose -> good, but no bump so no change
for j in range(25):
    add("2026-12-1%d" % (j % 9), "KXNFLRSHYDS-26DEC10AAABBB-AAAX1-50", 0.55, j % 10 < 7, 0.58)
# cheap band 40-45c: 21 bets lose with price falling -> floor up
for j in range(21):
    add("2026-12-2%d" % (j % 9), "KXNFLRECYDS-26DEC20AAABBB-AAAY1-40", 0.42, j % 4 == 0, 0.40, n=1)
c.commit()
ch, t = P.tune(c, "2026-12-29")
for x in ch: print("-", x["learned"], "=>", x["changed"])
assert t["categories"]["line: quarter spread"]["ev_bump"] == 0.01
assert t["price_floor"] == 0.43
assert "prop: rushing yards" not in t["categories"]
tuning.save(t); P.write_log("2026-12-29", ch)
assert tuning.allows("KXNFL4QSPREAD-x-AAA3", 0.50, 0.012, 0.0, "2026-12-30") and not tuning.allows("KXNFL4QSPREAD-x-AAA3", 0.50, 0.008, 0.0, "2026-12-30")
assert not tuning.allows("KXNFLREC-x-Y-3", 0.42, 0.05, 0.0, "2026-12-30"), "under new floor"
assert tuning.allows("KXNFLREC-x-Y-3", 0.55, 0.0, 0.0, "2026-12-30")
# cooldown: next day no new change for the same dials
ch2, _ = P.tune(c, "2026-12-30"); assert not ch2, ch2
# after cooldown, still bad with 15 new bets -> bump again; repeated -> block
for k, day in enumerate(["2027-01-06", "2027-01-14", "2027-01-22", "2027-01-30"]):
    for j in range(16): add(day, "KXNFL4QSPREAD-27JAN06AAABBB-AAA3", 0.48, j < 4, 0.46)
    c.commit(); ch3, t3 = P.tune(c, day); tuning.save(t3); P.write_log(day, ch3)
    print(day, t3["categories"]["line: quarter spread"])
q = tuning.load(fresh=True)["categories"]["line: quarter spread"]
assert q["blocked_until"], q
assert not tuning.allows("KXNFL4QSPREAD-x-AAA3", 0.50, 0.10, 0.0, "2027-02-01")
# block lapses -> probation
ch4, t4 = P.tune(c, (dt.date.fromisoformat(q["blocked_until"]) + dt.timedelta(days=1)).isoformat())
print("after block:", [x["changed"] for x in ch4])
assert t4["categories"]["line: quarter spread"]["ev_bump"] == tuning.EV_BUMP_MAX and not t4["categories"]["line: quarter spread"]["blocked_until"]
# damaged file -> defaults; out-of-limit values clamped
tuning.PATH.write_text("{bad json"); assert tuning.load(fresh=True)["price_floor"] == 0.40
tuning.PATH.write_text(json.dumps({"price_floor": 0.9, "categories": {"x": {"ev_bump": 5}}}))
t5 = tuning.load(fresh=True); assert t5["price_floor"] == 0.52 and t5["categories"]["x"]["ev_bump"] == tuning.EV_BUMP_MAX

print("tuning tests passed")
