import hashlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quantsys.execution.store import StateStore
from quantsys.risk import controls
from quantsys.risk.engine import (AccountSnapshot, LimitsNotAccepted, OrderIntent, RiskEngine, RiskLimits,
                                  ValidatedOrder)

L = RiskLimits()


def acct(**kw):
    base = dict(equity=100_000.0, cash=100_000.0, sod_equity=100_000.0, sow_equity=100_000.0,
                peak_equity=100_000.0, positions={})
    base.update(kw)
    return AccountSnapshot(**base)


_n = [0]


def buy(qty=10, px=1000.0, stop=950.0, limit=None, sid="A", kind="ENTRY", cid=None):
    _n[0] += 1
    return OrderIntent(cid or f"id{_n[0]}", "s", sid, sid, "BUY", qty, px, limit if limit is not None else px * 1.02,
                       stop, kind, "2024-01-01")


def sell(qty=10, px=1000.0, sid="A", kind="EXIT"):
    _n[0] += 1
    return OrderIntent(f"id{_n[0]}", "s", sid, sid, "SELL", qty, px, None, None, kind, "2024-01-01")


def one(intent, a=None, limits=L, **kw):
    return RiskEngine(limits).evaluate_batch([intent], a or acct(), **kw)[0]


def test_valid_entry_approved_and_validated_order_unforgeable():
    d = one(buy(qty=10))
    assert d.approved and isinstance(d.order, ValidatedOrder) and d.order.intent.qty == 10
    with pytest.raises(PermissionError):
        ValidatedOrder(buy(), "x", ())


@pytest.mark.parametrize("intent,why", [
    (buy(stop=None), "without a stop"),
    (buy(stop=1000.0), "not below price"),
    (buy(qty=0), "invalid quantity"),
    (buy(px=float("nan")), "no valid reference price"),
    (buy(limit=1040.0), "collar"),
    (buy(qty=26, px=1000, stop=990), "order value"),                # 26.5k > 25k
    (buy(qty=20, px=1000, stop=950), "risk"),                       # 1000 > 750
    (sell(qty=5), "exceeds holding"),
])
def test_single_rule_rejections(intent, why):
    d = one(intent)
    assert not d.approved and any(why in r for r in d.reasons), d.reasons


def test_risk_per_trade_boundary():
    assert one(buy(qty=15, px=1000, stop=950)).approved                # 750 exactly
    assert not one(buy(qty=16, px=1000, stop=950)).approved


def test_position_and_gross_and_count_limits():
    a = acct(positions={"A": (19, 19_000.0)})
    assert not one(buy(qty=2, px=1000, stop=990), a).approved          # 21% of equity
    a = acct(cash=5_000.0, positions={f"S{i}": (1, 9_500.0) for i in range(10)})
    d = one(buy(qty=1, px=1000, stop=990, sid="NEW"), a)
    assert not d.approved and "max open positions" in d.reasons[0]
    a = acct(cash=10_000.0, positions={f"S{i}": (1, 10_000.0) for i in range(9)})
    d = one(buy(qty=12, px=1000, stop=990, sid="NEW", limit=1000), a)
    assert not d.approved and any("exposure" in r or "position would be" in r for r in d.reasons)


def test_cash_and_batch_cumulative_effects():
    a = acct(cash=12_000.0)
    ds = RiskEngine(L).evaluate_batch([buy(qty=10, px=1000, stop=990, sid="A", limit=1000),
                                       buy(qty=10, px=1000, stop=990, sid="B", limit=1000)], a)
    assert ds[0].approved and not ds[1].approved and "insufficient cash" in ds[1].reasons[0]
    a = acct(cash=0.0, positions={"A": (20, 20_000.0)})
    ds = RiskEngine(L).evaluate_batch([buy(qty=10, px=1000, stop=990, sid="B", limit=1000), sell(qty=20, sid="A")], a)
    assert all(d.approved for d in ds)                                  # sell processed first, proceeds credited
    assert a.cash == 0.0                                                # caller's snapshot untouched


def test_duplicates_and_daily_order_cap():
    i = buy(cid="same")
    a = acct()
    a.seen_order_ids.add("same")
    assert "duplicate" in one(i, a).reasons[0]
    ds = RiskEngine(L.model_copy(update={"max_orders_per_day": 2})).evaluate_batch(
        [buy(qty=1, sid=s) for s in "ABC"], acct())
    assert [d.approved for d in ds] == [True, True, False]


def test_loss_limits_block_buys_but_not_sells():
    for a, msg in ((acct(equity=97_900.0), "daily loss"), (acct(equity=95_900.0, sod_equity=95_900.0), "weekly loss"),
                   (acct(equity=84_000.0, sod_equity=84_000.0, sow_equity=84_000.0), "drawdown")):
        d = one(buy(qty=1), a)
        assert not d.approved and msg in d.reasons[0]
        a.positions["A"] = (5, 5000.0)
        assert one(sell(qty=5), a).approved
    eng = RiskEngine(L)
    assert eng.must_halt(acct(equity=85_000.0)) and not eng.must_halt(acct(equity=86_000.0))


