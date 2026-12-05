"""Acceptance gates (Phase A, section 10) and the full validation report for a strategy."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd
from pydantic import BaseModel

from quantsys.backtest.engine import BacktestConfig, BacktestEngine
from quantsys.backtest.metrics import max_drawdown, sharpe, trade_stats
from quantsys.costs import CostModel
from quantsys.research.panel import Panel
from quantsys.strategies.library import make_strategy
from quantsys.validation.stats import deflated_sharpe, monte_carlo
from quantsys.validation.walk_forward import WalkForwardResult, walk_forward


class Gates(BaseModel):
    min_oos_sharpe: float = 0.7
    min_dsr: float = 0.90
    max_pbo: float = 0.30
    max_drawdown: float = -0.25
    min_oos_trades: int = 100
    min_stress_sharpe: float = 0.4
    stress_slippage_mult: float = 2.0
    min_param_stability: float = 0.5     # share of grid with test Sharpe >= 70% of the best
    must_beat_benchmark: bool = True


@dataclass
class Check:
    name: str
    value: float
    threshold: str
    passed: bool


@dataclass
class Verdict:
    strategy: str
    passed: bool
    checks: list[Check]
    oos: dict
    monte_carlo: dict
    folds: list[dict]
    notes: list[str] = field(default_factory=list)
    synthetic: bool = False

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, default=str)

    def to_markdown(self) -> str:
        tag = " (SYNTHETIC DATA - NOT EVIDENCE OF REAL PERFORMANCE)" if self.synthetic else ""
        lines = [f"# Validation: {self.strategy} -> **{'PASS' if self.passed else 'FAIL'}**{tag}", "",
                 "| Check | Value | Threshold | Result |", "|---|---|---|---|"]
        for c in self.checks:
            lines.append(f"| {c.name} | {c.value:.3f} | {c.threshold} | {'pass' if c.passed else 'FAIL'} |")
        mc = self.monte_carlo
        lines += ["", "## Target feasibility (block-bootstrap of OOS net daily returns)", "",
                  f"- P(month >= {mc['target_month']:.0%}): **{mc['p_month_ge_target']:.2%}**",
                  f"- P(losing month): {mc['p_month_negative']:.1%}",
                  f"- Mean / median month: {mc['mean_month']:+.2%} / {mc['median_month']:+.2%}",
                  f"- P(drawdown > 15% / 25% / 50% within a year): {mc['p_drawdown_gt_15']:.1%} / "
                  f"{mc['p_drawdown_gt_25']:.1%} / {mc['p_drawdown_gt_50']:.1%}",
                  f"- Risk of ruin (equity < 50%): {mc['p_ruin']:.2%}",
                  f"- 1-year return 5th / 50th / 95th pct: {mc['horizon_return_p05']:+.1%} / "
                  f"{mc['horizon_return_p50']:+.1%} / {mc['horizon_return_p95']:+.1%}",
                  f"- P(compounding to the 20%/month target over a year): {mc['p_reach_target_compounded']:.3%}",
                  "", "## Out-of-sample summary", ""]
        for k in ("oos_return", "oos_cagr", "oos_sharpe", "oos_max_drawdown", "trades", "win_rate",
                  "profit_factor", "expectancy", "bench_sharpe"):
            if k in self.oos:
                v = self.oos[k]
                lines.append(f"- {k}: {v:.4f}" if isinstance(v, float) else f"- {k}: {v}")
        if self.notes:
            lines += ["", "## Notes", ""] + [f"- {n}" for n in self.notes]
        return "\n".join(lines) + "\n"


def validate_strategy(panel: Panel, mask: pd.DataFrame, bench: pd.Series, strategy: str,
                      grid: dict[str, list], gates: Gates | None = None, costs: CostModel | None = None,
                      config: BacktestConfig | None = None, train: int = 756, test: int = 252,
                      synthetic: bool = False) -> tuple[Verdict, WalkForwardResult]:
    gates = gates or Gates()
    costs = costs or CostModel()
    cfg = config or BacktestConfig()
    wf = walk_forward(panel, mask, bench, strategy, grid, train, test, costs, cfg)
    r = wf.oos_returns
    eq = (1 + r).cumprod()
    b = bench.reindex(r.index).ffill().pct_change().fillna(0.0)
    oos_sharpe, bench_sharpe = sharpe(r), sharpe(b)
    ts = trade_stats(wf.oos_trades)
    dsr = deflated_sharpe(r, wf.trial_sharpes)
    mdd = max_drawdown(eq)[0]

    # Stress: most common chosen params, full OOS span, slippage multiplied.
    chosen = pd.Series([json.dumps(f["params"], sort_keys=True) for f in wf.folds]).mode().iloc[0]
    stress_costs = costs.model_copy(update={"slippage_bps": costs.slippage_bps * gates.stress_slippage_mult})
    stress_cfg = BacktestConfig(**{**cfg.__dict__, "start": r.index[0], "end": r.index[-1]})
    stress = BacktestEngine(panel, make_strategy(strategy, **json.loads(chosen)), mask, bench,
                            stress_costs, stress_cfg).run()
    stress_sharpe = sharpe(stress.returns)

    s = wf.sensitivity
    best_test = s["test_sharpe"].max()
    stability = float((s["test_sharpe"] >= 0.7 * best_test).mean()) if best_test > 0 else 0.0

    checks = [
        Check("oos_sharpe", oos_sharpe, f">= {gates.min_oos_sharpe}", oos_sharpe >= gates.min_oos_sharpe),
        Check("deflated_sharpe_prob", dsr, f">= {gates.min_dsr}", dsr >= gates.min_dsr),
        Check("oos_max_drawdown", mdd, f">= {gates.max_drawdown}", mdd >= gates.max_drawdown),
        Check("oos_trades", float(ts["trades"]), f">= {gates.min_oos_trades}", ts["trades"] >= gates.min_oos_trades),
        Check("stress_sharpe_2x_slippage", stress_sharpe, f">= {gates.min_stress_sharpe}",
              stress_sharpe >= gates.min_stress_sharpe),
        Check("param_stability", stability, f">= {gates.min_param_stability}", stability >= gates.min_param_stability),
    ]
    if not np.isnan(wf.pbo):
        checks.append(Check("pbo", wf.pbo, f"<= {gates.max_pbo}", wf.pbo <= gates.max_pbo))
    if gates.must_beat_benchmark:
        checks.append(Check("sharpe_minus_benchmark", oos_sharpe - bench_sharpe, "> 0", oos_sharpe > bench_sharpe))
    mc = monte_carlo(r)
    oos = dict(oos_return=float(eq.iloc[-1] - 1), oos_cagr=float(eq.iloc[-1] ** (252 / max(len(r), 1)) - 1),
               oos_sharpe=oos_sharpe, oos_max_drawdown=mdd, bench_sharpe=bench_sharpe, dsr=dsr,
               n_trials=wf.n_trials, pbo=wf.pbo, **ts)
    notes = []
    if len(wf.folds) < 3:
        notes.append(f"only {len(wf.folds)} walk-forward folds: low statistical power")
    if synthetic:
        notes.append("run on synthetic data: exercises the pipeline only")
    verdict = Verdict(strategy, all(c.passed for c in checks), checks, oos, mc, wf.folds, notes, synthetic)
    return verdict, wf
