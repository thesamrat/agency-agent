"""Daily event-driven backtester.

Timeline per session ``t``:

1. ex-date corporate actions convert held shares and pending orders;
2. orders decided at the close of ``t-1`` execute at the open of ``t`` (sells, then buys);
3. positions are marked at the close of ``t``;
4. stop-losses are checked on the close of ``t``; hits exit at the next open (gaps included);
5. the strategy decides the book after the close of ``t``; orders queue for ``t+1``.

Fills use raw prices; signals use adjusted prices. Costs follow :class:`CostModel`.
No step reads data dated after ``t``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quantsys.backtest.portfolio import OrderPlan, Position, apply_fill, plan_orders, simulate_open_fill
from quantsys.costs import CostModel
from quantsys.research.panel import Panel
from quantsys.strategies.base import PositionView, Strategy


@dataclass
class BacktestConfig:
    initial_capital: float = 100_000.0
    start: pd.Timestamp | None = None
    end: pd.Timestamp | None = None
    max_participation: float = 0.01
    rebalance_band: float = 0.25
    min_trade_value: float = 2_000.0
    limit_buffer: float = 0.02
    stale_exit_sessions: int = 20   # untradeable this long while held -> flagged
    sell_credit: float = 0.97       # share of same-day sell value usable for buys (= 1 - risk collar)


@dataclass
class BacktestResult:
    strategy: str
    params: dict
    config: BacktestConfig
    equity: pd.Series
    gross_equity: pd.Series
    cash: pd.Series
    exposure: pd.Series
    n_positions: pd.Series
    trades: pd.DataFrame
    fills: pd.DataFrame
    total_costs: float
    total_slippage: float
    unfilled_orders: int
    warnings: list[str] = field(default_factory=list)

    @property
    def returns(self) -> pd.Series:
        return self.equity.pct_change().fillna(0.0)


class BacktestEngine:
    def __init__(self, panel: Panel, strategy: Strategy, mask: pd.DataFrame, benchmark: pd.Series,
                 costs: CostModel | None = None, config: BacktestConfig | None = None):
        self.panel, self.strategy, self.mask, self.benchmark = panel, strategy, mask, benchmark
        self.costs = costs or CostModel()
        self.cfg = config or BacktestConfig()

    def run(self) -> BacktestResult:
        p, cfg, costs = self.panel, self.cfg, self.costs
        self.strategy.prepare(p, self.mask, self.benchmark)
        dates = p.dates
        first = dates[min(self.strategy.warmup, len(dates) - 1)]
        start = max(pd.Timestamp(cfg.start), first) if cfg.start is not None else first
        end = pd.Timestamp(cfg.end) if cfg.end is not None else dates[-1]
        idx = np.where((dates >= start) & (dates <= end))[0]
        if len(idx) == 0:
            raise ValueError("no sessions in backtest window after warm-up")

        close_ff = p.close.ffill()
        cash = cfg.initial_capital
        positions: dict[str, Position] = {}
        pending: list[OrderPlan] = []
        cum_costs = cum_slip = 0.0
        unfilled = 0
        rec_eq, rec_gross, rec_cash, rec_exp, rec_n = [], [], [], [], []
        trades, fills, warnings = [], [], []
        last_traded: dict[str, int] = {}
        pos_index = {d: k for k, d in enumerate(dates)}

        for k in idx:
            d = dates[k]
            # 1. corporate actions
            frow = p.factor.iloc[k]
            for sid in [s for s in positions if frow.get(s, 1.0) != 1.0]:
                positions[sid].apply_factor(frow[sid])
            for o in pending:
                f = frow.get(o.security_id, 1.0)
                if f != 1.0:
                    o.apply_factor(f)

            # 2. execute pending orders at the open
            sold_today: set[str] = set()
            for o in sorted(pending, key=lambda x: x.side != "SELL"):
                op, vol = p.open.iat[k, p.ids.get_loc(o.security_id)], p.volume.iat[k, p.ids.get_loc(o.security_id)]
                qty = o.qty
                if o.side == "SELL":
                    qty = min(qty, positions[o.security_id].qty if o.security_id in positions else 0)
                filled, px = simulate_open_fill(o.side, qty, o.limit_price, op, vol, costs, cfg.max_participation)
                if o.side == "BUY" and filled > 0:
                    afford = int(math.floor(cash / (px * (1 + costs.buy_cost_rate()))))
                    filled = min(filled, afford)
                if filled <= 0:
                    unfilled += 1
                    continue
                cash, c, trade = apply_fill(positions, cash, o.side, o.security_id, filled, px, costs, d,
                                            stop_pct=o.stop_pct, include_dp=o.security_id not in sold_today,
                                            exit_kind=o.kind)
                cum_costs += c
                cum_slip += abs(px - op) * filled
                if o.side == "SELL":
                    sold_today.add(o.security_id)
                if trade is not None:
                    trade.update(symbol=p.symbols.get(o.security_id, o.security_id),
                                 sessions=k - pos_index[trade["entry_date"]])
                    trades.append(trade)
                fills.append(dict(date=d, security_id=o.security_id, side=o.side, qty=filled, price=px,
                                  open=op, costs=c, kind=o.kind, reason=o.reason))
            pending = []

            # 3. mark to market
            crow = close_ff.iloc[k]
            mv = sum(pos.qty * crow[sid] for sid, pos in positions.items())
            equity = cash + mv
            rec_eq.append(equity)
            rec_gross.append(equity + cum_costs + cum_slip)
            rec_cash.append(cash)
            rec_exp.append(mv / equity if equity > 0 else 0.0)
            rec_n.append(len(positions))

            # 4. stops on today's close, then trailing update
            stop_exits: set[str] = set()
            raw_close = p.close.iloc[k]
            for sid, pos in positions.items():
                c_t = raw_close.get(sid)
                if c_t is not None and not pd.isna(c_t):
                    last_traded[sid] = k
                    if pos.stop is not None and c_t <= pos.stop:
                        pending.append(OrderPlan(sid, "SELL", pos.qty, "STOP", f"close {c_t:.2f} <= stop {pos.stop:.2f}"))
                        stop_exits.add(sid)
                    else:
                        pos.update_trailing(c_t)
                elif k - last_traded.get(sid, k) == cfg.stale_exit_sessions:
                    warnings.append(f"{d.date()}: {sid} untradeable for {cfg.stale_exit_sessions} sessions while held")

            # 5. strategy decision
            views = {sid: PositionView(sid, pos.qty, pos.entry_date, pos.entry_price, k - pos_index[pos.entry_date])
                     for sid, pos in positions.items() if sid not in stop_exits}
            targets = self.strategy.targets(d, views)
            if targets is not None:
                held = {sid: pos for sid, pos in positions.items() if sid not in stop_exits}
                plans = plan_orders(targets, held, raw_close, equity, rebalance_band=cfg.rebalance_band,
                                    min_trade_value=cfg.min_trade_value, limit_buffer=cfg.limit_buffer,
                                    cash=cash, sell_credit=cfg.sell_credit)
                pending.extend(x for x in plans if x.security_id not in stop_exits)

        ix = dates[idx]
        result = BacktestResult(
            strategy=self.strategy.name, params=dict(self.strategy.params), config=cfg,
            equity=pd.Series(rec_eq, index=ix, name="equity"),
            gross_equity=pd.Series(rec_gross, index=ix, name="gross_equity"),
            cash=pd.Series(rec_cash, index=ix), exposure=pd.Series(rec_exp, index=ix),
            n_positions=pd.Series(rec_n, index=ix),
            trades=pd.DataFrame(trades, columns=["security_id", "symbol", "entry_date", "exit_date", "entry_price",
                                                 "exit_price", "pnl", "ret", "sessions", "exit_reason"]),
            fills=pd.DataFrame(fills, columns=["date", "security_id", "side", "qty", "price", "open", "costs",
                                               "kind", "reason"]),
            total_costs=cum_costs, total_slippage=cum_slip, unfilled_orders=unfilled, warnings=warnings,
        )
        return result


def run_backtest(panel: Panel, strategy: Strategy, mask: pd.DataFrame, benchmark: pd.Series,
                 costs: CostModel | None = None, **config) -> BacktestResult:
    return BacktestEngine(panel, strategy, mask, benchmark, costs, BacktestConfig(**config)).run()
