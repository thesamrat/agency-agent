"""Deterministic market-regime classification (Market Regime Agent core).

Features (all causal):
* trend:   benchmark vs its 200-day SMA, and the SMA's 20-day slope
* vol:     20-day realised volatility, as a percentile of the trailing year
* breadth: share of the universe above its 50-day SMA

Labels: TREND_UP, TREND_DOWN, HIGH_VOL, RANGE. A new label must persist ``confirm``
sessions before it replaces the old one (hysteresis), so the state does not flicker.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import pandas as pd

from quantsys.research import indicators as ind
from quantsys.research.panel import Panel, breadth

LABELS = ("TREND_UP", "TREND_DOWN", "HIGH_VOL", "RANGE")


@dataclass(frozen=True)
class RegimeConfig:
    sma: int = 200
    slope_n: int = 20
    vol_n: int = 20
    vol_lookback: int = 252
    high_vol_pct: float = 0.90
    breadth_n: int = 50
    confirm: int = 3


@dataclass(frozen=True)
class RegimeState:
    date: str
    label: str
    raw_label: str
    benchmark_vs_sma: float
    sma_slope: float
    vol_annual: float
    vol_percentile: float
    breadth: float
    allow_new_longs: bool
    days_in_regime: int

    def as_dict(self) -> dict:
        return asdict(self)


def regime_features(bench: pd.Series, panel: Panel | None = None, mask: pd.DataFrame | None = None,
                    cfg: RegimeConfig = RegimeConfig()) -> pd.DataFrame:
    s = ind.sma(bench, cfg.sma)
    f = pd.DataFrame(index=bench.index)
    f["bench_vs_sma"] = bench / s - 1
    f["sma_slope"] = s / s.shift(cfg.slope_n) - 1
    f["vol"] = ind.realized_vol(bench, cfg.vol_n)
    f["vol_pct"] = ind.rolling_percentile(f["vol"], cfg.vol_lookback)
    f["breadth"] = breadth(panel, mask, cfg.breadth_n).reindex(bench.index) if panel is not None else float("nan")
    return f


def raw_labels(f: pd.DataFrame, cfg: RegimeConfig = RegimeConfig()) -> pd.Series:
    lab = pd.Series("RANGE", index=f.index, dtype="object")
    up = (f["bench_vs_sma"] > 0) & (f["sma_slope"] > 0)
    down = (f["bench_vs_sma"] < 0) & (f["sma_slope"] < 0)
    lab[up] = "TREND_UP"
    lab[down] = "TREND_DOWN"
    lab[f["vol_pct"] >= cfg.high_vol_pct] = "HIGH_VOL"     # volatility overrides trend
    lab[f["bench_vs_sma"].isna()] = None
    return lab


def smooth(labels: pd.Series, confirm: int) -> pd.Series:
    out, cur, cand, n = [], None, None, 0
    for x in labels:
        if x is None or (isinstance(x, float) and pd.isna(x)):
            out.append(cur)
            continue
        if cur is None:
            cur = x
        elif x != cur:
            n = n + 1 if x == cand else 1
            cand = x
            if n >= confirm:
                cur, n, cand = x, 0, None
        else:
            n, cand = 0, None
        out.append(cur)
    return pd.Series(out, index=labels.index, dtype="object")


def classify(bench: pd.Series, panel: Panel | None = None, mask: pd.DataFrame | None = None,
             cfg: RegimeConfig = RegimeConfig()) -> tuple[pd.Series, pd.DataFrame]:
    f = regime_features(bench, panel, mask, cfg)
    raw = raw_labels(f, cfg)
    return smooth(raw, cfg.confirm), f.assign(raw=raw)


def state_on(date: pd.Timestamp, labels: pd.Series, feats: pd.DataFrame) -> RegimeState:
    lab = labels.loc[:date]
    cur = lab.iloc[-1]
    streak = 0
    for x in reversed(lab.tolist()):
        if x != cur:
            break
        streak += 1
    r = feats.loc[date]
    f = lambda v: float(v) if pd.notna(v) else float("nan")
    return RegimeState(str(pd.Timestamp(date).date()), cur or "UNKNOWN", r["raw"] or "UNKNOWN",
                       f(r["bench_vs_sma"]), f(r["sma_slope"]), f(r["vol"]), f(r["vol_pct"]), f(r["breadth"]),
                       allow_new_longs=cur in ("TREND_UP", "RANGE"), days_in_regime=streak)
