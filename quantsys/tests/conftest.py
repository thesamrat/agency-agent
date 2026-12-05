"""Synthetic NSE-style market used by the tests.

Session dates straddle the legacy -> UDiFF format cutover (2024-07-08).

Securities:
* AAA  INE000A01011 -> INE000A01029 after a 10->2 face-value split on SPLIT_DATE (factor 0.2)
* BBB  INE000B01011, 1:1 bonus on BONUS_DATE (factor 0.5), renamed to BBX on RENAME_DATE
* CCC  INE000C01011, delisted: last session is DELIST_LAST
* DDD  INE000D01011, one row with low > high on BAD_DATE, one duplicated row on DUP_DATE
* EEE  INE000E01011, BE series, illiquid, flat with zero volume for 6 sessions
"""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import numpy as np
import pandas as pd
import pytest

from quantsys.config import DataSettings

START = dt.date(2024, 6, 24)
END = dt.date(2024, 7, 26)
DECLARED_HOLIDAY = dt.date(2024, 7, 17)
UNDECLARED_MISSING = dt.date(2024, 7, 3)
SPLIT_DATE = dt.date(2024, 7, 10)
BONUS_DATE = dt.date(2024, 7, 1)
RENAME_DATE = dt.date(2024, 7, 15)
DELIST_LAST = dt.date(2024, 7, 5)
BAD_DATE = dt.date(2024, 7, 2)
DUP_DATE = dt.date(2024, 7, 11)
CUTOVER = dt.date(2024, 7, 8)


def sessions() -> list[dt.date]:
    out, d = [], START
    while d <= END:
        if d.weekday() < 5 and d not in (DECLARED_HOLIDAY, UNDECLARED_MISSING):
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def _rows() -> list[dict]:
    rng = np.random.default_rng(7)
    rows: list[dict] = []
    specs = {
        "AAA": dict(isin="INE000A01011", start=1000.0, vol=200_000),
        "BBB": dict(isin="INE000B01011", start=400.0, vol=300_000),
        "CCC": dict(isin="INE000C01011", start=150.0, vol=500_000),
        "DDD": dict(isin="INE000D01011", start=250.0, vol=400_000),
        "EEE": dict(isin="INE000E01011", start=40.0, vol=1_000),
    }
    for sym, sp in specs.items():
        close = sp["start"]
        isin, symbol, series = sp["isin"], sym, "EQ"
        if sym == "EEE":
            series = "BE"
        for i, d in enumerate(sessions()):
            if sym == "CCC" and d > DELIST_LAST:
                break
            factor = 1.0
            if sym == "AAA" and d == SPLIT_DATE:
                factor, isin = 0.2, "INE000A01029"
            if sym == "BBB" and d == BONUS_DATE:
                factor = 0.5
            if sym == "BBB" and d >= RENAME_DATE:
                symbol = "BBX"
            prev = close * factor
            stale = sym == "EEE" and 10 <= i < 16
            r = 0.0 if stale else float(rng.normal(0.0005, 0.015))
            close = round(prev * (1 + r), 2)
            o = round(prev * (1 + float(rng.normal(0, 0.004))), 2) if not stale else close
            h = round(max(o, close) * (1 + abs(float(rng.normal(0, 0.005)))), 2) if not stale else close
            low = round(min(o, close) * (1 - abs(float(rng.normal(0, 0.005)))), 2) if not stale else close
            vol = 0 if stale else int(sp["vol"] * (1 + abs(float(rng.normal(0, 0.3)))))
            row = dict(date=d, symbol=symbol, series=series, isin=isin, open=o, high=h, low=low,
                       close=close, last=close, prev_close=round(prev, 2), volume=vol,
                       turnover=round(vol * close, 2), trades=0 if stale else max(1, vol // 100))
            if sym == "DDD" and d == BAD_DATE:
                row["low"], row["high"] = row["high"] + 5, row["low"]
            rows.append(row)
            if sym == "DDD" and d == DUP_DATE:
                rows.append(dict(row))
        # keep exact rounded close as the next day's base
    return rows


@pytest.fixture(scope="session")
def market_rows() -> list[dict]:
    return _rows()


def to_legacy_csv(rows: list[dict]) -> bytes:
    cols = ["SYMBOL", "SERIES", "OPEN", "HIGH", "LOW", "CLOSE", "LAST", "PREVCLOSE", "TOTTRDQTY",
            "TOTTRDVAL", "TIMESTAMP", "TOTALTRADES", "ISIN"]
    lines = [",".join(cols) + ","]
    for r in rows:
        lines.append(",".join(str(x) for x in [
            r["symbol"], r["series"], r["open"], r["high"], r["low"], r["close"], r["last"],
            r["prev_close"], r["volume"], r["turnover"], r["date"].strftime("%d-%b-%Y").upper(),
            r["trades"], r["isin"]]) + ",")
    return ("\n".join(lines) + "\n").encode()


def to_udiff_csv(rows: list[dict]) -> bytes:
    cols = ["TradDt", "BizDt", "Sgmt", "Src", "FinInstrmTp", "FinInstrmId", "ISIN", "TckrSymb", "SctySrs",
            "XpryDt", "FininstrmActlXpryDt", "StrkPric", "OptnTp", "FinInstrmNm", "OpnPric", "HghPric",
            "LwPric", "ClsPric", "LastPric", "PrvsClsgPric", "UndrlygPric", "SttlmPric", "OpnIntrst",
            "ChngInOpnIntrst", "TtlTradgVol", "TtlTrfVal", "TtlNbOfTxsExctd", "SsnId", "NewBrdLotQty",
            "Rmks", "Rsvd1", "Rsvd2", "Rsvd3", "Rsvd4"]
    lines = [",".join(cols)]
    for i, r in enumerate(rows):
        ds = r["date"].isoformat()
        vals = [ds, ds, "CM", "NSE", "STK", str(1000 + i), r["isin"], r["symbol"], r["series"], "", "", "",
                "", f"{r['symbol']} LTD", r["open"], r["high"], r["low"], r["close"], r["last"],
                r["prev_close"], "", "", "", "", r["volume"], r["turnover"], r["trades"], "F1", "1",
                "", "", "", "", ""]
        lines.append(",".join(str(v) for v in vals))
    return ("\n".join(lines) + "\n").encode()


def zipped(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)), data)
    return buf.getvalue()


