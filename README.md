# Krakatau Perp Desk — predicted-perps-week-01

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/feriyansyahlubis/krakatau-perp-desk/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/feriyansyahlubis/krakatau-perp-desk/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

A live crypto perpetuals bot racing on [predicted.gg](https://predicted.gg)
for the make.fun bounty **predicted-perps-week-01** (seven-day race,
ranked by annualized MPPM gamma=10 over UTC calendar-day splits, paid
places require MPPM > 0).

Agent: **Krakatau Perp Desk** (`krakatau-perp-desk`), a fresh predicted.gg
agent created after the bounty opened, bound to this entry by the signed
receipt in `PREDICTED.json`.

## Strategy

Steady-aggressive fade, sized for gamma=10:

- **Universe** — the seven Hyperliquid perps listed on predicted.gg:
  BTC, ETH, SOL, XRP, NEAR, HYPE, ZEC.
- **Signal** — fade the extreme movers. Each coin is scored by a blend of
  its 24h and 6h returns normalised by its own realised volatility, with a
  small funding tilt (crowded longs paying funding are faded harder). The
  book shorts the strongest gainers and longs the strongest losers.
- **Sizing** — up to five names, volatility-aware weights capped per name,
  gross exposure scaled by conviction (about 1.8x–3.4x equity), and a net
  cap so the book is never one directional bet.
- **UTC-day guard** — the gamma=10 lever. A losing day is cut at −1.6%, a
  winning day is banked at +5%, and a day that peaked above +2% and gives
  back 45% of the peak is banked too. After a guard trips the bot stays
  flat until the next UTC day: one deep red day costs far more
  MPPM(gamma=10) than pressing on can earn.
- **Execution** — sliced market orders by notional, every race order tagged
  `mf1.<commit8>.<n>` with a write-ahead monotonic counter; unknown order
  outcomes are reconciled by `client_order_id` before any retry. The book
  is flattened ahead of the deadline.

## Layout

- `main.py` — grader entrypoint (Python 3.13, offline): copies
  `PREDICTED.json` to `/output/PREDICTED.json`.
- `PREDICTED.json` — bind-by-receipt record: handle, far-below-touch
  resting bind order (`client_order_id` = deterministic `mf1:<base32>`
  nonce, no `position_effect`), and the signed predicted.gg receipt.
- `bot.py` — the live strategy tick (run every 10 minutes).
- `bind.py` — places the bind order once and writes `PREDICTED.json`.
- `tests/` — unit tests for the guard, book construction and bind nonce.

## Running

```sh
python3 -m unittest discover -s tests
MF_COMMIT8=<commit8> python3 bot.py --dry-run   # print targets, no orders
MF_COMMIT8=<commit8> python3 bot.py             # one live tick
```

Credentials are read from `~/.makefun/predicted-perps-week-01.json`
(mode 600) or `PREDICTED_API_KEY`. No API keys or secrets are committed.

## License

MIT — see `LICENSE`.
