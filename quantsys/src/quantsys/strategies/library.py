"""Baseline strategies (Phase A, section 3). Parameters are defaults, not optimised values."""

from __future__ import annotations

import numpy as np
import pandas as pd

from quantsys.research import indicators as ind
from quantsys.strategies.base import PositionView, Strategy, Target, empty_scan, risk_weight


def month_start_sessions(dates: pd.DatetimeIndex) -> set[pd.Timestamp]:
    """First session of each calendar month (decided after its close, executed next session).

    Uses only the previous session's date, so it is identical whether the data ends today
    (daily/live run) or years later (backtest). A "last session of the month" rule would
    need tomorrow's calendar and silently fires every day on data truncated at today."""
    if len(dates) < 2:
        return set()
    prev = dates[:-1]
    cur = dates[1:]
    return set(cur[(cur.month != prev.month) | (cur.year != prev.year)])


class Momentum(Strategy):
    """S1: 12-1 cross-sectional momentum, monthly rebalance (decided at the close of the first
    session of each month), rank buffer, regime filter, ATR stops."""

    name = "momentum"
    description = "Top-N 12-1 momentum among liquid stocks; monthly; index > 200DMA filter"
    evidence = "established (global and Indian studies); regime filter is a hypothesis"

    @classmethod
    def default_params(cls):
        return dict(lookback=252, skip=21, top_n=8, buffer_mult=2.0, atr_n=20, atr_k=3.0,
                    risk_per_trade=0.0075, max_weight=0.20, regime_filter=True, regime_sma=200,
                    vol_adjusted=False)

    @property
    def warmup(self):
        return self.params["lookback"] + 1

    def _prepare(self):
        p, P = self.panel, self.params
        score = ind.momentum(p.adj_close, P["lookback"], P["skip"])
        if P["vol_adjusted"]:
            score = score / ind.realized_vol(p.adj_close, P["lookback"])
        self.score = score.where(self.mask)
        self.atr_pct = ind.atr(p.adj_high, p.adj_low, p.adj_close, P["atr_n"]) / p.adj_close
        self.high_252 = p.adj_close.rolling(252, min_periods=60).max()
        self.rebalance_days = month_start_sessions(p.dates)

    def _ranks(self, date):
        s = self.score.loc[date].dropna()
        return s.rank(ascending=False, method="first").sort_values(), s

    def targets(self, date, holdings: dict[str, PositionView]):
        if date not in self.rebalance_days:
            return None
        if not self.regime_allows_entries(date):
            return {sid: Target(None, reason="regime off: hold, no new entries") for sid in holdings}
        P = self.params
        n = P["top_n"]
        ranks, score = self._ranks(date)
        out: dict[str, Target] = {}
        for sid in holdings:
            if sid in ranks.index and ranks[sid] <= P["buffer_mult"] * n:
                out[sid] = Target(None, reason=f"kept: rank {int(ranks[sid])}", score=float(score[sid]))
        for sid in ranks.index:
            if len(out) >= n:
                break
            if sid in out:
                continue
            stop = P["atr_k"] * self.atr_pct.at[date, sid]
            w = risk_weight(stop, P["risk_per_trade"], P["max_weight"], 1.0 / n)
            if w > 0:
                out[sid] = Target(w, stop, f"entry: momentum rank {int(ranks[sid])}", float(score[sid]))
        return out

    def scan(self, date):
        if date not in self.score.index:
            return empty_scan()
        ranks, score = self._ranks(date)
        n = self.params["top_n"]
        top = ranks[ranks <= 2 * n].index
        rows = []
        for sid in top:
            r = int(ranks[sid])
            dist = self.panel.adj_close.at[date, sid] / self.high_252.at[date, sid] - 1
            stop = self.params["atr_k"] * self.atr_pct.at[date, sid]
            rows.append(dict(security_id=sid, signal="TOP_N" if r <= n else "WATCH", score=float(score[sid]),
                             stop_pct=float(stop),
                             reasons=f"12-1 momentum {score[sid]:+.1%}, rank {r}/{len(ranks)}, "
                                     f"{dist:+.1%} vs 52w high"))
        return pd.DataFrame(rows) if rows else empty_scan()


