"""The daily end-of-day cycle: one command after the NSE bhavcopy is published (~18:00 IST).

1. (optional) download + build today's data
2. paper: fill orders queued yesterday at today's open; live: sync fills, reconcile
3. mark to market, update trailing stops, detect stop hits, account-level risk state
4. regime classification and the Daily Market Analyst's opportunity scan
5. strategy decides tomorrow's book -> order intents -> risk engine -> order queue
6. risk audit, performance review, report (markdown + JSON), agent messages, audit log

Re-running for the same date is safe: account state advances only once per session and
order ids are deterministic, so no duplicate orders are created.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from quantsys.agents.bus import AgentMessage, MessageBus
from quantsys.agents.llm import load_router
from quantsys.agents.market_analyst import DailyMarketAnalyst, MarketAnalysis, analysis_json, render_markdown
from quantsys.agents.reviewers import PerformanceAgent, RiskAuditor
from quantsys.backtest.portfolio import Position, plan_orders
from quantsys.costs import CostModel
from quantsys.data.universe import IndexMembership
from quantsys.execution import registry
from quantsys.execution.broker import BrokerAdapter
from quantsys.execution.oms import OrderManager, client_order_id
from quantsys.execution.store import StateStore
from quantsys.regime import classify, state_on
from quantsys.research.panel import Panel, benchmark_series, liquidity_mask, membership_mask
from quantsys.risk import controls
from quantsys.risk.engine import AccountSnapshot, OrderIntent, RiskEngine
from quantsys.strategies.base import PositionView
from quantsys.strategies.library import make_strategy


@dataclass
class DailyConfig:
    strategy: str = "momentum"
    strategy_params: dict = field(default_factory=dict)
    scan_strategies: tuple[str, ...] = ("momentum", "breakout", "mean_reversion", "trend")
    mode: str = "PAPER"
    initial_capital: float = 100_000.0
    benchmark_symbol: str | None = "NIFTYBEES"
    min_median_turnover: float = 25e7
    min_price: float = 50.0
    min_history: int = 252
    index_name: str | None = None
    membership_file: Path | None = None
    limits_path: Path | None = None
    costs_path: Path | None = None
    agents_path: Path | None = None
    use_llm: bool = False
    synthetic: bool = False
    rebalance_band: float = 0.25
    min_trade_value: float = 2_000.0
    limit_buffer: float = 0.02
    max_participation: float = 0.01


@dataclass
class DailyResult:
    date: str
    report_path: Path
    json_path: Path
    analysis: MarketAnalysis
    orders: pd.DataFrame
    portfolio: dict
    review: dict
    performance: dict
    new_session: bool


def build_universe(panel: Panel, cfg: DailyConfig, master: pd.DataFrame | None = None) -> pd.DataFrame:
    mask = liquidity_mask(panel, min_median_turnover=cfg.min_median_turnover, min_price=cfg.min_price,
                          min_history=cfg.min_history)
    if cfg.index_name and cfg.membership_file and Path(cfg.membership_file).exists():
        ev = pd.read_csv(cfg.membership_file, comment="#")
        if not ev.empty:
            mask &= membership_mask(IndexMembership(ev, master), cfg.index_name, panel)
    if cfg.benchmark_symbol:   # the benchmark ETF is not a stock candidate
        sid = panel.id_for_symbol(cfg.benchmark_symbol)
        if sid in mask.columns:
            mask[sid] = False
    return mask


def run_daily(state: StateStore, panel: Panel, cfg: DailyConfig, reports_dir: Path,
              as_of: str | pd.Timestamp | None = None, broker: BrokerAdapter | None = None,
              master: pd.DataFrame | None = None, actor: str = "daily_runner") -> DailyResult:
    as_of = pd.Timestamp(as_of) if as_of is not None else panel.dates[-1]
    if as_of not in panel.dates:
        raise ValueError(f"{as_of.date()} is not a session in the data")
    panel = panel.slice(as_of)                       # nothing after as_of is visible
    ds = str(as_of.date())
    mode = cfg.mode
    limits = controls.load_verified_limits(state, cfg.limits_path)
    risk = RiskEngine(limits)
    costs = CostModel.load(cfg.costs_path) if cfg.costs_path else CostModel.load()
    mask = build_universe(panel, cfg, master)
    bench = benchmark_series(panel, cfg.benchmark_symbol, mask)
    labels, feats = classify(bench, panel, mask)
    regime = state_on(as_of, labels, feats)
    oms = OrderManager(state, risk, mode, costs, broker, actor)
    close = panel.close.loc[as_of]
    close_ff = panel.close.ffill().loc[as_of]

    # --- 2/3. advance account state once per session ------------------------------------
    acct = state.account(mode) or dict(initial=cfg.initial_capital, cash=cfg.initial_capital,
                                       peak_equity=cfg.initial_capital, sod_equity=cfg.initial_capital,
                                       sow_equity=cfg.initial_capital, last_date=None,
                                       last_equity=cfg.initial_capital)
    positions: dict[str, Position] = state.positions(mode)
    cash = float(acct["cash"])
    new_session = acct["last_date"] is None or ds > acct["last_date"]
    stop_hits: list[str] = []
    if new_session:
        last = pd.Timestamp(acct["last_date"]) if acct["last_date"] else None
        for d in panel.dates[(panel.dates > last) if last is not None else (panel.dates == as_of)]:
            frow = panel.factor.loc[d]
            for sid, pos in positions.items():
                if frow.get(sid, 1.0) != 1.0:
                    pos.apply_factor(frow[sid])
                    state.audit(actor, "corporate_action_applied", {"security_id": sid, "factor": frow[sid], "date": str(d.date())})
            q = state.orders(mode, ("QUEUED", "PENDING_APPROVAL"))
            for o in q.itertuples(index=False):
                f = frow.get(o.security_id, 1.0)
                if f != 1.0:
                    state.update_order(o.client_order_id, qty=int(round(o.qty / f)),
                                       limit_price=None if pd.isna(o.limit_price) else o.limit_price * f,
                                       stop_price=None if pd.isna(o.stop_price) else o.stop_price * f,
                                       reference_price=o.reference_price * f)
        if mode == "PAPER":
            cash = oms.paper_fill(as_of, panel.open.loc[as_of], panel.volume.loc[as_of], positions, cash,
                                  panel.symbols, cfg.max_participation)
            for o in state.orders(mode, "QUEUED").itertuples(index=False):   # stale queue from older signals
                if o.signal_date < ds:
                    state.update_order(o.client_order_id, status="EXPIRED")
        else:
            cash = oms.sync_live(positions, cash, panel.symbols, as_of)
            oms.reconcile(positions, panel.symbols)
        for sid, pos in positions.items():
            c = close.get(sid)
            if c is not None and not pd.isna(c):
                if pos.stop is not None and c <= pos.stop:
                    stop_hits.append(sid)
                else:
                    pos.update_trailing(float(c))
        mv = sum(p.qty * float(close_ff[sid]) for sid, p in positions.items())
        equity = cash + mv
        prev_eq = float(acct["last_equity"])
        same_week = acct["last_date"] is not None and \
            pd.Timestamp(acct["last_date"]).isocalendar()[:2] == as_of.isocalendar()[:2]
        sow = float(acct["sow_equity"]) if same_week else prev_eq
        peak = max(float(acct["peak_equity"]), equity)
        with state.tx():
            for sid in list(state.positions(mode)):
                if sid not in positions:
                    state.delete_position(mode, sid)
            for sid, pos in positions.items():
                state.save_position(mode, pos, panel.symbols.get(sid, sid))
            state.save_account(mode, initial=acct["initial"], cash=cash, peak_equity=peak, sod_equity=prev_eq,
                               sow_equity=sow, last_date=ds, last_equity=equity)
            state.record_equity(mode, ds, equity, cash, mv / equity if equity else 0.0)
        acct = state.account(mode)
    else:
        for sid, pos in positions.items():
            c = close.get(sid)
            if c is not None and not pd.isna(c) and pos.stop is not None and c <= pos.stop:
                stop_hits.append(sid)
    mv = sum(p.qty * float(close_ff[sid]) for sid, p in positions.items())
    equity = float(acct["cash"]) + mv
    snap = AccountSnapshot(equity, float(acct["cash"]), float(acct["sod_equity"]), float(acct["sow_equity"]),
                           float(acct["peak_equity"]),
                           {sid: (p.qty, p.qty * float(close_ff[sid])) for sid, p in positions.items()},
                           orders_today=state.orders_on(mode, ds), halted=controls.halted(state),
                           killed=controls.kill_active(state))
    if new_session and risk.must_halt(snap) and not snap.halted:
        controls.set_halt(state, True, "risk_engine", f"drawdown {risk.drawdown(snap):.2%} breached halt level")
        snap.halted = True

    # --- 5. decisions -> intents -> risk -> queue ------------------------------------------
    intents: list[OrderIntent] = []
    for sid in stop_hits:
        p = positions[sid]
        intents.append(OrderIntent(client_order_id(mode, cfg.strategy, ds, sid, "SELL", "STOP"), cfg.strategy, sid,
                                   panel.symbols.get(sid, sid), "SELL", p.qty, float(close[sid]), None, None,
                                   "STOP", ds, f"close {close[sid]:.2f} <= stop {p.stop:.2f}"))
    trading_ok, trading_why = registry.can_trade(state, cfg.strategy, mode)
    strat = make_strategy(cfg.strategy, **cfg.strategy_params)
    strat.prepare(panel, mask, bench)
    if trading_ok:
        idx = {d: k for k, d in enumerate(panel.dates)}
        k_now = idx[as_of]
        views = {sid: PositionView(sid, p.qty, p.entry_date, p.entry_price,
                                   k_now - idx.get(p.entry_date, k_now))
                 for sid, p in positions.items() if sid not in stop_hits}
        targets = strat.targets(as_of, views)
        if targets is not None:
            held = {sid: p for sid, p in positions.items() if sid not in stop_hits}
            for pl in plan_orders(targets, held, close, equity * risk.size_multiplier(snap),
                                  rebalance_band=cfg.rebalance_band, min_trade_value=cfg.min_trade_value,
                                  limit_buffer=cfg.limit_buffer, cash=float(acct["cash"]),
                                  sell_credit=1 - limits.price_collar_pct):
                if pl.security_id in stop_hits:
                    continue
                ref = float(close[pl.security_id])
                stop = round(ref * (1 - pl.stop_pct), 2) if pl.side == "BUY" and pl.stop_pct else None
                intents.append(OrderIntent(client_order_id(mode, cfg.strategy, ds, pl.security_id, pl.side, pl.kind),
                                           cfg.strategy, pl.security_id, panel.symbols.get(pl.security_id, pl.security_id),
                                           pl.side, int(pl.qty), ref, pl.limit_price, stop, pl.kind, ds, pl.reason))
    batch = f"{mode}-{ds}"
    oms.submit(intents, snap, batch)
    orders = state.orders(mode, batch_id=batch)

    # --- 4/6. agents and report ---------------------------------------------------------
    scanners = [strat] + [make_strategy(n) for n in cfg.scan_strategies if n != cfg.strategy]
    for s in scanners[1:]:
        s.prepare(panel, mask, bench)
    status = {}
    for s in scanners:
        r = state.strategy(s.name)
        status[s.name] = r["state"] if r else "UNVALIDATED"
    analyst = DailyMarketAnalyst(panel, mask, bench, scanners, limits, status, cfg.strategy, cfg.synthetic)
    analysis = analyst.analyze(as_of, regime, equity, held=set(positions))
    if not trading_ok:
        analysis.notes.append(f"No orders generated: {trading_why}")
    if cfg.use_llm:
        analyst.add_commentary(analysis, load_router(state, cfg.agents_path))
    review = RiskAuditor().review(analysis.opportunities, list(positions), panel, as_of, analysis.regime)
    perf = PerformanceAgent(state, mode).report()
    portfolio = dict(mode=mode, equity=equity, initial=float(acct["initial"]), cash=float(acct["cash"]),
                     drawdown=risk.drawdown(snap), positions=len(positions),
                     day_pnl=equity - float(acct["sod_equity"]), blocks=risk.entry_blocks(snap))
    bus = MessageBus(state)
    corr = f"daily-{ds}"
    if new_session:
        bus.publish(AgentMessage(type="RegimeState", sender="market_regime", correlation_id=corr, payload=analysis.regime))
        bus.publish(AgentMessage(type="MarketAnalysis", sender=analyst.name, correlation_id=corr,
                                 model_used=analysis.commentary_model or "none",
                                 payload=dict(date=ds, market=analysis.market, n_candidates=len(analysis.opportunities),
                                              top=analysis.opportunities.head(10)[["symbol", "strategy", "signal"]]
                                              .to_dict("records") if not analysis.opportunities.empty else [])))
        bus.publish(AgentMessage(type="RiskReview", sender="risk_auditor", correlation_id=corr, payload=review))
        bus.publish(AgentMessage(type="PerformanceReport", sender="performance", correlation_id=corr, payload=perf))
        if perf.get("flags"):
            bus.publish(AgentMessage(type="SuspensionRecommendation", sender="performance", correlation_id=corr,
                                     requires_human=True, payload=dict(strategy=cfg.strategy, flags=perf["flags"])))
    out = Path(reports_dir) / "daily"
    out.mkdir(parents=True, exist_ok=True)
    md = out / f"{ds}.md"
    js = out / f"{ds}.json"
    md.write_text(render_markdown(analysis, review, portfolio, orders, perf))
    payload = json.loads(analysis_json(analysis))
    payload.update(portfolio=portfolio, review=review, performance=perf,
                   orders=json.loads(orders.to_json(orient="records")))
    js.write_text(json.dumps(payload, indent=2, default=str))
    state.audit(actor, "daily_run", {"date": ds, "mode": mode, "new_session": new_session, "orders": len(orders),
                                     "equity": round(equity, 2), "regime": regime.label})
    return DailyResult(ds, md, js, analysis, orders, portfolio, review, perf, new_session)
