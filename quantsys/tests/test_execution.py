import json

import pandas as pd
import pytest

from quantsys.backtest.portfolio import Position
from quantsys.costs import CostModel
from quantsys.execution import registry
from quantsys.execution.broker import BrokerError, BrokerHolding, BrokerOrderStatus, OpenAlgoAdapter
from quantsys.execution.oms import OrderManager, client_order_id
from quantsys.execution.store import DuplicateOrder, StateStore
from quantsys.risk import controls
from quantsys.risk.engine import AccountSnapshot, OrderIntent, RiskEngine, RiskLimits


@pytest.fixture()
def store(tmp_path):
    return StateStore(tmp_path / "state.db")


def snap(cash=100_000.0, positions=None):
    return AccountSnapshot(100_000.0, cash, 100_000.0, 100_000.0, 100_000.0, positions or {})


def intent(side="BUY", sid="A", qty=10, px=1000.0, date="2024-01-01", kind="ENTRY", mode="PAPER"):
    cid = client_order_id(mode, "s", date, sid, side, kind)
    return OrderIntent(cid, "s", sid, sid, side, qty, px, px * 1.02 if side == "BUY" else None,
                       px * 0.95 if side == "BUY" else None, kind, date)


def test_client_order_id_deterministic():
    a = client_order_id("PAPER", "m", "2024-01-01", "X", "BUY", "ENTRY")
    assert a == client_order_id("PAPER", "m", "2024-01-01", "X", "BUY", "ENTRY")
    assert a != client_order_id("LIVE", "m", "2024-01-01", "X", "BUY", "ENTRY")


def test_store_duplicate_order_rejected_and_position_roundtrip(store):
    row = dict(client_order_id="x", mode="PAPER", status="QUEUED")
    store.insert_order(row)
    with pytest.raises(DuplicateOrder):
        store.insert_order(row)
    p = Position("A", 5, 100.0, pd.Timestamp("2024-01-02"), 100.0, stop=95.0, trail_pct=0.05, high_close=101.0)
    store.save_position("PAPER", p, "AAA")
    assert store.positions("PAPER")["A"] == p and store.positions("LIVE") == {}
    assert store.positions_frame("PAPER").symbol.item() == "AAA"


def test_audit_is_written_for_flags(store):
    store.set_flag("halted", "1", "test", "me")
    log = store.audit_log()
    assert log.event.iloc[0] == "flag:halted" and json.loads(log.payload.iloc[0])["reason"] == "test"


def test_submit_is_idempotent_and_records_rejections(store):
    oms = OrderManager(store, RiskEngine(RiskLimits()), "PAPER", CostModel())
    good, bad = intent(qty=10), intent(sid="B", qty=100)       # 100 x 1020 > max order value
    oms.submit([good, bad], snap(), "b1")
    oms.submit([good, bad], snap(), "b1")                      # re-run: nothing new
    o = store.orders("PAPER")
    assert len(o) == 2 and set(o.status) == {"QUEUED", "REJECTED"}
    assert "order value" in o[o.status == "REJECTED"].risk_notes.item()


def test_kill_switch_blocks_submission(store):
    controls.set_kill(store, True, "me", "test")
    oms = OrderManager(store, RiskEngine(RiskLimits()), "PAPER", CostModel())
    d = oms.submit([intent()], snap(), "b")
    assert not d[0].approved and "kill" in d[0].reasons[0]


