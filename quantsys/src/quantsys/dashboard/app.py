"""Read-only Streamlit dashboard.

    streamlit run src/quantsys/dashboard/app.py -- --data-root ./data

It reads the state database and reports; the only control it offers is the kill switch,
which needs a typed reason (everything else is done deliberately from the CLI).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

from quantsys.dashboard import data as D
from quantsys.execution.store import StateStore
from quantsys.risk import controls
from quantsys.risk.engine import RiskLimits


def _args():
    p = argparse.ArgumentParser()
    p.add_argument("--data-root", default="data")
    return p.parse_args(sys.argv[1:])


root = Path(_args().data_root)
synthetic = (root / "SYNTHETIC").exists()
state = StateStore(root / "state" / "quantsys.db")
reports = root / "reports"

st.set_page_config(page_title="quantsys", layout="wide")
st.title("quantsys - Indian equities")
if synthetic:
    st.error("SYNTHETIC DATA: every number on this page is a pipeline demonstration, not evidence of performance.")

mode = st.sidebar.radio("Mode", ["PAPER", "LIVE"])
st.sidebar.caption(f"data root: {root}")
bs = D.broker_status(state)
st.sidebar.write({"kill switch": bs["kill"], "halted": bs["halted"], "live armed for": bs["live_armed_for"],
                  "last reconcile": bs["last_reconcile"]})
with st.sidebar.expander("Emergency kill switch"):
    reason = st.text_input("Reason (required)")
    if st.button("ACTIVATE KILL SWITCH", type="primary", disabled=not reason.strip()):
        controls.set_kill(state, True, "dashboard", reason)
        st.warning("Kill switch ON. Clear it from the CLI: quantsys risk unkill --reason ...")

tab_over, tab_market, tab_pos, tab_exec, tab_agents = st.tabs(
    ["Overview", "Daily market analysis", "Positions & orders", "Execution & risk", "Agents & AI"])

with tab_over:
    ov = D.overview(state, mode)
    st.subheader(D.mode_label(mode, synthetic))
    if ov is None:
        st.info(f"No {mode} account yet. Run `quantsys daily --mode {mode}`.")
    else:
        c = st.columns(6)
        c[0].metric("Starting capital", f"Rs {ov['starting_capital']:,.0f}")
        c[1].metric("Equity", f"Rs {ov['equity']:,.0f}", f"{ov['total_return']:+.2%}")
        c[2].metric("Cash available", f"Rs {ov['cash']:,.0f}")
        c[3].metric("Day P&L", f"Rs {ov['day_pnl']:+,.0f}")
        c[4].metric("Month P&L", f"Rs {ov['month_pnl']:+,.0f}")
        c[5].metric("Drawdown", f"{ov['drawdown']:.2%}")
        c = st.columns(4)
        c[0].metric("Open positions", ov["open_positions"])
        c[1].metric("Closed trades", ov["closed_trades"])
        c[2].metric("Win rate", "-" if ov["win_rate"] is None else f"{ov['win_rate']:.0%}")
        c[3].metric("Profit factor", "-" if ov["profit_factor"] is None else f"{ov['profit_factor']:.2f}")
    eqc = D.equity_comparison(state, reports)
    if not eqc.empty:
        st.subheader("Backtest vs paper vs live (each rebased to 1.0 at its own start)")
        st.line_chart(eqc.pivot_table(index="date", columns="series", values="value"))
    strategies = state.strategies()
    if not strategies.empty:
        st.subheader("Strategies")
        st.dataframe(strategies[["name", "state", "params", "approved_by", "reason", "updated_ts"]], hide_index=True)

with tab_market:
    md, js = D.latest_daily_report(reports)
    if md is None:
        st.info("No daily report yet.")
    else:
        st.markdown(md)

with tab_pos:
    st.subheader(f"Open positions ({D.mode_label(mode, synthetic)})")
    st.dataframe(state.positions_frame(mode), hide_index=True)
    st.subheader("Orders")
    st.dataframe(state.orders(mode), hide_index=True)
    st.subheader("Closed trades")
    st.dataframe(state.trades(mode), hide_index=True)

with tab_exec:
    try:
        limits, _ = RiskLimits.load()
        st.subheader("Risk utilisation")
        ru = D.risk_utilisation(state, mode, limits)
        st.dataframe(ru.style.format({"current": "{:.3f}", "limit_value": "{:.3f}", "utilisation": "{:.0%}"}),
                     hide_index=True)
    except Exception as e:  # dashboard must never crash on a bad limits file
        st.error(f"cannot read risk limits: {e}")
    st.subheader("Execution errors and rejections")
    st.dataframe(D.execution_issues(state, mode), hide_index=True)
    st.subheader("Fills")
    st.dataframe(state.fills(mode), hide_index=True)
    st.subheader("Audit log (latest)")
    st.dataframe(state.audit_log(100), hide_index=True)

with tab_agents:
    st.subheader("AI model usage and cost")
    st.dataframe(D.ai_usage_summary(state), hide_index=True)
    st.subheader("Agent activity")
    st.dataframe(D.agent_activity(state), hide_index=True)
