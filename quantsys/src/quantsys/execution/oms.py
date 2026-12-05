"""Order management: idempotent order records, risk gating, paper fills, live send/sync,
and broker reconciliation.

Modes:
* PAPER: approved orders are QUEUED and filled at the next session's open from EOD
  data, with the same fill model as the backtester.
* LIVE: approved orders wait as PENDING_APPROVAL until a human runs
  ``quantsys orders approve``; risk is re-checked with fresh broker prices at send time.
"""

from __future__ import annotations

import hashlib
import json
import math

import pandas as pd

from quantsys.backtest.portfolio import Position, apply_fill, simulate_open_fill
from quantsys.costs import CostModel
from quantsys.execution.broker import BrokerAdapter, BrokerError
from quantsys.execution.store import StateStore, now_ts
from quantsys.risk import controls
from quantsys.risk.engine import AccountSnapshot, OrderIntent, RiskDecision, RiskEngine


def client_order_id(mode: str, strategy: str, signal_date: str, security_id: str, side: str, kind: str) -> str:
    """Deterministic id: re-running the same day's decision produces the same id, so a
    retry or restart can never create a second order for the same signal."""
    key = f"{mode}|{strategy}|{signal_date}|{security_id}|{side}|{kind}"
    return hashlib.sha256(key.encode()).hexdigest()[:24]


