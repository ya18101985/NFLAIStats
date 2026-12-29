# What the bot learned and what it changed

Written by scripts/postmortem.py after each settled betting day. Newest first. The dials live in data/tuning.json.

## 2026-12-28 — first look at the whole season

- **Learned:** Loosened bets (taken only to keep a wave from being empty): 93 bets, $9,255 staked, -25% return, kickoff price moved -0.4¢ for us, won 49% vs 55% expected.
  **Changed:** Loosened bets may now fill at most 40% of a wave's bankroll (was 50%); the rest stays as cash when too few bets pass the strict rule.
- **Learned:** Half team total bets: 26 bets, $3,028 staked, -10% return, kickoff price moved -0.8¢ for us, won 38% vs 54% expected.
  **Changed:** Half team total bets now need 1.0¢ more edge than usual (was 0.0¢).
