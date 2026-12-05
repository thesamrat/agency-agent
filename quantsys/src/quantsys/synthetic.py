"""Synthetic NSE-like market for tests and offline demos.

**Results on synthetic data say nothing about real-world profitability.** The generator
exists to exercise every code path (splits, delistings, illiquid names, regime shifts)
without network access. Every report produced from it is labelled SYNTHETIC.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quantsys.data.adjust import adjust_prices
from quantsys.data.schema import conform
from quantsys.data.securities import attach_security_id, build_security_master

BENCHMARK_SYMBOL = "NIFTYBEES"


def generate_market(n_stocks: int = 40, sessions: int = 900, seed: int = 11,
                    start: str = "2021-01-01") -> pd.DataFrame:
    """Canonical bhavcopy-schema rows for ``n_stocks`` + one index ETF (NIFTYBEES)."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=sessions)
    # Market with a calm/turbulent regime switch.
    vol = np.where((np.arange(sessions) // 120) % 4 == 3, 0.022, 0.010)
    mkt = rng.normal(0.0004, 1.0, sessions) * vol
    rows: list[dict] = []

    def emit(symbol, isin, closes, base_vol_value, split_at=None, delist_at=None, series="EQ"):
        prev = None
        cur_isin = isin
        for k, d in enumerate(dates):
            if delist_at is not None and k >= delist_at:
                break
            c = float(closes[k])
            factor = 1.0
            if split_at is not None and k == split_at:
                factor = 0.2
                cur_isin = isin[:-3] + "029"
            if split_at is not None and k >= split_at:
                c *= 0.2
            pc = (prev * factor) if prev is not None else c / (1 + rng.normal(0, 0.01))
            o = pc * (1 + rng.normal(0, 0.006))
            hi = max(o, c) * (1 + abs(rng.normal(0, 0.006)))
            lo = min(o, c) * (1 - abs(rng.normal(0, 0.006)))
            value = base_vol_value * float(np.exp(rng.normal(0, 0.35)))
            vol_shares = max(1, int(value / c))
            rows.append(dict(date=d, symbol=symbol, series=series, isin=cur_isin, open=round(o, 2),
                             high=round(hi, 2), low=round(lo, 2), close=round(c, 2), last=round(c, 2),
                             prev_close=round(pc, 2), volume=vol_shares, turnover=round(vol_shares * c, 2),
                             trades=max(1, vol_shares // 50)))
            prev = round(c, 2)

    bench = 200 * np.exp(np.cumsum(mkt))
    emit(BENCHMARK_SYMBOL, "INF000N01011", bench, 8e8)
    for i in range(n_stocks):
        beta = rng.uniform(0.6, 1.4)
        # Slowly changing idiosyncratic drift: gives trends something to find (or not).
        drift = np.repeat(rng.normal(0.0, 0.0012, sessions // 126 + 1), 126)[:sessions]
        idio = rng.normal(0, rng.uniform(0.012, 0.025), sessions)
        r = beta * mkt + drift + idio
        px = rng.uniform(100, 2500) * np.exp(np.cumsum(r))
        liq = 10 ** rng.uniform(7.5, 9.3)          # ~Rs 3 cr to 200 cr per day
        emit(f"STK{i:02d}", f"INE{i:03d}S01011", px, liq,
             split_at=sessions // 2 if i == 3 else None,
             delist_at=int(sessions * 0.7) if i == 5 else None)
    return conform(pd.DataFrame(rows))


def synthetic_adjusted(n_stocks: int = 40, sessions: int = 900, seed: int = 11):
    """(prices_adjusted, ca_factors) built through the real Phase B code path."""
    raw = generate_market(n_stocks, sessions, seed)
    master, _ = build_security_master(raw)
    with_id = attach_security_id(raw, master)
    res = adjust_prices(with_id)
    return res.prices, res.factors
