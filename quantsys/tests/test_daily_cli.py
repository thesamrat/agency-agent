import json

import pandas as pd
import pytest
import yaml
from typer.testing import CliRunner

from conftest import Scripted
from quantsys.backtest.engine import run_backtest
from quantsys.cli import app
from quantsys.daily import DailyConfig, build_universe, run_daily
from quantsys.dashboard import data as D
from quantsys.execution import registry
from quantsys.execution.store import StateStore
from quantsys.research.panel import benchmark_series
from quantsys.risk import controls
from quantsys.risk.engine import LimitsNotAccepted, RiskLimits
from quantsys.strategies import library
from quantsys.strategies.library import make_strategy

PERMISSIVE = dict(max_risk_per_trade_pct=1.0, max_position_pct=1.0, max_open_positions=100, max_order_value=1e12,
                  max_orders_per_day=1000, max_daily_loss_pct=1.0, max_weekly_loss_pct=1.0,
                  drawdown_reduce_pct=0.99, drawdown_halt_pct=0.999)


def setup_state(tmp_path, strategy="momentum", limits: dict | None = None):
    st = StateStore(tmp_path / "state.db")
    path = None
    if limits is not None:
        path = tmp_path / "limits.yaml"
        path.write_text(yaml.safe_dump(limits))
    controls.accept_limits(st, path, "t", "test")
    registry.promote(st, strategy, "PAPER", "t", "test")
    return st, path


@pytest.mark.parametrize("strategy", ["momentum", "mean_reversion"])
def test_paper_trading_reproduces_backtest_exactly(synth, tmp_path, strategy):
    _, _, panel = synth
    st, lim = setup_state(tmp_path, strategy, PERMISSIVE)
    cfg = DailyConfig(strategy=strategy, min_median_turnover=5e7, limits_path=lim)
    days = panel.dates[-100:]
    for d in days:
        run_daily(st, panel, cfg, tmp_path / "rep", as_of=d)
    mask = build_universe(panel, cfg)
    bt = run_backtest(panel, make_strategy(strategy), mask, benchmark_series(panel, "NIFTYBEES", mask), start=days[0])
    key = ["date", "security_id", "side", "qty"]
    a = st.fills("PAPER").assign(date=lambda x: pd.to_datetime(x.date))[key + ["price"]]
    b = bt.fills[key + ["price"]]
    m = a.merge(b, on=key, how="outer", indicator=True, suffixes=("_p", "_b"))
    assert len(a) > 5 and (m["_merge"] == "both").all()
    assert (m.price_p - m.price_b).abs().max() < 1e-9
    assert st.equity_curve("PAPER").equity.iloc[-1] == pytest.approx(bt.equity.iloc[-1], rel=1e-12)


def test_rerun_same_day_is_idempotent(synth, tmp_path):
    _, _, panel = synth
    st, _ = setup_state(tmp_path)
    cfg = DailyConfig(min_median_turnover=5e7)
    for d in panel.dates[-25:]:
        r1 = run_daily(st, panel, cfg, tmp_path / "rep", as_of=d)
    n_orders, eq = len(st.orders("PAPER")), st.equity_curve("PAPER")
    r2 = run_daily(st, panel, cfg, tmp_path / "rep", as_of=panel.dates[-1])
    assert r1.new_session and not r2.new_session
    assert len(st.orders("PAPER")) == n_orders
    pd.testing.assert_frame_equal(st.equity_curve("PAPER"), eq)
    assert r2.report_path.exists() and json.loads(r2.json_path.read_text())["date"] == str(panel.dates[-1].date())
    assert st.audit_log().event.str.contains("order_duplicate_skipped").any() or len(r2.orders) == 0


def test_daily_refuses_without_accepted_limits(synth, tmp_path):
    _, _, panel = synth
    st = StateStore(tmp_path / "s.db")
    with pytest.raises(LimitsNotAccepted):
        run_daily(st, panel, DailyConfig(), tmp_path)


def test_unregistered_strategy_gets_analysis_but_no_orders(synth, tmp_path):
    _, _, panel = synth
    st = StateStore(tmp_path / "s.db")
    controls.accept_limits(st, None, "t", "x")
    r = run_daily(st, panel, DailyConfig(min_median_turnover=5e7), tmp_path, as_of=panel.dates[-1])
    assert r.orders.empty and any("not registered" in n for n in r.analysis.notes)
    assert "Daily market analysis" in r.report_path.read_text()


def test_kill_switch_stops_everything(synth, tmp_path):
    _, _, panel = synth
    st, _ = setup_state(tmp_path)
    controls.set_kill(st, True, "t", "test")
    cfg = DailyConfig(min_median_turnover=5e7)
    for d in panel.dates[-25:]:
        run_daily(st, panel, cfg, tmp_path, as_of=d)
    o = st.orders("PAPER")
    assert (o.status == "REJECTED").all() and st.fills("PAPER").empty


