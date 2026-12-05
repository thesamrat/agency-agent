import numpy as np
import pandas as pd
import pytest

from quantsys.regime import RegimeConfig, classify, raw_labels, smooth, state_on
from quantsys.research.panel import Panel, benchmark_series, breadth, liquidity_mask
from quantsys.strategies.base import PositionView, risk_weight
from quantsys.strategies.library import STRATEGIES, make_strategy
from quantsys.synthetic import BENCHMARK_SYMBOL


@pytest.fixture(scope="module")
def ctx(synth):
    _, _, panel = synth
    mask = liquidity_mask(panel, min_median_turnover=5e7)
    bench = benchmark_series(panel, BENCHMARK_SYMBOL)
    return panel, mask, bench


def test_registry_and_param_validation():
    assert set(STRATEGIES) == {"momentum", "mean_reversion", "breakout", "trend"}
    with pytest.raises(ValueError):
        make_strategy("momentum", topn=5)
    with pytest.raises(KeyError):
        make_strategy("magic")


def test_risk_weight():
    assert risk_weight(0.06, 0.0075, 0.2) == pytest.approx(0.125)
    assert risk_weight(0.01, 0.0075, 0.2) == 0.2
    assert risk_weight(0.06, 0.0075, 0.2, equal_weight=0.1) == 0.1
    assert risk_weight(0.0, 0.0075, 0.2) == 0.0 and risk_weight(float("nan"), 0.01, 0.2) == 0.0


def test_momentum_rebalances_monthly_and_picks_top_ranks(ctx):
    panel, mask, bench = ctx
    s = make_strategy("momentum", top_n=5, regime_filter=False)
    s.prepare(panel, mask, bench)
    days = [d for d in panel.dates[300:] if s.targets(d, {}) is not None]
    assert all(d in s.rebalance_days for d in days) and len(days) >= 10
    d = days[-1]
    t = s.targets(d, {})
    ranks = s.score.loc[d].dropna().sort_values(ascending=False)
    assert set(t) <= set(ranks.index[:5]) and len(t) >= 1
    assert all(x.weight <= 0.2 + 1e-12 and x.stop_pct > 0 for x in t.values())
    assert all(mask.at[d, sid] for sid in t)


def test_momentum_buffer_keeps_holdings_and_regime_off_holds(ctx):
    panel, mask, bench = ctx
    s = make_strategy("momentum", top_n=3, buffer_mult=3.0, regime_filter=False)
    s.prepare(panel, mask, bench)
    d = sorted(s.rebalance_days)[-1]
    ranks = s.score.loc[d].dropna().sort_values(ascending=False)
    fifth = ranks.index[4]
    view = {fifth: PositionView(fifth, 10, d, 100.0, 20)}
    t = s.targets(d, view)
    assert fifth in t and t[fifth].weight is None          # rank 5 <= 3*3: kept, not resized
    s2 = make_strategy("momentum", regime_filter=True)
    s2.prepare(panel, mask, bench)
    off = [x for x in sorted(s2.rebalance_days) if not s2.regime_allows_entries(x)]
    if off:
        out = s2.targets(off[0], view)
        assert set(out) == {fifth} and out[fifth].weight is None


def test_mean_reversion_exits_after_max_hold(ctx):
    panel, mask, bench = ctx
    s = make_strategy("mean_reversion", regime_filter=False, max_hold=7)
    s.prepare(panel, mask, bench)
    d = panel.dates[-1]
    sid = panel.ids[1]
    assert sid not in s.targets(d, {sid: PositionView(sid, 5, d, 100.0, 7)})
    entries = {k: v for k, v in s.targets(d, {}).items() if v.weight}
    assert all(s.setup.at[d, k] for k in entries)


def test_breakout_and_trend_signals_consistent_with_scan(ctx):
    panel, mask, bench = ctx
    for name in ("breakout", "trend"):
        s = make_strategy(name, regime_filter=False)
        s.prepare(panel, mask, bench)
        for d in panel.dates[-120:]:
            scan = s.scan(d)
            t = s.targets(d, {})
            new = {k for k, v in t.items() if v.weight}
            assert new <= set(scan.security_id)
            assert list(scan.columns) == ["security_id", "signal", "score", "stop_pct", "reasons"]


def test_scan_on_truncated_panel_equals_full(ctx):
    panel, mask, bench = ctx
    d = panel.dates[-40]
    full = make_strategy("momentum")
    full.prepare(panel, mask, bench)
    cut = make_strategy("momentum")
    cut.prepare(panel.slice(d), mask.loc[:d], bench.loc[:d])
    pd.testing.assert_frame_equal(full.scan(d), cut.scan(d))
    assert (d in full.rebalance_days) == (d in cut.rebalance_days)


def test_regime_labels_and_hysteresis():
    n = 600
    idx = pd.bdate_range("2020-01-01", periods=n)
    up = pd.Series(100 * np.exp(np.linspace(0, 0.6, n)), index=idx)
    lab, feats = classify(up)
    assert lab.iloc[-1] == "TREND_UP"
    down = pd.Series(100 * np.exp(np.linspace(0, -0.6, n)), index=idx)
    assert classify(down)[0].iloc[-1] == "TREND_DOWN"
    raw = pd.Series(["RANGE"] * 5 + ["TREND_UP", "RANGE", "TREND_UP", "TREND_UP", "TREND_UP", "TREND_UP"])
    sm = smooth(raw, 3)
    assert list(sm[:7]) == ["RANGE"] * 7                        # single-day blip ignored
    assert sm.iloc[9] == "TREND_UP" and sm.iloc[8] == "RANGE"     # switches after 3 confirmations
    st = state_on(idx[-1], lab, feats)
    assert st.label == "TREND_UP" and st.allow_new_longs and st.days_in_regime > 3


def test_high_vol_overrides_trend():
    f = pd.DataFrame({"bench_vs_sma": [0.1, 0.1], "sma_slope": [0.01, 0.01], "vol_pct": [0.5, 0.95]})
    assert list(raw_labels(f, RegimeConfig())) == ["TREND_UP", "HIGH_VOL"]


def test_panel_helpers(synth):
    prices, factors, panel = synth
    assert panel.factor.values[panel.factor.values != 1].size == len(factors)
    mask = liquidity_mask(panel, min_median_turnover=5e7)
    assert not mask.iloc[:251].any().any()                       # min_history 252
    b = breadth(panel, mask)
    assert b.dropna().between(0, 1).all()
    ew = benchmark_series(panel, None, mask)
    assert ew.iloc[0] == pytest.approx(100.0, rel=0.05)
    assert panel.id_for_symbol(BENCHMARK_SYMBOL) is not None and panel.id_for_symbol("NOPE") is None
