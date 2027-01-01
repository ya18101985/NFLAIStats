# NFAIstats

## Project
Automated NFL betting on Kalshi, focused on player props, with a few parlays. A model projects
player stats, compares them with Kalshi prices, sizes bets by the user's rules, and places them
on the user's real Kalshi account through the API. Standalone project; unrelated to the Stock
Trading / trading-bot project.

## Layout
- `nfai/kalshi.py`: Kalshi API client (public data, portfolio, guarded orders). V2 orders quote
  from the YES side: buying NO at p is `side=ask, price=1-p`. Buying a combo (parlay) means
  accepting the maker's NO bid (`accepted_side="no"`), price 1 - no_bid.
- `nfai/data.py`: nflverse downloads (play-by-play, weekly stats, snaps, NGS, injury reports) into `data/`.
- `nfai/model.py`: usage x efficiency x opponent x weather projections, simulated per team.
  Rain or snow forecast during a game (`slate.weather_at`) lowers the model's chance of passing and
  receiving overs (WET_SHIFT in picks.py), tested by `scripts/factor_test.py` (2026-12-31): it helped in
  every held-out season; cold, short weeks, byes and rest advantage did not, so they are not used. Players on
  the week's injury report who still play get their usage cut by last practice (INJURY_USAGE).
- `nfai/slate.py`: games, kickoffs, lines, ESPN injuries, Open-Meteo wind, Kalshi prop markets.
- `nfai/picks.py`: calibration, market blend, filters, sizing, parlay selection.
- `nfai/execute.py`: order placement, parlay RFQs, SQLite ledger (`ledger/ledger.db`).
- `scripts/run_day.py`: waits for each wave and runs it. `scripts/preview.py`: dry-run picks.
  `scripts/backtest.py [start] [end] [seasons...]`: walk-forward calibration over any seasons
  (refit CAL_A/CAL_B in picks.py from it; judge model changes by its overall Brier score).
  `scripts/clv.py`: read-only check of each single's price paid vs. Kalshi's price at kickoff.
  `scripts/kalshi_check.py`: read-only balance/positions/fills.
- `scripts/postmortem.py` + `nfai/tuning.py`: nightly post-mortem and self-tuning (see below).

## Credentials
Kalshi key lives in `~/.kalshi/` (`key_id.txt`, `private_key.pem`), never in the repo. Never
print or read the key contents into the conversation. `~/.kalshi/STOP` halts all waves.

## Betting rules (agreed with the user, 2026-10-30)
- Pregame only, except the Sunday 10 AM wave's top-ups (see below). Unfilled pregame orders
  expire 1 minute before kickoff; top-ups after kickoff rest 2 minutes.
- Parlays: OFF since the 2026-11-08 post-mortem (PARLAY_SHARE = 0; 21 settled parlays returned -51%,
  mostly bought above our own odds). Earlier rule: 20% into up to 4 parlays, best quote at the deadline.