def test_corporate_action_on_held_position(synth, tmp_path, monkeypatch):
    prices, factors, panel = synth
    sid, ex = factors.security_id.iloc[0], pd.Timestamp(factors.ex_date.iloc[0])
    k = panel.dates.get_loc(ex)
    buy_day = panel.dates[k - 3]
    monkeypatch.setitem(library.STRATEGIES, "scripted", Scripted)
    st, lim = setup_state(tmp_path, "scripted", PERMISSIVE)
    cfg = DailyConfig(strategy="scripted", strategy_params={"plan": {str(buy_day.date()): {sid: (0.3, 0.5)}}},
                      scan_strategies=("momentum",), min_median_turnover=5e7, limits_path=lim)
    for d in panel.dates[k - 4: k + 2]:
        run_daily(st, panel, cfg, tmp_path, as_of=d)
    pos = st.positions("PAPER")[sid]
    filled = st.fills("PAPER").qty.iloc[0]
    assert pos.qty == round(filled / factors.factor.iloc[0])            # 1 -> 5 shares per share
    eq = st.equity_curve("PAPER").set_index("date").equity
    assert abs(eq[str(ex.date())] / eq[str(panel.dates[k - 1].date())] - 1) < 0.15   # no fake 80% loss


def test_risk_limits_block_entries_after_loss(synth, tmp_path):
    _, _, panel = synth
    st, _ = setup_state(tmp_path)
    st.save_account("PAPER", initial=100_000.0, cash=80_000.0, peak_equity=100_000.0, sod_equity=100_000.0,
                    sow_equity=100_000.0, last_date=str(panel.dates[-2].date()), last_equity=80_000.0)
    r = run_daily(st, panel, DailyConfig(min_median_turnover=5e7), tmp_path, as_of=panel.dates[-1])
    assert controls.halted(st)                                          # 20% drawdown > 15% halt
    assert r.portfolio["blocks"] and not (r.orders.side == "BUY").any() or \
        (r.orders[r.orders.side == "BUY"].status == "REJECTED").all()


# ------------------------------------------------------------------------------- CLI + dashboard
def test_cli_demo_backtest_validate_and_controls(tmp_path):
    root = str(tmp_path / "demo")
    run = CliRunner().invoke
    r = run(app, ["demo", "--data-root", root, "--sessions", "15", "--stocks", "16"])
    assert r.exit_code == 0, r.output
    assert "SYNTHETIC" in r.output and "Opportunity candidates" in r.output
    r = run(app, ["backtest", "--strategy", "trend", "--min-turnover", "5e7", "--data-root", root])
    assert r.exit_code == 0, r.output
    assert "net_return" in r.output and "synthetic data" in r.output
    r = run(app, ["validate", "--strategy", "trend", "--grid", '{"entry_n":[40,55]}', "--train", "200",
                  "--test", "150", "--min-turnover", "5e7", "--data-root", root])
    assert r.exit_code == 0, r.output
    assert "P(month >= 20%)" in r.output and (tmp_path / "demo" / "research_notebook.md").exists()
    for cmd in (["strategy", "list"], ["orders", "list"], ["risk", "status"], ["agents", "messages"], ["dashboard"]):
        r = run(app, cmd + ["--data-root", root])
        assert r.exit_code == 0, (cmd, r.output)
    r = run(app, ["risk", "kill", "--reason", "drill", "--data-root", root])
    assert r.exit_code == 0 and "KILL SWITCH ON" in r.output
    st = StateStore(tmp_path / "demo" / "state" / "quantsys.db")
    assert controls.kill_active(st) and st.orders("PAPER", "QUEUED").empty
    r = run(app, ["risk", "unkill", "--reason", "drill over", "--data-root", root])
    assert r.exit_code == 0 and not controls.kill_active(st)
    r = run(app, ["strategy", "promote", "trend", "--to", "VALIDATED", "--reason", "x", "--data-root", root])
    assert r.exit_code != 0                                             # no passing verdict
    r = run(app, ["backtest", "--params", "not json", "--data-root", root])
    assert r.exit_code != 0


def test_dashboard_data_functions(tmp_path):
    root = tmp_path / "demo"
    assert CliRunner().invoke(app, ["demo", "--data-root", str(root), "--sessions", "12", "--stocks", "16"]).exit_code == 0
    st = StateStore(root / "state" / "quantsys.db")
    ov = D.overview(st, "PAPER")
    assert ov["starting_capital"] == 100_000 and ov["as_of"] and D.overview(st, "LIVE") is None
    ru = D.risk_utilisation(st, "PAPER", RiskLimits())
    assert set(ru["limit"]) >= {"open positions", "gross exposure", "drawdown vs halt"}
    assert (ru.utilisation >= 0).all()
    eqc = D.equity_comparison(st, root / "reports")
    assert "PAPER" in set(eqc.series)
    md, js = D.latest_daily_report(root / "reports")
    assert md and js["synthetic"] is True
    assert D.mode_label("PAPER", True) == "PAPER - SYNTHETIC DATA"
    assert {"last_reconcile", "kill", "halted"} <= set(D.broker_status(st))
    assert list(D.ai_usage_summary(st).columns)[:2] == ["adapter", "task"]
    assert len(D.agent_activity(st)) > 0


def test_dashboard_page_renders(tmp_path):
    pytest.importorskip("streamlit")
    import sys

    from streamlit.testing.v1 import AppTest

    root = tmp_path / "demo"
    assert CliRunner().invoke(app, ["demo", "--data-root", str(root), "--sessions", "12", "--stocks", "16"]).exit_code == 0
    app_file = str(__import__("quantsys.dashboard.app", fromlist=["x"]).__file__) if False else \
        str((__import__("pathlib").Path(D.__file__).parent / "app.py"))
    old = sys.argv
    sys.argv = ["app.py", "--data-root", str(root)]
    try:
        at = AppTest.from_file(app_file, default_timeout=60).run()
    finally:
        sys.argv = old
    assert not at.exception
    labels = [m.label for m in at.metric]
    assert "Equity" in labels and "Drawdown" in labels
    assert any("SYNTHETIC" in e.value for e in at.error)