def test_paper_fill_buys_sells_and_expiry(store):
    oms = OrderManager(store, RiskEngine(RiskLimits()), "PAPER", CostModel(slippage_bps=0))
    oms.submit([intent(qty=10, px=1000.0), intent(sid="B", qty=10, px=500.0)], snap(), "b")
    positions: dict = {}
    d = pd.Timestamp("2024-01-02")
    cash = oms.paper_fill(d, pd.Series({"A": 1005.0, "B": 600.0}), pd.Series({"A": 1e6, "B": 1e6}), positions,
                          100_000.0, {"A": "A", "B": "B"})
    o = store.orders("PAPER").set_index("security_id")
    assert o.at["A", "status"] == "FILLED" and o.at["B", "status"] == "EXPIRED"   # B gapped above its limit
    assert positions["A"].qty == 10 and positions["A"].stop == pytest.approx(1005 * 0.95)
    assert cash == pytest.approx(100_000 - 10_050 - CostModel().cost("BUY", 10_050).total)
    oms.submit([intent("SELL", qty=10, px=1010.0, date="2024-01-02", kind="EXIT")],
               snap(cash, {"A": (10, 10_100.0)}), "b2")
    cash = oms.paper_fill(pd.Timestamp("2024-01-03"), pd.Series({"A": 1020.0}), pd.Series({"A": 1e6}), positions,
                          cash, {"A": "A"})
    assert "A" not in positions and len(store.trades("PAPER")) == 1
    assert store.trades("PAPER").pnl.item() == pytest.approx(
        (1020 - 1005) * 10 - CostModel().cost("BUY", 10_050).total - CostModel().cost("SELL", 10_200).total)


class FakeResp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = responses, []

    def post(self, url, json, timeout):
        self.calls.append((url, json))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def validated(qty=10, px=1000.0, limit=1020.0):
    d = RiskEngine(RiskLimits()).evaluate_batch([OrderIntent("c1", "s", "A", "RELIANCE", "BUY", qty, px, limit,
                                                             px * 0.95, "ENTRY", "d")], snap())[0]
    assert d.approved
    return d.order


def test_openalgo_place_order_payload_and_key_handling(monkeypatch):
    monkeypatch.setenv("OPENALGO_API_KEY", "secret-key")
    s = FakeSession([FakeResp({"status": "success", "orderid": "123"})])
    a = OpenAlgoAdapter("http://x:5000", session=s)
    assert a.place_order(validated(), tag="c1") == "123"
    url, body = s.calls[0]
    assert url == "http://x:5000/api/v1/placeorder"
    assert body["symbol"] == "RELIANCE" and body["action"] == "BUY" and body["pricetype"] == "LIMIT"
    assert body["price"] == "1020.00" and body["quantity"] == "10" and body["product"] == "CNC"
    with pytest.raises(TypeError):
        a.place_order("not validated", tag="x")
    monkeypatch.delenv("OPENALGO_API_KEY")
    with pytest.raises(BrokerError):
        a.funds()


def test_openalgo_errors_fail_closed(monkeypatch):
    monkeypatch.setenv("OPENALGO_API_KEY", "k")
    for resp in (FakeResp({"status": "error", "message": "RMS rejected"}), FakeResp({}, 500),
                 ConnectionError("down")):
        a = OpenAlgoAdapter("http://x", session=FakeSession([resp]))
        with pytest.raises(BrokerError) as e:
            a.place_order(validated(), tag="c")
        assert "secret" not in str(e.value) and "k" != str(e.value)


def test_openalgo_status_holdings_funds(monkeypatch):
    monkeypatch.setenv("OPENALGO_API_KEY", "k")
    s = FakeSession([FakeResp({"status": "success", "data": {"order_status": "complete", "quantity": "10",
                                                             "average_price": "1001.5"}}),
                     FakeResp({"status": "success", "data": {"holdings": [{"symbol": "TCS", "exchange": "NSE",
                                                                           "quantity": 3}]}}),
                     FakeResp({"status": "success", "data": {"availablecash": "5000.5"}})])
    a = OpenAlgoAdapter("http://x", session=s)
    st = a.order_status("1")
    assert st.status == "COMPLETE" and st.filled_qty == 10 and st.avg_price == 1001.5
    assert a.holdings() == [BrokerHolding("TCS", 3, None)]
    assert a.funds() == 5000.5


class FakeBroker:
    name = "fake"

    def __init__(self, holdings=None, ltp=1000.0):
        self.sent, self._h, self._ltp = [], holdings or [], ltp

    def place_order(self, order, tag):
        self.sent.append(order)
        return f"B{len(self.sent)}"

    def order_status(self, boid):
        return BrokerOrderStatus(boid, "COMPLETE", self.sent[int(boid[1:]) - 1].intent.qty, 1001.0)

    def holdings(self):
        return self._h

    def ltp(self, symbol):
        return self._ltp

    def cancel_order(self, boid):
        pass

    def funds(self):
        return 0.0


