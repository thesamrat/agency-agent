"""Order planning and fill simulation shared by the backtester and the paper/live runner."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

from quantsys.costs import CostModel
from quantsys.strategies.base import Target


@dataclass
class Position:
    security_id: str
    qty: int
    avg_price: float               # raw INR per share, excluding costs
    entry_date: pd.Timestamp
    entry_price: float
    stop: float | None = None      # raw INR
    trail_pct: float | None = None
    high_close: float = 0.0
    buy_costs: float = 0.0         # costs attributable to the shares still held
    realized: float = 0.0          # P&L realised so far in this position's life (net)
    invested: float = 0.0          # gross buy value + buy costs over the life

    def apply_factor(self, f: float) -> None:
        """Corporate action on ex-date: prices scale by f, share count by 1/f."""
        self.qty = int(round(self.qty / f))
        self.avg_price *= f
        self.entry_price *= f
        self.high_close *= f
        if self.stop is not None:
            self.stop *= f

    def update_trailing(self, close: float) -> None:
        if close > self.high_close:
            self.high_close = close
        if self.trail_pct:
            trail = self.high_close * (1 - self.trail_pct)
            self.stop = trail if self.stop is None else max(self.stop, trail)


@dataclass
class OrderPlan:
    security_id: str
    side: str                       # BUY | SELL
    qty: int
    kind: str                       # ENTRY | ADD | REDUCE | EXIT | STOP
    reason: str = ""
    limit_price: float | None = None  # None = market (exits)
    stop_pct: float | None = None
    meta: dict = field(default_factory=dict)

    def apply_factor(self, f: float) -> None:
        self.qty = int(round(self.qty / f))
        if self.limit_price is not None:
            self.limit_price *= f


def plan_orders(
    targets: dict[str, Target],
    positions: dict[str, Position],
    prices: pd.Series,
    equity: float,
    *,
    rebalance_band: float = 0.25,
    min_trade_value: float = 2_000.0,
    limit_buffer: float = 0.02,
    max_gross: float = 1.0,
    cash: float | None = None,
    sell_credit: float = 0.97,
) -> list[OrderPlan]:
    """Translate a desired book into orders. Sells are listed before buys.

    New buying is scaled down pro rata so that the book after these orders never exceeds
    ``max_gross`` x equity (no leverage) and, when ``cash`` is given, never needs more than
    cash plus ``sell_credit`` x the value of today's sells at the buy limit price (the same
    rule the risk engine applies). Scaled orders below ``min_trade_value`` are dropped."""
    sells: list[OrderPlan] = []
    buys: list[OrderPlan] = []
    for sid, pos in positions.items():
        if sid not in targets and pos.qty > 0:
            sells.append(OrderPlan(sid, "SELL", pos.qty, "EXIT", "not in target book"))
    for sid, t in targets.items():
        if t.weight is None:
            continue
        px = prices.get(sid)
        if px is None or pd.isna(px) or px <= 0:
            continue
        cur = positions[sid].qty if sid in positions else 0
        tgt = int(math.floor(max(t.weight, 0.0) * equity / px))
        diff = tgt - cur
        if diff == 0:
            continue
        if cur > 0 and abs(diff) < rebalance_band * cur:
            continue
        if abs(diff) * px < min_trade_value and tgt > 0:
            continue
        if diff > 0:
            buys.append(OrderPlan(sid, "BUY", diff, "ENTRY" if cur == 0 else "ADD", t.reason,
                                  limit_price=round(px * (1 + limit_buffer), 2), stop_pct=t.stop_pct))
        else:
            sells.append(OrderPlan(sid, "SELL", -diff, "EXIT" if tgt == 0 else "REDUCE", t.reason))
    if buys:
        sold = {o.security_id: o.qty for o in sells}
        remaining = sum((pos.qty - sold.get(sid, 0)) * float(prices.get(sid, pos.avg_price) or pos.avg_price)
                        for sid, pos in positions.items())
        budget = max(max_gross * equity - remaining, 0.0)
        if cash is not None:
            sell_value = sum(o.qty * float(prices.get(o.security_id, 0.0) or 0.0) for o in sells)
            budget = min(budget, max(cash + sell_credit * sell_value, 0.0) / (1 + limit_buffer + 0.002))
        want = sum(o.qty * prices[o.security_id] for o in buys)
        if want > budget:
            scale = budget / want if want > 0 else 0.0
            scaled = []
            for o in buys:
                q = int(math.floor(o.qty * scale))
                if q > 0 and q * prices[o.security_id] >= min_trade_value:
                    o.qty = q
                    o.meta["scaled"] = round(scale, 4)
                    scaled.append(o)
            buys = scaled
    return sells + buys


def simulate_open_fill(side: str, qty: int, limit: float | None, open_px: float, volume: float,
                       costs: CostModel, max_participation: float = 0.01) -> tuple[int, float]:
    """Fill an order at the session open. Returns (filled_qty, price); (0, nan) if unfilled.

    * no trade that day (open missing or zero volume) -> unfilled
    * buy limit below the open -> unfilled (no chasing gaps)
    * price includes slippage but never crosses the limit
    * quantity capped at ``max_participation`` of the day's volume
    """
    if qty <= 0 or open_px is None or pd.isna(open_px) or not volume or pd.isna(volume) or volume <= 0:
        return 0, float("nan")
    if side == "BUY" and limit is not None and open_px > limit:
        return 0, float("nan")
    if side == "SELL" and limit is not None and open_px < limit:
        return 0, float("nan")
    price = costs.fill_price(side, open_px)
    if limit is not None:
        price = min(price, limit) if side == "BUY" else max(price, limit)
    cap = int(math.floor(max_participation * volume))
    return min(qty, cap), price


def apply_fill(positions: dict[str, Position], cash: float, side: str, security_id: str, qty: int, price: float,
               costs: CostModel, date: pd.Timestamp, *, stop_pct: float | None = None, include_dp: bool = True,
               exit_kind: str = "") -> tuple[float, float, dict | None]:
    """Apply one fill to ``positions`` (mutated). Returns (new cash, costs paid, closed trade or None).

    Used by both the backtester and the paper/live position keeper, so P&L and cost
    accounting are identical in research and production."""
    value = qty * price
    c = costs.cost(side, value, include_dp=include_dp).total
    if side == "BUY":
        pos = positions.get(security_id)
        if pos is None:
            stop = price * (1 - stop_pct) if stop_pct else None
            pos = Position(security_id, 0, 0.0, pd.Timestamp(date), price, stop=stop, trail_pct=stop_pct,
                           high_close=price)
            positions[security_id] = pos
        pos.avg_price = (pos.avg_price * pos.qty + value) / (pos.qty + qty)
        pos.qty += qty
        pos.buy_costs += c
        pos.invested += value + c
        return cash - value - c, c, None
    pos = positions[security_id]
    if qty > pos.qty:
        raise ValueError(f"sell {qty} > held {pos.qty} for {security_id}")
    alloc = pos.buy_costs * qty / pos.qty
    pnl = (price - pos.avg_price) * qty - c - alloc
    pos.buy_costs -= alloc
    pos.realized += pnl
    pos.qty -= qty
    trade = None
    if pos.qty == 0:
        trade = dict(security_id=security_id, entry_date=pos.entry_date, exit_date=pd.Timestamp(date),
                     entry_price=pos.entry_price, exit_price=price, pnl=pos.realized,
                     ret=pos.realized / pos.invested if pos.invested else 0.0, exit_reason=exit_kind)
        del positions[security_id]
    return cash + value - c, c, trade
