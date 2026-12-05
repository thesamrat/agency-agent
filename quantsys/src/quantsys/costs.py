"""Transaction-cost model for NSE cash equities (delivery).

All rates come from ``config/costs_india.yaml``. Slippage is modelled in the fill price
(see :func:`fill_price`), not as a cost line, so it shows up in execution quality reports.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel

DEFAULT_COSTS_FILE = Path(__file__).resolve().parents[2] / "config" / "costs_india.yaml"


@dataclass(frozen=True)
class CostBreakdown:
    brokerage: float
    stt: float
    exchange: float
    sebi: float
    stamp: float
    gst: float
    dp: float

    @property
    def total(self) -> float:
        return self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst + self.dp


class CostModel(BaseModel):
    effective_from: str = "2024-10-01"
    product: str = "CNC"
    brokerage_pct: float = 0.0
    brokerage_min: float = 0.0
    brokerage_max: float = 20.0
    stt_buy_pct: float = 0.001
    stt_sell_pct: float = 0.001
    exchange_txn_pct: float = 0.0000297
    sebi_fee_pct: float = 0.000001
    stamp_duty_buy_pct: float = 0.00015
    gst_pct: float = 0.18
    dp_charge_per_sell: float = 15.93
    slippage_bps: float = 10.0

    @classmethod
    def load(cls, path: Path | None = None) -> "CostModel":
        path = Path(path) if path else DEFAULT_COSTS_FILE
        return cls(**yaml.safe_load(path.read_text()))

    def _brokerage(self, value: float) -> float:
        if self.brokerage_pct <= 0:
            return 0.0
        return min(max(value * self.brokerage_pct, self.brokerage_min), self.brokerage_max)

    def cost(self, side: str, value: float, include_dp: bool = True) -> CostBreakdown:
        """Charges for one executed order of ``value`` rupees. ``include_dp`` should be False
        for the second and later sell orders of the same scrip on the same day."""
        if value <= 0:
            return CostBreakdown(0, 0, 0, 0, 0, 0, 0)
        side = side.upper()
        brk = self._brokerage(value)
        exch = value * self.exchange_txn_pct
        sebi = value * self.sebi_fee_pct
        gst = (brk + exch + sebi) * self.gst_pct
        if side == "BUY":
            return CostBreakdown(brk, value * self.stt_buy_pct, exch, sebi, value * self.stamp_duty_buy_pct, gst, 0.0)
        if side == "SELL":
            return CostBreakdown(brk, value * self.stt_sell_pct, exch, sebi, 0.0, gst,
                                 self.dp_charge_per_sell if include_dp else 0.0)
        raise ValueError(f"side must be BUY or SELL, got {side}")

    def round_trip_pct(self, value: float) -> float:
        """Total cost of buying and selling ``value`` rupees, as a fraction, excluding slippage."""
        return (self.cost("BUY", value).total + self.cost("SELL", value).total) / value

    def fill_price(self, side: str, reference: float) -> float:
        s = self.slippage_bps / 10_000
        return reference * (1 + s) if side.upper() == "BUY" else reference * (1 - s)

    def buy_cost_rate(self) -> float:
        """Approximate proportional buy cost (for cash sizing)."""
        return self.stt_buy_pct + self.stamp_duty_buy_pct + self.exchange_txn_pct * (1 + self.gst_pct) \
            + self.sebi_fee_pct * (1 + self.gst_pct) + self.brokerage_pct * (1 + self.gst_pct)