def test_live_requires_approval_arming_and_rechecks(store, monkeypatch):
    broker = FakeBroker()
    oms = OrderManager(store, RiskEngine(RiskLimits()), "LIVE", CostModel(), broker)
    oms.submit([intent(mode="LIVE")], snap(), "L1")
    assert store.orders("LIVE").status.item() == "PENDING_APPROVAL" and not broker.sent
    monkeypatch.delenv(controls.LIVE_ENV, raising=False)
    with pytest.raises(PermissionError):
        oms.approve("L1", snap(), "me")
    monkeypatch.setenv(controls.LIVE_ENV, "1")
    controls.arm_live(store, controls.ARM_PHRASE, "me")
    out = oms.approve("L1", snap(), "me")
    assert out[0]["status"] == "SENT" and len(broker.sent) == 1
    positions: dict = {}
    oms.sync_live(positions, 100_000.0, {"A": "A"}, pd.Timestamp("2024-01-02"))
    assert positions["A"].qty == 10 and store.orders("LIVE").status.item() == "COMPLETE"


def test_live_approval_rejects_when_price_moved(store, monkeypatch):
    monkeypatch.setenv(controls.LIVE_ENV, "1")
    controls.arm_live(store, controls.ARM_PHRASE, "me")
    broker = FakeBroker(ltp=1100.0)                                   # limit 1020 now > 3% from LTP
    oms = OrderManager(store, RiskEngine(RiskLimits()), "LIVE", CostModel(), broker)
    oms.submit([intent(mode="LIVE")], snap(), "L1")
    out = oms.approve("L1", snap(), "me")
    assert out[0]["status"] == "REJECTED" and not broker.sent


def test_reconcile_mismatch_halts(store):
    oms = OrderManager(store, RiskEngine(RiskLimits()), "LIVE", CostModel(), FakeBroker([BrokerHolding("A", 7)]))
    pos = {"A": Position("A", 10, 100.0, pd.Timestamp("2024-01-01"), 100.0)}
    problems = oms.reconcile(pos, {"A": "A"})
    assert problems and controls.halted(store)
    controls.set_halt(store, False, "me", "fixed")
    oms2 = OrderManager(store, RiskEngine(RiskLimits()), "LIVE", CostModel(), FakeBroker([BrokerHolding("A", 10)]))
    assert oms2.reconcile(pos, {"A": "A"}) == [] and not controls.halted(store)


def test_registry_promotion_gates(store, tmp_path):
    with pytest.raises(registry.PromotionRefused):
        registry.promote(store, "momentum", "PAPER", "me", "")
    registry.promote(store, "momentum", "PAPER", "me", "start paper")
    assert registry.can_trade(store, "momentum", "PAPER")[0] and not registry.can_trade(store, "momentum", "LIVE")[0]
    assert not registry.can_trade(store, "trend", "PAPER")[0]
    with pytest.raises(registry.PromotionRefused):
        registry.promote(store, "momentum", "VALIDATED", "me", "no verdict")
    v = tmp_path / "v.json"
    v.write_text(json.dumps({"strategy": "momentum", "passed": True, "synthetic": True}))
    with pytest.raises(registry.PromotionRefused, match="synthetic"):
        registry.promote(store, "momentum", "VALIDATED", "me", "x", verdict_path=str(v))
    v.write_text(json.dumps({"strategy": "momentum", "passed": True, "synthetic": False}))
    with pytest.raises(registry.PromotionRefused, match="paper sessions"):
        registry.promote(store, "momentum", "LIVE_MANUAL", "me", "x", verdict_path=str(v))
    for k in range(registry.MIN_PAPER_SESSIONS):
        store.record_equity("PAPER", f"2024-{1 + k // 28:02d}-{1 + k % 28:02d}", 1e5, 1e5, 0)
    registry.promote(store, "momentum", "LIVE_MANUAL", "me", "reviewed", verdict_path=str(v))
    assert registry.can_trade(store, "momentum", "LIVE")[0]
    with pytest.raises(registry.PromotionRefused, match="live-manual"):
        registry.promote(store, "momentum", "LIVE_AUTO", "me", "x")
    registry.promote(store, "momentum", "SUSPENDED", "me", "decay")
    assert not registry.can_trade(store, "momentum", "PAPER")[0]
