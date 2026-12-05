"""Performance metrics. All return figures are net of modelled costs unless named gross."""

from __future__ import annotations

import numpy as np
import pandas as pd

PERIODS = 252


def max_drawdown(equity: pd.Series) -> tuple[float, pd.Timestamp | None, pd.Timestamp | None, int | None]:
    """(max drawdown as a negative fraction, peak date, trough date, sessions to recover or None)."""
    if equity.empty:
        return 0.0, None, None, None
    peak = equity.cummax()
    dd = equity / peak - 1
    trough = dd.idxmin()
    mdd = float(dd.min())
    if mdd == 0:
        return 0.0, None, None, 0
    peak_date = equity.loc[:trough].idxmax()
    after = equity.loc[trough:]
    rec = after[after >= equity.loc[peak_date]]
    recovery = None if rec.empty else int(equity.index.get_loc(rec.index[0]) - equity.index.get_loc(trough))
    return mdd, peak_date, trough, recovery


def sharpe(r: pd.Series, periods: int = PERIODS) -> float:
    sd = r.std(ddof=1)
    return float(np.sqrt(periods) * r.mean() / sd) if sd and sd > 0 else 0.0


def sortino(r: pd.Series, periods: int = PERIODS) -> float:
    down = np.sqrt((np.minimum(r, 0) ** 2).mean())
    return float(np.sqrt(periods) * r.mean() / down) if down > 0 else 0.0


def cagr(equity: pd.Series, periods: int = PERIODS) -> float:
    if len(equity) < 2 or equity.iloc[0] <= 0:
        return 0.0
    years = (len(equity) - 1) / periods
    return float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1) if years > 0 else 0.0


def monthly_returns(equity: pd.Series) -> pd.Series:
    m = equity.resample("ME").last()
    first = equity.iloc[0]
    return m.pct_change().fillna(m.iloc[0] / first - 1)


def trade_stats(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return dict(trades=0, win_rate=0.0, avg_win=0.0, avg_loss=0.0, profit_factor=0.0, expectancy=0.0,
                    expectancy_pct=0.0, avg_holding_sessions=0.0)
    w, l = trades[trades.pnl > 0], trades[trades.pnl <= 0]
    gross_loss = -l.pnl.sum()
    return dict(
        trades=int(len(trades)),
        win_rate=float(len(w) / len(trades)),
        avg_win=float(w.pnl.mean()) if len(w) else 0.0,
        avg_loss=float(l.pnl.mean()) if len(l) else 0.0,
        profit_factor=float(w.pnl.sum() / gross_loss) if gross_loss > 0 else float("inf"),
        expectancy=float(trades.pnl.mean()),
        expectancy_pct=float(trades.ret.mean()),
        avg_holding_sessions=float(trades.sessions.mean()),
    )


def compute_metrics(result, benchmark: pd.Series | None = None) -> dict:
    eq = result.equity
    r = eq.pct_change().dropna()
    mdd, peak, trough, rec = max_drawdown(eq)
    mret = monthly_returns(eq)
    out = dict(
        start=str(eq.index[0].date()), end=str(eq.index[-1].date()), sessions=len(eq),
        initial=float(eq.iloc[0]), final=float(eq.iloc[-1]),
        net_return=float(eq.iloc[-1] / result.config.initial_capital - 1),
        gross_return=float(result.gross_equity.iloc[-1] / result.config.initial_capital - 1),
        cagr=cagr(pd.concat([pd.Series([result.config.initial_capital]), eq], ignore_index=True)),
        sharpe=sharpe(r), sortino=sortino(r), max_drawdown=mdd,
        drawdown_peak=str(peak.date()) if peak is not None else None,
        drawdown_trough=str(trough.date()) if trough is not None else None,
        recovery_sessions=rec,
        vol_annual=float(r.std() * np.sqrt(PERIODS)) if len(r) > 1 else 0.0,
        skew=float(r.skew()) if len(r) > 2 else 0.0, kurtosis=float(r.kurt()) if len(r) > 3 else 0.0,
        cvar_95=float(r[r <= r.quantile(0.05)].mean()) if len(r) > 20 else 0.0,
        avg_exposure=float(result.exposure.mean()),
        turnover_annual=_turnover(result),
        total_costs=float(result.total_costs), total_slippage=float(result.total_slippage),
        unfilled_orders=int(result.unfilled_orders),
        months=int(len(mret)), pct_months_positive=float((mret > 0).mean()) if len(mret) else 0.0,
        best_month=float(mret.max()) if len(mret) else 0.0, worst_month=float(mret.min()) if len(mret) else 0.0,
        mean_month=float(mret.mean()) if len(mret) else 0.0,
        months_ge_20pct=int((mret >= 0.20).sum()),
    )
    out.update(trade_stats(result.trades))
    if benchmark is not None:
        out.update(benchmark_stats(r, benchmark.reindex(eq.index).ffill()))
    return out


def _turnover(result) -> float:
    if result.fills.empty:
        return 0.0
    traded = (result.fills.qty * result.fills.price).sum()
    years = max(len(result.equity) / PERIODS, 1e-9)
    return float(traded / 2 / result.equity.mean() / years)


def benchmark_stats(r: pd.Series, bench_px: pd.Series) -> dict:
    b = bench_px.pct_change().reindex(r.index).fillna(0.0)
    var = b.var()
    beta = float(r.cov(b) / var) if var > 0 else 0.0
    alpha = float((r.mean() - beta * b.mean()) * PERIODS)
    active = r - b
    te = active.std()
    beq = (1 + b).cumprod()
    return dict(bench_return=float(beq.iloc[-1] - 1), bench_sharpe=sharpe(b), bench_max_drawdown=max_drawdown(beq)[0],
                beta=beta, alpha_annual=alpha,
                information_ratio=float(np.sqrt(PERIODS) * active.mean() / te) if te > 0 else 0.0)


def regime_breakdown(result, regimes: pd.Series) -> pd.DataFrame:
    """Return statistics by regime label (label known at the prior close)."""
    r = result.returns
    lab = regimes.shift(1).reindex(r.index)
    rows = []
    for name, g in r.groupby(lab):
        rows.append(dict(regime=name, sessions=len(g), mean_daily=g.mean(), sharpe=sharpe(g),
                         total=(1 + g).prod() - 1))
    return pd.DataFrame(rows)
