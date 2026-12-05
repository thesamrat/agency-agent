import numpy as np
import pandas as pd
import pytest

from conftest import BONUS_DATE, RENAME_DATE, SPLIT_DATE
from quantsys.data.adjust import adjust_prices, expected_factor, select_primary_series
from quantsys.data.securities import attach_security_id, build_security_master, events_frame
from quantsys.data.validate import drop_error_rows, validate_prices


@pytest.fixture()
def clean(prices_df):
    return drop_error_rows(prices_df, validate_prices(prices_df))


@pytest.fixture()
def master(prices_df):
    return build_security_master(prices_df)[0]


@pytest.fixture()
def with_id(clean, master):
    return attach_security_id(clean, master)


@pytest.fixture()
def unfiltered(prices_df, master):
    return attach_security_id(prices_df.drop_duplicates(["date", "isin", "series"]), master)


def test_split_isin_change_is_one_security(clean):
    master, events = build_security_master(clean)
    sid = dict(zip(master["isin"], master["security_id"]))
    assert sid["INE000A01011"] == sid["INE000A01029"] == "INE000A01011"
    ev = events_frame(events)
    ic = ev[ev.kind == "isin_change"]
    assert list(zip(ic.security_id, ic.date)) == [("INE000A01011", pd.Timestamp(SPLIT_DATE))]


def test_rename_recorded_and_id_stable(clean):
    master, events = build_security_master(clean)
    ev = events_frame(events)
    rn = ev[ev.kind == "rename"]
    assert list(zip(rn.old, rn.new, rn.date)) == [("BBB", "BBX", pd.Timestamp(RENAME_DATE))]
    assert master.loc[master["isin"] == "INE000B01011", "last_symbol"].item() == "BBX"


def test_symbol_reuse_after_long_gap_is_new_security():
    rows = []
    days = pd.bdate_range("2024-01-01", periods=40)
    for d in days[:5]:
        rows.append(dict(date=d, symbol="XYZ", isin="INE111X01011"))
    for d in days[30:]:
        rows.append(dict(date=d, symbol="XYZ", isin="INE999Y01011"))
    # Gaps are counted in market sessions, so the market must exist on the gap days.
    rows += [dict(date=d, symbol="FILL", isin="INE000F01011") for d in days]
    master, _ = build_security_master(pd.DataFrame(rows), max_gap_sessions=10)
    sid = dict(zip(master["isin"], master["security_id"]))
    assert sid["INE111X01011"] != sid["INE999Y01011"]


def test_isin_change_not_linked_while_old_isin_still_trades():
    days = pd.bdate_range("2024-01-01", periods=3)
    rows = [dict(date=d, symbol="XYZ", isin="INE111X01011") for d in days]
    rows.append(dict(date=days[2], symbol="XYZ", isin="INE222X01011"))
    master, _ = build_security_master(pd.DataFrame(rows))
    assert master.security_id.nunique() == 2


def test_manual_override_wins():
    days = pd.bdate_range("2024-01-01", periods=40)
    rows = [dict(date=d, symbol="OLD", isin="INE111X01011") for d in days[:5]]
    rows += [dict(date=d, symbol="NEW", isin="INE222X01011") for d in days[30:]]
    master, _ = build_security_master(pd.DataFrame(rows), overrides={"INE222X01011": "INE111X01011"})
    assert master.security_id.nunique() == 1


def test_attach_security_id_fails_on_unknown_isin(clean):
    master, _ = build_security_master(clean)
    bad = clean.iloc[[0]].assign(isin="INE_UNKNOWN")
    with pytest.raises(ValueError):
        attach_security_id(bad, master)


def test_expected_factor():
    assert expected_factor("split", 10, 2) == pytest.approx(0.2)
    assert expected_factor("bonus", 1, 1) == pytest.approx(0.5)
    assert expected_factor("bonus", 2, 1) == pytest.approx(2 / 3)
    with pytest.raises(ValueError):
        expected_factor("merger", 1, 1)


def test_excluded_rows_create_spurious_factors_without_factor_source(with_id):
    # Documents why the pipeline passes factor_source: gaps from excluded rows look like resets.
    assert len(adjust_prices(with_id).factors) > 2


def test_derived_factors_and_continuous_adjusted_series(with_id, unfiltered):
    res = adjust_prices(with_id, factor_source=unfiltered)
    f = res.factors.set_index("security_id")
    assert f.loc["INE000A01011", "factor"] == pytest.approx(0.2, rel=1e-3)
    assert f.loc["INE000A01011", "ex_date"] == pd.Timestamp(SPLIT_DATE)
    assert f.loc["INE000B01011", "factor"] == pytest.approx(0.5, rel=1e-3)
    assert f.loc["INE000B01011", "ex_date"] == pd.Timestamp(BONUS_DATE)
    assert len(res.factors) == 2

    p = res.prices
    adj_ret = p.groupby("security_id")["adj_close"].pct_change()
    assert adj_ret.abs().max() < 0.10  # no artificial split/bonus jumps remain
    raw_ret = p.groupby("security_id")["close"].pct_change()
    assert raw_ret.abs().max() > 0.40  # whereas raw prices do jump
    assert not [i for i in res.issues if i.check == "adjusted_return_mismatch"]

    aaa = p[p.security_id == "INE000A01011"]
    after = aaa[aaa.date >= pd.Timestamp(SPLIT_DATE)]
    assert np.allclose(after.adj_close, after.close)  # latest prices unadjusted
    before = aaa[aaa.date < pd.Timestamp(SPLIT_DATE)]
    assert np.allclose(before.adj_volume, before.volume / before.adj_factor)


def test_curated_actions_cross_check(with_id, unfiltered):
    curated = pd.DataFrame([
        dict(security_id="INE000A01011", ex_date=str(SPLIT_DATE), kind="split", old=10, new=2),     # matches
        dict(security_id="INE000B01011", ex_date=str(BONUS_DATE), kind="bonus", old=1, new=2),     # wrong ratio
        dict(security_id="INE000D01011", ex_date="2024-07-16", kind="bonus", old=1, new=1),       # not in data
    ])
    res = adjust_prices(with_id, curated, factor_source=unfiltered)
    checks = {i.check: i for i in res.issues}
    assert "ca_factor_mismatch" in checks and checks["ca_factor_mismatch"].isin == "INE000B01011"
    assert "ca_missing_in_prices" in checks
    src = {(r.security_id, pd.Timestamp(r.ex_date)): r.source for r in res.factors.itertuples()}
    assert src[("INE000A01011", pd.Timestamp(SPLIT_DATE))] == "derived+curated"
    assert src[("INE000D01011", pd.Timestamp("2024-07-16"))] == "curated"
    assert len(res.factors) == 3
    # Derived factor wins on mismatch.
    bbb = res.factors[res.factors.security_id == "INE000B01011"].factor.item()
    assert bbb == pytest.approx(0.5, rel=1e-3)


def test_select_primary_series_prefers_eq(with_id):
    row = with_id[with_id.symbol == "CCC"].iloc[[0]].assign(series="BE", close=1.0)
    out = select_primary_series(pd.concat([with_id, row], ignore_index=True))
    assert not out.duplicated(["security_id", "date"]).any()
    kept = out[(out.security_id == "INE000C01011") & (out.date == row.date.item())]
    assert kept.series.item() == "EQ"
