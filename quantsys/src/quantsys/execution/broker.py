"""Broker adapters. Strategy and risk code never import a concrete adapter.

``OpenAlgoAdapter`` talks to a self-hosted OpenAlgo server (an open-source bridge to many
Indian brokers). Endpoint names and payloads follow OpenAlgo's REST API as documented at
the time of writing; [verify] them against your installed OpenAlgo version, and test in
OpenAlgo's analyzer (sandbox) mode first. The API key is read from the environment
(``OPENALGO_API_KEY``) at call time and is never stored or logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

from quantsys.risk.engine import ValidatedOrder


class BrokerError(RuntimeError):
    pass


@dataclass(frozen=True)
class BrokerHolding:
    symbol: str
    qty: int
    avg_price: float | None = None


@dataclass(frozen=True)
class BrokerOrderStatus:
    broker_order_id: str
    status: str            # OPEN | COMPLETE | REJECTED | CANCELLED
    filled_qty: int
    avg_price: float | None


class BrokerAdapter(Protocol):
    name: str

    def place_order(self, order: ValidatedOrder, tag: str) -> str: ...
    def cancel_order(self, broker_order_id: str) -> None: ...
    def order_status(self, broker_order_id: str) -> BrokerOrderStatus: ...
    def holdings(self) -> list[BrokerHolding]: ...
    def funds(self) -> float: ...
    def ltp(self, symbol: str) -> float: ...


class OpenAlgoAdapter:
    name = "openalgo"

    def __init__(self, base_url: str | None = None, exchange: str = "NSE", product: str = "CNC",
                 session=None, timeout: float = 10.0, strategy_tag: str = "quantsys"):
        if session is None:
            import requests

            session = requests.Session()
        self.base = (base_url or os.environ.get("OPENALGO_URL", "http://127.0.0.1:5000")).rstrip("/")
        self.exchange, self.product, self.session, self.timeout = exchange, product, session, timeout
        self.strategy_tag = strategy_tag

    def _key(self) -> str:
        key = os.environ.get("OPENALGO_API_KEY")
        if not key:
            raise BrokerError("OPENALGO_API_KEY is not set")
        return key

    def _post(self, endpoint: str, payload: dict) -> dict:
        body = {"apikey": self._key(), **payload}
        try:
            r = self.session.post(f"{self.base}/api/v1/{endpoint}", json=body, timeout=self.timeout)
        except Exception as e:  # network errors: fail closed, never retry orders blindly
            raise BrokerError(f"{endpoint}: {type(e).__name__}") from None
        try:
            data = r.json()
        except Exception:
            raise BrokerError(f"{endpoint}: HTTP {getattr(r, 'status_code', '?')} non-JSON response") from None
        if getattr(r, "status_code", 200) != 200 or data.get("status") != "success":
            msg = data.get("message") or data.get("error") or "unknown error"
            raise BrokerError(f"{endpoint}: {msg}")
        return data

    def place_order(self, order: ValidatedOrder, tag: str) -> str:
        if not isinstance(order, ValidatedOrder):
            raise TypeError("place_order accepts only a ValidatedOrder")
        i = order.intent
        payload = {"strategy": self.strategy_tag, "symbol": i.symbol, "action": i.side, "exchange": self.exchange,
                   "product": self.product, "quantity": str(i.qty)}
        if i.limit_price is not None:
            payload.update(pricetype="LIMIT", price=f"{i.limit_price:.2f}")
        else:
            payload.update(pricetype="MARKET", price="0")
        data = self._post("placeorder", payload)
        oid = data.get("orderid")
        if not oid:
            raise BrokerError("placeorder: no order id returned")
        return str(oid)

    def cancel_order(self, broker_order_id: str) -> None:
        self._post("cancelorder", {"strategy": self.strategy_tag, "orderid": broker_order_id})

    def order_status(self, broker_order_id: str) -> BrokerOrderStatus:
        d = self._post("orderstatus", {"strategy": self.strategy_tag, "orderid": broker_order_id}).get("data", {})
        raw = str(d.get("order_status", "")).lower()
        status = {"complete": "COMPLETE", "rejected": "REJECTED", "cancelled": "CANCELLED"}.get(raw, "OPEN")
        qty = int(float(d.get("filled_quantity", d.get("quantity", 0)) or 0)) if status == "COMPLETE" else \
            int(float(d.get("filled_quantity", 0) or 0))
        avg = d.get("average_price")
        return BrokerOrderStatus(broker_order_id, status, qty, float(avg) if avg not in (None, "") else None)

    def holdings(self) -> list[BrokerHolding]:
        d = self._post("holdings", {}).get("data", {})
        rows = d.get("holdings", d if isinstance(d, list) else [])
        return [BrokerHolding(h["symbol"], int(float(h.get("quantity", 0))), h.get("average_price"))
                for h in rows if h.get("exchange", self.exchange) == self.exchange]

    def funds(self) -> float:
        return float(self._post("funds", {}).get("data", {}).get("availablecash", 0.0))

    def ltp(self, symbol: str) -> float:
        d = self._post("quotes", {"symbol": symbol, "exchange": self.exchange}).get("data", {})
        v = d.get("ltp")
        if v is None:
            raise BrokerError(f"quotes: no ltp for {symbol}")
        return float(v)
