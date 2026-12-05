import numpy as np
import pandas as pd
from hypothesis import given, settings
from hypothesis import strategies as st

from quantsys.data.adjust import adjust_prices

FACTORS = [0.5, 0.2, 0.1, 1 / 3, 2 / 3, 0.25]


@settings(max_examples=60, deadline=None)
@given(
    rets=st.lists(st.floats(-0.09, 0.09), min_size=5, max_size=60),
    events=st.lists(st.tuples(st.integers(1, 59), st.sampled_from(FACTORS)), max_size=4),
)
def test_adjusted_returns_equal_true_returns(rets, events):
    n = len(rets)
    ev = {i: f for i, f in events if i < n}
    dates = pd.bdate_range("2020-01-01", periods=n)
    close, rows = 1000.0, []
    for i, (d, r) in enumerate(zip(dates, rets)):
        prev = close * ev.get(i, 1.0)
        close = prev * (1 + r)
        rows.append(dict(date=d, symbol="S", series="EQ", isin="I", security_id="I",
                         open=close, high=close, low=close, close=close, last=close,
                         prev_close=prev, volume=1000, turnover=1000 * close, trades=10))
    res = adjust_prices(pd.DataFrame(rows))
    adj = res.prices["adj_close"].to_numpy()
    assert np.allclose(adj[1:] / adj[:-1] - 1, rets[1:], atol=1e-9)
    assert sorted(res.factors["ex_date"]) == sorted(dates[i] for i in ev)
    assert np.isclose(adj[-1], close)  # latest price is never adjusted
    assert not [i for i in res.issues if i.check == "adjusted_return_mismatch"]
