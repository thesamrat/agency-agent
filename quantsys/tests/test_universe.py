import pandas as pd
import pytest

from conftest import DELIST_LAST, SPLIT_DATE
from quantsys.data.adjust import adjust_prices
from quantsys.data.securities import attach_security_id, build_security_master
from quantsys.data.universe import IndexMembership, MembershipError, liquid_universe
from quantsys.data.validate import drop_error_rows, validate_prices


@pytest.fixture()
def adjusted(prices_df):
    clean = drop_error_rows(prices_df, validate_prices(prices_df))
    master, _ = build_security_master(clean)
    return adjust_prices(attach_security_id(clean, master)).prices, master


def events(*rows):
    return pd.DataFrame(rows, columns=["date", "index", "isin", "action"])


def test_membership_point_in_time():
    m = IndexMembership(events(
        ("2024-01-01", "IDX", "A", "add"), ("2024-01-01", "IDX", "B", "add"),
        ("2024-03-01", "IDX", "B", "remove"), ("2024-03-01", "IDX", "C", "add"),
    ))
    assert m.members("IDX", "2024-02-29") == {"A", "B"}
    assert m.members("IDX", "2024-03-01") == {"A", "C"}
    with pytest.raises(MembershipError):
        m.members("IDX", "2023-12-31")


def test_same_day_remove_then_readd_is_ordered():
    m = IndexMembership(events(
        ("2024-01-01", "IDX", "A", "add"),
        ("2024-03-01", "IDX", "A", "add"), ("2024-03-01", "IDX", "A", "remove"),
    ))
    assert m.members("IDX", "2024-03-01") == {"A"}


@pytest.mark.parametrize("rows", [
    [("2024-01-01", "IDX", "A", "add"), ("2024-02-01", "IDX", "A", "add")],
    [("2024-01-01", "IDX", "A", "remove")],
    [("2024-01-01", "IDX", "A", "replace")],
])
def test_inconsistent_membership_rejected(rows):
    with pytest.raises(MembershipError):
        IndexMembership(events(*rows))


def test_membership_follows_isin_change_via_master(adjusted):
    _, master = adjusted
    m = IndexMembership(events(
        ("2024-06-24", "IDX", "INE000A01011", "add"),
        ("2024-07-22", "IDX", "INE000A01029", "remove"),  # removal quoted with the post-split ISIN
    ), master)
    assert m.members("IDX", SPLIT_DATE) == {"INE000A01011"}
    assert m.members("IDX", "2024-07-22") == set()


def test_liquid_universe_filters(adjusted):
    prices, _ = adjusted
    as_of = pd.Timestamp("2024-07-04")
    u = liquid_universe(prices, as_of, lookback=5, min_median_turnover=1e6, min_price=50)
    assert "INE000E01011" not in u            # illiquid and below min price
    assert {"INE000A01011", "INE000B01011", "INE000C01011"} <= u
    after = liquid_universe(prices, pd.Timestamp("2024-07-12"), lookback=5, min_median_turnover=1e6)
    assert "INE000C01011" not in after         # delisted after DELIST_LAST: no longer trading
    assert pd.Timestamp(DELIST_LAST) < pd.Timestamp("2024-07-12")


def test_liquid_universe_has_no_lookahead(adjusted):
    prices, _ = adjusted
    as_of = pd.Timestamp("2024-07-04")
    base = liquid_universe(prices, as_of, lookback=5, min_median_turnover=1e6)
    future = prices.copy()
    later = future.date > as_of
    future.loc[later, ["close", "turnover"]] = 0.0     # destroy all future information
    future.loc[later & (future.symbol == "EEE"), "turnover"] = 1e12
    assert liquid_universe(future, as_of, lookback=5, min_median_turnover=1e6) == base


def test_liquid_universe_restricted_to_candidates(adjusted):
    prices, _ = adjusted
    u = liquid_universe(prices, "2024-07-04", candidates={"INE000A01011"}, lookback=5, min_median_turnover=1e6)
    assert u == {"INE000A01011"}
