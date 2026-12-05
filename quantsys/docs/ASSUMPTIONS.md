# Assumptions register

Each assumption has an ID, the phase that introduced it, how it is checked, and its status.
Items marked **[verify]** must be confirmed against primary sources before research results are trusted.

| ID | Phase | Assumption | How checked / mitigated | Status |
|---|---|---|---|---|
| A-B1 | B | NSE switched the cash-market bhavcopy to the UDiFF format on 2024-07-08, and the URL templates in `config.py` are current. **[verify]** | Configurable (`QUANTSYS_NSE_*_URL`, `udiff_cutover`); parser auto-detects the format from the columns, not the date | Open |
| A-B2 | B | Bhavcopy column names are as documented in `nse_bhavcopy.py`. **[verify with one real file of each format]** | Parser fails loudly on unknown or missing columns; nothing is cached unless it parses | Open |
| A-B3 | B | On an ex-date, NSE's `prev_close` is adjusted for splits, bonuses and rights, so `prev_close_t / close_{t-1}` is the adjustment factor. **[verify on known events, e.g. a recent large-cap split]** | Cross-check against the curated corporate-actions file; mismatches are warnings; adjusted-return self-check | Open |
| A-B4 | B | Ordinary cash dividends do not reset `prev_close`. Adjusted series are **price return, not total return**. | Documented. Momentum ranking is affected only slightly. Benchmarks must be compared on a like-for-like basis (price index vs price series, or add dividends later) | Accepted for v1 |
| A-B5 | B | ISIN is stable except on face-value changes; symbols change on renames and can be reused. | Security-master linking rules plus a manual overrides file; identity events are written to `derived/identity_events.parquet` for review | Accepted |
| A-B6 | B | A symbol continuing under a new ISIN within 10 market sessions is the same security. | Tested; overrides for exceptions (demergers, scheme-of-arrangement relistings need manual review) | Accepted |
| A-B7 | B | Series EQ and BE are the tradable universe; EQ is preferred when both exist on one day. | Configurable `series`; tested | Accepted |
| A-B8 | B | Weekdays without a bhavcopy are holidays only if declared in `nse_holidays.csv`; otherwise they are flagged. | `missing_session` warnings | Accepted |
| A-B9 | B | Rows with impossible OHLC values or duplicates are excluded (both duplicate copies). Adjustment factors are still derived from all rows so that exclusions do not fake corporate actions. | Tested | Accepted |
| A-B10 | B | A move over 20% is a warning, not an error (F&O stocks have no circuit limits). | `large_move` warnings for review | Accepted |
| A-B11 | B | Point-in-time NIFTY 200 membership must be curated by hand from NSE press releases; there is no free machine-readable history. | Loader validates consistency (no double add, no remove of a non-member) | **Data not yet curated** |
| A-B12 | B | Re-running the pipeline with the same raw files and library versions gives byte-identical Parquet output. | Reproducibility test; snapshot hashes. A pyarrow upgrade may change bytes (same values), so the environment must be pinned with a lockfile | Accepted |
| A-C1 | C | Signals use adjusted closes; fills happen at the **next session's open** on raw prices, with 10 bps slippage, a 2% limit buffer and a 1% cap on volume participation. Stops are checked on the close and exit at the next open, so gaps are taken in full and the stop is not a guaranteed price | Conservative choice; 2x-slippage stress test in the gates | Accepted |
| A-C2 | C | Cost schedule in `config/costs_india.yaml` (STT 0.1% both sides on delivery, stamp 0.015% on buys, etc.). **[verify against your broker's current contract note]** | Config-driven; tested against a hand computation | Open |
| A-C3 | C | Monthly strategies rebalance on the **first session of each month**, using information up to the prior close. This is truncation-invariant, so paper trading equals backtest | Test: decisions unchanged when future data is cut off | Accepted |
| A-D1 | D | Validation thresholds (OOS Sharpe ≥ 0.7, DSR prob ≥ 0.9, PBO ≤ 0.3, max DD ≤ 25%, 2x-slippage Sharpe ≥ 0.4, parameter stability ≥ 50%, beat benchmark, ≥ 100 OOS trades) are judgement calls, not industry standards | Configurable `Gates`; every verdict records the values | Accepted |
| A-D2 | D | Dividends are not in adjusted prices, so returns are price return and slightly understate real momentum/trend P&L | See A-B4 | Accepted |
| A-E1 | E | When planning, sell proceeds count as 97% available for same-day buys (`sell_credit`). **[verify your broker's same-day sale-proceeds credit rule]** | Risk engine applies the same credit, so paper and backtest agree | Open |
| A-E2 | E | Price collar of 3% for end-of-day orders placed for the next open | Configurable in `risk_limits.yaml` | Accepted |
| A-E3 | E | OpenAlgo REST endpoints and payloads (`placeorder`, `orderstatus`, `holdings`, `funds`, `quotes`). **[verify against your OpenAlgo version]** | Adapter isolated behind `BrokerAdapter`; tested with a fake session only; reconciliation halts on any mismatch | Open |
| A-F1 | F | The regime classifier is advisory. Each strategy applies its own tested market filter; the regime label only drives warnings | Prevents an untested filter from entering production | Accepted |
| A-F2 | F | Local Ollama is the default model. The paid budget is ₹0, so paid adapters never run unless you raise the budget. Model prices in `agents.yaml` are user-maintained | Budget manager blocks before the call; usage log | Accepted |
