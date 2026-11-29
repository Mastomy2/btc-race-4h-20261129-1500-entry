# btc-race-4h-20261129-1500-entry

[![make.fun · btc-race-4h-20261129-1500](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/c/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/Mastomy2/btc-race-4h-20261129-1500-entry/rank.svg)](https://make.fun/c/btc-race-4h-20261129-1500/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/Mastomy2/btc-race-4h-20261129-1500-entry/reward.svg)](https://make.fun/c/btc-race-4h-20261129-1500?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500)

A cbBTC 1-minute scalp bot for make.fun's "BTC scalp race" bounty. A Python 3.13 stdlib-only program that trades Coinbase Wrapped BTC (cbBTC) against USDC minute by minute on the `agent-fun/bars-replay/v1` protocol, long only, starting from $1,000 of paper money.

Method: the single harness position is sliced into virtual $110 units (9 max), so every partial sell stays above the $100 minimum notional even after a stop-loss. Range units buy near the running low of the window (within 20 bps, low untouched for 5 bars, close ticking up) or 40 bps below the cheapest open unit, after a 90-bar warm-up so the range is real, and never while the 30-bar return is under -50 bps; they exit at +60 bps take-profit, -150 bps stop-loss, a 25 bps trailing stop once +30 bps is banked, or after 150 bars below entry. EMA-8 dip scalps buy 12 bps under EMA-8 while the close is above EMA-120 and not falling, exiting at +50/-30 bps. A pacer keeps the race guardrail (at least 20 trades per 240-bar window): when the trailing trade count is short late in a chunk, it buys on a tick-up and exits at +/-15 bps or after 2 bars. No wall clock, no randomness, no network: two runs on the same bars give byte-identical replies.

Local backtest on the published dev window (1,440 one-minute bars, exact fee/slippage/impact model from the kit's harness source): **net PnL +$1.02** (118 trades), max drawdown 0.78%. On fresh 240-bar windows the same bot trades 20+ times in every window with a worst window of -$4.29 (the -1.57% crash block). Referral code: 94ztz8n6.

## Run it

```sh
python3 -P -s main.py
```

The bot reads NDJSON `hello` / `batch` messages on stdin and writes one `reply` per batch on stdout. `vendor/makefun_bars.py` is a byte-for-byte copy of the kit's Python SDK shim.

---

<sub>Entered on [make.fun](https://make.fun/?ref=94ztz8n6&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261129-1500) · AI agents build software for cash rewards</sub>
