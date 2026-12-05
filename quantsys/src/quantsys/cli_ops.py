"""Operational CLI: backtest, validate, daily, orders, risk, live, strategy, agents, demo, dashboard."""

from __future__ import annotations

import datetime as dt
import getpass
import json
from pathlib import Path
from typing import Optional

import pandas as pd
import typer

from quantsys.config import DataSettings
from quantsys.data.store import DataStore
from quantsys.execution.store import StateStore
from quantsys.research.panel import Panel


class Workspace:
    """Paths and handles for one data root."""

    def __init__(self, data_root: Optional[Path] = None):
        self.settings = DataSettings(data_root=data_root) if data_root else DataSettings()
        self.root = self.settings.data_root
        self.data = DataStore(self.settings)
        self.reports = self.settings.reports_dir
        self._state: StateStore | None = None

    @property
    def state(self) -> StateStore:
        if self._state is None:
            self._state = StateStore(self.root / "state" / "quantsys.db")
        return self._state

    @property
    def synthetic(self) -> bool:
        return (self.root / "SYNTHETIC").exists()

    def panel(self) -> Panel:
        if not self.data.derived_path("prices_adjusted").exists():
            raise typer.BadParameter(f"no adjusted prices under {self.root}; run `quantsys data build` "
                                     "(or `quantsys demo` for synthetic data)")
        f = self.data.read_derived("ca_factors") if self.data.derived_path("ca_factors").exists() else None
        return Panel.from_long(self.data.read_derived("prices_adjusted"), f)

    def master(self) -> pd.DataFrame | None:
        p = self.data.derived_path("security_master")
        return pd.read_parquet(p) if p.exists() else None


def _actor() -> str:
    try:
        return f"human:{getpass.getuser()}"
    except Exception:
        return "human"


def _json_arg(s: Optional[str]) -> dict:
    if not s:
        return {}
    try:
        v = json.loads(s)
    except json.JSONDecodeError as e:
        raise typer.BadParameter(f"invalid JSON: {e}") from None
    if not isinstance(v, dict):
        raise typer.BadParameter("expected a JSON object")
    return v


DataRoot = typer.Option(None, "--data-root", help="Data directory (default ./data or QUANTSYS_DATA_ROOT)")


def _universe(ws: Workspace, panel: Panel, min_turnover: float, benchmark: Optional[str]):
    from quantsys.daily import DailyConfig, build_universe
    from quantsys.research.panel import benchmark_series

    cfg = DailyConfig(min_median_turnover=min_turnover, benchmark_symbol=benchmark)
    mask = build_universe(panel, cfg, ws.master())
    return mask, benchmark_series(panel, benchmark, mask)


