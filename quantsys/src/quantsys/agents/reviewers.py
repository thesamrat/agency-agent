"""Risk Auditor, Performance and Research-notebook agents (deterministic cores).

None of these can change orders, limits or sizing. They write reviews and flags; the
risk engine and the human decide.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pandas as pd

from quantsys.backtest.metrics import max_drawdown, sharpe
from quantsys.execution.store import StateStore
from quantsys.research.panel import Panel


class RiskAuditor:
    name = "risk_auditor"

    def __init__(self, high_vol_atr_pct: float = 0.05, corr_threshold: float = 0.80, max_adv_participation: float = 0.01):
        self.hv, self.ct, self.adv = high_vol_atr_pct, corr_threshold, max_adv_participation

    def review(self, opportunities: pd.DataFrame, held: list[str], panel: Panel, date: pd.Timestamp,
               regime: dict) -> dict:
        flags: list[str] = []
        if opportunities.empty:
            return dict(flags=flags, clusters=[])
        act = opportunities[opportunities.get("actionable", False) == True]  # noqa: E712
        for o in act.itertuples(index=False):
            if o.atr_pct and o.atr_pct > self.hv:
                flags.append(f"{o.symbol}: ATR {o.atr_pct:.1%} of price - high gap risk beyond the stop")
            if o.median_turnover_cr and o.position_value > self.adv * o.median_turnover_cr * 1e7:
                flags.append(f"{o.symbol}: order would be >{self.adv:.0%} of median daily turnover")
            if o.volume_x_avg and o.volume_x_avg >= 5:
                flags.append(f"{o.symbol}: volume {o.volume_x_avg:.1f}x average - check for news/corporate events")
        ids = list(dict.fromkeys(list(act["security_id"]) + list(held)))
        clusters = []
        if len(ids) > 1:
            r = panel.adj_close.loc[:date, ids].pct_change(fill_method=None).tail(60)
            c = r.corr(min_periods=40)
            seen = set()
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    v = c.at[a, b] if a in c.index and b in c.columns else np.nan
                    if pd.notna(v) and v >= self.ct and (a, b) not in seen:
                        seen.add((a, b))
                        sa, sb = panel.symbols.get(a, a), panel.symbols.get(b, b)
                        clusters.append(dict(a=sa, b=sb, corr=round(float(v), 2)))
                        flags.append(f"{sa} & {sb}: 60d correlation {v:.2f} - effectively one bet")
        if not regime.get("allow_new_longs", True) and not act.empty:
            flags.append(f"regime agent reads {regime.get('label')} while {len(act)} entries are actionable - "
                         "consider whether to suspend new entries (human decision)")
        return dict(flags=flags, clusters=clusters, reviewed=int(len(act)))


class PerformanceAgent:
    """Compares paper/live results with expectations and measures execution quality.
    It may recommend reducing or suspending; it never recommends adding risk."""

    name = "performance"

    def __init__(self, store: StateStore, mode: str = "PAPER", expectation_path: Path | None = None,
                 model_slippage_bps: float = 10.0):
        self.store, self.mode, self.exp_path, self.model_slip = store, mode, expectation_path, model_slippage_bps

    def report(self) -> dict:
        eq = self.store.equity_curve(self.mode)
        out: dict = {"mode": self.mode, "sessions": int(len(eq))}
        flags: list[str] = []
        if len(eq) >= 2:
            s = eq.set_index(pd.to_datetime(eq["date"]))["equity"]
            r = s.pct_change().dropna()
            out.update(total_return=f"{s.iloc[-1] / s.iloc[0] - 1:+.2%}", max_drawdown=f"{max_drawdown(s)[0]:.2%}",
                       sharpe_annualised=round(sharpe(r), 2) if len(r) > 20 else "n/a (<20 sessions)")
            if self.exp_path and Path(self.exp_path).exists():
                exp = json.loads(Path(self.exp_path).read_text())
                mu, sd = exp.get("mean_daily"), exp.get("std_daily")
                if mu is not None and sd:
                    z = (r.sum() - mu * len(r)) / (sd * np.sqrt(len(r)))
                    out["z_vs_backtest"] = round(float(z), 2)
                    if z < -2:
                        flags.append("results >2 sd below backtest expectation: review for decay; consider suspending")
        fills = self.store.fills(self.mode)
        if not fills.empty and "reference_open" in fills:
            f = fills.dropna(subset=["reference_open"])
            if not f.empty:
                sign = np.where(f.side == "BUY", 1, -1)
                slip = sign * (f.price / f.reference_open - 1) * 1e4
                out["avg_slippage_bps"] = round(float(slip.mean()), 1)
                if slip.mean() > 2 * self.model_slip:
                    flags.append(f"slippage {slip.mean():.0f} bps exceeds 2x model ({self.model_slip:.0f} bps)")
            traded = (fills.qty * fills.price).sum()
            out["costs_pct_of_traded"] = f"{fills.costs.sum() / traded:.3%}" if traded else "n/a"
        tr = self.store.trades(self.mode)
        if not tr.empty:
            out.update(closed_trades=int(len(tr)), win_rate=f"{(tr.pnl > 0).mean():.0%}",
                       expectancy_inr=round(float(tr.pnl.mean()), 0))
        rej = self.store.orders(self.mode, "REJECTED")
        if len(rej):
            out["risk_rejections"] = int(len(rej))
        out["flags"] = flags
        return out


class ResearchNotebook:
    """Append-only markdown notebook of hypotheses and validation outcomes."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def record_verdict(self, verdict, evidence: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        status = "PASS" if verdict.passed else "FAIL"
        failed = [c.name for c in verdict.checks if not c.passed]
        entry = [f"## {dt.date.today()} - {verdict.strategy}: {status}" + (" (synthetic)" if verdict.synthetic else ""),
                 f"- Prior evidence level: {evidence}",
                 f"- OOS Sharpe {verdict.oos.get('oos_sharpe', float('nan')):.2f}, DSR {verdict.oos.get('dsr', float('nan')):.2f}, "
                 f"max DD {verdict.oos.get('oos_max_drawdown', float('nan')):.1%}, trades {verdict.oos.get('trades')}",
                 f"- P(month >= 20%) {verdict.monte_carlo['p_month_ge_target']:.2%}; P(losing month) "
                 f"{verdict.monte_carlo['p_month_negative']:.0%}",
                 f"- Failed checks: {', '.join(failed) or 'none'}", ""]
        with open(self.path, "a") as f:
            f.write("\n".join(entry) + "\n")
