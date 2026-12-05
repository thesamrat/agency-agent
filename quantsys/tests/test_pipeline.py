import json
import shutil

import pandas as pd
from typer.testing import CliRunner

from conftest import DELIST_LAST, sessions
from quantsys.cli import app
from quantsys.config import DataSettings
from quantsys.data import pipeline
from quantsys.data.store import DataStore


def test_end_to_end_build(populated, holidays_file):
    assert pipeline.normalize_all(populated) == len(sessions())
    summary = pipeline.build(populated, holidays_file=holidays_file)
    assert summary.sessions == len(sessions())
    assert summary.rows_excluded == 3                    # bad OHLC row + both duplicate copies
    assert summary.securities == 5                       # AAA's two ISINs are one security
    assert summary.identity_events == {"new": 5, "isin_change": 1, "rename": 1}
    assert summary.ca_factors == 2
    assert summary.issue_counts["missing_session"] == {"warning": 1}

    store = DataStore(populated)
    prices = store.read_derived("prices_adjusted")
    ccc = prices[prices.symbol == "CCC"]
    assert ccc.date.max() == pd.Timestamp(DELIST_LAST)   # delisted stock retained (no survivorship bias)
    assert (populated.reports_dir / "validation_issues.csv").exists()
    q = store.query("SELECT count(DISTINCT security_id) AS n FROM prices")
    assert q.n.item() == 5


def test_rebuild_is_byte_reproducible(populated, tmp_path):
    pipeline.normalize_all(populated)
    pipeline.build(populated)
    first = DataStore(populated).snapshot(write=False)

    other = DataSettings(data_root=tmp_path / "copy")
    shutil.copytree(populated.raw_dir, other.raw_dir)
    pipeline.normalize_all(other)
    pipeline.build(other)
    second = DataStore(other).snapshot(write=False)

    for group in ("raw", "normalized", "derived"):
        assert first[group]["hash"] == second[group]["hash"], group
    assert first["dataset_hash"] == second["dataset_hash"]


def test_snapshot_changes_when_data_changes(populated):
    pipeline.normalize_all(populated)
    store = DataStore(populated)
    h1 = store.snapshot(write=False)["dataset_hash"]
    victim = store.normalized_files()[0]
    df = pd.read_parquet(victim)
    df.loc[0, "close"] += 1
    df.to_parquet(victim, index=False)
    assert store.snapshot(write=False)["dataset_hash"] != h1


def test_read_normalized_date_filter(populated):
    pipeline.normalize_all(populated)
    df = DataStore(populated).read_normalized(sessions()[2], sessions()[4])
    assert sorted(df.date.dt.date.unique()) == sessions()[2:5]


def test_cli_normalize_build_snapshot(populated):
    runner = CliRunner()
    root = str(populated.data_root)
    r = runner.invoke(app, ["data", "normalize", "--data-root", root])
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["data", "build", "--data-root", root])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["securities"] == 5
    r = runner.invoke(app, ["data", "snapshot", "--data-root", root])
    assert r.exit_code == 0, r.output
    assert len(json.loads(r.output)["dataset_hash"]) == 64


def test_download_range_counts_sessions_and_holidays(settings, market_rows):
    import datetime as dt

    from conftest import bhav_bytes_for
    from quantsys.data.sources.nse_bhavcopy import BhavcopyDownloader

    class Resp:
        def __init__(self, status, content=b""):
            self.status_code, self.content = status, content

    class Session:
        def get(self, url, timeout, headers):
            day = dt.datetime.strptime(url.rsplit("_0_0_0_", 1)[1][:8], "%Y%m%d").date()
            if day in set(sessions()):
                return Resp(200, bhav_bytes_for(day, market_rows))
            return Resp(404)

    dl = BhavcopyDownloader(settings, session=Session(), sleep=lambda s: None)
    stats = pipeline.download(settings, dt.date(2024, 7, 15), dt.date(2024, 7, 21), downloader=dl)
    # Mon-Fri = 5 weekdays, one declared holiday (17th) -> 4 sessions; 3 no-session days.
    assert stats == {"cached_or_downloaded": 4, "no_session": 3}


def test_cli_import(settings, market_rows, tmp_path):
    from conftest import to_udiff_csv

    d = sessions()[-1]
    src = tmp_path / "manual.csv"
    src.write_bytes(to_udiff_csv([r for r in market_rows if r["date"] == d]))
    r = CliRunner().invoke(app, ["data", "import", str(src), "--data-root", str(settings.data_root)])
    assert r.exit_code == 0, r.output
    assert f"bhav_{d:%Y%m%d}" in r.output
