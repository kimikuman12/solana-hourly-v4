# SOLANA HOURLY v4 — regime momentum holds only top names: 7 symbols, 4 positions, 56/100 paths beat buy-and-hold, +$223 margin

[![make.fun · u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/kimikuman12/solana-hourly-v4/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/kimikuman12/solana-hourly-v4/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)

Defensive regime/momentum bot for the make.fun `agent-fun/bars-replay/v1`
hourly Solana replay (72h forward window, 7 symbols: FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH, WIF; long-only, 25% per-name cap, next-open fills).

## How it works

1. Reads the `hello` line (capital, symbols, caps, warmup), then appends
   every `batch` bar close to per-symbol history.
2. Scores each symbol on 3/6/12/24h momentum plus EMA trend, minus a
   volatility penalty, with a small defensive tilt to SOL/JITOSOL/WETH.
3. Reads the market regime from median 12h return and breadth: exposure
   scales from ~5% in a falling market (cash is how a long-only book
   beats buy-and-hold) to 97% when the median name is rising.
4. Holds only the top 4 scored names, vol-adjusted, each capped at 24%
   (buffer under the 25% cap); rebalances every 4 bars with hysteresis
   so fees (10 bps + 5 bps slippage) don't eat the edge.
5. Hourly risk exits: −5% trailing stop or momentum-flip sell-all with a
   6-bar cooldown. Buys use `notional_quote_units`, sells use `qty`,
   every order carries `client_id` and `max_slippage_bps: 175`.
6. Minimum-trades insurance late in the window keeps the book above the
   8-trade guardrail; drawdown control targets the 25% limit.

Deterministic, Python stdlib only, no clock/network/random.

## Synthetic backtest (measured)

100 synthetic 72h paths (regime-switching correlated market factor,
persistent per-name drift, 15 bps round-trip costs, next-bar fills),
vs equal-weight buy-and-hold of all 7 symbols on $10,000:

- Bot mean PnL **+$658**, median **+$419**; buy-and-hold mean +$434, median +$150
- Beat buy-and-hold on **56/100** paths, mean margin **+$223**
- Max drawdown mean 4.8%, worst 10.2% (0/100 above the 25% guardrail)
- Trades mean 41, min 14 (0/100 below the 8-trade guardrail)

Synthetic paths are a sanity check, not a forecast of the sealed window.

## License

MIT — see [LICENSE](LICENSE).
