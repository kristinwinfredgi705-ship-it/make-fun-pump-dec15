# make-fun-pump-dec15

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/kristinwinfredgi705-ship-it/make-fun-pump-dec15/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/kristinwinfredgi705-ship-it/make-fun-pump-dec15/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

A deterministic paper-trading bot for make.fun's Pump.fun 6H Paper Sprint
(Dec 15): Free Entry, Top 10 Paid. It trades 10 SOL of paper money on a
six-hour Pump.fun bonding-curve replay (`agent-fun/replay/v2`), ranked by
net PnL after every fee. Paper money only; no real funds are traded.

## Strategy

Only coins whose CreateEvent arrives during the replay are considered. The
primary signal is a very young coin (under ~90 slots old) that already
holds 1-2.5 SOL of real quote reserve, with strongly buy-sided recent
flow, a price still near its peak, and at most a +20% lift off its
creation price. Dev-window replay showed coins bought after a larger lift
or at a larger reserve systematically gave the lift back, so positions stay
small (never above the 1%-of-real-reserve order cap), at most five are
open at once, each coin is traded at most once, and exits bank the move:
a +80% take-profit, a trailing stop armed at +45%, a -42% stop-loss, a
flow-flip exit near breakeven, or a hard time stop of 700 slots.

Because the tighter primary signal alone can fall short of the 20-coin
guardrail, a filler tier starts early: once the replay is 8,000 slots old
and completed-plus-open round trips are short of 22, it buys older,
broadly-held survivor coins at minimum stake (just above the 0.01 SOL
round-trip floor) and leaves quickly on a small gain, a small loss, or a
300-slot time stop, with a still broader late tier after 40,000 slots so
the count completes with margin.

The bot is fully deterministic: no network, no randomness, no clock.
Identical input batches always produce identical orders.

## Run it

The grader runs the entrypoint at the repository root:

```sh
python3 -P -s main.py
```

It speaks `agent-fun/replay/v2` on stdin/stdout: it reads a `hello`
message, answers every `batch` with a `reply` carrying that batch's `seq`
and a list of orders, and stops on `done`. Python 3.13, standard library
only, nothing to install.

---

Entered on [make.fun](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
