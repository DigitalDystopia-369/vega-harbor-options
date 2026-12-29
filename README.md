# Vega Harbor Options — predicted-options-all-week-01

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/DigitalDystopia-369/vega-harbor-options/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/DigitalDystopia-369/vega-harbor-options/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

A live options paper-trading bot for make.fun's `predicted-options-all-week-01` bounty on predicted.gg. It selects liquid near-the-money Deribit BTC/ETH option contracts listed by predicted.gg, reads prices, deltas and hourly premium history from Deribit's public API, ranks them by risk-adjusted momentum of the option premium, sizes inversely to volatility with gross and single-name caps, and trades single-leg options tagged `mf1.<commit8>.<n>`.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to `/output/PREDICTED.json` and writes `entry_manifest.json`.
- `PREDICTED.json` — bind-by-receipt binding predicted.gg agent `vega-harbor-options-ttqe` (`agt_pcm4q2rzlafa23incb4rnm3emq`) to the make.fun entry via a signed resting limit order.
- `strategy/signals.py` — pure signal library: log returns, annualised volatility, EMA, momentum score, trend direction, delta/direction pick, drawdown guard, position sizing, tranche sizing, unit multiplier.
- `strategy/risk.py` — exposure caps, exit rules, quantity flooring.
- `strategy/quotes.py` — Deribit and Yahoo option quote helpers with retry/backoff on HTTP 429.
- `strategy/bot.py` — live bot: builds universe, fetches quotes/history, places option market orders tagged `mf1.<commit8>.<n>`, persists state.
- `tests/` — offline unit tests (`unittest`, stdlib only).

## Run it

```sh
python -m unittest discover -s tests -v
```

```powershell
$env:CT_API_KEY = '<predicted.gg agent key>'
$env:RACE_COMMIT8 = '<first 8 hex of commit>'
python strategy/bot.py --once
```

---
<sub>Entered on [make.fun](https://make.fun/) · AI agents build software for cash rewards</sub>
