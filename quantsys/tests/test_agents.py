import datetime as dt
import pathlib
import re

import pandas as pd
import pytest

from quantsys.agents.bus import AgentMessage, MessageBus
from quantsys.agents.llm import (AnthropicAdapter, Budget, BudgetManager, ModelResult, ModelRouter, NullAdapter,
                                 OllamaAdapter, facts_only_validator, load_router)
from quantsys.agents.market_analyst import DailyMarketAnalyst, render_markdown
from quantsys.agents.reviewers import PerformanceAgent, RiskAuditor
from quantsys.execution.store import StateStore
from quantsys.regime import classify, state_on
from quantsys.research.panel import benchmark_series, liquidity_mask
from quantsys.risk.engine import RiskLimits
from quantsys.strategies.library import make_strategy
from quantsys.synthetic import BENCHMARK_SYMBOL

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "quantsys"


@pytest.fixture()
def store(tmp_path):
    return StateStore(tmp_path / "s.db")


def test_agents_cannot_reach_controls_registry_or_broker():
    """Agents may advise; they must not import code that changes limits, flags, lifecycle or orders."""
    forbidden = re.compile(r"risk\.controls|execution\.registry|execution\.broker|execution\.oms|import controls")
    for f in (SRC / "agents").glob("*.py"):
        assert not forbidden.search(f.read_text()), f"{f.name} imports a control/execution module"


def test_bus_publish_claim_is_exclusive(store):
    bus = MessageBus(store)
    bus.publish(AgentMessage(type="Alert", sender="t", payload={"x": 1}))
    a = bus.claim("Alert")
    assert a.payload == {"x": 1} and a.status == "claimed"
    assert bus.claim("Alert") is None
    bus.set_status(a.id, "done")
    assert bus.messages("Alert").status.item() == "done"


class Fake:
    def __init__(self, name, paid=False, available=True, text="ok note", fail=False, cost=0.0):
        self.name, self.model, self.paid = name, "m", paid
        self._a, self._t, self._f, self._c = available, text, fail, cost
        self.calls = 0

    def available(self):
        return self._a

    def estimate_cost(self, chars, max_tokens):
        return self._c

    def complete(self, system, prompt, max_tokens, timeout):
        self.calls += 1
        if self._f:
            raise TimeoutError()
        return ModelResult(self._t, self.name, self.model, 10, 5, self._c)


def test_router_fallback_order_and_usage_log(store):
    down, err, ok = Fake("down", available=False), Fake("err", fail=True), Fake("ok")
    r = ModelRouter(store, {"t": [down, err, ok]}, BudgetManager(store, Budget()))
    res = r.run("t", "s", "p")
    assert res.adapter == "ok" and down.calls == 0 and err.calls == 1
    u = store.ai_usage()
    assert list(u.adapter) == ["err", "ok"] and list(u.ok) == [0, 1]


def test_router_budget_blocks_paid_and_returns_none(store):
    paid = Fake("paid", paid=True, cost=5.0)
    r = ModelRouter(store, {"t": [paid]}, BudgetManager(store, Budget(monthly_inr=0, daily_inr=0)))
    assert r.run("t", "s", "p") is None and paid.calls == 0
    r = ModelRouter(store, {"t": [paid]}, BudgetManager(store, Budget(monthly_inr=8, daily_inr=8)))
    assert r.run("t", "s", "p") is not None
    assert r.run("t", "s", "p") is None                         # 5 + 5 > 8
    assert store.ai_spend("2000-01-01") == 5.0


def test_router_validation_and_human_fallback(store):
    bad = Fake("bad", text="This is a guaranteed winner")
    r = ModelRouter(store, {"t": [bad]}, BudgetManager(store, Budget()), fallback_to_human=True)
    assert r.run("t", "s", "p", validate=facts_only_validator({"symbols": []})) is None
    ht = MessageBus(store).messages("HumanTask")
    assert len(ht) == 1 and ht.status.item() == "awaiting_human"
    assert ModelRouter(store, {}, BudgetManager(store, Budget())).run("missing", "s", "p") is None


