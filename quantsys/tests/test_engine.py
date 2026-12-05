import pandas as pd
import pytest

from conftest import Scripted, tiny_long
from quantsys.backtest.engine import BacktestConfig, BacktestEngine, run_backtest
from quantsys.backtest.portfolio import OrderPlan, Position, plan_orders, simulate_open_fill
from quantsys.costs import CostModel
from quantsys.research.panel import Panel
from quantsys.strategies.base import Target

NOSLIP = CostModel(slippage_bps=0)


def run(spec, plan, costs=NOSLIP, factors=None, **cfg):
    long = tiny_long(spec)
    panel = Panel.from_long(long, factors)
    mask = panel.close.notna()
    bench = panel.close.iloc[:, 0]
    return run_backtest(panel, Scripted(plan=plan), mask, bench, costs, **cfg), panel


def test_next_open_fill_costs_and_pnl_exact():
    spec = {"A": [(100, 100), (101, 102), (105, 110), (111, 108)]}
    d = pd.bdate_range("2024-01-01", periods=4)
    plan = {str(d[0].date()): {"A": (0.5, None)}, str(d[2].date()): {}}
    res, _ = run(spec, plan, initial_capital=10_000, min_trade_value=0)
    f = res.fills
    assert list(f.side) == ["BUY", "SELL"]
    assert f.date.iloc[0] == d[1] and f.price.iloc[0] == 101          # next open, no slippage
    assert f.qty.iloc[0] == 50                                         # floor(0.5 * 10000 / 100)
    assert f.date.iloc[1] == d[3] and f.price.iloc[1] == 111
    c = NOSLIP
    expected = (111 - 101) * 50 - c.cost("BUY", 5050).total - c.cost("SELL", 5550).total
    t = res.trades.iloc[0]
    assert t.pnl == pytest.approx(expected)
    assert res.equity.iloc[-1] == pytest.approx(10_000 + expected)
    assert res.total_costs == pytest.approx(c.cost("BUY", 5050).total + c.cost("SELL", 5550).total)


def test_stop_loss_exits_next_open_including_gap():
    spec = {"A": [(100, 100), (100, 100), (99, 92), (85, 86), (86, 86)]}
    d = pd.bdate_range("2024-01-01", periods=5)
    res, _ = run(spec, {str(d[0].date()): {"A": (0.5, 0.05)}}, initial_capital=10_000, min_trade_value=0)
    sells = res.fills[res.fills.side == "SELL"]
    assert sells.kind.item() == "STOP"
    assert sells.date.item() == d[3] and sells.price.item() == 85      # gap below the stop: fill at open
    assert res.trades.exit_reason.item() == "STOP"


def test_trailing_stop_ratchets_up():
    spec = {"A": [(100, 100), (100, 100), (100, 120), (120, 113), (113, 113), (113, 113)]}
    d = pd.bdate_range("2024-01-01", periods=6)
    res, _ = run(spec, {str(d[0].date()): {"A": (0.5, 0.05)}}, initial_capital=10_000, min_trade_value=0)
    # trail = 120 * 0.95 = 114; close 113 on d[3] triggers; exit d[4] open 113
    s = res.fills[res.fills.side == "SELL"]
    assert s.date.item() == d[4] and s.kind.item() == "STOP"


def test_buy_limit_not_chased_on_gap_up():
    spec = {"A": [(100, 100), (110, 110), (110, 110)]}
    d = pd.bdate_range("2024-01-01", periods=3)
    res, _ = run(spec, {str(d[0].date()): {"A": (0.5, None)}}, initial_capital=10_000, min_trade_value=0,
                 limit_buffer=0.02)
    assert res.fills.empty and res.unfilled_orders == 1