class OrderManager:
    def __init__(self, store: StateStore, risk: RiskEngine, mode: str, costs: CostModel,
                 broker: BrokerAdapter | None = None, actor: str = "system"):
        if mode not in ("PAPER", "LIVE"):
            raise ValueError("mode must be PAPER or LIVE")
        self.store, self.risk, self.mode, self.costs, self.broker, self.actor = store, risk, mode, costs, broker, actor

    # --- submission --------------------------------------------------------------------
    def submit(self, intents: list[OrderIntent], acct: AccountSnapshot, batch_id: str) -> list[RiskDecision]:
        fresh = [i for i in intents if not self.store.order_exists(i.client_order_id)]
        for i in intents:
            if i not in fresh:
                self.store.audit(self.actor, "order_duplicate_skipped", {"client_order_id": i.client_order_id})
        acct.killed = acct.killed or controls.kill_active(self.store)
        decisions = self.risk.evaluate_batch(fresh, acct)
        for d in decisions:
            i = d.intent
            status = ("QUEUED" if self.mode == "PAPER" else "PENDING_APPROVAL") if d.approved else "REJECTED"
            self.store.insert_order(dict(
                client_order_id=i.client_order_id, mode=self.mode, batch_id=batch_id, created_ts=now_ts(),
                signal_date=i.signal_date, strategy=i.strategy, security_id=i.security_id, symbol=i.symbol,
                side=i.side, qty=i.qty, limit_price=i.limit_price, stop_price=i.stop_price,
                reference_price=i.reference_price, kind=i.kind, reason=i.reason, status=status,
                risk_notes="; ".join(d.reasons)))
            self.store.audit("risk_engine", "order_approved" if d.approved else "order_rejected",
                             {"client_order_id": i.client_order_id, "symbol": i.symbol, "side": i.side,
                              "qty": i.qty, "reasons": list(d.reasons)})
        return decisions

    # --- paper ---------------------------------------------------------------------------
    def paper_fill(self, date: pd.Timestamp, open_px: pd.Series, volume: pd.Series, positions: dict[str, Position],
                   cash: float, symbols: dict[str, str], max_participation: float = 0.01) -> float:
        """Fill QUEUED paper orders from earlier signal dates at ``date``'s open.
        Unfilled orders expire (a new decision is made each day). Returns new cash."""
        q = self.store.orders("PAPER", "QUEUED")
        q = q[q.signal_date < str(pd.Timestamp(date).date())]
        q = q.assign(_o=(q.side != "SELL").astype(int)).sort_values(["_o", "created_ts"])
        sold_today: set[str] = set()
        for o in q.itertuples(index=False):
            sid = o.security_id
            qty = int(o.qty)
            if o.side == "SELL":
                qty = min(qty, positions[sid].qty if sid in positions else 0)
            filled, px = simulate_open_fill(o.side, qty, o.limit_price if not pd.isna(o.limit_price) else None,
                                            open_px.get(sid), volume.get(sid), self.costs, max_participation)
            if o.side == "BUY" and filled > 0:
                filled = min(filled, int(math.floor(cash / (px * (1 + self.costs.buy_cost_rate())))))
            if filled <= 0:
                self.store.update_order(o.client_order_id, status="EXPIRED")
                self.store.audit(self.actor, "paper_unfilled", {"client_order_id": o.client_order_id})
                continue
            stop_pct = None
            if o.side == "BUY" and not pd.isna(o.stop_price) and o.reference_price:
                stop_pct = 1 - o.stop_price / o.reference_price
            cash, c, trade = apply_fill(positions, cash, o.side, sid, filled, px, self.costs, date,
                                        stop_pct=stop_pct, include_dp=sid not in sold_today, exit_kind=o.kind)
            if o.side == "SELL":
                sold_today.add(sid)
            self.store.add_fill(dict(client_order_id=o.client_order_id, mode="PAPER", date=str(pd.Timestamp(date).date()),
                                     ts=now_ts(), security_id=sid, symbol=o.symbol, side=o.side, qty=filled,
                                     price=px, reference_open=float(open_px.get(sid)), costs=c))
            self.store.update_order(o.client_order_id, status="FILLED" if filled == o.qty else "PARTIAL",
                                    filled_qty=filled, avg_fill_price=px)
            if trade is not None:
                self.store.add_trade("PAPER", {**trade, "symbol": symbols.get(sid, sid)})
        return cash

    # --- live ----------------------------------------------------------------------------
    def approve(self, batch_id: str, acct: AccountSnapshot, actor: str) -> list[dict]:
        """Human approval of a LIVE batch: re-check risk with fresh LTPs, then send."""
        if self.mode != "LIVE":
            raise ValueError("approval is only needed in LIVE mode")
        ok, why = controls.live_allowed(self.store)
        if not ok:
            raise PermissionError(f"live trading not allowed: {why}")
        if self.broker is None:
            raise RuntimeError("no broker adapter configured")
        pending = self.store.orders("LIVE", "PENDING_APPROVAL", batch_id)
        intents = []
        for o in pending.itertuples(index=False):
            try:
                ltp = self.broker.ltp(o.symbol)
            except BrokerError as e:
                self.store.update_order(o.client_order_id, status="REJECTED", risk_notes=f"no quote: {e}")
                continue
            intents.append(OrderIntent(o.client_order_id, o.strategy, o.security_id, o.symbol, o.side, int(o.qty),
                                       ltp, None if pd.isna(o.limit_price) else float(o.limit_price),
                                       None if pd.isna(o.stop_price) else float(o.stop_price), o.kind,
                                       o.signal_date, o.reason))
        acct.seen_order_ids = set()   # these ids are already stored; re-check limits only
        out = []
        for d in self.risk.evaluate_batch(intents, acct):
            cid = d.intent.client_order_id
            if not d.approved:
                self.store.update_order(cid, status="REJECTED", risk_notes="; ".join(d.reasons))
                out.append(dict(client_order_id=cid, status="REJECTED", reasons=list(d.reasons)))
                continue
            try:
                boid = self.broker.place_order(d.order, tag=cid)
            except BrokerError as e:
                self.store.update_order(cid, status="SEND_FAILED", risk_notes=str(e))
                self.store.audit(actor, "live_send_failed", {"client_order_id": cid, "error": str(e)})
                out.append(dict(client_order_id=cid, status="SEND_FAILED", reasons=[str(e)]))
                continue
            self.store.update_order(cid, status="SENT", broker_order_id=boid, qty=d.intent.qty)
            self.store.audit(actor, "live_order_sent", {"client_order_id": cid, "broker_order_id": boid,
                                                         "check_id": d.order.check_id})
            out.append(dict(client_order_id=cid, status="SENT", broker_order_id=boid))
        return out

    def sync_live(self, positions: dict[str, Position], cash: float, symbols: dict[str, str],
                  date: pd.Timestamp) -> float:
        if self.broker is None:
            return cash
        for o in self.store.orders("LIVE", "SENT").itertuples(index=False):
            st = self.broker.order_status(o.broker_order_id)
            if st.status == "OPEN":
                continue
            if st.status == "COMPLETE" and st.filled_qty > 0:
                stop_pct = (1 - o.stop_price / o.reference_price) if (o.side == "BUY" and not pd.isna(o.stop_price)) else None
                cash, c, trade = apply_fill(positions, cash, o.side, o.security_id, st.filled_qty,
                                            st.avg_price or o.reference_price, self.costs, date, stop_pct=stop_pct,
                                            exit_kind=o.kind)
                self.store.add_fill(dict(client_order_id=o.client_order_id, mode="LIVE", date=str(date.date()),
                                         ts=now_ts(), security_id=o.security_id, symbol=o.symbol, side=o.side,
                                         qty=st.filled_qty, price=st.avg_price, reference_open=None, costs=c))
                if trade is not None:
                    self.store.add_trade("LIVE", {**trade, "symbol": symbols.get(o.security_id, o.security_id)})
            self.store.update_order(o.client_order_id, status=st.status, filled_qty=st.filled_qty,
                                    avg_fill_price=st.avg_price)
        return cash

    def reconcile(self, positions: dict[str, Position], symbols: dict[str, str]) -> list[str]:
        """Compare internal LIVE positions with broker holdings; any mismatch halts trading."""
        if self.broker is None:
            return []
        try:
            broker = {h.symbol: h.qty for h in self.broker.holdings()}
        except BrokerError as e:
            controls.set_halt(self.store, True, "reconciler", f"cannot read broker holdings: {e}")
            return [f"broker holdings unavailable: {e}"]
        ours = {symbols.get(sid, sid): p.qty for sid, p in positions.items()}
        problems = [f"{s}: internal {ours.get(s, 0)} vs broker {broker.get(s, 0)}"
                    for s in sorted(set(ours) | set(broker)) if ours.get(s, 0) != broker.get(s, 0)]
        if problems:
            controls.set_halt(self.store, True, "reconciler", "position mismatch: " + "; ".join(problems))
        self.store.audit("reconciler", "reconcile", {"mismatches": problems})
        return problems