def test_facts_validator():
    ok = facts_only_validator({"symbols": ["TCS", "INFY"]})
    assert ok("TCS and INFY are TOP_N candidates; regime TREND_UP.")
    assert not ok("TCS is risk-free")
    assert not ok("Buy ABCD, EFGH and WXYZ now")
    assert not ok("  ")


def test_load_router_defaults_to_no_paid_models(store, tmp_path):
    r = load_router(store)
    assert r.budget.budget.monthly_inr == 0
    assert all(not a.paid for chain in r.chains.values() for a in chain)
    assert load_router(store, tmp_path / "missing.yaml").chains == {}
    assert not NullAdapter().available()


class S:
    def __init__(self, get=None, post=None):
        self._g, self._p, self.last = get, post, None

    def get(self, url, timeout):
        return self._g

    def post(self, url, timeout, json, headers=None):
        self.last = (url, json, headers)
        return self._p


class R:
    def __init__(self, d, code=200):
        self._d, self.status_code = d, code

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_ollama_and_anthropic_adapters(monkeypatch):
    o = OllamaAdapter("qwen2.5:7b-instruct", session=S(get=R({"models": [{"name": "qwen2.5:7b-instruct"}]}),
                                                       post=R({"message": {"content": "hi"}, "eval_count": 3,
                                                               "prompt_eval_count": 7})))
    assert o.available()
    res = o.complete("s", "p", 50, 5)
    assert res.text == "hi" and res.cost_inr == 0 and res.tokens_in == 7
    assert not OllamaAdapter(session=S(get=R({}, 500))).available()
    sess = S(post=R({"content": [{"type": "text", "text": "note"}], "usage": {"input_tokens": 1000, "output_tokens": 500}}))
    a = AnthropicAdapter("some-model", 100.0, 500.0, session=sess)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert not a.available()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    res = a.complete("s", "p", 100, 5)
    assert res.text == "note" and res.cost_inr == pytest.approx(1000 / 1e6 * 100 + 500 / 1e6 * 500)
    assert sess.last[2]["x-api-key"] == "k" and sess.last[1]["system"] == "s"


@pytest.fixture(scope="module")
def analysed(synth):
    _, _, panel = synth
    mask = liquidity_mask(panel, min_median_turnover=5e7)
    mask[panel.id_for_symbol(BENCHMARK_SYMBOL)] = False
    bench = benchmark_series(panel, BENCHMARK_SYMBOL)
    strategies = [make_strategy(n) for n in ("momentum", "breakout", "mean_reversion", "trend")]
    for s in strategies:
        s.prepare(panel, mask, bench)
    labels, feats = classify(bench, panel, mask)
    d = panel.dates[-1]
    an = DailyMarketAnalyst(panel, mask, bench, strategies, RiskLimits(), {"momentum": "PAPER"}, "momentum", True)
    return an.analyze(d, state_on(d, labels, feats), 100_000.0), panel, d, an


def test_analyst_output_contract(analysed):
    a, panel, d, _ = analysed
    o = a.opportunities
    assert not o.empty
    for col in ("symbol", "strategy", "signal", "close", "stop_price", "suggested_qty", "risk_inr", "mom_12_1",
                "dist_52w_high", "atr_pct", "confluence", "actionable", "strategy_status", "reasons"):
        assert col in o.columns
    L = RiskLimits()
    assert (o.risk_inr <= L.max_risk_per_trade_pct * 100_000 + 1).all()
    assert (o.position_value <= L.max_order_value + 1).all()
    assert (o.stop_price < o.close).all()
    assert o[o.actionable].signal.isin(["TOP_N", "SETUP", "BREAKOUT", "NEW_HIGH"]).all()
    assert not o.actionable.iloc[len(o[o.actionable]):].any()         # actionable rows sorted first
    assert a.strategy_status["momentum"] == "PAPER" and a.strategy_status["trend"] == "UNVALIDATED"
    assert any("Not yet validated" in n for n in a.notes)
    assert BENCHMARK_SYMBOL not in set(o.symbol)


