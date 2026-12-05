"""Daily Market Analyst agent (Live Market Analysis + Market Regime agents, Phase A s.5).

Every evening it answers: what regime is the market in, what moved, and which liquid
stocks currently satisfy a strategy's rules? Each candidate carries the rule that fired,
a stop level, a risk-sized quantity and that strategy's validation status.

What it does NOT do: predict returns, rank by "expected profit", or place orders. An
opportunity is a rule match; whether the rule has an edge is answered only by the
validation pipeline, and the report says so for every strategy.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quantsys.agents.llm import ModelRouter, dumps_facts, facts_only_validator
from quantsys.regime import RegimeState
from quantsys.research.panel import Panel
from quantsys.risk.engine import RiskLimits
from quantsys.strategies.base import Strategy

SYSTEM_PROMPT = (
    "You are a cautious market analyst for Indian equities. Write a short evening note (<=180 words) "
    "using ONLY the JSON facts provided. Do not invent numbers, tickers, news or forecasts. Do not "
    "promise returns. Mention the regime, breadth, and the main rule-based candidates with their stop "
    "levels, and remind the reader that candidates are rule matches, not predictions."
)


@dataclass
class MarketAnalysis:
    date: str
    synthetic: bool
    regime: dict
    market: dict
    opportunities: pd.DataFrame
    movers: dict
    strategy_status: dict
    notes: list[str] = field(default_factory=list)
    commentary: str | None = None
    commentary_model: str | None = None

    def facts(self, top: int = 10) -> dict:
        o = self.opportunities.head(top)
        return dict(date=self.date, regime=self.regime, market=self.market,
                    candidates=o[["symbol", "strategy", "signal", "close", "stop_price", "reasons"]].to_dict("records"),
                    strategy_status=self.strategy_status, symbols=list(o["symbol"]))


class DailyMarketAnalyst:
    name = "market_analyst"

    def __init__(self, panel: Panel, mask: pd.DataFrame, bench: pd.Series, strategies: list[Strategy],
                 limits: RiskLimits, strategy_status: dict[str, str] | None = None, primary: str | None = None,
                 synthetic: bool = False):
        self.panel, self.mask, self.bench, self.strategies = panel, mask, bench, strategies
        self.limits, self.primary, self.synthetic = limits, primary, synthetic
        self.status = strategy_status or {}
        c = panel.adj_close
        self.ret = {n: c / c.shift(n) - 1 for n in (1, 5, 21, 63, 126)}
        self.mom12_1 = c.shift(21) / c.shift(252) - 1
        self.high_252 = c.rolling(252, min_periods=60).max()
        self.low_252 = c.rolling(252, min_periods=60).min()
        self.vol_ratio = panel.volume / panel.volume.rolling(20, min_periods=20).mean().shift(1)
        self.med_turnover = panel.turnover.rolling(20, min_periods=10).median()
        self.gap = panel.adj_open / c.shift(1) - 1
        from quantsys.research.indicators import atr
        self.atr_pct = atr(panel.adj_high, panel.adj_low, c, 20) / c

    def _size(self, close: float, stop_pct: float, equity: float) -> tuple[int, float]:
        L = self.limits
        if not stop_pct or not math.isfinite(stop_pct) or stop_pct <= 0 or close <= 0:
            return 0, 0.0
        caps = [L.max_risk_per_trade_pct * equity / (close * stop_pct), L.max_position_pct * equity / close,
                L.max_order_value / close]
        q = int(math.floor(min(caps)))
        return q, q * close * stop_pct

    def market_summary(self, d: pd.Timestamp) -> tuple[dict, dict]:
        m = self.mask.loc[d]
        r1 = self.ret[1].loc[d][m].dropna()
        b = self.bench.loc[:d]
        info = dict(
            universe_size=int(m.sum()),
            advancers=int((r1 > 0).sum()), decliners=int((r1 < 0).sum()),
            benchmark_1d=float(b.iloc[-1] / b.iloc[-2] - 1) if len(b) > 1 else float("nan"),
            benchmark_5d=float(b.iloc[-1] / b.iloc[-6] - 1) if len(b) > 5 else float("nan"),
            benchmark_21d=float(b.iloc[-1] / b.iloc[-22] - 1) if len(b) > 21 else float("nan"),
            new_52w_highs=int(((self.panel.adj_close.loc[d] >= self.high_252.loc[d]) & m).sum()),
            new_52w_lows=int(((self.panel.adj_close.loc[d] <= self.low_252.loc[d]) & m).sum()),
        )
        sym = self.panel.symbols
        top = lambda s, asc: [dict(symbol=sym.get(k, k), value=round(float(v), 4))
                              for k, v in s.sort_values(ascending=asc).head(5).items()]
        vr = self.vol_ratio.loc[d][m].dropna()
        gp = self.gap.loc[d][m].dropna()
        movers = dict(gainers=top(r1, False), losers=top(r1, True),
                      unusual_volume=[dict(symbol=sym.get(k, k), volume_x_avg=round(float(v), 2),
                                           ret_1d=round(float(r1.get(k, np.nan)), 4))
                                      for k, v in vr[vr >= 3].sort_values(ascending=False).head(8).items()],
                      large_gaps=[dict(symbol=sym.get(k, k), gap=round(float(v), 4))
                                  for k, v in gp[gp.abs() >= 0.04].sort_values().items()][:8])
        return info, movers

    def analyze(self, date: pd.Timestamp, regime: RegimeState, equity: float, held: set[str] | None = None,
                top: int = 15) -> MarketAnalysis:
        d = pd.Timestamp(date)
        held = held or set()
        rows = []
        for s in self.strategies:
            gate_open = s.regime_allows_entries(d)
            scan = s.scan(d)
            for r in scan.itertuples(index=False):
                sid = r.security_id
                close = float(self.panel.close.at[d, sid])
                stop_pct = float(r.stop_pct) if r.stop_pct is not None else float("nan")
                qty, risk = self._size(close, stop_pct, equity)
                rows.append(dict(
                    symbol=self.panel.symbols.get(sid, sid), security_id=sid, strategy=s.name, signal=r.signal,
                    score=float(r.score), close=close,
                    stop_price=round(close * (1 - stop_pct), 2) if math.isfinite(stop_pct) else None,
                    stop_pct=stop_pct, suggested_qty=qty, position_value=round(qty * close, 0), risk_inr=round(risk, 0),
                    ret_1m=_f(self.ret[21].at[d, sid]), ret_3m=_f(self.ret[63].at[d, sid]),
                    ret_6m=_f(self.ret[126].at[d, sid]), mom_12_1=_f(self.mom12_1.at[d, sid]),
                    rel_strength_3m=_f(self.ret[63].at[d, sid] - (self.bench.loc[:d].iloc[-1] /
                                                                  self.bench.loc[:d].iloc[-64] - 1))
                    if len(self.bench.loc[:d]) > 64 else float("nan"),
                    dist_52w_high=_f(self.panel.adj_close.at[d, sid] / self.high_252.at[d, sid] - 1),
                    volume_x_avg=_f(self.vol_ratio.at[d, sid]), atr_pct=_f(self.atr_pct.at[d, sid]),
                    median_turnover_cr=_f(self.med_turnover.at[d, sid] / 1e7),
                    held=sid in held, entries_allowed=gate_open, reasons=r.reasons, strategy_status=self.status.get(s.name, "UNVALIDATED")))
        opp = pd.DataFrame(rows)
        notes = []
        if not opp.empty:
            conf = opp.groupby("security_id")["strategy"].transform("nunique")
            opp["confluence"] = conf
            # Actionable = the strategy's own (backtested) entry filter is open, the signal is an
            # entry signal, the risk-sized quantity is positive and the stock is not already held.
            opp["actionable"] = (opp["signal"].isin(["TOP_N", "SETUP", "BREAKOUT", "NEW_HIGH"])
                                 & opp["entries_allowed"] & (opp["suggested_qty"] > 0) & ~opp["held"])
            prio = {self.primary: 0} if self.primary else {}
            opp["_prio"] = opp["strategy"].map(lambda x: prio.get(x, 1))
            opp = (opp.sort_values(["actionable", "confluence", "_prio", "score"], ascending=[False, False, True, False])
                   .drop(columns="_prio").reset_index(drop=True))
        if not regime.allow_new_longs:
            notes.append(f"Regime agent ({regime.label}) advises caution on new longs. Advisory only: each strategy "
                         "applies its own tested entry filter; disabling a strategy is a human decision.")
        unvalidated = [s.name for s in self.strategies if self.status.get(s.name, "UNVALIDATED") not in ("VALIDATED", "PAPER", "LIVE_MANUAL", "LIVE_AUTO")]
        if unvalidated:
            notes.append("Not yet validated (rule matches carry no evidence of edge): " + ", ".join(unvalidated))
        info, movers = self.market_summary(d)
        return MarketAnalysis(str(d.date()), self.synthetic, regime.as_dict(), info,
                              opp.head(top * len(self.strategies)) if not opp.empty else opp, movers,
                              {s.name: self.status.get(s.name, "UNVALIDATED") for s in self.strategies}, notes)

    def add_commentary(self, analysis: MarketAnalysis, router: ModelRouter | None) -> None:
        if router is None or analysis.opportunities.empty:
            return
        facts = analysis.facts()
        res = router.run("market_commentary", SYSTEM_PROMPT, dumps_facts(facts),
                         validate=facts_only_validator(facts))
        if res is not None:
            analysis.commentary, analysis.commentary_model = res.text.strip(), f"{res.adapter}:{res.model}"


def _f(x) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def render_markdown(a: MarketAnalysis, review: dict | None = None, portfolio: dict | None = None,
                    orders: pd.DataFrame | None = None, performance: dict | None = None, top: int = 15) -> str:
    banner = "SYNTHETIC DATA - pipeline demonstration only" if a.synthetic else "Data: NSE end-of-day"
    r = a.regime
    m = a.market
    L = [f"# Daily market analysis - {a.date}", "", f"_{banner}. Candidates below are rule matches, not "
         "predictions or advice. Nothing is traded without the risk engine and (for live) your approval._", "",
         "## Regime", "",
         f"- **{r['label']}** for {r['days_in_regime']} sessions (raw today: {r['raw_label']}); regime agent "
         f"view on new longs: {'favourable' if r['allow_new_longs'] else '**caution** (advisory)'}",
         f"- Benchmark vs 200DMA {r['benchmark_vs_sma']:+.1%}, 200DMA slope {r['sma_slope']:+.2%}, "
         f"20d vol {r['vol_annual']:.1%} (pct {r['vol_percentile']:.0%}), breadth {r['breadth']:.0%} above 50DMA",
         "", "## Market", "",
         f"- Benchmark: 1d {m['benchmark_1d']:+.2%}, 5d {m['benchmark_5d']:+.2%}, 21d {m['benchmark_21d']:+.2%}",
         f"- Universe {m['universe_size']}: {m['advancers']} up / {m['decliners']} down; "
         f"{m['new_52w_highs']} new 52w highs, {m['new_52w_lows']} new lows"]
    for key, title in (("gainers", "Top gainers"), ("losers", "Top losers")):
        if a.movers.get(key):
            L.append(f"- {title}: " + ", ".join(f"{x['symbol']} {x['value']:+.1%}" for x in a.movers[key]))
    if a.movers.get("unusual_volume"):
        L.append("- Unusual volume (>=3x 20d avg): " + ", ".join(
            f"{x['symbol']} {x['volume_x_avg']:.1f}x ({x['ret_1d']:+.1%})" for x in a.movers["unusual_volume"]))
    if a.movers.get("large_gaps"):
        L.append("- Opening gaps >=4%: " + ", ".join(f"{x['symbol']} {x['gap']:+.1%}" for x in a.movers["large_gaps"]))
    L += ["", "## Opportunity candidates", ""]
    if a.opportunities.empty:
        L.append("No strategy rule fired today.")
    else:
        L += ["| # | Symbol | Strategy (status) | Signal | Close | Stop | Qty | Risk Rs | 3m | 12-1 mom | vs 52w high | Conf. | Actionable | Why |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for k, o in enumerate(a.opportunities.head(top).itertuples(index=False), 1):
            L.append(f"| {k} | {o.symbol} | {o.strategy} ({o.strategy_status}) | {o.signal} | {o.close:,.2f} | "
                     f"{o.stop_price if o.stop_price is not None else '-'} | {o.suggested_qty} | {o.risk_inr:,.0f} | "
                     f"{_pct(o.ret_3m)} | {_pct(o.mom_12_1)} | {_pct(o.dist_52w_high)} | {o.confluence} | "
                     f"{'yes' if o.actionable else 'no'} | {o.reasons} |")
    if review:
        L += ["", "## Risk auditor", ""] + ([f"- {x}" for x in review.get("flags", [])] or ["- no flags"])
    if portfolio:
        L += ["", f"## {portfolio.get('mode', 'PAPER')} portfolio", "",
              f"- Equity {portfolio['equity']:,.0f} (start {portfolio['initial']:,.0f}, "
              f"{portfolio['equity'] / portfolio['initial'] - 1:+.2%}); cash {portfolio['cash']:,.0f}; "
              f"drawdown {portfolio['drawdown']:.2%}; positions {portfolio['positions']}",
              f"- Day P&L {portfolio['day_pnl']:+,.0f}; entry blocks: {', '.join(portfolio['blocks']) or 'none'}"]
    if orders is not None and not orders.empty:
        L += ["", "## Orders for next session", "", "| Symbol | Side | Qty | Limit | Stop | Kind | Status | Notes |",
              "|---|---|---|---|---|---|---|---|"]
        for o in orders.itertuples(index=False):
            L.append(f"| {o.symbol} | {o.side} | {o.qty} | {_num(o.limit_price)} | {_num(o.stop_price)} | {o.kind} | "
                     f"{o.status} | {o.risk_notes or ''} |")
    if performance:
        L += ["", "## Performance agent", ""] + [f"- {k}: {v}" for k, v in performance.items() if k != "flags"]
        L += [f"- FLAG: {f}" for f in performance.get("flags", [])]
    if a.notes:
        L += ["", "## Notes", ""] + [f"- {n}" for n in a.notes]
    if a.commentary:
        L += ["", f"## AI commentary ({a.commentary_model}; generated from the facts above, may contain errors)", "",
              a.commentary]
    return "\n".join(L) + "\n"


def _pct(x) -> str:
    return "-" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{x:+.1%}"


def _num(x) -> str:
    return "-" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{x:,.2f}"


def analysis_json(a: MarketAnalysis) -> str:
    d = dict(date=a.date, synthetic=a.synthetic, regime=a.regime, market=a.market, movers=a.movers,
             strategy_status=a.strategy_status, notes=a.notes, commentary=a.commentary,
             commentary_model=a.commentary_model,
             opportunities=json.loads(a.opportunities.to_json(orient="records")) if not a.opportunities.empty else [])
    return json.dumps(d, indent=2, default=str)