- Singles: the rest, 5-15% of the wave bankroll each (half-Kelly, clamped), scaled up so the full
  wave bankroll is used; if they can't be, edge bars step down (RELAX_STEPS) but never below
  break-even: no filler bets (user's choice, 2026-11-08; negative-edge singles returned -22%).
  Full allocation goes into edge bets instead: if the 15% cap can't place the budget, the per-bet
  cap rises (BIG_STAKE_CAPS 25/40/60/100%) until the break-even-or-better bets absorb it.
- Sportsbook lines (The Odds API, key in `~/.kalshi/odds_api_key.txt`) are a third opinion.
  Conservative singles (user's choice, 2026-11-14, after 100 settled singles: model-only bets -21%,
  45-50c coin flips won half): only contracts priced 52-66c that the books rate above the price
  plus fee, with blended EV >= 0.5c (>= 0 on the relax step). No model-only bets (group B) and no
  group C (`MODEL_ONLY_BETS = False` in picks.py brings both back). Unders stay allowed.
  Strict bets are capped at 20% of the wave each, with no limit on the wave total. No empty waves
  (user's choice, 2026-11-14): if strict bets place under half the bankroll, LOOSE_STEPS widen the
  price range (to 40-75c) and let the books sit up to 3c below break-even, step by step, 15% per
  bet, until half the bankroll is placed. This overrides "no filler" for those loosened bets only.
- No loosened game lines (user's rule, 2026-12-31): game lines are bet only when they pass the strict
  rule, never as loosened filler (LOOSE_GAME_LINES in picks.py). Season to date: strict lines +4% (27),
  loosened lines -42% (41). Loosened props are still allowed.
- Game lines (`nfai/gamelines.py`): winner/spread/total for full game, halves and quarters, plus
  team totals (full, 1H), priced only against the books (70% books / 30% Kalshi mid); they
  join group A. Quarter lines need an exact book line; partial-game winners need a 3-way book
  price. Not used in parlays.
- Props only on players with real usage over the last 4 games: RB 12+ touches, WR/TE 5+ targets,
  QB confirmed starter; skip anyone Questionable/Doubtful/Out/IR. Depth chart (nflverse, refreshed
  each wave): QB must be QB1; skip players off the chart or whose starter status (QB1/RB1/WR1-3/TE1)
  changed in the last 14 days.
- Wave bankroll = free cash (balance less resting orders), max $5,000 (user's choice, 2026-11-08):
  Europe 100%. Sunday 10 AM wave 80%: bets from 9:45 PT, then every ~90 s bets newly arrived
  Europe payouts (at live prices, no guard, user's choice) until the Europe bets settle or 10:10.
  1:05, 1:25 and the night game: all cash. TNF/MNF: 100%.
  Night game (user's choice, 2026-11-08): after its first bets, keeps betting newly settled afternoon
  payouts every ~90 s until those games settle or 3 min before kickoff (pregame only).
- In-game cutoff (user's rule, 2026-11-14): no new bets on a game once 7 minutes of its game clock
  have gone (ESPN clock, checked every round; MAX_GAME_MINUTES in run_day.py). If ESPN can't be
  read, only games before kickoff are bet.
- No balance floor (user's choice, 2026-11-08): the 40% safety stop was removed so every wave can
  spend all available funds. Only the STOP file halts betting.
- No hedges inside a wave (user's request, 2026-12-28): `picks.is_hedge` skips a bet that pulls against
  one already chosen on the same game (opposite team on the margin, over vs under on overlapping
  periods' points, a player's over vs under in the same stat family, or same-team props whose
  simulated outcomes correlate at HEDGE_CORR or below). The higher-EV bet is kept.
- Self-learning (user's choice, 2026-12-28: changes apply on their own, every change logged): after a
  day's bets all settle, the Bets workflow runs `scripts/postmortem.py --auto`. It records results and
  kickoff prices (ledger table `results`), writes and emails `learning/daily/<day>.md`, then tunes
  `data/tuning.json` and logs what it learned and changed in `learning/LEARNING_LOG.md`. Dials (hard
  limits in nfai/tuning.py; they can only make betting stricter than the rules above, or undo the
  tuner's own earlier tightening): extra edge per kind of bet (0-3c, then a 28-day block, then
  probation), the price floor (40-52c) and ceiling (66-75c), and the share loosened bets may fill
  (20-50%, overriding "no empty waves" downward only). It acts only with 20+ settled bets (15+ since
  its last change) showing both a loss over 10% and the kickoff price moving against us; 7-day
  cooldown per dial; at most 3 changes a night. Delete data/tuning.json to return to the rules as written.
- Shadow test (user's choice, 2026-12-31): unders on players who miss only the role rule (RB under 12
  touches, WR/TE under 5 targets over the last 4 games; settled depth-chart role, 3+ games) are priced
  in a separate simulation (real bets unchanged), and those passing the strict or a loosened rule are
  recorded in the ledger's `shadow` table, never bet. The post-mortem reports how they would have done;
  the user decides whether to bet them for real once there are 20-30.
- Halftime live bets (user's request, 2026-12-31; experimental, an exception to "pregame only"): only when
  the Bets workflow is started by hand with halftime=true (`scripts/halftime.py --live`). At halftime it
  moves each player's usage 35% toward his first-half share (the "hot hand" that carries over is role;
  efficiency stays at the pregame level), sets the second-half script from the score, simulates the
  second half, and prices full-game props as first-half stat + simulation (model 40% / Kalshi 60%; no
  live book lines). At most 3 bets, $50 each, total min(15% of cash, $150); needs 4c+ edge, 40-70c;
  orders expire after 8 minutes. Never scheduled automatically.
- Fully automatic placement (user's choice). The user prefers plain language and one decision
  at a time.

## Cloud operations (since 2026-11-06)
- Live bets run automatically on GitHub Actions (`.github/workflows/bets.yml`, since 2026-11-12, user's
  choice: no manual setup per week through the Super Bowl). It runs only on game days: two runs per
  betting wave, 20 and 8 min before its bet time, each `scripts/cloud_tick.py --live --window 60`
  (looping while it prints MORE), then any due settlement emails; plus two runs after each day's
  last game (4.5 h and 15 h after kickoff) that only send settlement emails. A failed wave or a
  crashed run emails an alert (`scripts/alert.py`). The cron lines come from the NFL
  schedule via `scripts/plan_runs.py` (covers Sunday flex slots, Week 18 and playoff slots); rerun it
  and push if the schedule changes outside those slots. Secrets in the repo's Actions settings:
  KALSHI_API_KEY_ID, KALSHI_PRIVATE_KEY, ODDS_API_KEY, NFAI_MAIL_KEY. Without the Kalshi secrets, or
  after Feb 16 2027, each run exits doing nothing.
- Schedule changes (user's request, 2026-11-14): `.github/workflows/schedule-watch.yml` runs
  `scripts/schedule_watch.py` three times a day. It reads the day's real kickoffs from ESPN (any
  weekday), and for a wave no cron line reaches it starts the Bets and Dashboard workflows itself
  and emails a note. A workflow cannot rewrite its own cron lines, so `plan_runs.py` is still rerun
  by hand to make a change permanent.
- Never run `run_day.py` or `cloud_tick.py --live` by hand while the workflow is enabled: it uses a
  concurrency group, but a hand run outside it can double-bet. Pause: Actions > Bets > Disable workflow.
- Public dashboard (user's request, 2026-11-14): `.github/workflows/dashboard.yml` runs
  `scripts/dash_live.py` on game days (run times from `plan_runs.py`): every 2 min during games it
  rebuilds the page and force-pushes its data to branch `dashboard-live`; the page is served by
  GitHub Pages from branch `gh-pages` (https://ya18101985.github.io/NFLAIStats/) and polls that data
  every 90 s. No Claude session involved; the old claude.ai artifact dashboard and its
  `dash_wait.py` loop were removed (2026-11-14).
- Emails: each wave emails yash.us.visa@gmail.com twice (bets placed; settlement), through the user's
  Apps Script mailer (`nfai/report.py`, key in env NFAI_MAIL_KEY). The cloud has no SMTP.
- Kill switch from a phone: add a file named `STOP` at the repo root on GitHub.
