import numpy as np
import pandas as pd
import pytest

from quantsys.costs import CostModel
from quantsys.research import indicators as ind
from quantsys.strategies.library import month_start_sessions


def test_delivery_costs_hand_computed():
    c = CostModel.load()
    buy = c.cost("BUY", 20_000)
    assert buy.stt == pytest.approx(20.0)
    assert buy.stamp == pytest.approx(3.0)
    assert buy.exchange == pytest.approx(0.594)
    assert buy.sebi == pytest.approx(0.02)
    assert buy.gst == pytest.approx(0.18 * (0.594 + 0.02))
    assert buy.dp == 0 and buy.brokerage == 0
    assert buy.total == pytest.approx(23.72452)
    sell = c.cost("SELL", 20_000)
    assert sell.dp == pytest.approx(15.93) and sell.stamp == 0
    assert sell.total == pytest.approx(36.65452)
    assert c.round_trip_pct(20_000) == pytest.approx((23.72452 + 36.65452) / 20_000)
    assert c.cost("SELL", 20_000, include_dp=False).dp == 0


def test_brokerage_pct_with_cap_and_gst():
    c = CostModel(brokerage_pct=0.0003, brokerage_max=20.0)
    assert c.cost("BUY", 10_000).brokerage == pytest.approx(3.0)
    assert c.cost("BUY", 1_000_000).brokerage == pytest.approx(20.0)
    b = c.cost("BUY", 1_000_000)
    assert b.gst == pytest.approx(0.18 * (20.0 + b.exchange + b.sebi))


def test_fill_price_slippage_and_bad_side():
    c = CostModel(slippage_bps=10)
    assert c.fill_price("BUY", 100) == pytest.approx(100.1)
    assert c.fill_price("SELL", 100) == pytest.approx(99.9)
    assert c.cost("BUY", 0).total == 0
    with pytest.raises(ValueError):
        c.cost("SHORT", 100)


def test_buy_cost_rate_matches_cost_for_large_order():
    c = CostModel()
    v = 1_000_000
    assert c.buy_cost_rate() == pytest.approx(c.cost("BUY", v).total / v, rel=1e-9)


def _frame(n=300, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2023-01-02", periods=n)
    c = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.01, (n, 3)), axis=0)), index=idx, columns=list("abc"))
    return c, c * 1.01, c * 0.99


def test_indicators_are_causal():
    c, h, l = _frame()
    t = 200
    funcs = {
        "sma": lambda c, h, l: ind.sma(c, 20), "atr": lambda c, h, l: ind.atr(h, l, c, 14),
        "rsi": lambda c, h, l: ind.rsi(c, 2), "prior_high": lambda c, h, l: ind.prior_high(c, 55),
        "vol": lambda c, h, l: ind.realized_vol(c, 20), "mom": lambda c, h, l: ind.momentum(c, 120, 21),
        "bb": lambda c, h, l: ind.bollinger(c)[2], "pct": lambda c, h, l: ind.rolling_percentile(c, 60),
    }
    c2, h2, l2 = c.copy(), h.copy(), l.copy()
    for f in (c2, h2, l2):
        f.iloc[t + 1:] *= 3.0
    for name, f in funcs.items():
        a, b = f(c, h, l).iloc[: t + 1], f(c2, h2, l2).iloc[: t + 1]
        pd.testing.assert_frame_equal(a, b, obj=name)


def test_indicator_values():
    s = pd.Series([1.0, 2, 3, 4, 5, 6])
    assert ind.sma(s, 3).iloc[-1] == 5
    assert ind.prior_high(s, 3).iloc[-1] == 5          # excludes today
    up = pd.Series(np.arange(1, 30, dtype=float))
    assert ind.rsi(up, 2).iloc[-1] == 100.0
    assert ind.momentum(pd.Series(np.arange(1, 300, dtype=float)), 252, 21).iloc[-1] == pytest.approx(278 / 47 - 1)


def test_month_start_rule_is_truncation_invariant():
    dates = pd.bdate_range("2024-01-01", "2024-06-30")
    full = month_start_sessions(dates)
    assert sorted(d.month for d in full) == [2, 3, 4, 5, 6]
    for k in range(5, len(dates)):
        part = month_start_sessions(dates[: k + 1])
        assert (dates[k] in part) == (dates[k] in full)
