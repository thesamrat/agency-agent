import datetime as dt

import pandas as pd

from conftest import (
    BAD_DATE,
    BONUS_DATE,
    DECLARED_HOLIDAY,
    DUP_DATE,
    UNDECLARED_MISSING,
    sessions,
)
from quantsys.data.calendar import TradingCalendar
from quantsys.data.validate import drop_error_rows, validate_prices


def test_calendar_navigation_and_missing_sessions():
    cal = TradingCalendar(sessions(), holidays=[DECLARED_HOLIDAY])
    assert cal.missing_weekdays() == [UNDECLARED_MISSING]
    assert cal.previous_session(dt.date(2024, 7, 8)) == dt.date(2024, 7, 5)
    assert cal.next_session(dt.date(2024, 7, 16)) == dt.date(2024, 7, 18)  # skips holiday
    assert cal.previous_session(sessions()[0]) is None
    assert cal.next_session(sessions()[-1]) is None
    assert cal.is_session(dt.date(2024, 7, 8)) and not cal.is_session(DECLARED_HOLIDAY)


def test_calendar_from_holiday_file(holidays_file):
    cal = TradingCalendar.from_holiday_file(sessions(), holidays_file)
    assert DECLARED_HOLIDAY in cal.holidays


def test_validation_finds_every_planted_problem(prices_df, holidays_file):
    cal = TradingCalendar.from_holiday_file(prices_df["date"].dt.date.unique(), holidays_file)
    rep = validate_prices(prices_df, cal)
    df = rep.to_frame()

    bad = df[df.check == "ohlc_inconsistent"]
    assert list(zip(bad.symbol, bad.date)) == [("DDD", BAD_DATE)]

    dup = df[df.check == "duplicate_row"]
    assert set(dup.symbol) == {"DDD"} and set(dup.date) == {DUP_DATE} and len(dup) == 2

    missing = df[df.check == "missing_session"]
    assert list(missing.date) == [UNDECLARED_MISSING]

    resets = df[df.check == "prev_close_reset"]
    assert ("BBB", BONUS_DATE) in set(zip(resets.symbol, resets.date))

    assert set(df[df.check == "stale_price"].symbol) == {"EEE"}
    assert rep.has_errors


def test_clean_data_has_no_errors(prices_df):
    clean = prices_df[(prices_df.symbol != "DDD")]
    assert not validate_prices(clean).has_errors


def test_drop_error_rows_removes_bad_and_both_duplicates(prices_df):
    rep = validate_prices(prices_df)
    clean = drop_error_rows(prices_df, rep)
    ddd = clean[clean.symbol == "DDD"]
    assert pd.Timestamp(BAD_DATE) not in set(ddd.date)
    assert pd.Timestamp(DUP_DATE) not in set(ddd.date)
    assert len(prices_df) - len(clean) == 3


def test_large_move_and_nonpositive_price_detected(prices_df):
    df = prices_df.copy()
    i = df.index[(df.symbol == "CCC")][3]
    df.loc[i, ["close", "high", "last"]] = df.loc[i, "prev_close"] * 1.35
    j = df.index[(df.symbol == "AAA")][2]
    df.loc[j, "open"] = 0.0
    out = validate_prices(df).to_frame()
    assert "CCC" in set(out[out.check == "large_move"].symbol)
    assert "AAA" in set(out[out.check == "ohlc_nonpositive_or_missing"].symbol)


def test_weekend_session_is_info_not_error(prices_df):
    row = prices_df.iloc[[0]].copy()
    row["date"] = pd.Timestamp("2024-11-02")  # a Saturday (e.g. Muhurat-style special session)
    rep = validate_prices(pd.concat([prices_df, row], ignore_index=True))
    wk = rep.to_frame().query("check == 'weekend_session'")
    assert len(wk) == 1 and wk.severity.iloc[0] == "info"