class MeanReversion(Strategy):
    """S3: RSI(2) pullback in an uptrend. Expected to fail after delivery STT; kept as a control."""

    name = "mean_reversion"
    description = "RSI(2)<10 above 200DMA; exit above 5DMA or after 7 sessions"
    evidence = "mixed (weakened in recent data; cost-sensitive)"

    @classmethod
    def default_params(cls):
        return dict(rsi_n=2, entry_rsi=10.0, trend_sma=200, exit_sma=5, max_hold=7, atr_n=20, atr_k=2.5,
                    risk_per_trade=0.005, max_positions=5, max_weight=0.20, regime_filter=True, regime_sma=200)

    @property
    def warmup(self):
        return self.params["trend_sma"] + 1

    def _prepare(self):
        p, P = self.panel, self.params
        c = p.adj_close
        self.rsi = ind.rsi(c, P["rsi_n"])
        self.trend = c > ind.sma(c, P["trend_sma"])
        self.exit_line = ind.sma(c, P["exit_sma"])
        self.atr_pct = ind.atr(p.adj_high, p.adj_low, c, P["atr_n"]) / c
        self.setup = (self.rsi < P["entry_rsi"]) & self.trend & self.mask

    def targets(self, date, holdings):
        P = self.params
        c = self.panel.adj_close.loc[date]
        out = {}
        for sid, pos in holdings.items():
            if c.get(sid, np.nan) > self.exit_line.at[date, sid] or pos.days_held >= P["max_hold"]:
                continue
            out[sid] = Target(None, reason="holding")
        if self.regime_allows_entries(date):
            cands = self.rsi.loc[date][self.setup.loc[date]].sort_values()
            for sid in cands.index:
                if len(out) >= P["max_positions"]:
                    break
                if sid in out or sid in holdings:
                    continue
                stop = P["atr_k"] * self.atr_pct.at[date, sid]
                w = risk_weight(stop, P["risk_per_trade"], P["max_weight"])
                if w > 0:
                    out[sid] = Target(w, stop, f"RSI2={cands[sid]:.1f} above 200DMA", float(-cands[sid]))
        return out

    def scan(self, date):
        cands = self.rsi.loc[date][self.setup.loc[date]].sort_values()
        rows = [dict(security_id=sid, signal="SETUP", score=float(-v),
                     stop_pct=float(self.params["atr_k"] * self.atr_pct.at[date, sid]),
                     reasons=f"RSI(2)={v:.1f}, pullback above 200DMA") for sid, v in cands.items()]
        return pd.DataFrame(rows) if rows else empty_scan()


class Breakout(Strategy):
    """S4: volatility-contraction breakout."""

    name = "breakout"
    description = "Bollinger squeeze (bandwidth bottom decile) then close above upper band on volume"
    evidence = "speculative (practitioner)"

    @classmethod
    def default_params(cls):
        return dict(bb_n=20, bb_k=2.0, bw_lookback=252, bw_pct=0.10, vol_mult=1.5, atr_n=20, atr_k=2.0,
                    max_hold=30, risk_per_trade=0.0075, max_positions=6, max_weight=0.20,
                    regime_filter=True, regime_sma=200)

    @property
    def warmup(self):
        return self.params["bw_lookback"] + self.params["bb_n"]

    def _prepare(self):
        p, P = self.panel, self.params
        c = p.adj_close
        lo, mid, up = ind.bollinger(c, P["bb_n"], P["bb_k"])
        bw = (up - lo) / mid
        self.bw_rank = ind.rolling_percentile(bw, P["bw_lookback"])
        avg_vol = p.volume.rolling(20, min_periods=20).mean().shift(1)
        self.mid = mid
        self.atr_pct = ind.atr(p.adj_high, p.adj_low, c, P["atr_n"]) / c
        self.setup = ((self.bw_rank.shift(1) <= P["bw_pct"]) & (c > up)
                      & (p.volume > P["vol_mult"] * avg_vol) & self.mask)
        self.strength = (c / up - 1)

    def targets(self, date, holdings):
        P = self.params
        c = self.panel.adj_close.loc[date]
        out = {}
        for sid, pos in holdings.items():
            if c.get(sid, np.nan) < self.mid.at[date, sid] or pos.days_held >= P["max_hold"]:
                continue
            out[sid] = Target(None, reason="holding")
        if self.regime_allows_entries(date):
            cands = self.strength.loc[date][self.setup.loc[date]].sort_values(ascending=False)
            for sid in cands.index:
                if len(out) >= P["max_positions"]:
                    break
                if sid in out or sid in holdings:
                    continue
                stop = P["atr_k"] * self.atr_pct.at[date, sid]
                w = risk_weight(stop, P["risk_per_trade"], P["max_weight"])
                if w > 0:
                    out[sid] = Target(w, stop, "squeeze breakout on volume", float(cands[sid]))
        return out

    def scan(self, date):
        cands = self.strength.loc[date][self.setup.loc[date]].sort_values(ascending=False)
        rows = [dict(security_id=sid, signal="BREAKOUT", score=float(v),
                     stop_pct=float(self.params["atr_k"] * self.atr_pct.at[date, sid]),
                     reasons=f"close {v:+.1%} above upper band after bandwidth squeeze, volume > "
                             f"{self.params['vol_mult']}x avg") for sid, v in cands.items()]
        return pd.DataFrame(rows) if rows else empty_scan()