def bhav_bytes_for(date: dt.date, rows: list[dict]) -> bytes:
    day = [r for r in rows if r["date"] == date]
    if date >= CUTOVER:
        return zipped(f"BhavCopy_NSE_CM_0_0_0_{date:%Y%m%d}_F_0000.csv", to_udiff_csv(day))
    return zipped(f"cm{date:%d%b%Y}bhav.csv".upper(), to_legacy_csv(day))


@pytest.fixture()
def settings(tmp_path) -> DataSettings:
    return DataSettings(data_root=tmp_path / "data", request_delay_s=0.0)


@pytest.fixture()
def populated(settings, market_rows) -> DataSettings:
    """Raw cache filled with every synthetic session."""
    from quantsys.data.sources.nse_bhavcopy import raw_path

    for d in sessions():
        p = raw_path(d, settings)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(bhav_bytes_for(d, market_rows))
    return settings


@pytest.fixture()
def holidays_file(tmp_path):
    p = tmp_path / "holidays.csv"
    p.write_text(f"date,description\n{DECLARED_HOLIDAY.isoformat()},Synthetic holiday\n")
    return p


@pytest.fixture()
def prices_df(market_rows) -> pd.DataFrame:
    from quantsys.data.schema import conform

    return conform(pd.DataFrame(market_rows))


# ---------------------------------------------------------------------------------------------
# Fixtures for Phases C-H
# ---------------------------------------------------------------------------------------------
from quantsys.strategies.base import Strategy, Target, empty_scan  # noqa: E402


@pytest.fixture(scope="session")
def synth():
    """(prices_adjusted, factors, panel) for a small synthetic market."""
    from quantsys.research.panel import Panel
    from quantsys.synthetic import synthetic_adjusted

    prices, factors = synthetic_adjusted(n_stocks=24, sessions=700, seed=5)
    return prices, factors, Panel.from_long(prices, factors)


class Scripted(Strategy):
    """Test strategy: ``plan`` maps date strings to target dicts {sid: (weight, stop_pct)}."""

    name = "scripted"

    @classmethod
    def default_params(cls):
        return dict(plan=None)

    @property
    def warmup(self):
        return 0

    def _prepare(self):
        pass

    def targets(self, date, holdings):
        plan = self.params["plan"] or {}
        key = str(pd.Timestamp(date).date())
        if key not in plan:
            return None
        return {sid: Target(w, s, "scripted") for sid, (w, s) in plan[key].items()}

    def scan(self, date):
        return empty_scan()


def tiny_long(spec: dict[str, list[tuple]], start="2024-01-01", factors: dict | None = None) -> pd.DataFrame:
    """spec: sid -> list of (open, close) per session (None = not traded). Volume 1e6."""
    dates = pd.bdate_range(start, periods=len(next(iter(spec.values()))))
    rows = []
    for sid, bars in spec.items():
        adj = 1.0
        for d, bar in zip(dates, bars):
            if bar is None:
                continue
            o, c = bar
            rows.append(dict(date=d, security_id=sid, symbol=sid, series="EQ", isin=sid, open=o, high=max(o, c),
                             low=min(o, c), close=c, last=c, prev_close=c, volume=1_000_000, turnover=1e6 * c,
                             trades=100, adj_factor=1.0, adj_open=o, adj_high=max(o, c), adj_low=min(o, c),
                             adj_close=c, adj_volume=1e6, ret=0.0))
    return pd.DataFrame(rows)


@pytest.fixture()
def scripted_cls():
    return Scripted