def test_drawdown_size_reduction_never_increases():
    a = acct(equity=89_000.0, sod_equity=89_000.0, sow_equity=89_000.0, cash=89_000.0)
    d = one(buy(qty=10, px=1000, stop=960), a)
    assert d.approved and d.order.intent.qty == 5 and "size x0.5" in d.reasons[0]


def test_kill_and_halt():
    assert "kill switch" in one(sell(), acct(killed=True, positions={"A": (10, 1e4)})).reasons[0]
    a = acct(halted=True, positions={"A": (10, 1e4)})
    assert not one(buy(qty=1), a).approved and one(sell(qty=10), a).approved


def test_stale_quote_rejected():
    assert "old" in one(buy(qty=1), quote_age_s=120).reasons[0]


def test_limits_acceptance_hash(tmp_path):
    st = StateStore(tmp_path / "s.db")
    f = tmp_path / "limits.yaml"
    f.write_text("max_order_value: 10000\n")
    with pytest.raises(LimitsNotAccepted):
        controls.load_verified_limits(st, f)
    h = controls.accept_limits(st, f, "me", "test")
    assert h == hashlib.sha256(f.read_bytes()).hexdigest()
    assert controls.load_verified_limits(st, f).max_order_value == 10000
    f.write_text("max_order_value: 99999999\n")                         # tampered
    with pytest.raises(LimitsNotAccepted):
        controls.load_verified_limits(st, f)
    f.write_text("max_order_value: 1\nunknown_key: 2\n")
    with pytest.raises(Exception):
        RiskLimits.load(f)
    with pytest.raises(ValueError):
        controls.accept_limits(st, f, "me", " ")


def test_kill_file_and_live_arming(tmp_path, monkeypatch):
    st = StateStore(tmp_path / "s.db")
    assert not controls.kill_active(st, tmp_path)
    controls.kill_file(tmp_path).write_text("stop")
    assert controls.kill_active(st, tmp_path)
    monkeypatch.delenv(controls.LIVE_ENV, raising=False)
    assert not controls.live_allowed(st)[0]
    with pytest.raises(PermissionError):
        controls.arm_live(st, controls.ARM_PHRASE, "me")
    monkeypatch.setenv(controls.LIVE_ENV, "1")
    with pytest.raises(PermissionError):
        controls.arm_live(st, "yes", "me")
    controls.arm_live(st, controls.ARM_PHRASE, "me")
    assert controls.live_allowed(st)[0]
    controls.set_kill(st, True, "me", "panic")
    assert not controls.live_allowed(st)[0]


intent_st = st.builds(
    lambda side, qty, px, stop_frac, lim_frac, sid: OrderIntent(
        f"{side}{qty}{px}{sid}{stop_frac}{lim_frac}", "s", sid, sid, side, qty, px,
        None if side == "SELL" else round(px * (1 + lim_frac), 2),
        None if side == "SELL" else round(px * (1 - stop_frac), 2), "ENTRY" if side == "BUY" else "EXIT", "d"),
    st.sampled_from(["BUY", "SELL"]), st.integers(1, 400), st.floats(10, 5000), st.floats(0.0, 0.2),
    st.floats(0, 0.05), st.sampled_from(list("ABCDEFGHIJKL")))


@settings(max_examples=150, deadline=None)
@given(st.lists(intent_st, max_size=25), st.floats(0, 1))
def test_property_approved_batch_respects_every_limit(intents, invested):
    held = {"A": (10, 10_000.0 * invested), "B": (5, 5_000.0)}
    a = acct(cash=100_000.0 - 10_000.0 * invested - 5_000.0, positions=held)
    ds = RiskEngine(L).evaluate_batch(intents, a)
    pos = {k: list(v) for k, v in held.items()}
    cash, risk_ok = a.cash, True
    for d in ds:
        if not d.approved:
            continue
        i = d.order.intent
        q, mv = pos.get(i.security_id, [0, 0.0])
        if i.side == "SELL":
            assert i.qty <= q
            pos[i.security_id] = [q - i.qty, max(mv - i.qty * i.reference_price, 0)]
            cash += i.qty * i.reference_price * (1 - L.price_collar_pct)
        else:
            value = i.qty * i.limit_price
            assert value <= L.max_order_value + 1e-6 and value <= cash + 1e-6
            assert (i.reference_price - i.stop_price) * i.qty <= L.max_risk_per_trade_pct * a.equity + 1e-6
            assert mv + i.qty * i.reference_price <= L.max_position_pct * a.equity + 1e-6
            cash -= value
            pos[i.security_id] = [q + i.qty, mv + i.qty * i.reference_price]
        assert sum(v[1] for v in pos.values()) <= L.max_gross_exposure_pct * a.equity + 1e-6 or i.side == "SELL"
        assert sum(1 for v in pos.values() if v[0] > 0) <= L.max_open_positions
    assert sum(d.approved for d in ds) <= L.max_orders_per_day