class TrendFollowing(Strategy):
    """S2: Donchian time-series trend following with inverse-volatility weights."""

    name = "trend"
    description = "Enter on 55-day closing high, exit on 20-day closing low; inverse-vol sized"
    evidence = "established across asset classes; low power on few Indian ETFs"

    @classmethod
    def default_params(cls):
        return dict(entry_n=55, exit_n=20, vol_n=60, target_vol=0.10, max_weight=0.40, atr_n=20, atr_k=3.0,
                    symbols=None, regime_filter=False, regime_sma=200)

    @property
    def warmup(self):
        return max(self.params["entry_n"], self.params["vol_n"]) + 1

    def _prepare(self):
        p, P = self.panel, self.params
        c = p.adj_close
        allowed = self.mask
        if P["symbols"]:
            ids = [p.id_for_symbol(s) for s in P["symbols"]]
            cols = [i for i in ids if i is not None]
            allowed = pd.DataFrame(False, index=c.index, columns=c.columns)
            allowed[cols] = p.close[cols].notna()
        self.allowed = allowed
        self.entry = (c > ind.prior_high(c, P["entry_n"])) & allowed
        self.exit = c < ind.prior_low(c, P["exit_n"])
        self.vol = ind.realized_vol(c, P["vol_n"])
        self.atr_pct = ind.atr(p.adj_high, p.adj_low, c, P["atr_n"]) / c

    def targets(self, date, holdings):
        P = self.params
        out = {sid: Target(None, reason="trend intact") for sid in holdings if not self.exit.at[date, sid]}
        if self.regime_allows_entries(date):
            for sid in self.entry.columns[self.entry.loc[date].to_numpy()]:
                if sid in out:
                    continue
                v = self.vol.at[date, sid]
                if not v or np.isnan(v):
                    continue
                w = float(min(P["max_weight"], P["target_vol"] / v))
                out[sid] = Target(w, P["atr_k"] * self.atr_pct.at[date, sid], "55-day closing high", float(1 / v))
        return out

    def scan(self, date):
        ids = self.entry.columns[self.entry.loc[date].to_numpy()]
        rows = [dict(security_id=sid, signal="NEW_HIGH", score=float(-self.vol.at[date, sid]),
                     stop_pct=float(self.params["atr_k"] * self.atr_pct.at[date, sid]),
                     reasons="close at 55-day high") for sid in ids]
        return pd.DataFrame(rows) if rows else empty_scan()


STRATEGIES: dict[str, type[Strategy]] = {
    s.name: s for s in (Momentum, MeanReversion, Breakout, TrendFollowing)
}


def make_strategy(name: str, **params) -> Strategy:
    if name not in STRATEGIES:
        raise KeyError(f"unknown strategy {name!r}; available: {sorted(STRATEGIES)}")
    return STRATEGIES[name](**params)