def test_split_converts_held_shares_and_keeps_equity_continuous():
    spec = {"A": [(100, 100), (100, 100), (20, 20), (20, 20)]}
    d = pd.bdate_range("2024-01-01", periods=4)
    factors = pd.DataFrame({"security_id": ["A"], "ex_date": [d[2]], "factor": [0.2]})
    res, _ = run(spec, {str(d[0].date()): {"A": (0.5, 0.10)}}, factors=factors, initial_capital=10_000,
                 min_trade_value=0)
    assert res.equity.iloc[2] == pytest.approx(res.equity.iloc[1])     # 50 sh @100 -> 250 sh @20
    assert res.fills[res.fills.side == "SELL"].empty                  # stop scaled too: no false stop-out


def test_participation_cap_and_untradeable_day():
    assert simulate_open_fill("BUY", 50_000, None, 10.0, 1_000_000, NOSLIP, 0.01) == (10_000, 10.0)
    assert simulate_open_fill("BUY", 10, None, float("nan"), 1e6, NOSLIP)[0] == 0
    assert simulate_open_fill("SELL", 10, None, 10.0, 0, NOSLIP)[0] == 0
    assert simulate_open_fill("BUY", 10, 10.0, 10.0, 1e6, CostModel(slippage_bps=50))[1] == 10.0  # never above limit


def test_no_lookahead_in_engine():
    spec = {"A": [(100 + i, 100 + i) for i in range(10)], "B": [(50, 50)] * 10}
    d = pd.bdate_range("2024-01-01", periods=10)
    plan = {str(d[1].date()): {"A": (0.4, 0.1), "B": (0.4, 0.1)}}
    base, _ = run(spec, plan, initial_capital=10_000)
    spec2 = {k: v[:6] + [(1, 1)] * 4 for k, v in spec.items()}        # crash after d[5]
    alt, _ = run(spec2, plan, initial_capital=10_000)
    pd.testing.assert_series_equal(base.equity.iloc[:6], alt.equity.iloc[:6])


def test_plan_orders_band_min_value_and_budgets():
    px = pd.Series({"A": 100.0, "B": 100.0, "C": 100.0})
    pos = {"A": Position("A", 50, 100, pd.Timestamp("2024-01-01"), 100), "B": Position("B", 30, 100, pd.Timestamp("2024-01-01"), 100)}
    plans = plan_orders({"A": Target(0.52), "C": Target(0.4, 0.05)}, pos, px, 10_000, rebalance_band=0.25)
    sides = {(p.security_id, p.side, p.kind) for p in plans}
    assert ("B", "SELL", "EXIT") in sides                          # dropped from book
    assert not any(p.security_id == "A" for p in plans)            # 52 vs 50: inside band
    c = [p for p in plans if p.security_id == "C"][0]
    assert c.qty == 40 and c.limit_price == pytest.approx(102.0) and c.stop_pct == 0.05
    # gross budget: holding A (5000) + wanting 2 x 40% = 13000 > 10000 -> scaled
    plans = plan_orders({"A": Target(None), "B": Target(None), "C": Target(0.4, 0.05)},
                        {"A": pos["A"], "B": pos["B"]}, px, 10_000)
    assert [p.qty for p in plans] == [20]                          # 10000 - 8000 held = 2000 budget
    plans = plan_orders({"C": Target(0.4, 0.05)}, {}, px, 10_000, cash=1_000)
    assert sum(p.qty * 100 * 1.022 for p in plans) <= 1_000 + 1e-6  # cash budget at limit price


def test_order_plan_factor_and_engine_rejects_empty_window():
    o = OrderPlan("A", "BUY", 10, "ENTRY", limit_price=100.0)
    o.apply_factor(0.5)
    assert o.qty == 20 and o.limit_price == 50
    long = tiny_long({"A": [(1, 1)] * 3})
    p = Panel.from_long(long)
    with pytest.raises(ValueError):
        BacktestEngine(p, Scripted(), p.close.notna(), p.close.iloc[:, 0], NOSLIP,
                       BacktestConfig(start=pd.Timestamp("2030-01-01"))).run()
