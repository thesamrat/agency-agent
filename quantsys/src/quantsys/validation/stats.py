"""Statistical tools: probabilistic / deflated Sharpe ratio and bootstrap Monte Carlo.

References: Bailey & Lopez de Prado (2012, 2014) for PSR/DSR; Politis & Romano (1994)
for the stationary bootstrap.
"""

from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

N = NormalDist()
EULER = 0.5772156649015329


def probabilistic_sharpe(returns: pd.Series, sr_benchmark: float = 0.0) -> float:
    """P(true per-period Sharpe > sr_benchmark) given sample length, skew and kurtosis."""
    r = pd.Series(returns).dropna()
    n = len(r)
    if n < 3 or r.std(ddof=1) == 0:
        return 0.0
    sr = r.mean() / r.std(ddof=1)
    g3 = float(r.skew())
    g4 = float(r.kurt()) + 3.0          # pandas gives excess kurtosis
    denom = math.sqrt(max(1 - g3 * sr + (g4 - 1) / 4 * sr * sr, 1e-12))
    return N.cdf((sr - sr_benchmark) * math.sqrt(n - 1) / denom)


def expected_max_sharpe(trial_sharpes: list[float]) -> float:
    """Expected maximum per-period Sharpe among N unskilled trials with the observed variance."""
    k = len(trial_sharpes)
    if k < 2:
        return 0.0
    sd = float(np.std(trial_sharpes, ddof=1))
    return sd * ((1 - EULER) * N.inv_cdf(1 - 1 / k) + EULER * N.inv_cdf(1 - 1 / (k * math.e)))


def deflated_sharpe(returns: pd.Series, trial_sharpes: list[float]) -> float:
    """PSR against the Sharpe that pure luck would produce across all the trials run.

    ``trial_sharpes`` are per-period (not annualised) Sharpe ratios of every configuration
    tried, so the more you search, the higher the bar."""
    return probabilistic_sharpe(returns, expected_max_sharpe(trial_sharpes))


def per_period_sharpe(r: pd.Series) -> float:
    r = pd.Series(r).dropna()
    sd = r.std(ddof=1)
    return float(r.mean() / sd) if sd and sd > 0 else 0.0


def stationary_bootstrap(r: np.ndarray, n_paths: int, horizon: int, mean_block: int = 10,
                         rng: np.random.Generator | None = None) -> np.ndarray:
    """(n_paths, horizon) array of resampled returns preserving short-range dependence."""
    rng = rng or np.random.default_rng(0)
    n = len(r)
    if n == 0:
        raise ValueError("no returns to bootstrap")
    p = 1.0 / mean_block
    idx = np.empty((n_paths, horizon), dtype=np.int64)
    idx[:, 0] = rng.integers(0, n, n_paths)
    jump = rng.random((n_paths, horizon)) < p
    fresh = rng.integers(0, n, (n_paths, horizon))
    for t in range(1, horizon):
        idx[:, t] = np.where(jump[:, t], fresh[:, t], (idx[:, t - 1] + 1) % n)
    return r[idx]


def monte_carlo(returns: pd.Series, n_paths: int = 5000, horizon: int = 252, month: int = 21,
                target_month: float = 0.20, ruin_level: float = 0.5, seed: int = 0) -> dict:
    """Distribution of outcomes implied by a daily net return series.

    Answers the Phase A questions: P(a month >= target), P(losing month), P(drawdown > x)
    within ``horizon`` sessions, risk of ruin (equity < ruin_level x start), and quantiles
    of the horizon return. It assumes the future resembles the sampled past, which is the
    most optimistic assumption available; treat these as upper bounds on confidence."""
    r = pd.Series(returns).dropna().to_numpy()
    paths = stationary_bootstrap(r, n_paths, horizon, rng=np.random.default_rng(seed))
    eq = np.cumprod(1 + paths, axis=1)
    m = horizon // month
    monthly = (np.prod(1 + paths[:, : m * month].reshape(n_paths, m, month), axis=2) - 1).ravel()
    peak = np.maximum.accumulate(np.concatenate([np.ones((n_paths, 1)), eq], axis=1), axis=1)[:, 1:]
    mdd = (eq / peak - 1).min(axis=1)
    final = eq[:, -1] - 1
    return dict(
        paths=n_paths, horizon_sessions=horizon,
        p_month_ge_target=float((monthly >= target_month).mean()),
        target_month=target_month,
        p_month_negative=float((monthly < 0).mean()),
        mean_month=float(monthly.mean()), median_month=float(np.median(monthly)),
        p_drawdown_gt_15=float((mdd < -0.15).mean()), p_drawdown_gt_25=float((mdd < -0.25).mean()),
        p_drawdown_gt_50=float((mdd < -0.50).mean()),
        p_ruin=float((eq.min(axis=1) < ruin_level).mean()),
        horizon_return_p05=float(np.quantile(final, 0.05)),
        horizon_return_p50=float(np.quantile(final, 0.50)),
        horizon_return_p95=float(np.quantile(final, 0.95)),
        p_horizon_loss=float((final < 0).mean()),
        p_reach_target_compounded=float((final >= (1 + target_month) ** m - 1).mean()),
    )
