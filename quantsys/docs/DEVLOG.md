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
