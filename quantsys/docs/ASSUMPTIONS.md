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
