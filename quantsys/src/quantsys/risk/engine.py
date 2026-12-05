"""Deterministic pre-trade risk engine.

* Independent of strategies and AI agents; nothing outside this module can create a
  :class:`ValidatedOrder`, and execution code accepts nothing else.
* Fails closed: missing prices, stale quotes or unreadable limits reject the order.
* Can only ever *reduce* an order (drawdown size reduction), never enlarge it.
* Sells that reduce an existing position stay allowed during a trading halt; nothing
  passes while the kill switch is on.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

DEFAULT_LIMITS_FILE = Path(__file__).resolve().parents[3] / "config" / "risk_limits.yaml"


class RiskLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    max_risk_per_trade_pct: float = 0.0075
    max_position_pct: float = 0.20
    max_open_positions: int = 10
    max_gross_exposure_pct: float = 1.0
    max_order_value: float = 25_000.0
    max_orders_per_day: int = 30
    price_collar_pct: float = 0.03
    max_quote_age_s: float = 60.0
    max_daily_loss_pct: float = 0.02
    max_weekly_loss_pct: float = 0.04
    drawdown_reduce_pct: float = 0.10
    drawdown_halt_pct: float = 0.15
    require_stop_on_entry: bool = True
    allow_short: bool = False

    @classmethod
    def load(cls, path: Path | None = None) -> tuple["RiskLimits", str]:
        path = Path(path) if path else DEFAULT_LIMITS_FILE
        data = path.read_bytes()
        return cls(**yaml.safe_load(data)), hashlib.sha256(data).hexdigest()


class LimitsNotAccepted(RuntimeError):
    pass


@dataclass(frozen=True)
class OrderIntent:
    client_order_id: str
    strategy: str
    security_id: str
    symbol: str
    side: str                 # BUY | SELL
    qty: int
    reference_price: float    # last close / LTP used for checks
    limit_price: float | None
    stop_price: float | None
    kind: str                 # ENTRY | ADD | REDUCE | EXIT | STOP
    signal_date: str
    reason: str = ""


@dataclass
class AccountSnapshot:
    equity: float
    cash: float
    sod_equity: float
    sow_equity: float
    peak_equity: float
    positions: dict[str, tuple[int, float]]      # security_id -> (qty, market value)
    orders_today: int = 0
    seen_order_ids: set[str] = field(default_factory=set)
    halted: bool = False
    killed: bool = False


_TOKEN = object()


class ValidatedOrder:
    """An order that passed the risk engine. Constructible only by :class:`RiskEngine`."""

    __slots__ = ("intent", "check_id", "notes")

    def __init__(self, intent: OrderIntent, check_id: str, notes: tuple[str, ...], _token=None):
        if _token is not _TOKEN:
            raise PermissionError("ValidatedOrder can only be created by the risk engine")
        self.intent, self.check_id, self.notes = intent, check_id, notes

    def __repr__(self):
        i = self.intent
        return f"ValidatedOrder({i.side} {i.qty} {i.symbol} @ {i.limit_price}, {self.check_id[:8]})"


@dataclass(frozen=True)
class RiskDecision:
    intent: OrderIntent
    approved: bool
    order: ValidatedOrder | None
    reasons: tuple[str, ...]


class RiskEngine:
    def __init__(self, limits: RiskLimits):
        self.limits = limits

    # --- account-level state -------------------------------------------------------
    def entry_blocks(self, a: AccountSnapshot) -> list[str]:
        """Conditions that block new risk (buys). Empty list = buys allowed."""
        L, out = self.limits, []
        if a.killed:
            out.append("kill switch active")
        if a.halted:
            out.append("trading halted (manual reset required)")
        if a.sod_equity > 0 and a.equity / a.sod_equity - 1 <= -L.max_daily_loss_pct:
            out.append(f"daily loss {a.equity / a.sod_equity - 1:.2%} breaches {-L.max_daily_loss_pct:.2%}")
        if a.sow_equity > 0 and a.equity / a.sow_equity - 1 <= -L.max_weekly_loss_pct:
            out.append(f"weekly loss {a.equity / a.sow_equity - 1:.2%} breaches {-L.max_weekly_loss_pct:.2%}")
        if self.drawdown(a) <= -L.drawdown_halt_pct:
            out.append(f"drawdown {self.drawdown(a):.2%} breaches halt level {-L.drawdown_halt_pct:.2%}")
        return out

    def drawdown(self, a: AccountSnapshot) -> float:
        return a.equity / a.peak_equity - 1 if a.peak_equity > 0 else 0.0

    def must_halt(self, a: AccountSnapshot) -> bool:
        """Persistent halt condition (drawdown); daily/weekly blocks clear by themselves."""
        return self.drawdown(a) <= -self.limits.drawdown_halt_pct

    def size_multiplier(self, a: AccountSnapshot) -> float:
        return 0.5 if self.drawdown(a) <= -self.limits.drawdown_reduce_pct else 1.0

    # --- order checks ----------------------------------------------------------------
    def evaluate_batch(self, intents: list[OrderIntent], a: AccountSnapshot,
                       quote_age_s: float = 0.0) -> list[RiskDecision]:
        """Check intents in order (sells first), updating a working copy of the account so
        the batch as a whole respects every limit."""
        work = AccountSnapshot(a.equity, a.cash, a.sod_equity, a.sow_equity, a.peak_equity,
                               dict(a.positions), a.orders_today, set(a.seen_order_ids), a.halted, a.killed)
        ordered = sorted(intents, key=lambda i: i.side != "SELL")
        return [self._evaluate(i, work, quote_age_s) for i in ordered]

    def _reject(self, i: OrderIntent, *reasons: str) -> RiskDecision:
        return RiskDecision(i, False, None, tuple(reasons))

    def _evaluate(self, i: OrderIntent, a: AccountSnapshot, quote_age_s: float) -> RiskDecision:
        L = self.limits
        if a.killed:
            return self._reject(i, "kill switch active")
        if i.client_order_id in a.seen_order_ids:
            return self._reject(i, "duplicate client_order_id")
        if i.side not in ("BUY", "SELL"):
            return self._reject(i, f"invalid side {i.side!r}")
        if not isinstance(i.qty, int) or i.qty <= 0:
            return self._reject(i, f"invalid quantity {i.qty!r}")
        px = i.reference_price
        if px is None or not math.isfinite(px) or px <= 0:
            return self._reject(i, "no valid reference price (fail closed)")
        if quote_age_s > L.max_quote_age_s:
            return self._reject(i, f"quote is {quote_age_s:.0f}s old (> {L.max_quote_age_s:.0f}s)")
        if a.orders_today >= L.max_orders_per_day:
            return self._reject(i, f"max orders per day ({L.max_orders_per_day}) reached")
        if i.limit_price is not None and abs(i.limit_price / px - 1) > L.price_collar_pct + 1e-12:
            return self._reject(i, f"limit {i.limit_price} outside {L.price_collar_pct:.1%} collar of {px}")
        held_qty, held_mv = a.positions.get(i.security_id, (0, 0.0))
        notes: list[str] = []
        qty = i.qty

        if i.side == "SELL":
            if not L.allow_short and qty > held_qty:
                return self._reject(i, f"sell {qty} exceeds holding {held_qty} (no short selling)")
            if qty * px > L.max_order_value and i.kind not in ("EXIT", "STOP"):
                return self._reject(i, f"order value {qty * px:,.0f} > max {L.max_order_value:,.0f}")
        else:
            blocks = self.entry_blocks(a)
            if blocks:
                return self._reject(i, *blocks)
            mult = self.size_multiplier(a)
            if mult < 1.0:
                qty = int(math.floor(qty * mult))
                notes.append(f"size x{mult} (drawdown {self.drawdown(a):.1%})")
                if qty <= 0:
                    return self._reject(i, "quantity rounds to zero after drawdown reduction")
            if L.require_stop_on_entry and (i.stop_price is None or i.stop_price <= 0):
                return self._reject(i, "entry without a stop-loss")
            if i.stop_price is not None and i.stop_price >= px:
                return self._reject(i, f"stop {i.stop_price} not below price {px}")
            value = qty * (i.limit_price or px)
            if value > L.max_order_value:
                return self._reject(i, f"order value {value:,.0f} > max {L.max_order_value:,.0f}")
            if i.stop_price is not None:
                risk = (px - i.stop_price) * qty
                if risk > L.max_risk_per_trade_pct * a.equity + 1e-9:
                    return self._reject(i, f"risk {risk:,.0f} > {L.max_risk_per_trade_pct:.2%} of equity "
                                           f"({L.max_risk_per_trade_pct * a.equity:,.0f})")
            if held_mv + qty * px > L.max_position_pct * a.equity + 1e-9:
                return self._reject(i, f"position would be {(held_mv + qty * px) / a.equity:.1%} of equity "
                                       f"(> {L.max_position_pct:.0%})")
            if held_qty == 0 and sum(1 for q, _ in a.positions.values() if q > 0) >= L.max_open_positions:
                return self._reject(i, f"max open positions ({L.max_open_positions}) reached")
            gross = sum(mv for _, mv in a.positions.values()) + qty * px
            if gross > L.max_gross_exposure_pct * a.equity + 1e-9:
                return self._reject(i, f"gross exposure would be {gross / a.equity:.1%} (> "
                                       f"{L.max_gross_exposure_pct:.0%})")
            if value > a.cash + 1e-9:
                return self._reject(i, f"insufficient cash ({a.cash:,.0f} < {value:,.0f})")

        # approved: update the working account
        a.seen_order_ids.add(i.client_order_id)
        a.orders_today += 1
        if i.side == "BUY":
            a.cash -= qty * (i.limit_price or px)
            a.positions[i.security_id] = (held_qty + qty, held_mv + qty * px)
        else:
            a.positions[i.security_id] = (held_qty - qty, max(held_mv - qty * px, 0.0))
            # Sells execute before buys at the open; credit proceeds at the collar-discounted price.
            a.cash += qty * px * (1 - L.price_collar_pct)
        final = replace(i, qty=qty) if qty != i.qty else i
        check_id = hashlib.sha256(f"{final}".encode()).hexdigest()
        return RiskDecision(final, True, ValidatedOrder(final, check_id, tuple(notes), _token=_TOKEN), tuple(notes))