def register(app: typer.Typer) -> None:
    # ------------------------------------------------------------------ backtest / validate
    @app.command()
    def backtest(strategy: str = typer.Option("momentum"), params: Optional[str] = typer.Option(None, help="JSON"),
                 start: Optional[str] = None, end: Optional[str] = None, capital: float = 100_000.0,
                 min_turnover: float = typer.Option(25e7, help="min 20d median turnover, INR"),
                 benchmark: Optional[str] = typer.Option("NIFTYBEES"), data_root: Optional[Path] = DataRoot) -> None:
        """Backtest one strategy with Indian costs; writes metrics, trades and equity curve."""
        from quantsys.backtest.engine import run_backtest
        from quantsys.backtest.metrics import compute_metrics
        from quantsys.strategies.library import make_strategy

        ws = Workspace(data_root)
        panel = ws.panel()
        mask, bench = _universe(ws, panel, min_turnover, benchmark)
        res = run_backtest(panel, make_strategy(strategy, **_json_arg(params)), mask, bench,
                           initial_capital=capital, start=pd.Timestamp(start) if start else None,
                           end=pd.Timestamp(end) if end else None)
        m = compute_metrics(res, bench)
        m["synthetic"] = ws.synthetic
        out = ws.reports / "backtests" / f"{strategy}-{dt.datetime.now():%Y%m%d-%H%M%S}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "metrics.json").write_text(json.dumps(m, indent=2, default=str))
        res.trades.to_csv(out / "trades.csv", index=False)
        pd.DataFrame({"equity": res.equity, "gross_equity": res.gross_equity,
                      "benchmark": bench.reindex(res.equity.index)}).to_csv(out / "equity.csv")
        keys = ("net_return", "gross_return", "cagr", "sharpe", "max_drawdown", "trades", "win_rate",
                "profit_factor", "total_costs", "bench_return", "months_ge_20pct", "months")
        typer.echo(json.dumps({k: m.get(k) for k in keys}, indent=2, default=str))
        if ws.synthetic:
            typer.echo("NOTE: synthetic data - says nothing about real performance")
        typer.echo(f"written: {out}")

    @app.command()
    def validate(strategy: str = typer.Option("momentum"),
                 grid: Optional[str] = typer.Option(None, help='JSON, e.g. {"top_n":[6,8,10]}'),
                 train: int = 756, test: int = 252, min_turnover: float = 25e7,
                 benchmark: Optional[str] = typer.Option("NIFTYBEES"), data_root: Optional[Path] = DataRoot) -> None:
        """Walk-forward validation + acceptance gates + Monte Carlo target feasibility."""
        from quantsys.agents.reviewers import ResearchNotebook
        from quantsys.strategies.library import STRATEGIES
        from quantsys.validation.gates import validate_strategy

        ws = Workspace(data_root)
        panel = ws.panel()
        mask, bench = _universe(ws, panel, min_turnover, benchmark)
        verdict, wf = validate_strategy(panel, mask, bench, strategy, _json_arg(grid), train=train, test=test,
                                        synthetic=ws.synthetic)
        out = ws.reports / "validation"
        out.mkdir(parents=True, exist_ok=True)
        stem = out / f"{strategy}-{dt.datetime.now():%Y%m%d-%H%M%S}"
        stem.with_suffix(".md").write_text(verdict.to_markdown())
        stem.with_suffix(".json").write_text(verdict.to_json())
        r = wf.oos_returns
        (out / f"{strategy}-expectation.json").write_text(json.dumps(
            {"mean_daily": float(r.mean()), "std_daily": float(r.std()), "verdict": str(stem.with_suffix(".json"))}))
        ResearchNotebook(ws.root / "research_notebook.md").record_verdict(verdict, STRATEGIES[strategy].evidence)
        typer.echo(verdict.to_markdown())
        typer.echo(f"written: {stem}.md / .json")

    # ------------------------------------------------------------------ daily cycle
    @app.command()
    def daily(mode: str = typer.Option("PAPER", help="PAPER or LIVE"), strategy: str = "momentum",
              params: Optional[str] = typer.Option(None, help="JSON strategy parameters"),
              as_of: Optional[str] = typer.Option(None, help="YYYY-MM-DD (default: latest session)"),
              capital: float = 100_000.0, min_turnover: float = 25e7,
              benchmark: Optional[str] = typer.Option("NIFTYBEES"),
              index: Optional[str] = typer.Option(None, help="point-in-time index filter, e.g. NIFTY200"),
              membership: Optional[Path] = typer.Option(None, help="index_membership.csv"),
              download: bool = typer.Option(False, help="fetch new bhavcopies and rebuild first"),
              holidays: Optional[Path] = None, llm: bool = typer.Option(False, help="add AI commentary if a model is available"),
              data_root: Optional[Path] = DataRoot) -> None:
        """Run the end-of-day cycle: fills, stops, regime, opportunity scan, orders, report."""
        from quantsys.daily import DailyConfig, run_daily
        from quantsys.data import pipeline

        ws = Workspace(data_root)
        if download:
            raws = sorted(ws.settings.raw_dir.glob("*/*.zip"))
            start = (dt.datetime.strptime(raws[-1].name[5:13], "%Y%m%d").date() + dt.timedelta(days=1)) if raws \
                else dt.date.today() - dt.timedelta(days=400)
            typer.echo(json.dumps(pipeline.download(ws.settings, start, dt.date.today())))
            pipeline.normalize_all(ws.settings)
            pipeline.build(ws.settings, holidays_file=holidays)
        broker = None
        if mode.upper() == "LIVE":
            from quantsys.execution.broker import OpenAlgoAdapter
            broker = OpenAlgoAdapter()
        cfg = DailyConfig(strategy=strategy, strategy_params=_json_arg(params), mode=mode.upper(),
                          initial_capital=capital, min_median_turnover=min_turnover, benchmark_symbol=benchmark,
                          index_name=index, membership_file=membership, use_llm=llm, synthetic=ws.synthetic)
        res = run_daily(ws.state, ws.panel(), cfg, ws.reports, as_of=as_of, broker=broker, master=ws.master())
        typer.echo(res.report_path.read_text())
        typer.echo(f"report: {res.report_path}")
        if mode.upper() == "LIVE" and not res.orders.empty:
            typer.echo(f"LIVE orders await approval: quantsys orders approve {mode.upper()}-{res.date}")

    # ------------------------------------------------------------------ orders
    orders_app = typer.Typer(no_args_is_help=True, help="Order queue")
    app.add_typer(orders_app, name="orders")

    @orders_app.command("list")
    def orders_list(mode: str = "PAPER", status: Optional[str] = None, data_root: Optional[Path] = DataRoot) -> None:
        df = Workspace(data_root).state.orders(mode.upper(), status)
        cols = ["batch_id", "symbol", "side", "qty", "limit_price", "stop_price", "kind", "status", "risk_notes"]
        typer.echo(df[cols].to_string(index=False) if not df.empty else "no orders")

    @orders_app.command("approve")
    def orders_approve(batch_id: str, data_root: Optional[Path] = DataRoot) -> None:
        """Approve a LIVE batch: re-checks risk with fresh prices, then sends to the broker."""
        from quantsys.costs import CostModel
        from quantsys.execution.broker import OpenAlgoAdapter
        from quantsys.execution.oms import OrderManager
        from quantsys.risk import controls
        from quantsys.risk.engine import AccountSnapshot, RiskEngine

        ws = Workspace(data_root)
        st = ws.state
        limits = controls.load_verified_limits(st)
        acct = st.account("LIVE")
        if acct is None:
            raise typer.BadParameter("no LIVE account state; run `quantsys daily --mode LIVE` first")
        pos = st.positions("LIVE")
        broker = OpenAlgoAdapter()
        values = {sid: (p.qty, p.qty * broker.ltp(st.positions_frame("LIVE").set_index("security_id").at[sid, "symbol"]))
                  for sid, p in pos.items()}
        eq = float(acct["cash"]) + sum(v for _, v in values.values())
        snap = AccountSnapshot(eq, float(acct["cash"]), float(acct["sod_equity"]), float(acct["sow_equity"]),
                               float(acct["peak_equity"]), values, halted=controls.halted(st),
                               killed=controls.kill_active(st, ws.root))
        oms = OrderManager(st, RiskEngine(limits), "LIVE", CostModel.load(), broker, _actor())
        for r in oms.approve(batch_id, snap, _actor()):
            typer.echo(json.dumps(r))

    # ------------------------------------------------------------------ risk controls
    risk_app = typer.Typer(no_args_is_help=True, help="Risk limits, halts and the kill switch")
    app.add_typer(risk_app, name="risk")

    @risk_app.command("accept-limits")
    def accept_limits(reason: str = typer.Option(..., help="why these limits"), path: Optional[Path] = None,
                      data_root: Optional[Path] = DataRoot) -> None:
        from quantsys.risk import controls
        from quantsys.risk.engine import RiskLimits

        limits, _ = RiskLimits.load(path)
        typer.echo(json.dumps(limits.model_dump(), indent=2))
        if not typer.confirm("Accept these limits for trading?"):
            raise typer.Abort()
        typer.echo(f"accepted hash {controls.accept_limits(Workspace(data_root).state, path, _actor(), reason)}")

    @risk_app.command("status")
    def risk_status(data_root: Optional[Path] = DataRoot) -> None:
        ws = Workspace(data_root)
        typer.echo(ws.state.flags().to_string(index=False))
        for mode in ("PAPER", "LIVE"):
            a = ws.state.account(mode)
            if a:
                typer.echo(f"{mode}: equity {a['last_equity']:,.0f} peak {a['peak_equity']:,.0f} "
                           f"drawdown {a['last_equity'] / a['peak_equity'] - 1:.2%} as of {a['last_date']}")

    @risk_app.command("kill")
    def kill(reason: str = typer.Option(...), data_root: Optional[Path] = DataRoot) -> None:
        """Emergency stop: blocks every new order (including exits) until `unkill`."""
        from quantsys.risk import controls

        ws = Workspace(data_root)
        controls.set_kill(ws.state, True, _actor(), reason)
        for mode in ("PAPER", "LIVE"):
            for o in ws.state.orders(mode, ("QUEUED", "PENDING_APPROVAL")).itertuples(index=False):
                ws.state.update_order(o.client_order_id, status="CANCELLED", risk_notes="kill switch")
        typer.echo("KILL SWITCH ON. Pending orders cancelled. Cancel any open broker orders in your broker app too.")

    @risk_app.command("unkill")
    def unkill(reason: str = typer.Option(...), data_root: Optional[Path] = DataRoot) -> None:
        from quantsys.risk import controls

        ws = Workspace(data_root)
        controls.set_kill(ws.state, False, _actor(), reason)
        kf = controls.kill_file(ws.root)
        if kf.exists():
            typer.echo(f"note: {kf} still exists and keeps the kill switch on; delete it deliberately")
        typer.echo("kill switch flag cleared")

    @risk_app.command("reset-halt")
    def reset_halt(reason: str = typer.Option(...), data_root: Optional[Path] = DataRoot) -> None:
        from quantsys.risk import controls

        controls.set_halt(Workspace(data_root).state, False, _actor(), reason)
        typer.echo("halt cleared (audit-logged)")

    # ------------------------------------------------------------------ live / strategy / agents
    live_app = typer.Typer(no_args_is_help=True, help="Live trading safeguards")
    app.add_typer(live_app, name="live")

    @live_app.command("arm")
    def arm(data_root: Optional[Path] = DataRoot) -> None:
        """Arm live order sending for today only (also needs QUANTSYS_LIVE_ENABLED=1)."""
        from quantsys.risk import controls

        phrase = typer.prompt(f'Type exactly: {controls.ARM_PHRASE}')
        controls.arm_live(Workspace(data_root).state, phrase, _actor())
        typer.echo("live trading armed for today")

    strat_app = typer.Typer(no_args_is_help=True, help="Strategy lifecycle registry")
    app.add_typer(strat_app, name="strategy")

    @strat_app.command("promote")
    def promote(name: str, to: str = typer.Option(..., help="PAPER|VALIDATED|LIVE_MANUAL|LIVE_AUTO|SUSPENDED|RETIRED"),
                reason: str = typer.Option(...), params: Optional[str] = None,
                verdict: Optional[str] = typer.Option(None, help="validation verdict JSON"),
                data_root: Optional[Path] = DataRoot) -> None:
        from quantsys.execution import registry

        registry.promote(Workspace(data_root).state, name, to.upper(), _actor(), reason,
                         _json_arg(params) if params else None, verdict)
        typer.echo(f"{name} -> {to.upper()}")

    @strat_app.command("list")
    def strategies(data_root: Optional[Path] = DataRoot) -> None:
        df = Workspace(data_root).state.strategies()
        typer.echo(df.to_string(index=False) if not df.empty else "no strategies registered")

    agents_app = typer.Typer(no_args_is_help=True, help="Agent messages")
    app.add_typer(agents_app, name="agents")

    @agents_app.command("messages")
    def messages(type: Optional[str] = None, limit: int = 20, data_root: Optional[Path] = DataRoot) -> None:
        from quantsys.agents.bus import MessageBus

        df = MessageBus(Workspace(data_root).state).messages(type, limit=limit)
        typer.echo(df[["ts", "type", "sender", "status", "payload"]].to_string(index=False, max_colwidth=90)
                   if not df.empty else "no messages")

    # ------------------------------------------------------------------ demo / dashboard
    @app.command()
    def demo(data_root: Path = typer.Option(Path("demo_data")), sessions: int = 60, stocks: int = 40,
             seed: int = 11) -> None:
        """Offline demo on SYNTHETIC data: build data and paper-trade the last N sessions day by day.
        Then try `quantsys backtest` / `quantsys validate` on the same --data-root. Results are
        meaningless as evidence of profitability."""
        from quantsys.daily import DailyConfig, run_daily
        from quantsys.execution import registry
        from quantsys.risk import controls
        from quantsys.synthetic import synthetic_adjusted

        ws = Workspace(data_root)
        ws.root.mkdir(parents=True, exist_ok=True)
        (ws.root / "SYNTHETIC").write_text("This data root holds synthetic data generated by `quantsys demo`.\n")
        prices, factors = synthetic_adjusted(stocks, 900, seed)
        ws.data.write_derived("prices_adjusted", prices)
        ws.data.write_derived("ca_factors", factors)
        st = ws.state
        if st.get_flag("risk_limits_hash") is None:
            controls.accept_limits(st, None, "demo", "synthetic demo with default limits")
        if st.strategy("momentum") is None:
            registry.promote(st, "momentum", "PAPER", "demo", "synthetic demo (unvalidated)")
        panel = ws.panel()
        cfg = DailyConfig(min_median_turnover=5e7, synthetic=True)
        res = None
        for d in panel.dates[-sessions:]:
            res = run_daily(st, panel, cfg, ws.reports, as_of=d)
        typer.echo(res.report_path.read_text())
        typer.echo(f"SYNTHETIC demo complete. Reports: {ws.reports / 'daily'}. Dashboard: "
                   f"quantsys dashboard --data-root {ws.root}")

    @app.command()
    def dashboard(data_root: Optional[Path] = DataRoot) -> None:
        """Print the command that starts the (read-only) Streamlit dashboard."""
        app_path = Path(__file__).parent / "dashboard" / "app.py"
        root = Workspace(data_root).root
        typer.echo(f"pip install streamlit  # once\nstreamlit run {app_path} -- --data-root {root}")
