"""Command-line interface: ``quantsys data|backtest|validate|daily|orders|risk|live|strategy|agents|demo``."""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Optional

import typer

from quantsys.config import DataSettings
from quantsys.data import pipeline
from quantsys.data.sources.nse_bhavcopy import import_local_file
from quantsys.data.store import DataStore

app = typer.Typer(no_args_is_help=True, help="quantsys: research-first trading system")
data_app = typer.Typer(no_args_is_help=True, help="Market data ingestion and validation")
app.add_typer(data_app, name="data")


def _settings(data_root: Optional[Path]) -> DataSettings:
    return DataSettings(data_root=data_root) if data_root else DataSettings()


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@data_app.command()
def download(start: str = typer.Option(..., help="YYYY-MM-DD"),
             end: str = typer.Option(..., help="YYYY-MM-DD"),
             data_root: Optional[Path] = typer.Option(None)) -> None:
    """Download NSE bhavcopies into the raw cache (skips files already cached)."""
    stats = pipeline.download(_settings(data_root), _date(start), _date(end))
    typer.echo(json.dumps(stats))


@data_app.command("import")
def import_files(paths: list[Path], data_root: Optional[Path] = typer.Option(None)) -> None:
    """Import manually downloaded bhavcopy files (CSV or ZIP) into the raw cache."""
    s = _settings(data_root)
    for p in paths:
        typer.echo(f"{p} -> {import_local_file(p, s)}")


@data_app.command()
def normalize(data_root: Optional[Path] = typer.Option(None)) -> None:
    """Rebuild normalised per-session files from the raw cache."""
    typer.echo(f"normalised {pipeline.normalize_all(_settings(data_root))} sessions")


@data_app.command()
def build(data_root: Optional[Path] = typer.Option(None),
          holidays: Optional[Path] = typer.Option(None, help="CSV: date,description"),
          corporate_actions: Optional[Path] = typer.Option(None, help="CSV: security_id,ex_date,kind,old,new"),
          identity_overrides: Optional[Path] = typer.Option(None, help="CSV: isin,security_id")) -> None:
    """Validate, build the security master and adjusted prices, write reports."""
    summary = pipeline.build(_settings(data_root), holidays, corporate_actions, identity_overrides)
    typer.echo(summary.to_json())


@data_app.command()
def snapshot(data_root: Optional[Path] = typer.Option(None)) -> None:
    """Hash all data files; prints the dataset hash recorded with research results."""
    m = DataStore(_settings(data_root)).snapshot()
    typer.echo(json.dumps({k: (v if k in ("dataset_hash", "created_utc") else
                               {"files": v["files"], "hash": v["hash"]}) for k, v in m.items()}, indent=2))


from quantsys.cli_ops import register as _register_ops  # noqa: E402

_register_ops(app)

if __name__ == "__main__":
    app()
