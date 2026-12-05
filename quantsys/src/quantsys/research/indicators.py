"""Causal technical indicators on wide frames (index = dates, columns = securities).

Every value at row ``t`` uses only rows ``<= t``. ``test_indicators`` checks this by
perturbing the future.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def sma(df: pd.DataFrame | pd.Series, n: int):
    return df.rolling(n, min_periods=n).mean()


def true_range(high, low, close):
    prev = close.shift(1)
    a = high - low
    b = (high - prev).abs()
    c = (low - prev).abs()
    if isinstance(a, pd.DataFrame):
        return np.maximum(np.maximum(a, b), c).where(a.notna())
    return pd.concat([a, b, c], axis=1).max(axis=1).where(a.notna())


def atr(high, low, close, n: int = 20):
    return true_range(high, low, close).rolling(n, min_periods=n).mean()


def rsi(close, n: int = 14):
    """Wilder RSI."""
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0).where(up.notna())


def prior_high(close, n: int):
    """Highest value of the previous ``n`` rows (excluding today)."""
    return close.shift(1).rolling(n, min_periods=n).max()


def prior_low(close, n: int):
    return close.shift(1).rolling(n, min_periods=n).min()


def log_returns(close):
    return np.log(close / close.shift(1))


def realized_vol(close, n: int = 20, periods: int = 252):
    return log_returns(close).rolling(n, min_periods=n).std() * np.sqrt(periods)


def bollinger(close, n: int = 20, k: float = 2.0):
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std()
    return mid - k * sd, mid, mid + k * sd


def rolling_percentile(x, n: int = 252):
    """Percentile rank (0..1) of today's value within the trailing ``n`` values (inclusive)."""
    return x.rolling(n, min_periods=n).rank(pct=True)


def momentum(close, lookback: int = 252, skip: int = 21):
    return close.shift(skip) / close.shift(lookback) - 1
