"""Wide price panels for research, backtesting and daily analysis.

Raw prices are used for fills and position sizing (what you actually pay). Adjusted
prices are used for signals (continuous across splits/bonuses). ``factor`` holds the
corporate-action multiplier on each ex-date (1.0 otherwise); the engine uses it to
convert held share counts on the ex-date.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quantsys.data.universe import IndexMembership


@dataclass
class Panel:
    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    adj_open: pd.DataFrame
    adj_high: pd.DataFrame
    adj_low: pd.DataFrame
    adj_close: pd.DataFrame
    volume: pd.DataFrame
    turnover: pd.DataFrame
    factor: pd.DataFrame
    symbols: dict[str, str] = field(default_factory=dict)   # security_id -> latest symbol

    @property
    def dates(self) -> pd.DatetimeIndex:
        return self.close.index

    @property
    def ids(self) -> pd.Index:
        return self.close.columns

    def id_for_symbol(self, symbol: str) -> str | None:
        for sid, sym in self.symbols.items():
            if sym == symbol:
                return sid
        return None

    @classmethod
    def from_long(cls, prices: pd.DataFrame, factors: pd.DataFrame | None = None) -> "Panel":
        """Build from ``prices_adjusted`` (one row per date x security_id)."""
        p = prices.sort_values(["date", "security_id"])
        def wide(col):
            return p.pivot(index="date", columns="security_id", values=col).astype("float64")
        close = wide("close")
        fac = pd.DataFrame(1.0, index=close.index, columns=close.columns)
        if factors is not None and not factors.empty:
            for sid, ex, f in zip(factors["security_id"], pd.to_datetime(factors["ex_date"]), factors["factor"]):
                if sid in fac.columns and ex in fac.index:
                    fac.loc[ex, sid] *= f
        last = p.sort_values("date").groupby("security_id")["symbol"].last()
        return cls(
            open=wide("open"), high=wide("high"), low=wide("low"), close=close,
            adj_open=wide("adj_open"), adj_high=wide("adj_high"), adj_low=wide("adj_low"),
            adj_close=wide("adj_close"), volume=wide("volume"), turnover=wide("turnover"),
            factor=fac, symbols=last.to_dict(),
        )

    def slice(self, end: pd.Timestamp) -> "Panel":
        """Panel truncated at ``end`` (inclusive): used to prove no look-ahead."""
        cut = lambda df: df.loc[:end]
        return Panel(*(cut(getattr(self, f)) for f in
                       ("open", "high", "low", "close", "adj_open", "adj_high", "adj_low",
                        "adj_close", "volume", "turnover", "factor")), symbols=dict(self.symbols))


def liquidity_mask(panel: Panel, lookback: int = 20, min_median_turnover: float = 25e7,
                   min_price: float = 50.0, min_history: int = 252) -> pd.DataFrame:
    """Vectorised point-in-time version of :func:`quantsys.data.universe.liquid_universe`."""
    traded = panel.close.notna() & (panel.volume > 0)
    med = panel.turnover.rolling(lookback, min_periods=lookback).median()
    history = panel.close.notna().cumsum()
    return traded & (med >= min_median_turnover) & (panel.close >= min_price) & (history >= min_history)


def membership_mask(membership: IndexMembership, index: str, panel: Panel) -> pd.DataFrame:
    """Boolean mask of point-in-time index membership aligned to the panel."""
    mask = pd.DataFrame(False, index=panel.dates, columns=panel.ids)
    ev = membership.events[membership.events["index"] == index]
    members: set[str] = set()
    ptr = 0
    rows = list(ev.itertuples(index=False))
    for d in panel.dates:
        while ptr < len(rows) and rows[ptr].date <= d:
            r = rows[ptr]
            (members.add if r.action == "add" else members.discard)(r.security_id)
            ptr += 1
        cols = [m for m in members if m in mask.columns]
        if cols:
            mask.loc[d, cols] = True
    return mask


def benchmark_series(panel: Panel, symbol: str | None = None, mask: pd.DataFrame | None = None) -> pd.Series:
    """Benchmark price index. Uses ``symbol`` (e.g. NIFTYBEES) if present, else an
    equal-weighted index of the universe (``mask``) rebased to 100."""
    if symbol:
        sid = panel.id_for_symbol(symbol)
        if sid is not None:
            return panel.adj_close[sid].ffill().rename("benchmark")
    rets = panel.adj_close.pct_change(fill_method=None)
    if mask is not None:
        rets = rets.where(mask.shift(1, fill_value=False))
    ew = rets.mean(axis=1, skipna=True).fillna(0.0)
    return (100 * (1 + ew).cumprod()).rename("benchmark")


def breadth(panel: Panel, mask: pd.DataFrame, n: int = 50) -> pd.Series:
    """Share of universe members trading above their n-day SMA."""
    above = panel.adj_close > panel.adj_close.rolling(n, min_periods=n).mean()
    m = mask & panel.adj_close.rolling(n, min_periods=n).mean().notna()
    return (above & m).sum(axis=1) / m.sum(axis=1).replace(0, np.nan)
