# quantsys

Quantitative research and trading system for Indian equities: research first, risk first.
No profitability is assumed; strategies must pass the validation protocol in
[`docs/PHASE_A_DESIGN.md`](docs/PHASE_A_DESIGN.md) before they get anywhere near capital.

**Status: Phase B (data ingestion and validation) is implemented and tested. No strategy,
risk, broker or live-trading code exists yet. Live trading is not possible.**

## Setup

```bash
cd quantsys
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                       # 47 tests, synthetic data only, no network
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
config/                        operator-maintained CSVs (holidays, corporate actions, index membership)
docs/                          design, assumptions, dev log, phase reports
```
