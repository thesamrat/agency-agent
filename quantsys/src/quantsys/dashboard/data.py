"""Data access for the dashboard (pure functions, unit-tested; the Streamlit page is a thin view).

Every figure carries its source mode: BACKTEST, PAPER or LIVE (and SYNTHETIC when the data
root holds synthetic data). Modes are never mixed in one number.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from quantsys.agents.bus import MessageBus
from quantsys.execution.store import StateStore
from quantsys.risk.engine import RiskLimits


def mode_label(mode: str, synthetic: bool) -> str:
    return f"{mode} - SYNTHETIC DATA" if synthetic else mode


def overview(state: StateStore, mode: str) -> dict | None:
    acct = state.account(mode)
    if acct is None:
        return None
    eq = state.equity_curve(mode)
    s = eq.set_index(pd.to_datetime(eq["date"]))["equity"] if not eq.empty else pd.Series(dtype=float)
    month_start = s[s.index < s.index[-1].replace(day=1)] if len(s) else s
    base_month = month_start.iloc[-1] if len(month_start) else float(acct["initial"])
    trades = state.trades(mode)
    wins, losses = trades[trades.pnl > 0], trades[trades.pnl <= 0]
    equity = float(acct["last_equity"])
    return dict(
        mode=mode, as_of=acct["last_date"], starting_capital=float(acct["initial"]), equity=equity,
        cash=float(acct["cash"]), invested=equity - float(acct["cash"]),
        total_return=equity / float(acct["initial"]) - 1,
        day_pnl=equity - float(acct["sod_equity"]), month_pnl=equity - float(base_month),
        drawdown=equity / float(acct["peak_equity"]) - 1 if acct["peak_equity"] else 0.0,
        open_positions=len(state.positions(mode)), closed_trades=int(len(trades)),
        win_rate=float(len(wins) / len(trades)) if len(trades) else None,
        profit_factor=float(wins.pnl.sum() / -losses.pnl.sum()) if len(losses) and losses.pnl.sum() < 0 else None,
    )


def risk_utilisation(state: StateStore, mode: str, limits: RiskLimits) -> pd.DataFrame:
    acct = state.account(mode)
    pos = state.positions_frame(mode)
    if acct is None:
        return pd.DataFrame(columns=["limit", "current", "limit_value", "utilisation"])
    eq = float(acct["last_equity"])
    peak = float(acct["peak_equity"]) or eq
    day = eq / float(acct["sod_equity"]) - 1 if acct["sod_equity"] else 0.0
    week = eq / float(acct["sow_equity"]) - 1 if acct["sow_equity"] else 0.0
    gross = (eq - float(acct["cash"])) / eq if eq else 0.0
    largest = 0.0
    if not pos.empty and eq:
        last_px = pos.set_index("security_id")
        largest = float((last_px["qty"] * last_px["high_close"]).max() / eq)   # conservative (high close)
    rows = [("open positions", len(pos), limits.max_open_positions),
            ("gross exposure", gross, limits.max_gross_exposure_pct),
            ("largest position (at high close)", largest, limits.max_position_pct),
            ("daily loss", max(-day, 0.0), limits.max_daily_loss_pct),
            ("weekly loss", max(-week, 0.0), limits.max_weekly_loss_pct),
            ("drawdown vs halt", max(1 - eq / peak, 0.0), limits.drawdown_halt_pct)]
    df = pd.DataFrame(rows, columns=["limit", "current", "limit_value"])
    df["utilisation"] = df["current"] / df["limit_value"]
    return df


def equity_comparison(state: StateStore, reports_dir: Path) -> pd.DataFrame:
    """Paper, live and latest-backtest equity, each rebased to 1 at its own start, in long format."""
    frames = []
    for mode in ("PAPER", "LIVE"):
        e = state.equity_curve(mode)
        if not e.empty:
            frames.append(pd.DataFrame({"date": pd.to_datetime(e["date"]), "value": e["equity"] / e["equity"].iloc[0],
                                        "series": mode}))
    bt = sorted(Path(reports_dir).glob("backtests/*/equity.csv"))
    if bt:
        b = pd.read_csv(bt[-1], parse_dates=[0], index_col=0)
        frames.append(pd.DataFrame({"date": b.index, "value": b["equity"] / b["equity"].iloc[0],
                                    "series": f"BACKTEST ({bt[-1].parent.name})"}))
        if "benchmark" in b and b["benchmark"].notna().any():
            bb = b["benchmark"].dropna()
            frames.append(pd.DataFrame({"date": bb.index, "value": bb / bb.iloc[0], "series": "BENCHMARK"}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "value", "series"])


def execution_issues(state: StateStore, mode: str) -> pd.DataFrame:
    o = state.orders(mode, ("REJECTED", "SEND_FAILED", "EXPIRED", "CANCELLED"))
    return o[["signal_date", "symbol", "side", "qty", "kind", "status", "risk_notes"]] if not o.empty else o


def broker_status(state: StateStore) -> dict:
    log = state.audit_log(500)
    rec = log[log.event == "reconcile"]
    last = json.loads(rec.payload.iloc[0]) if not rec.empty else None
    return dict(last_reconcile=rec.ts.iloc[0] if not rec.empty else None,
                mismatches=(last or {}).get("mismatches"),
                live_armed_for=state.get_flag("live_armed"), halted=state.get_flag("halted") == "1",
                kill=state.get_flag("kill") == "1")


def ai_usage_summary(state: StateStore) -> pd.DataFrame:
    u = state.ai_usage()
    if u.empty:
        return pd.DataFrame(columns=["adapter", "task", "calls", "ok", "tokens_in", "tokens_out", "cost_inr"])
    return (u.groupby(["adapter", "task"]).agg(calls=("id", "size"), ok=("ok", "sum"), tokens_in=("tokens_in", "sum"),
                                               tokens_out=("tokens_out", "sum"), cost_inr=("cost_inr", "sum"))
            .reset_index())


def agent_activity(state: StateStore, limit: int = 50) -> pd.DataFrame:
    return MessageBus(state).messages(limit=limit)


def latest_daily_report(reports_dir: Path) -> tuple[str | None, dict | None]:
    mds = sorted((Path(reports_dir) / "daily").glob("*.md"))
    if not mds:
        return None, None
    js = mds[-1].with_suffix(".json")
    return mds[-1].read_text(), json.loads(js.read_text()) if js.exists() else None
