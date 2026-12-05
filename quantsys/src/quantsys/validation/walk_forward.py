"""Walk-forward optimisation and evaluation.

For each fold, every parameter set is backtested on the training window and on the test
window. The set with the best training Sharpe is "chosen"; only its test window counts
toward the out-of-sample (OOS) record. Running all sets on the test window as well gives
the walk-forward probability of backtest overfitting (PBO): how often the chosen set
lands in the bottom half out of sample.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quantsys.backtest.engine import BacktestConfig, BacktestEngine
from quantsys.backtest.metrics import compute_metrics, sharpe
from quantsys.costs import CostModel
from quantsys.research.panel import Panel
from quantsys.strategies.library import make_strategy
from quantsys.validation.stats import per_period_sharpe


@dataclass(frozen=True)
class Fold:
    train_start: pd.Timestamp
    train_end: pd.Timestamp
    test_start: pd.Timestamp
    test_end: pd.Timestamp


def make_folds(dates: pd.DatetimeIndex, first_usable: int, train: int, test: int,
               step: int | None = None) -> list[Fold]:
    step = step or test
    folds, s = [], first_usable
    while s + train + test <= len(dates):
        folds.append(Fold(dates[s], dates[s + train - 1], dates[s + train], dates[s + train + test - 1]))
        s += step
    return folds


def param_grid(grid: dict[str, list]) -> list[dict]:
    if not grid:
        return [{}]
    keys = sorted(grid)
    return [dict(zip(keys, vals)) for vals in itertools.product(*(grid[k] for k in keys))]


@dataclass
class WalkForwardResult:
    strategy: str
    folds: list[dict]
    oos_returns: pd.Series
    oos_trades: pd.DataFrame
    trial_sharpes: list[float]          # per-period Sharpe of every (fold, params) training run
    sensitivity: pd.DataFrame           # params -> mean train / test Sharpe across folds
    pbo: float
    n_trials: int
    oos_metrics: dict = field(default_factory=dict)

    @property
    def oos_equity(self) -> pd.Series:
        return (1 + self.oos_returns).cumprod()


def _run(panel, name, params, mask, bench, costs, cfg: BacktestConfig, start, end):
    c = BacktestConfig(**{**cfg.__dict__, "start": start, "end": end})
    return BacktestEngine(panel, make_strategy(name, **params), mask, bench, costs, c).run()


def walk_forward(panel: Panel, mask: pd.DataFrame, bench: pd.Series, strategy: str, grid: dict[str, list],
                 train: int = 756, test: int = 252, costs: CostModel | None = None,
                 config: BacktestConfig | None = None, min_train_trades: int = 10) -> WalkForwardResult:
    costs = costs or CostModel()
    cfg = config or BacktestConfig()
    params_list = param_grid(grid)
    warm = max(make_strategy(strategy, **p).warmup for p in params_list)
    folds = make_folds(panel.dates, warm, train, test)
    if not folds:
        raise ValueError("not enough history for one walk-forward fold")
    fold_rows, oos, oos_trades, trials, sens = [], [], [], [], []
    for fi, f in enumerate(folds):
        train_scores, test_scores, results = [], [], []
        for p in params_list:
            tr = _run(panel, strategy, p, mask, bench, costs, cfg, f.train_start, f.train_end)
            te = _run(panel, strategy, p, mask, bench, costs, cfg, f.test_start, f.test_end)
            s_tr = sharpe(tr.returns) if len(tr.trades) >= min_train_trades else -np.inf
            trials.append(per_period_sharpe(tr.returns))
            train_scores.append(s_tr)
            test_scores.append(sharpe(te.returns))
            results.append(te)
            sens.append(dict(fold=fi, **{f"p_{k}": v for k, v in p.items()},
                             train_sharpe=sharpe(tr.returns), test_sharpe=sharpe(te.returns),
                             train_trades=len(tr.trades)))
        best = int(np.argmax(train_scores))
        chosen = results[best]
        oos.append(chosen.returns.iloc[1:] if oos else chosen.returns)
        oos_trades.append(chosen.trades.assign(fold=fi))
        test_rank = pd.Series(test_scores).rank(pct=True).iloc[best]
        fold_rows.append(dict(fold=fi, train_start=f.train_start.date(), train_end=f.train_end.date(),
                              test_start=f.test_start.date(), test_end=f.test_end.date(),
                              params=params_list[best], train_sharpe=train_scores[best],
                              test_sharpe=test_scores[best], test_rank_pct=float(test_rank),
                              test_return=float(chosen.equity.iloc[-1] / chosen.equity.iloc[0] - 1)))
    oos_r = pd.concat(oos)
    oos_r = oos_r[~oos_r.index.duplicated()]
    sens_df = pd.DataFrame(sens)
    pcols = [c for c in sens_df.columns if c.startswith("p_")]
    sens_summary = (sens_df.groupby(pcols)[["train_sharpe", "test_sharpe"]].mean().reset_index()
                    if pcols else sens_df[["train_sharpe", "test_sharpe"]].mean().to_frame().T)
    pbo = float(np.mean([r["test_rank_pct"] <= 0.5 for r in fold_rows])) if len(params_list) > 1 else float("nan")
    return WalkForwardResult(strategy, fold_rows, oos_r, pd.concat(oos_trades, ignore_index=True), trials,
                             sens_summary, pbo, len(trials))
