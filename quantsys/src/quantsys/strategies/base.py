"""Strategy interface shared by the backtester, the daily paper/live runner and the
market-analysis agent. The same object produces backtest trades, live orders and the
daily opportunity list, so research and production cannot silently diverge."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import pandas as pd

from quantsys.research.indicators import sma
from quantsys.research.panel import Panel


@dataclass(frozen=True)
class Target:
    weight: float | None          # fraction of equity; None = keep current quantity unchanged
    stop_pct: float | None = None  # stop distance below the reference close, as a fraction
    reason: str = ""
    score: float | None = None


@dataclass(frozen=True)
class PositionView:
    security_id: str
    qty: int
    entry_date: pd.Timestamp
    entry_price: float
    days_held: int


def risk_weight(stop_pct: float, risk_per_trade: float, max_weight: float, equal_weight: float = 1.0) -> float:
    """Weight such that hitting the stop loses ``risk_per_trade`` of equity, capped."""
    if not stop_pct or stop_pct <= 0 or pd.isna(stop_pct):
        return 0.0
    return float(min(max_weight, equal_weight, risk_per_trade / stop_pct))


class Strategy(ABC):
    name: str = "base"
    description: str = ""
    evidence: str = "speculative"   # established | mixed | speculative

    def __init__(self, **params):
        self.params = {**self.default_params(), **params}
        unknown = set(params) - set(self.default_params())
        if unknown:
            raise ValueError(f"{self.name}: unknown parameters {sorted(unknown)}")
        self.panel: Panel | None = None

    @classmethod
    @abstractmethod
    def default_params(cls) -> dict: ...

    @property
    def warmup(self) -> int:
        """Sessions of history needed before the first valid signal."""
        return 252

    def prepare(self, panel: Panel, mask: pd.DataFrame, benchmark: pd.Series) -> None:
        self.panel, self.mask, self.benchmark = panel, mask, benchmark
        n = self.params.get("regime_sma", 200)
        self.regime_ok = (benchmark > sma(benchmark, n)).reindex(panel.dates).fillna(False)
        self._prepare()

    @abstractmethod
    def _prepare(self) -> None: ...

    @abstractmethod
    def targets(self, date: pd.Timestamp, holdings: dict[str, PositionView]) -> dict[str, Target] | None:
        """Desired book after the close of ``date``. ``None`` = no change today.
        Held securities absent from the dict are exited."""

    @abstractmethod
    def scan(self, date: pd.Timestamp) -> pd.DataFrame:
        """Candidates on ``date`` with columns: security_id, signal, score, stop_pct, reasons."""

    def regime_allows_entries(self, date) -> bool:
        return (not self.params.get("regime_filter", False)) or bool(self.regime_ok.get(date, False))


SCAN_COLUMNS = ["security_id", "signal", "score", "stop_pct", "reasons"]


def empty_scan() -> pd.DataFrame:
    return pd.DataFrame(columns=SCAN_COLUMNS)
