# trading-desk-data

Free price collector and backtests for the Trading Desk paper-trading lab.

- `collect.py` (GitHub Actions): Yahoo 15-minute bars into `data/<IN|US>/<SYM>.csv`, plus `data/scan.json` (today's movers).
- `backtest.py IN|US`: runs the paper engine (`engine.py`) over the history, tests stock selection and tunes parameters with a train/test split.
- `universe.json`: the stocks tracked. Paper trading research only; not investment advice.