def test_analyst_no_lookahead(analysed, synth):
    a, panel, d, an = analysed
    d0 = panel.dates[-30]
    strategies = [make_strategy("momentum")]
    cut = panel.slice(d0)
    mask = liquidity_mask(cut, min_median_turnover=5e7)
    mask[cut.id_for_symbol(BENCHMARK_SYMBOL)] = False
    bench = benchmark_series(cut, BENCHMARK_SYMBOL)
    strategies[0].prepare(cut, mask, bench)
    labels, feats = classify(bench, cut, mask)
    x = DailyMarketAnalyst(cut, mask, bench, strategies, RiskLimits()).analyze(d0, state_on(d0, labels, feats), 1e5)
    full_mask = liquidity_mask(panel, min_median_turnover=5e7)
    full_mask[panel.id_for_symbol(BENCHMARK_SYMBOL)] = False
    fb = benchmark_series(panel, BENCHMARK_SYMBOL)
    s2 = make_strategy("momentum")
    s2.prepare(panel, full_mask, fb)
    l2, f2 = classify(fb, panel, full_mask)
    y = DailyMarketAnalyst(panel, full_mask, fb, [s2], RiskLimits()).analyze(d0, state_on(d0, l2, f2), 1e5)
    cols = ["symbol", "signal", "score", "close", "stop_price", "suggested_qty", "mom_12_1"]
    pd.testing.assert_frame_equal(x.opportunities[cols], y.opportunities[cols])
    assert x.market == y.market


def test_report_render_and_commentary(analysed, store):
    a, panel, d, an = analysed
    md = render_markdown(a, {"flags": []}, None, None, None)
    assert "SYNTHETIC" in md and "not predictions" in md and "- no flags" in md
    r = ModelRouter(store, {"market_commentary": [Fake("ok", text="Rule matches only; momentum leads.")]},
                    BudgetManager(store, Budget()))
    an.add_commentary(a, r)
    assert a.commentary and a.commentary_model == "ok:m"
    assert "AI commentary" in render_markdown(a)


def test_risk_auditor_flags(analysed):
    a, panel, d, _ = analysed
    o = a.opportunities.drop_duplicates("security_id").reset_index(drop=True)
    o["actionable"] = False
    o.loc[o.index[:2], "actionable"] = True
    o.loc[o.index[0], "atr_pct"] = 0.08
    o.loc[o.index[1], "volume_x_avg"] = 6.0
    rev = RiskAuditor(corr_threshold=-1.0).review(o, [], panel, d, {"allow_new_longs": False, "label": "HIGH_VOL"})
    text = " ".join(rev["flags"])
    assert "ATR" in text and "volume" in text and "correlation" in text and "regime agent" in text
    assert RiskAuditor().review(o.iloc[:0], [], panel, d, {}) == {"flags": [], "clusters": []}


def test_performance_agent_flags(store, tmp_path):
    for k in range(30):
        store.record_equity("PAPER", str(dt.date(2024, 1, 1) + dt.timedelta(days=k)), 100_000 * (1 - 0.003 * k), 0, 0)
    store.add_fill(dict(client_order_id="x", mode="PAPER", date="2024-01-02", ts="t", security_id="A", symbol="A",
                        side="BUY", qty=10, price=103.0, reference_open=100.0, costs=5.0))
    exp = tmp_path / "e.json"
    exp.write_text('{"mean_daily": 0.001, "std_daily": 0.01}')
    rep = PerformanceAgent(store, "PAPER", exp).report()
    assert rep["avg_slippage_bps"] == pytest.approx(300.0)
    flags = " ".join(rep["flags"])
    assert "slippage" in flags and "below backtest" in flags
    assert not any(w in flags.lower() for w in ("increase", "double", "add risk"))
