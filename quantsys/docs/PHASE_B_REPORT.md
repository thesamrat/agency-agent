# Phase B report: data ingestion and validation

## Plan (as executed)

1. Parse both NSE bhavcopy formats into one canonical schema.
2. Download politely into an immutable raw cache; support manual import.
3. Validate data quality and exclude only provably bad rows.
4. Give every security a stable identity across renames and ISIN changes.
5. Adjust prices for corporate actions, using the exchange's own numbers, with cross-checks.
6. Provide point-in-time universes with no look-ahead.
7. Make every dataset reproducible and identifiable by hash.

## Completed and tested

| Module | Tests | Notes |
|---|---|---|
| `sources/nse_bhavcopy.py` | 12 | Format equivalence (legacy = UDiFF output), zip/CSV, series filter, malformed input, URL cutover, caching, 404 handling, HTTP errors, throttling, import conflict detection, no personal data in the User-Agent |
| `calendar.py`, `validate.py` | 7 | Every planted fault in the synthetic market is found; error rows are excluded |
| `securities.py`, `adjust.py` | 11 + 1 property test | Split with ISIN change, bonus, rename, symbol reuse, overrides, curated cross-check (match, mismatch, missing), property test: adjusted returns equal true returns for random split/bonus sequences |
| `universe.py` | 9 | Point-in-time membership, same-day swaps, consistency errors, ISIN change via master, liquidity filter, **look-ahead test** (destroying all future data does not change the result) |
| `store.py`, `pipeline.py`, `cli.py` | 7 | End-to-end build; delisted stock retained (no survivorship bias); **byte-identical rebuild**; snapshot hash changes when data changes; CLI commands |

Totals: 47 tests passing; 97% line coverage; runtime about 6 seconds; no network needed.

## Integration test status

- **Done:** the full pipeline on a synthetic market spanning the legacy/UDiFF format cutover.
- **Not done:** a run on real NSE files. This environment cannot reach NSE (blocked by network policy). **Next step, on your machine:**
  1. Download one legacy file (e.g. 2024-07-05) and one UDiFF file (e.g. 2024-07-08).
  2. Run `quantsys data import` and `quantsys data normalize`.
  3. Confirm A-B1 and A-B2.
  4. Then pick a known split (any NIFTY 100 stock's recent face-value split) and confirm A-B3 using `data/derived/ca_factors.parquet`.

## Security review

- No credentials are used or stored by the data layer. `.gitignore` excludes `data/`, `.env` and `secrets/`.
- Outbound requests go only to the configured NSE URLs, with a generic User-Agent and no personal details (tested).
- Input files are treated as untrusted:
  - They are parsed as CSV with `dtype=str`.
  - A zip must contain exactly one CSV.
  - Nothing is cached unless it parses.
  - Nothing is executed.
- Writes are atomic (`.part` file, then rename), so an interrupted run cannot corrupt the cache.
- DuckDB queries take user values as bound parameters. File globs come only from settings.

## Unresolved risks

1. **Real-format verification pending** (A-B1 to A-B3).
2. **Point-in-time NIFTY 200 membership is not yet curated** (A-B11). Phase C cannot run S1 on a survivorship-correct universe until it is. Interim fallback: a liquidity-ranked top-200 universe computed point-in-time from turnover. This is mechanically free of look-ahead but differs from the real index.
3. **Total-return gap** (A-B4): price-only series. Benchmark comparisons must use price indices until dividend data is added.
4. **Historical depth:** NSE archive availability for early years, and endpoint changes, are unknown until the first bulk download.
5. **Placement in this repository:** `quantsys/` is a new top-level folder, which this repo's `check-divisions` CI flags on pull requests. It belongs in its own repository; see the Phase A open questions.
6. **No CI yet** for `quantsys` tests. Add a workflow once the repository question is settled.
