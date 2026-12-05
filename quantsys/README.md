# quantsys

Quantitative research and trading system for Indian equities: research first, risk first.
No profitability is assumed; strategies must pass the validation protocol in
[`docs/PHASE_A_DESIGN.md`](docs/PHASE_A_DESIGN.md) before they get anywhere near capital.

**Status: the equity system works end to end on synthetic data:** data, research, backtesting,
validation, a deterministic risk engine, paper trading, a daily market-analysis agent, the
order manager, an OpenAlgo adapter, a CLI and a read-only dashboard. 137 tests pass.
**No strategy has passed validation on real NSE data yet.** Live trading is off by default and
needs four separate human steps (see below).

## Setup

```bash
cd quantsys
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pip install -e ".[dashboard]"  # optional: Streamlit dashboard
pytest                       # 137 tests, synthetic data only, no network
```

## Data workflow (run on your own machine)

```bash
# 1. Fill the raw cache with NSE bhavcopies (polite, cached, never re-downloads)
quantsys data download --start 2010-01-01 --end 2026-12-04
#    If NSE blocks automated downloads, download files in a browser and import them:
quantsys data import ~/Downloads/BhavCopy_NSE_CM_*.zip

# 2. Parse into normalised per-session Parquet files
quantsys data normalize

# 3. Validate, build the security master, adjust for corporate actions, write reports
quantsys data build --holidays config/nse_holidays.csv \
                    --corporate-actions config/corporate_actions.csv \
                    --identity-overrides config/identity_overrides.csv

# 4. Record the dataset hash (cite it with every research result)
quantsys data snapshot
```

Data lands under `./data` (override with `--data-root` or `QUANTSYS_DATA_ROOT`) and is
never committed. Reports: `data/reports/build_summary.json`, `data/reports/validation_issues.csv`.

## Try it offline (synthetic data)

```bash
quantsys demo --data-root demo_data            # paper-trades 60 synthetic sessions, prints the daily report
quantsys backtest --strategy momentum --min-turnover 5e7 --data-root demo_data
quantsys validate --strategy trend --grid '{"entry_n":[40,55]}' --train 200 --test 150 \
                  --min-turnover 5e7 --data-root demo_data
quantsys dashboard --data-root demo_data       # prints the `streamlit run ...` command
```

Every output from a synthetic data root is labelled SYNTHETIC. The numbers say nothing about real
markets. They show that the machinery works.

## Daily workflow on real data

```bash
# one-time
quantsys risk accept-limits --reason "initial limits"            # hashes config/risk_limits.yaml
quantsys validate --strategy momentum --grid '{"top_n":[6,8,10]}'  # walk-forward + gates + Monte Carlo
quantsys strategy promote momentum --to PAPER --reason "start paper trading"

# every trading day, after the bhavcopy is published (~18:00 IST)
quantsys daily --download                    # fills, stops, regime, opportunity scan, orders, report
quantsys orders list
quantsys risk status
```

`quantsys daily` writes `reports/daily/YYYY-MM-DD.md` and `.json`. Each file contains:
- the market summary and regime (advisory);
- the **opportunity table**: per stock, the strategy and signal, the stop, the size the risk engine
  would allow, and the reasons. The table holds rule matches. It does not hold predictions;
- the risk auditor's flags;
- paper-vs-backtest performance;
- the orders, with every risk decision.

Re-running the same day is idempotent.

Safety controls:
- `quantsys risk kill --reason ...` blocks all orders (so does creating `data/KILL`).
- A drawdown halt needs `quantsys risk reset-halt`.
- Editing `risk_limits.yaml` without running `risk accept-limits` again stops the system.

### Going live (not recommended until paper results match the backtest)
Every one of these steps is required:
1. A passing, non-synthetic verdict, and `strategy promote --to VALIDATED --verdict <json>`.
2. At least 60 paper sessions, then `--to LIVE_MANUAL`.
3. `QUANTSYS_LIVE_ENABLED=1`, plus `OPENALGO_API_KEY` / `OPENALGO_HOST` in the environment
   (never in files).
4. `quantsys live arm` each day, which requires typing the confirmation phrase.

`quantsys daily --mode LIVE` then reconciles with the broker and queues orders. Nothing is sent
until you run `quantsys orders approve LIVE-<date>`, which re-checks every order against fresh
quotes. Any mismatch between the broker and the order manager halts trading.

## Layout

```
src/quantsys/
  config.py                    settings (env-overridable, no credentials)
  cli.py                       `quantsys data ...`
  data/sources/nse_bhavcopy.py legacy + UDiFF parser, downloader, manual import
  data/schema.py               canonical column layout
  data/calendar.py             trading calendar from data + declared holidays
  data/validate.py             data-quality checks -> ValidationReport
  data/securities.py           stable security_id across renames and ISIN changes
  data/adjust.py               corporate-action adjustment (derived + curated cross-check)
  data/universe.py             point-in-time index membership, liquidity filter
  data/store.py                Parquet + DuckDB storage, snapshot hashing
  data/pipeline.py             download -> normalize -> build
  costs.py                     Indian delivery cost model (STT, stamp, exchange, SEBI, GST, DP)
  research/                    indicators, wide price panel, liquidity/membership masks
  strategies/                  momentum, mean reversion, breakout, trend following
  backtest/                    event-driven engine (next-open fills), shared portfolio logic, metrics
  validation/                  walk-forward, PBO, deflated Sharpe, bootstrap Monte Carlo, gates
  regime.py                    deterministic regime classifier (advisory)
  risk/                        RiskEngine (only source of ValidatedOrder), limits hash, kill switch, live arming
  execution/                   SQLite state store, OMS, OpenAlgo adapter, strategy lifecycle registry
  agents/                      daily market analyst, risk auditor, performance agent, LLM router, message bus
  daily.py                     end-of-day cycle (paper and live share it)
  cli_ops.py                   backtest / validate / daily / orders / risk / live / strategy / agents / demo
  dashboard/                   read-only Streamlit dashboard (only write: kill switch)
config/                        operator-maintained CSVs (holidays, corporate actions, index membership)
docs/                          design, assumptions, dev log, phase reports
```
