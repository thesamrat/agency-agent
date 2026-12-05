import numpy as np
import pandas as pd
import pytest

from quantsys.backtest.metrics import cagr, max_drawdown, monthly_returns, sharpe, sortino, trade_stats
from quantsys.research.panel import benchmark_series, liquidity_mask
from quantsys.synthetic import BENCHMARK_SYMBOL
from quantsys.validation.gates import Gates, validate_strategy
from quantsys.validation.stats import (deflated_sharpe, expected_max_sharpe, monte_carlo, probabilistic_sharpe,
                                       stationary_bootstrap)
from quantsys.validation.walk_forward import make_folds, param_grid


def test_max_drawdown_and_recovery():
    idx = pd.bdate_range("2024-01-01", periods=7)
    eq = pd.Series([100, 120, 90, 100, 125, 110, 130], index=idx, dtype=float)
    mdd, peak, trough, rec = max_drawdown(eq)
    assert mdd == pytest.approx(-0.25) and peak == idx[1] and trough == idx[2] and rec == 2
    assert max_drawdown(pd.Series([1.0, 2.0, 3.0]))[0] == 0


def test_return_ratios():
    r = pd.Series([0.01, -0.005] * 126)
    assert sharpe(r) == pytest.approx(np.sqrt(252) * r.mean() / r.std(ddof=1))
    assert sortino(r) > sharpe(r) > 0
    assert sharpe(pd.Series([0.0] * 10)) == 0
    eq = pd.Series(100 * 1.1 ** (np.arange(253) / 252))
    assert cagr(eq) == pytest.approx(0.10, rel=1e-6)


def test_monthly_returns_and_trade_stats():
    idx = pd.bdate_range("2024-01-01", "2024-03-29")
    eq = pd.Series(np.linspace(100, 130, len(idx)), index=idx)
    m = monthly_returns(eq)
    assert len(m) == 3 and (1 + m).prod() == pytest.approx(1.3)
    t = pd.DataFrame({"pnl": [100.0, -50, 200, -50], "ret": [0.1, -0.05, 0.2, -0.05], "sessions": [5, 3, 10, 2]})
    s = trade_stats(t)
    assert s["win_rate"] == 0.5 and s["profit_factor"] == pytest.approx(3.0) and s["expectancy"] == 50
    assert trade_stats(t.iloc[:0])["trades"] == 0


def test_psr_and_dsr_behave():
    rng = np.random.default_rng(0)
    good = pd.Series(rng.normal(0.001, 0.01, 1000))
    noise = pd.Series(rng.normal(0.0, 0.01, 1000))
    assert probabilistic_sharpe(good) > 0.95 > probabilistic_sharpe(noise)
    few = [0.01, 0.02, 0.0]
    many = list(rng.normal(0, 0.03, 500))
    assert expected_max_sharpe(many) > expected_max_sharpe(few)
    assert deflated_sharpe(good, many) < deflated_sharpe(good, few)   # more searching, higher bar


def test_bootstrap_and_monte_carlo_exact_cases():
    paths = stationary_bootstrap(np.arange(10.0), 50, 30, rng=np.random.default_rng(1))
    assert paths.shape == (50, 30) and set(np.unique(paths)) <= set(range(10))
    mc = monte_carlo(pd.Series([0.01] * 300), n_paths=200)
    assert mc["p_month_ge_target"] == 1.0 and mc["p_month_negative"] == 0.0 and mc["p_ruin"] == 0.0
    mc = monte_carlo(pd.Series([-0.01] * 300), n_paths=200)
    assert mc["p_month_ge_target"] == 0.0 and mc["p_drawdown_gt_50"] == 1.0 and mc["p_ruin"] == 1.0
    mc = monte_carlo(pd.Series([0.0005, -0.0003] * 200), n_paths=500)
    assert mc["p_month_ge_target"] == 0.0 and mc["p_reach_target_compounded"] == 0.0


def test_folds_and_grid():
    dates = pd.bdate_range("2015-01-01", periods=2000)
    folds = make_folds(dates, 260, 756, 252)
    assert len(folds) == 3
    for f in folds:
        assert f.train_end < f.test_start
    assert all(a.test_end < b.test_start for a, b in zip(folds, folds[1:]))
    assert len(param_grid({"a": [1, 2], "b": [3, 4, 5]})) == 6 and param_grid({}) == [{}]


def test_validate_strategy_end_to_end_rejects_noise(synth):
    _, _, panel = synth
    mask = liquidity_mask(panel, min_median_turnover=5e7)
    bench = benchmark_series(panel, BENCHMARK_SYMBOL)
    v, wf = validate_strategy(panel, mask, bench, "trend", {"entry_n": [40, 55]}, train=200, test=100,
                              synthetic=True, gates=Gates(min_oos_trades=10))
    names = {c.name for c in v.checks}
    assert {"oos_sharpe", "deflated_sharpe_prob", "oos_max_drawdown", "stress_sharpe_2x_slippage", "pbo",
            "param_stability", "sharpe_minus_benchmark", "oos_trades"} <= names
    assert v.passed == all(c.passed for c in v.checks)
    assert wf.n_trials == 2 * len(wf.folds) and len(wf.folds) >= 2
    assert not wf.oos_returns.index.duplicated().any()
    assert wf.oos_returns.index[0] >= pd.Timestamp(wf.folds[0]["test_start"])
    md = v.to_markdown()
    assert "SYNTHETIC" in md and "P(month >= 20%)" in md
    assert '"passed"' in v.to_json()
