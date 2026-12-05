# Development log

## 2026-12-05: Phase A
- Wrote the feasibility, architecture and specification document (`PHASE_A_DESIGN.md`).
- Main conclusions: a 20%/month return is not a realistic target for a validated strategy. The initial market is NSE cash equities, long-only, swing/positional on daily bars. The primary baseline is regime-filtered cross-sectional momentum.

## 2026-12-05: Phase B (data ingestion and validation)
The open Phase A questions were not answered when Phase B started, so the defaults from the design were used:
- broker-agnostic
- ₹0 paid budget
- S1 as the primary strategy
- the proposed risk defaults

Built:
- Bhavcopy parser for both the legacy and UDiFF formats, with auto-detection. Zip and plain CSV are both accepted.
- Downloader: polite, write-once cache, atomic writes, 404 treated as a holiday, nothing cached unless it parses.
- Manual import path, for when NSE blocks automated downloads.
- Canonical schema with deterministic row order.
- Trading calendar.
- Validation suite: OHLC, volume, duplicates, weekend sessions, missing sessions, prev-close resets, large moves, stale prices.
- Security master that links ISIN changes and renames.
- Corporate-action adjustment: factors derived from NSE `prev_close`, cross-checked against a curated file, with a self-check.
- Point-in-time index membership and liquidity universe.
- Parquet/DuckDB store with snapshot hashing.
- Pipeline and CLI.

Bugs found by tests and fixed:
- Rows excluded by validation left gaps that looked like corporate actions (spurious factors). Fix: factors are now derived from the unfiltered rows, and the self-check only compares consecutive source sessions.
- Two test bugs: `df.isin` attribute access returned the DataFrame method, and the gap-test dataset had no market-wide sessions.

Tests: 47 passing, including a hypothesis property test and a byte-reproducibility test. Coverage is 97% of 720 statements.

Not done or blocked:
- NSE hosts are blocked by this cloud environment's network policy, so no real bhavcopy has been downloaded or parsed. The A-B1, A-B2 and A-B3 checks must be run on your machine.

## 2026-12-05: Phases C–H (equity system end to end)
Scope, by request: a complete equity pipeline, plus a daily agent that scans the market for opportunity stocks. The work is on branch `claude/brave-euler-blifld` and kept separate from other repos.

Built:
- **C, research and backtest:**
  - cost model and indicators;
  - wide price panel;
  - four strategies: momentum, mean reversion, breakout, trend;
  - event-driven backtester with next-open fills, ex-date share conversion and ATR trailing stops;
  - metrics.
- **D, validation:** walk-forward over a parameter grid, PBO, deflated Sharpe, stationary-bootstrap Monte Carlo (reports P(month ≥ 20%) honestly), 2x-slippage stress, parameter stability, acceptance gates, research notebook.
- **E, risk and execution:**
  - deterministic `RiskEngine`; `ValidatedOrder` cannot be built anywhere else;
  - limits are hash-accepted; kill switch; halts;
  - SQLite state store; OMS with idempotent client order IDs;
  - OpenAlgo adapter; reconciliation;
  - strategy lifecycle with promotion gates.
- **F, agents:**
  - regime classifier;
  - daily market analyst: opportunity table with confluence, risk-sized quantities and reasons;
  - risk auditor and performance agent;
  - LLM router: local first, budgeted paid models, facts-only validator, human fallback;
  - message bus.
- **G, daily runner:** one cycle for paper and live, with reports in markdown and JSON.
- **H, interfaces:** CLI (`backtest`, `validate`, `daily`, `orders`, `risk`, `live`, `strategy`, `agents`, `demo`, `dashboard`); read-only Streamlit dashboard.

Bugs found and fixed:
- **Look-ahead / paper divergence:**
  - Cause: the rebalance trigger used "last session of the month". On a panel sliced to today, every day looks like the last session, so paper trading rebalanced daily.
  - Fix: rebalance on the first session of the month.
  - Test: truncation-invariance.
- **Paper ≠ backtest:**
  - Cause: the risk engine rejected buys that the backtest filled, because sell proceeds were not credited within the batch.
  - Fix: the planner budgets cash with the same `sell_credit` the risk engine uses; orders are processed in rowid order; fills are sorted stably.
  - Test: paper trading now reproduces the backtest fill for fill, for momentum and mean reversion.
- **Trend strategy:** produced hundreds of unfillable orders. Fix: a gross-exposure budget in the planner.
- **Regime report contradiction:** the regime label blocked entries that the strategy's own tested filter allowed. Fix: the regime agent is advisory only (A-F1).
- Flag-fallback precedence bug in the state store; ATR proxy used before enough history existed.

Results on synthetic data (random walks with no edge, by construction):
- The momentum backtest loses money, which is correct.
- Mean reversion is positive gross and negative after costs.
- Validation rejects every strategy.

These results show that the machinery works. They say nothing about real markets.

Tests:
- 137 passing; coverage 91% of 3,493 statements.
- The dashboard page is exercised through Streamlit AppTest. It is not counted in coverage.

Not done or blocked:
- No real NSE data (the host is blocked here). Run `quantsys data download` on your machine, then `validate`.
- Point-in-time NIFTY 200 membership still needs curating.
- OpenAlgo endpoints are unverified (A-E3). LIVE mode is untested against a real broker.
- `scripts/check-divisions.sh` (repo CI) was not changed. A PR from this branch would fail that check until the CI is updated.
