# Phase A: Feasibility, Requirements and Architecture
## Multi-Agent Quantitative Trading and Research System (Indian markets)

Status: **DRAFT, awaiting approval. No implementation code has been written.**
Date: 2026-12-05

> **How to read this document.** Rates, lot sizes, margins and regulations below come from my knowledge, which runs to mid-2026. Indian market rules changed often in 2024–2026, so every figure marked **[verify]** has to be checked against the primary source (NSE/BSE circulars, SEBI circulars, your broker's charge sheet) before Phase B. The system keeps all of these values in configuration files, not in code, so a wrong figure can be corrected without changing code.

---

## 1. Feasibility assessment

### 1.1 The 20%-per-month target

| Horizon | Compounded at 20%/month | ₹1,00,000 becomes |
|---|---|---|
| 1 month | +20% | ₹1.20 L |
| 12 months | ×8.92 (+792%/yr) | ₹8.9 L |
| 36 months | ×708 | ₹7.08 Cr |

For comparison, the best-known systematic funds in the world have long-run net returns of roughly 15–40% **per year**. Published Indian factor indices (momentum, quality, low volatility) have long-run CAGRs in the mid-to-high teens, and their drawdowns at times went beyond 30%. **[verify against NSE index factsheets]**

**Assessment:** A sustained 20% monthly return is not a realistic design target for a robust, diversified, unleveraged system. The only ways to make it look reachable are:
- concentrated leverage, such as option buying or intraday margin, where a 20% month is possible but the risk of ruin is high;
- overfitting a backtest.

The project brief forbids both. SEBI's own studies found that about 91% of individual equity F&O traders lost money in FY2025 and about 93% lost money over FY22–FY24 **[verify: SEBI study, July 2025 / Sept 2024]**.

**What the system will do instead:** for every validated strategy, Phase D will produce a Monte Carlo estimate (block bootstrap of out-of-sample, net-of-cost daily returns) of:
- P(monthly return ≥ 20%)
- P(monthly return < 0)
- P(peak-to-trough drawdown > 15% / 25% / 50% within 12 months)
- Risk of ruin, defined as equity falling below 50% of its starting value
- Expected monthly and annual return after costs and taxes
- The distribution of 12-month outcomes (5th, 50th and 95th percentiles)

**Prior expectation, stated now so it can be checked later:** a validated swing strategy on liquid Indian equities might expect a mean monthly return of about 0.5–2% net, with P(month ≥ 20%) near zero and P(losing month) around 35–45%. If the data shows something different, the data wins.

### 1.2 What is feasible with ₹1,00,000

| Factor | Implication |
|---|---|
| Capital | 6–10 positions of about ₹10–16k each. That is enough for basic diversification, but whole-share rounding matters: a ₹12k slot cannot buy a ₹40k share. |
| Fixed costs | DP charges (about ₹13–20 per scrip per sell day) **[verify broker]** are a meaningful percentage on ₹10–15k positions. |
| Percentage costs | STT of 0.1% on both sides of a delivery trade dominates. Turnover is the enemy. |
| Futures | One NIFTY futures lot has a notional value of about ₹16–17 L, and its margin alone (about ₹1.5–2 L+) exceeds the capital **[verify lot size & SPAN]**. Not feasible. |
| Option buying | Affordable per lot, but has negative expected value without a proven edge, carries large cost and spread drag as a % of premium, and decays with time (theta). |
| Option selling | Needs hedged spreads, a margin of about ₹50k–1.5L, and carries tail risk. Not suitable for a first deployment. |
| Infrastructure | A laptop is enough for daily-bar swing trading. Intraday needs reliable low-latency connectivity and, under SEBI's retail algo rules, a static IP. |

**Conclusion:** the project is feasible as a **research system and a small-capital, long-only, low-turnover swing-trading system**. It is not feasible as a high-return leveraged trading business at this capital level.

---

## 2. Market evaluation and recommended initial market

### 2.1 Comparison

Scores run from 1 (poor) to 5 (good) for a ₹1 L, systematic, first-version deployment.

| Criterion | Liquid equities (cash, delivery) | NIFTY/sector ETFs | Equity intraday (MIS) | NIFTY/BANKNIFTY futures | Index options (buy) | Index options (sell/spreads) |
|---|---|---|---|---|---|---|
| Capital requirement | 5 | 5 | 4 | 1 (margin > capital) | 4 | 2 |
| Liquidity (NIFTY 100/200) | 4 | 3 (only a few ETFs are liquid) | 4 | 5 | 5 (near ATM) | 5 |
| Spread/slippage as % | 4 | 3–4 | 3 | 5 | 2 (high % of premium) | 3 |
| Costs | 3 (STT 0.1% each side) | 4 (lower STT on ETFs **[verify]**) | 3 | 4 | 2 | 3 |
| Market impact at ₹1 L | 5 (negligible) | 4 | 5 | 5 | 5 | 5 |
| Regulatory friction | 5 | 5 | 4 | 3 | 3 (2024–25 F&O tightening) | 2 |
| Execution complexity | 5 (EOD signals, next-day orders) | 5 | 2 (real-time, square-off) | 3 | 2 | 1 |
| Tail risk | 4 (gaps only) | 5 | 3 | 2 | 3 (capped at premium) | 1 |
| Scalability | 4 | 3 | 3 | 5 | 3 | 3 |
| Leverage temptation | None | None | 5× MIS | High | Implicit | High |

Notes on the 2024–2026 F&O changes **[verify all]**:
- Weekly expiries are limited to one benchmark index per exchange, so BANKNIFTY weekly options have been discontinued.
- Minimum contract value was raised to about ₹15–20 L.
- Option premium is collected upfront.
- An extra ELM applies on expiry day.
- Calendar-spread margin benefit on expiry day was removed.
- STT on F&O was raised in Oct 2024. A further increase was proposed in the 2026 Union Budget.

Together these make small-capital derivatives worse than they were in the past. Backtests on pre-2024 derivative data overstate what is achievable today.

### 2.2 Recommendation

**Initial market: NSE cash equities, long-only, delivery (CNC), using daily bars and a swing holding period of 1–8 weeks.**
- Universe: point-in-time NIFTY 200 constituents with a liquidity filter. The NIFTY 100 is the fallback.
- Secondary sleeve and benchmark: liquid exchange-traded funds (NIFTYBEES, JUNIORBEES, BANKBEES, GOLDBEES). LIQUIDBEES or a liquid fund holds idle cash.

Justification:
1. **Capital fit.** No margin, no leverage, no forced liquidation. The maximum loss on any position is bounded by its size, plus gap risk.
2. **Cost structure is known and testable.** A turnover-aware strategy can survive the 0.1% STT.
3. **Execution simplicity.** Signals are computed after the close and orders are placed the next morning, so latency does not matter. A manual approval step adds no real cost, so the system can run under human approval for months.
4. **Regulatory simplicity.** Order rates stay far below the SEBI retail-algo per-second threshold. There is no expiry, margin or physical-settlement risk.
5. **Research validity.** Daily data is cheap and auditable, and survivorship-bias-free data can be built from NSE bhavcopy archives.
6. **A credible benchmark exists.** If our strategy cannot beat a low-cost index or factor ETF after costs, the honest recommendation is to buy the ETF.

**Explicitly deferred:**
- Intraday trading, until a daily-bar strategy is validated and paper-traded.
- Options, until capital exceeds ₹5–10 L and a separate validated edge exists.
- Futures, which are not feasible at this capital level.

---

## 3. Baseline strategies

All rules use information available at the **close of day t**. Orders execute **on day t+1** with limit orders near the open, and slippage is modelled. Notation:
- P = adjusted close
- ATR(n) = Average True Range
- SMA(n) = simple moving average
- σ(n) = annualised standard deviation of daily log returns

### S1 (primary): Regime-filtered cross-sectional momentum

| Element | Definition |
|---|---|
| Universe U_t | Point-in-time NIFTY 200 members on date t; median 20-day traded value ≥ ₹25 Cr; price ≥ ₹50; not in ASM/GSM/T2T at t **[data dependent]** |
| Score | `MOM_i = P_{t-21} / P_{t-252} − 1` (12-1 momentum, skip the last month). Variant: `MOM_i / σ_i(252)` (risk-adjusted) |
| Rebalance | Monthly, on the last trading day; executed the next trading day |
| Selection | Hold the top N = 8 by score |
| Turnover buffer | A held stock stays held while its rank ≤ 2N; a new stock enters only in the top N |
| Regime filter | NIFTY 50 close > SMA(200) means fully invested. Otherwise no new entries, existing positions keep their stops, and freed capital goes to LIQUIDBEES. Variant: 50% gross exposure |
| Position sizing | `w_i = min(1/N, r_target / (k·ATR_i(20)/P_i))` with r_target = 0.75% of equity at risk per position and k = 3. Shares = floor(w_i · equity / price) |
| Stop-loss | Initial stop = entry − 3·ATR(20). Trailing stop = highest close since entry − 3·ATR(20). Evaluated at the close; exits at next open; gaps are modelled as fills at the open |
| Max exposure | 100% of equity in cash equities (no leverage); ≤ 20% per name; ≤ 35% per sector |
| Trade frequency | About 2–4 replacements per month, plus stop exits |
| Do not trade when | The regime filter is off; India VIX is above its 95th percentile (1y lookback, variant); a stock is at its upper or lower circuit; a corporate-action ex-date falls within 2 days without verified adjustment; there is a data-quality flag on the symbol |
| Benchmark | NIFTY 200 TRI, NIFTY 200 Momentum 30 TRI (the main rival: if S1 cannot beat a passive momentum index, buy that index), equal-weighted universe |

Evidence status: momentum is an **established** anomaly globally (Jegadeesh & Titman 1993; Asness, Moskowitz & Pedersen 2013). In India it has been documented in academic studies, and NSE publishes momentum indices that use it. **Known weaknesses:** momentum crashes during sharp rebounds after bear markets (Daniel & Moskowitz 2016), crowding, and high turnover cost. The regime filter is a **hypothesis** that Phase D will test.

### S2: Time-series trend following on ETFs

| Element | Definition |
|---|---|
| Universe | NIFTYBEES, JUNIORBEES, BANKBEES, GOLDBEES (only liquid ETFs; check tracking error and iNAV premium) |
| Entry | Close > highest close of the prior 55 days (Donchian). Variant: SMA(50) > SMA(200) and close > SMA(200) |
| Exit | Close < lowest close of the prior 20 days, or variant crossover reversal |
| Sizing | Inverse volatility: `w_i = min(0.40, 0.10 / σ_i(60))`, scaled so that Σw ≤ 1 |
| Stop | Implied by the 20-day low; a hard stop at 2.5·ATR(20) is a variant |
| Holding period | Weeks to months |
| Do not trade when | The ETF trades at a premium to iNAV above 0.5% **[if iNAV data is available]**; liquidity is below a threshold |
| Benchmark | Buy-and-hold of the same basket, and a 60/40 NIFTYBEES/LIQUIDBEES portfolio |

Evidence status: time-series momentum is **established** across asset classes (Moskowitz, Ooi & Pedersen 2012). Its effectiveness on just four correlated Indian ETFs is **speculative**, and few signals means low statistical power.

### S3: Short-term mean reversion (tested mainly as a cost-model stress test)

| Element | Definition |
|---|---|
| Universe | Point-in-time NIFTY 100 |
| Entry | RSI(2) < 10 and close > SMA(200), meaning a pullback within an uptrend |
| Exit | Close > SMA(5), or after 7 trading days, or a stop at entry − 2.5·ATR(20) |
| Sizing | Fixed fractional: risk 0.5% of equity at the stop distance; ≤ 5 concurrent positions |
| Do not trade when | NIFTY is below SMA(200); a realised-volatility spike (σ(20) > 90th percentile); results are due within 3 days **[if an event calendar is available]** |

Evidence status: short-term reversal is established in older US data and has weakened. **Expected outcome:** delivery STT of about 0.2% per round trip, plus slippage and DP charges, will probably remove the edge. Including it shows whether the validation pipeline correctly **rejects** a strategy that looks good before costs.

### S4: Volatility-contraction breakout

| Element | Definition |
|---|---|
| Universe | Point-in-time NIFTY 200 with the liquidity filter |
| Setup | Bollinger bandwidth `BW = (Upper − Lower)/SMA(20)` is in the lowest 10% of its trailing 252 days |
| Entry | Close > upper band (20, 2σ), and volume > 1.5× its 20-day average |
| Exit | Trailing stop at 2·ATR(20) from the highest close; time exit at 30 days; failure exit if the close returns inside the band within 3 days |
| Sizing | 0.75% equity risk at the stop; ≤ 6 positions |
| Do not trade when | Regime is "high volatility / downtrend" (§4 regime agent) |

Evidence status: **speculative / practitioner folklore.** It is included because it is a structurally different signal. It is expected to show low win rates and fat right tails, which makes it a good test that the system does not equate a high win rate with quality.

### S5: Regime-filtered variants (meta-strategy)

Every strategy from S1 to S4 runs twice: unfiltered, and gated by the Market Regime Agent's deterministic state. The filter is accepted **only if** it improves out-of-sample risk-adjusted return net of costs. A smaller drawdown that comes from simply being out of the market less often does not count as an improvement.

### Machine learning (later, only after the baselines)

The candidate is a gradient-boosted ranking model that replaces the S1 score, using features such as multi-horizon returns, volatility, distance to moving averages, and volume trend. It uses the same costs, universe and walk-forward splits. It must beat S1 on the **Deflated Sharpe Ratio** and on out-of-sample net metrics. Matching S1 is a rejection, because extra complexity has a cost.

---

## 4. System architecture

### 4.1 Design principles

1. **The deterministic core works without AI.** The trading daemon has no LLM imports. Any agent can be switched off and trading behaviour does not change.
2. **Agents advise; they do not act.** Agents write proposals, reports and alerts. Only deterministic code with human sign-off can move a strategy through its lifecycle or touch production risk limits.
3. **One process owns orders.** Only the trading daemon talks to the broker for orders.
4. **Configuration is data and is audited.** Risk limits live in a separate file owned by the human operator and are hash-checked on load. A change is logged and must be made through a CLI command, never by an agent.
5. **Simple first.** A single Python repository, files plus SQLite and DuckDB, and no microservices. Postgres and Redis come in only if they are measurably needed.

### 4.2 Component diagram

```
                         ┌──────────────────────── HUMAN OPERATOR ────────────────────────┐
                         │  CLI (approve / promote / kill)      Streamlit dashboard (read)│
                         └──────┬──────────────────────────────────────────┬─────────────┘
                                │ approvals, risk-config edits             │ reads only
 ┌──────────────────────────────▼──────────────┐                ┌──────────▼─────────────┐
 │           TRADING DAEMON  (no LLM code)     │                │   STATE STORE          │
 │  Scheduler ─► Data refresh ─► Validator     │  read/write    │  SQLite (WAL): orders, │
 │      │                                      │◄──────────────►│  fills, positions,     │
 │      ▼                                      │                │  approvals, audit log, │
 │  Strategy Runner (registered, PROMOTED only)│                │  agent message bus,    │
 │      │ TargetPortfolio                      │                │  strategy registry     │
 │      ▼                                      │                │  Parquet + DuckDB:     │
 │  Order Generator ─► OrderIntents            │                │  market data, features,│
 │      ▼                                      │                │  backtest results      │
 │  RISK ENGINE (deterministic, pre-trade) ──X─┼─ reject+log    └──────────▲─────────────┘
 │      ▼                                      │                           │ read data,
 │  Approval Gate (manual mode)                │                           │ write messages
 │      ▼                                      │                ┌──────────┴─────────────┐
 │  OMS (idempotency, state machine)           │                │   AGENT WORKER(S)      │
 │      ▼                                      │                │  7 agents + ModelRouter│
 │  ExecutionAdapter ◄─ Sim | Replay | Paper   │                │  + BudgetManager       │
 │                     | OpenAlgo | Direct     │                │  + Human task queue    │
 │      ▼                                      │                └──────────┬─────────────┘
 │  Reconciler ◄─► broker positions/orders     │                           │
 │  Kill switch / halt monitor                 │              Ollama (local) │ optional APIs
 └─────────────────────────────────────────────┘                           ▼
                                                              Local LLM / Claude API / GPT API
 ┌─────────────────────────────────────────────┐
 │  RESEARCH (offline, separate CLI entrypoint)│
 │  Backtest engine · cost model · validation  │
 │  experiments/ sandbox (no creds, no network)│
 └─────────────────────────────────────────────┘
```

### 4.3 Proposed repository layout

```
quantsys/
  config/            settings.py (pydantic), defaults.yaml, costs_india.yaml,
                     risk_limits.yaml (operator-owned, hash-checked), secrets via env/keyring
  data/              sources/ (nse_bhavcopy, broker_history, index_constituents, corp_actions)
                     validate.py, adjust.py, universe.py (point-in-time), store.py
  features/          indicators.py, regime_features.py
  strategies/        base.py (Strategy protocol), s1_momentum.py, s2_trend_etf.py, …
  backtest/          engine.py (event-driven, daily), fills.py, costs.py, portfolio.py
  validation/        walk_forward.py, sensitivity.py, dsr.py, pbo.py, montecarlo.py,
                     bias_checks.py, report.py
  risk/              limits.py, engine.py, killswitch.py, reconcile.py
  execution/         interface.py, oms.py, approval.py,
                     adapters/ (sim.py, replay.py, paper.py, openalgo.py, <broker>.py)
  agents/            base.py, bus.py, router.py, budget.py, human_queue.py,
                     model_adapters/ (ollama.py, anthropic_api.py, openai_api.py, null.py),
                     quant_research.py, regime.py, strategy_dev.py, validation.py,
                     risk_auditor.py, live_market.py, performance.py
  monitoring/        logging.py (structured JSON), alerts.py, audit.py
  dashboard/         app.py (Streamlit, read-only)
  cli/               main.py (typer): data, backtest, validate, paper, live, approve, kill
experiments/         sandboxed agent-generated code (never imported by quantsys/)
research_notebook/   markdown notebook of hypotheses and results (agent + human)
tests/               unit/, integration/, property/ (hypothesis), fixtures/
docs/                DEVLOG.md, ASSUMPTIONS.md, phase reports
```

### 4.4 Technology choices

| Need | Choice | Reason / rejected alternatives |
|---|---|---|
| Language | Python 3.12 | Ecosystem, broker SDKs, OpenAlgo |
| Dataframes | pandas + NumPy; Polars for bulk bhavcopy ingestion if pandas is slow | Daily data for about 2,000 symbols over 20 years is small (< 50M rows) |
| Backtester | **Custom daily event-driven engine** (about 1–2k lines, fully tested) plus a vectorised fast path for parameter sweeps | Backtrader is largely unmaintained. LEAN is heavy, built around US data, and hard to fit to Indian costs and point-in-time universes. A custom engine makes STT/DP/stamp/T+1 modelling explicit and testable. vectorbt is optional for exploration only |
| Analytical store | Parquet files + DuckDB | Zero-ops, fast SQL over files, reproducible snapshots |
| Operational state | SQLite (WAL mode) | Transactional order state, idempotency keys, audit log; single writer (the daemon) |
| Scheduling | APScheduler inside the daemon (or OS cron) | No Celery or Redis needed |
| API | FastAPI **only** when the dashboard or another process needs to send commands. v1 uses the CLI plus shared SQLite | Avoid premature services |
| Dashboard | Streamlit (read-only) | Fast to build; no order entry from the UI in v1, except the kill switch |
| Local LLM | Ollama | Simple, OpenAI-compatible endpoint, runs on CPU or GPU |
| Validation | pydantic v2 for every message, config and order object | Schema enforcement at boundaries |
| Testing | pytest, hypothesis (property tests for risk/OMS), coverage gate ≥ 85% on risk/, execution/, backtest/costs | |
| Packaging | uv or pip-tools lockfile; Dockerfile optional (for VPS later) | Reproducible environment |
| VCS | Git; data snapshots are referenced by content hash, not committed | |

**Deployment:** start on the operator's own machine. Move to a small VPS with a static IP **only** when automated order placement is approved, because the SEBI retail-algo framework requires broker API orders to come from a registered static IP **[verify broker's implementation & date]**.

---

## 5. Multi-agent design and communication

### 5.1 What agents actually do

Most of the agents' work is **deterministic Python**. An LLM is used only where language is the task: summarising papers, drafting hypotheses, writing reports, classifying news headlines, and drafting experimental code. The table describes each agent.

| Agent | Deterministic core | LLM-assisted (optional) | Can write to | Cannot |
|---|---|---|---|---|
| 1 Quant Research | Maintains `research_notebook/` entries with `evidence_level ∈ {established, mixed, speculative}` and citations | Summarise papers or notes the human supplies; propose hypotheses as structured `Hypothesis` objects | notebook, bus | Edit strategies, run live code |
| 2 Market Regime | Computes features: NIFTY vs SMA200 and its slope, ADX(14), σ(20) percentile, India VIX percentile, breadth (% of universe > SMA50), drawdown from 52-week high. Rule-based classification with hysteresis into {Trend-Up, Trend-Down, Range, High-Vol}. Optional HMM as an *experiment* | Plain-English regime commentary | `RegimeState`, `SuspensionRecommendation` | Disable strategies directly; its recommendation goes to the operator, or to a pre-approved deterministic rule |
| 3 Strategy Development | Parameter grids, variant generation from templates | Draft new strategy code **into `experiments/` only** | experiments/, bus | Write to `quantsys/`, access credentials or network |
| 4 Backtest & Validation | Runs the backtest + validation pipeline and issues a `ValidationVerdict` (PASS/FAIL with reasons) | Report narrative | results store, bus | Change thresholds or promote strategies |
| 5 Risk Auditor | Static checks of strategy specs and backtest exposure: concentration, correlation of positions, sector, gap risk, stop distance vs ATR, limit-breach history | Narrative risk memo | `RiskReview` | Modify `risk_limits.yaml` or bypass the risk engine |
| 6 Live Market Analysis | Volatility and gap scanners, circuit-hit detection, event calendar (RBI policy, Budget, results) from approved sources | Headline classification (local model), alert summaries | `Alert`, `SuspensionRecommendation` | Place or cancel orders |
| 7 Performance & Improvement | Live vs backtest attribution, slippage and cost analysis, decay detection (rolling Sharpe vs the expected distribution), change log | Experiment proposals | `PerformanceReport`, `ExperimentProposal` | Change sizing; it is specifically forbidden from proposing higher risk after losses (enforced by a schema rule) |

### 5.2 Communication: typed messages over a SQLite bus

```python
class AgentMessage(BaseModel):
    id: UUID
    type: Literal["Hypothesis","StrategySpec","BacktestRequest","BacktestReport",
                  "ValidationVerdict","RiskReview","RegimeState","Alert",
                  "SuspensionRecommendation","PerformanceReport","ExperimentProposal",
                  "HumanTask"]
    sender: AgentId
    created_at: datetime            # IST, tz-aware
    correlation_id: UUID            # ties a hypothesis → spec → backtest → verdict chain
    payload: dict                   # validated against the per-type pydantic schema
    requires_human: bool
    model_used: str | None          # "none" for deterministic outputs
    status: Literal["new","claimed","done","failed","awaiting_ai","awaiting_human"]
```

- **Pattern:** a blackboard plus a work queue. Agents poll for message types they subscribe to and claim work atomically with `UPDATE … WHERE status='new'`.
- **Orchestrator:** a deterministic scheduler, not an LLM. Example cadence:
  - Regime agent: after close every day.
  - Live-market agent: every 15 minutes during market hours.
  - Performance agent: weekly.
  - Research and Strategy-Dev: on demand.
- **Strategy lifecycle (registry state machine):**
  `RESEARCH → CANDIDATE → VALIDATED → PAPER → LIVE_MANUAL → LIVE_AUTO`, with `SUSPENDED` and `RETIRED` reachable from any state.
  Every forward transition requires (a) the deterministic gate to pass (e.g. a `ValidationVerdict=PASS` for →VALIDATED, or N paper days with tracking error in bounds for →LIVE_MANUAL) **and** (b) a human `approve` CLI command, recorded in the audit log.
  Moving to `SUSPENDED` can be automatic (risk engine or pre-approved rules) or done by the human. It never requires an agent.

### 5.3 Permission enforcement

The rules are enforced by code, not by prompts:
- The agent worker runs as a separate process with **read-only** access to `risk_limits.yaml`, and with no broker credentials in its environment.
- The `experiments/` runner uses a subprocess with a scrubbed environment, a timeout, no network (where the OS allows it), and output limited to the results directory.
- The daemon loads strategies only from `quantsys/strategies/` and only those in a `PAPER` or `LIVE_*` registry state, verified by a code hash recorded at promotion.

---

## 6. AI model and cost strategy

### 6.1 What each option can and cannot do

| Option | Programmatic access? | Role in this system |
|---|---|---|
| Claude Free (claude.ai) | **No API.** Usage-limited, interactive only | **Human-supervised research.** The system exports a "research packet" (markdown: question, data summary, required JSON response shape); you paste it into Claude yourself and paste the answer back with `quantsys agents import-response`. No browser automation, scraping, or credential sharing |
| Claude Code | Interactive developer tool; usable under the terms of a paid subscription or with an API key | Building and reviewing **this codebase** under supervision. It is not a production runtime component |
| Local open-weight models (Ollama: e.g. Qwen-, Llama- or Gemma-family 7–14B) | Yes, local HTTP | Default for routine tasks: headline classification, summaries, JSON extraction, report drafting. Quality depends on hardware: about 8 GB VRAM or 16 GB RAM for 7–8B quantised models **[depends on your machine]** |
| Low-cost hosted APIs (small or fast tiers from various providers) | Yes, pay per token | Fallback when the local model fails schema validation or quality checks |
| Claude API / GPT API (premium tiers) | Yes, pay per token | Optional, budget-capped: paper review and code-review assistance. Never on the trading path |
| Small specialised models (e.g. a FinBERT-style sentiment classifier, scikit-learn classifiers) | Local | Cheap, deterministic-ish classification where an LLM is overkill |

### 6.2 Model router and budget manager

```
task(type, prompt, schema, priority)
   └─► Router: policy[type] = ordered chain, e.g.
         news_classify : [finbert_local, ollama_small, null]
         paper_summary : [ollama_medium, cheap_api, human_queue]
         code_draft    : [premium_api?, human_queue]       # opt-in only
   for each adapter in chain:
       if not adapter.available(): continue          # health check, circuit breaker
       if budget.would_exceed(adapter, est_tokens): continue
       resp = adapter.complete(prompt, schema, timeout)
       if schema.validate(resp) and quality_checks(resp): record_usage(); return resp
   → enqueue as awaiting_ai / awaiting_human; return None  (callers MUST handle None)
```

- **Interface:** `ModelAdapter.complete(messages, json_schema, max_tokens, timeout) -> ModelResult(text, parsed, tokens_in, tokens_out, cost_inr, latency_ms)`.
- **BudgetManager:**
  - Reads a price table from config. Prices are never hardcoded and are updated by the operator.
  - Enforces daily and monthly caps per adapter and in total (default **₹0**: paid APIs are off until enabled).
  - Writes every call to `ai_usage` (model, tokens, cost, task, success), which the dashboard shows.
- **Graceful degradation:** every agent function returns a deterministic result even when LLM output is missing. For example, the regime agent still emits `RegimeState` without commentary, and a news alert is emitted as "unclassified" so it errs toward caution.
- **Prompt-injection defence:** news and web text is treated as untrusted data. Model outputs are only ever parsed into constrained schemas and can never trigger actions directly.

**Expected recurring AI cost for v1: ₹0** (local models plus manual free-tier research). Paid APIs are an opt-in with a hard cap you choose.

---

## 7. Data source evaluation

| Source | Coverage | Cost | Survivorship-safe? | Reliability / terms | Use |
|---|---|---|---|---|---|
| **NSE bhavcopy archives** (daily, all traded securities) | EOD OHLCV and delivery data, many years | Free | **Yes**, if archived daily (it includes stocks later delisted) | Official, but download endpoints change and may block automated or cloud traffic. Fetch politely, cache locally, respect the site's terms **[verify current URL/format]** | **Primary EOD source** |
| NSE index constituent files and change announcements | Index membership over time | Free | Needed to reconstruct a point-in-time NIFTY 200 | Historic reconstruction is laborious; may need manual curation for early years | Universe construction |
| NSE corporate actions | Splits, bonuses, dividends | Free | n/a | Must be cross-checked | Price adjustment (we compute our own adjusted series) |
| Broker historical APIs (Zerodha Kite, Upstox, Fyers, Dhan, Angel SmartAPI, …) | Daily and intraday candles | Free to about ₹500–2,000/month depending on broker **[verify]** | Usually current symbols only, so **not** survivorship-safe | Rate-limited; good for recent intraday and for cross-validating bhavcopy | Validation and live |
| yfinance / unofficial scrapers | EOD | Free | No | Unofficial, adjustment errors, breaks without notice | Spot checks only, **never** the source of truth |
| Paid vendors (NSE-authorised: e.g. TrueData, Global Datafeeds) | Tick, intraday, and EOD with corporate actions | Paid | Varies | Licensed, reliable | Only if intraday research is approved later |
| India VIX, index levels, TRI | NSE | Free | n/a | — | Regime features, benchmarks |
| News / economic calendar | RBI, PIB, exchange announcements (official RSS/pages) | Free | n/a | Use only sources whose terms permit automated access | Live-market agent |

**Data validation checks (Phase B):**
- OHLC consistency (L ≤ O,C ≤ H)
- Non-negative volume
- Duplicate or missing sessions against the NSE trading calendar
- Price jumps over 20% without a corporate action, flagged
- Stale prices
- Symbol changes (ISIN-based identity, not ticker)
- Adjusted-versus-raw reconciliation
- Cross-source agreement within tolerance against a broker API

**Point-in-time:**
- Universe membership uses the as-of date.
- Corporate-action adjustments are applied only from the ex-date backward.
- No fundamental data is used in v1, because free point-in-time fundamentals are not reliably available.

---

## 8. Broker integration plan

### 8.1 OpenAlgo

OpenAlgo is an open-source, self-hosted (Python/Flask) API bridge that exposes a single REST and WebSocket interface over many Indian brokers. It includes an "analyzer" (sandbox) mode for testing order flow without real orders.

- **Use:** as **one** `ExecutionAdapter` implementation, not as a hard dependency, because it is an extra moving part.
- **Licence:** AGPL, so check obligations if you ever distribute the system.
- **Verification in Phase G:**
  - Broker list and order types supported for your broker
  - Paper/analyzer fidelity
  - Behaviour on token expiry
  - Rate limits
  - Latency
  - Error mapping
  - Whether it supports the SEBI algo-ID tagging your broker requires

### 8.2 Broker selection criteria

You should choose the broker, ideally one you already use. Compare the brokers on:

| Criterion | Why it matters |
|---|---|
| Free or cheap order API | Recurring cost against ₹1 L capital |
| Free historical data via the API | Cross-validation and live data |
| DP charge per sell | Largest fixed cost for small positions |
| Supported by OpenAlgo | Adapter reuse |
| Static IP registration process and algo-ID support | SEBI retail algo framework compliance |
| Token lifecycle (daily login, TOTP) | Operational burden. **Automating the TOTP or login may violate broker terms; v1 assumes a manual daily login** |
| Order types: LIMIT, SL, SL-M; GTT/OCO | Server-side stops reduce dependence on the system being up |

Brokers to evaluate **[verify current API pricing and terms]**: Zerodha (Kite Connect), Upstox, Fyers, Dhan, Angel One (SmartAPI), ICICI Direct (Breeze).

### 8.3 Execution interface

```python
class ExecutionAdapter(Protocol):
    mode: Literal["SIM","REPLAY","PAPER","LIVE"]
    def place_order(self, o: ValidatedOrder) -> BrokerOrderAck: ...   # idempotent on o.client_order_id
    def cancel_order(self, broker_order_id: str) -> None: ...
    def order_status(self, broker_order_id: str) -> OrderState: ...
    def positions(self) -> list[BrokerPosition]: ...
    def holdings(self) -> list[BrokerHolding]: ...
    def funds(self) -> Funds: ...
    def quote(self, symbols: list[str]) -> dict[str, Quote]: ...
    def health(self) -> Health: ...
```

`ValidatedOrder` can only be constructed by the risk engine: it uses a private constructor and carries the risk-check ID. The adapter therefore cannot receive an unchecked order.

### 8.4 Modes, in order of rollout

1. **Backtest:** daily event engine with a cost and fill model.
2. **Market replay:** the production daemon code, run against historical days with simulated time. This proves that the live code path equals the backtest logic.
3. **Paper:** live quotes from the broker, an internal fill simulator (pessimistic: limit fills only when trades occur through the price, plus slippage), and a full audit log. OpenAlgo analyzer mode is a secondary check.
4. **Live, manual approval:** the daemon creates the order list and nothing is sent until the operator runs `quantsys approve <batch>`. It expires after a configured time.
5. **Live, automated:** requires a separate config flag **and** a CLI arming command each session **and** a registry state of `LIVE_AUTO`. The default is off.

**SEBI retail algo framework (Feb 2025 circular, phased implementation through 2025–26) [verify all specifics with your broker]:**
- API access only through the broker.
- Orders tagged with an algo identifier.
- Static IP whitelisting for API order placement.
- Order rates above an exchange-set threshold (understood as 10 orders per second) require a registered algo.

This system's design rate is under 1 order per second with about 10–30 orders per month. It hard-limits itself well below the threshold.

---

## 9. Risk management specification

### 9.1 Principles

- The risk engine is deterministic, has no AI dependency, and is tested independently, including property-based tests.
- It sits between every order source and every adapter. The rule "no order without a `ValidatedOrder`" is enforced in the type system.
- **Fail closed:** if a check cannot be evaluated (missing price, stale data, reconciliation mismatch, unreadable config, clock skew), the order is rejected and the condition is raised as an alert.
- Limits come from `risk_limits.yaml`:
  - It is owned by the operator.
  - Its SHA-256 hash is stored in the audit log at every change, made through `quantsys risk set …`, which requires interactive confirmation.
  - The daemon refuses to start if the hash does not match the last recorded hash.
  - Agents have no write path to it.

### 9.2 Default limits for ₹1,00,000 (all configurable)

| Control | Default | Behaviour on breach |
|---|---|---|
| Max risk per trade (entry − stop) × qty | 0.75% of equity (₹750) | Reject the order; the strategy may resize down only |
| Max position value | 20% of equity | Reject |
| Max sector exposure | 35% of equity | Reject |
| Max open positions | 10 | Reject new entries |
| Max gross exposure | 100% of equity (no leverage, no MTF, no short selling, no F&O) | Reject |
| Max single order value | ₹25,000 | Reject |
| Max orders per day | 30 | Reject + alert |
| Max order rate | 1 per second (hard throttle) | Queue |
| Limit-price collar | Within ±1.0% of last traded price, and inside the exchange price band | Reject |
| Max daily loss (realised + MTM) | 2% of start-of-day equity | **Halt new entries for the day**; exits are still allowed |
| Max weekly loss | 4% of start-of-week equity | Halt new entries until the next week, plus a human review |
| Drawdown from equity peak | 10% → **halve** position sizes; 15% → **halt all new entries** until the human runs `quantsys risk reset` after review | Never auto-resumes |
| Stop-loss enforcement | Every position must have a stop. If a GTT/SL order is supported, a server-side stop is placed; otherwise the daemon checks at the close and exits at the next open | A position without a registered stop triggers an alert and an exit order is proposed |
| Duplicate order prevention | Deterministic `client_order_id = H(strategy, signal_date, symbol, side, target_qty)`; uniqueness constraint in SQLite; one in-flight order per symbol | The duplicate is rejected |
| Order validation | Symbol in universe and tradable (not suspended, not in a restricted list), quantity > 0 and an integer, side consistent with position (no accidental short), price fresh (< N seconds old), market open | Reject |
| Broker reconciliation | At startup, before any order batch, every 15 minutes, and at end of day: internal positions and holdings vs broker | Any mismatch → **trading halt** + alert; the human resolves it |
| Data staleness | Signal data must be from the latest completed session; quotes < 10 s old | Reject |
| Trading halt | Persistent flag in the state DB, set by any breach. It blocks new entries and is cleared only by the human | — |
| **Emergency kill switch** | `quantsys kill` (CLI), a dashboard button, or a `KILL` file in the run directory. It cancels all open orders, blocks all new orders (including exits) until cleared, and optionally runs `--flatten` with explicit confirmation | Logged; requires `quantsys unkill` with a reason |
| Dead-man / heartbeat | If the daemon misses its heartbeat, nothing new is sent. Server-side stops (if used) protect existing positions | Alert |
| No-martingale rule | Position size is a function of equity and volatility only. Loss streaks can only *reduce* size | Enforced in the sizing function and tested |

### 9.3 Test plan for the risk engine

- Unit tests for every rule at the boundary: exactly at the limit, just above, just below.
- Property tests: for random sequences of orders and fills, the resulting state never violates the invariants.
- Fault injection:
  - stale quote
  - DB locked
  - broker timeout returning a later fill
  - duplicate fill message
  - partial fills
  - process killed mid-order, then restart and reconcile
- A replay of historical crash days (for example March 2020, June 2024 election-result day) through the full daemon in REPLAY mode.

---

## 10. Backtesting and validation protocol (Phase C–D)

- **Cost model (`costs_india.yaml`, versioned by effective date)** **[verify all rates]**:
  - Brokerage (broker-specific)
  - STT (delivery 0.1% buy and sell; intraday 0.025% sell)
  - Exchange transaction charge
  - SEBI fee
  - Stamp duty (0.015% buy for delivery)
  - 18% GST on brokerage and transaction charges
  - DP charge per scrip per sell day
- **Worked example:** a ₹20,000 delivery round trip at ₹0 brokerage costs about ₹60 (0.30%) before slippage, and about 0.4–0.5% with slippage. Monthly full turnover therefore costs about 5–6% a year, which is why S1 has a turnover buffer.
- **Slippage:** a base of 5–10 bps plus a spread proxy. The spread proxy uses the high-low range (Corwin-Schultz) where quotes are unavailable. Stressed runs use 2× and 3× slippage.
- **Fills:**
  - Next-day open for daily signals.
  - Limit orders fill only if the day's range trades through the price.
  - Participation capped at 1% of the day's volume.
  - Circuit-locked days produce no fill.
- **Taxes:** reported separately (STCG 20% and LTCG 12.5% above the exemption, based on holding period) **[verify current rates and your tax status]**. Results are shown before and after tax.
- **Splits:**
  - Development period about 2010–2019.
  - Walk-forward with rolling 5-year train / 1-year test windows.
  - Final holdout 2023–2026, untouched until a strategy is frozen, and used **once**.
  - Regime coverage: 2011 sideways, 2015–16 correction, 2018–19 midcap crash, 2020 COVID crash and rebound, 2022 rate cycle, 2024 elections, 2024–25 correction.
- **Overfitting controls:**
  - Every trial is logged (trial count feeds into the Deflated Sharpe Ratio).
  - Probability of Backtest Overfitting (CSCV).
  - Parameter sensitivity heatmaps: the strategy must sit on a plateau, not a spike.
  - Placebo tests with randomised entry dates.
  - Bias checks: an automated look-ahead test that shifts features by +1 day and requires results to collapse, and a universe check confirming that delisted names appear.
- **Metrics reported:**
  - Gross and net return
  - CAGR
  - Profit factor
  - Win rate
  - Average win and average loss
  - Expectancy per trade
  - Sharpe and Sortino ratios
  - Max drawdown and recovery time
  - Number of trades
  - Exposure
  - Turnover
  - Skewness, kurtosis, 95% CVaR
  - Per-regime breakdown
  - Benchmark-relative alpha, beta and information ratio
  - The Monte Carlo target and risk probabilities from §1.1
- **Acceptance gates (proposed; you approve the final numbers):**

| Gate | Threshold |
|---|---|
| Net out-of-sample (walk-forward) Sharpe | ≥ 0.7, and > benchmark Sharpe |
| Deflated Sharpe Ratio probability | ≥ 0.90 |
| PBO | ≤ 0.30 |
| Max drawdown (out-of-sample) | ≤ 25% |
| Number of out-of-sample trades | ≥ 100 (S2 is exempt but flagged as low power) |
| Survives 2× slippage | Net Sharpe stays > 0.4 |
| Parameter neighbourhood | ±20% parameter changes keep Sharpe within 30% of the optimum |
| Regime robustness | Positive net expectancy in at least 2 of 3 non-crash regimes |
| Final holdout | Not worse than the lower 10th percentile of the walk-forward distribution |

---

## 11. Development roadmap

Every phase delivers:
- a plan
- code
- unit and integration tests
- an `ASSUMPTIONS.md` update
- a security review
- a `DEVLOG.md` entry
- a list of unresolved risks

A module is not marked complete until its tests pass in CI.

| Phase | Scope | Exit criteria |
|---|---|---|
| **A** (this doc) | Feasibility, architecture | Your approval, plus answers to §13 |
| **B** Data | Bhavcopy ingest, NSE calendar, ISIN symbol master, corporate-action adjustment, point-in-time NIFTY 100/200 universe, validation suite, DuckDB views, snapshot hashing | Validation report; reproducible rebuild from raw files gives an identical hash; a known split or bonus is adjusted correctly; delisted names are present |
| **C** Backtest + baselines | Cost model, fill model, event engine, S1–S4, benchmarks, report generator | Engine tests (hand-computed P&L, cost totals, T+1, gaps); a replay matches the vectorised path; S1–S4 gross and net results produced |
| **D** Validation + selection | Walk-forward, DSR, PBO, sensitivity, Monte Carlo, regime breakdown; ML experiment last | Written verdict per strategy (PASS/FAIL with evidence) and the honest target-gap report. **If nothing passes, the project stops here for live trading**, and the recommendation becomes ETF investing plus continued research |
| **E** Risk engine | §9 in full, with property and fault-injection tests | 100% rule coverage; all fault scenarios fail closed |
| **F** Agents + model adapters | Message bus, router, budget manager, human queue, 7 agents (deterministic cores first, LLM add-ons second), Ollama adapter, null adapter, optional API adapters | All agent workflows run with **every** model disabled; budget caps enforced in tests |
| **G** Execution | OMS, sim, replay, paper adapter, OpenAlgo and/or direct broker adapter, reconciliation, approval CLI | Paper trading for **≥ 3 months and ≥ 30 orders**; zero unreconciled mismatches; duplicate-order tests pass; paper vs backtest tracking error within the agreed band |
| **H** Dashboard + monitoring | Streamlit pages per §12, structured logs, alerts (email or Telegram) | Each metric cross-checked against the DB; mode labels (SIM/PAPER/LIVE) are unmistakable |
| **I** Controlled live | Live manual approval with **₹25k of the ₹1 L** first, then scale in steps after each review; automated mode only after ≥ 2 months of clean manual operation | Production acceptance criteria in §13 all met and signed off by you |

---

## 12. Dashboard specification (Phase H)

The dashboard has these pages:
- Overview
- Positions
- Strategies
- Risk
- Execution
- Agents & AI
- Backtest vs Live

They show:
- Starting capital, current equity, available cash
- Daily and monthly P&L
- Open positions with their stops
- Active strategies and their lifecycle states
- Win rate, profit factor, drawdown
- Risk utilisation, as a bar for each limit
- Halt and kill status
- Broker connectivity and token expiry
- Execution errors and rejects
- Agent activity feed
- AI usage and cost (by model, by task, against budget)
- Backtest vs paper vs live equity curves and slippage

Every number carries a **mode badge**: SIMULATED, PAPER or LIVE. Data from different modes is stored in separate tables and never mixed in one aggregate.

---

## 13. Known limitations and open risks

1. **The 20%/month target is very unlikely to be achieved** by any strategy that passes validation. The project is valuable as research and capital-preserving trading, not as a wealth machine.
2. **Small capital:** whole-share rounding, fixed DP charges, and limited diversification (only 8–10 names).
3. **Data:** free sources need careful engineering. Reconstructing point-in-time index membership before about 2010 may be incomplete. There is no point-in-time fundamental data in v1. NSE endpoints may block automated or cloud traffic.
4. **Regulation and costs change frequently** (F&O rules, STT, the algo framework, static IP). Configuration is versioned by date, but backtests always reflect *today's* assumptions only approximately.
5. **Statistical power is low** at a monthly rebalance frequency. Fifteen years gives about 180 rebalances, so confidence intervals on Sharpe will be wide.
6. **Regime change and alpha decay:** past momentum premia may not persist, especially as factor ETFs grow.
7. **Operational:** daily broker login, a single-machine failure point, and broker API outages on volatile days.
8. **LLM limitations:** hallucination, fabricated citations (so the research agent must cite only sources the human provides or verifies), and limited local-model quality. None of these can affect orders, by design.
9. **Taxes:** short holding periods attract STCG. Intraday would be speculative business income. Consult a tax professional.
10. **This cloud environment** cannot hold broker credentials or run the live daemon. Implementation and testing happen here; paper and live operation happen on your machine or a VPS.
11. **Repository fit:** this repository (`agency-agent`) is a catalogue of agent persona files, and its CI fails on any new top-level directory. I recommend a **new dedicated repository** for the trading system (see the open questions).

---

## 14. Production acceptance criteria

The system is complete only when **all** of the following hold and are evidenced in `docs/`:

1. Backtests are reproducible: same data snapshot hash + same code commit + same config gives byte-identical results.
2. Strategy validation is documented: walk-forward, DSR, PBO, sensitivity and holdout, with a PASS/FAIL verdict for each strategy.
3. All transaction costs, slippage and taxes are included, and the cost model is unit-tested against broker contract notes from real or paper trades.
4. The risk engine passes its independent test suite (unit, property and fault-injection) and rejects AI- or strategy-originated orders that breach limits.
5. The broker adapter is tested against a mock and against paper/analyzer mode, including token-expiry, timeout and partial-fill cases.
6. Duplicate orders are proven impossible under retries and restarts (tests).
7. Position reconciliation detects injected mismatches and halts trading.
8. System failure causes safe behaviour: crash, network loss, DB lock or stale data each lead to no new orders and an alert.
9. Disabling every AI model and API leaves signal generation, risk, execution and the dashboard working (integration test).
10. Credentials are never in code, git, logs or agent processes. They are stored in the OS keyring or an environment file excluded from git, and a secret-scanning pre-commit hook is in place.
11. Paper trading produces an append-only audit log in which every order traces back to its signal, risk check, approval and fill.
12. Live execution requires explicit activation (config flag + per-session arming + registry state) and is off by default.
13. At least 3 months of paper trading, with tracking against the backtest within the agreed tolerance.

---

## 15. Decisions needed from you before Phase B

1. **Repository:** create a new private repository (recommended, e.g. `quantsys-india`), or use a single subfolder here? Using this repository needs a CI exclusion change.
2. **Broker:** which broker account do you have, or prefer? This decides the data API, the DP charge, and whether OpenAlgo is in the loop.
3. **Hardware:** your machine's RAM and GPU. This decides the feasible local model size.
4. **Paid budget:** monthly ceiling for data and AI APIs (default ₹0).
5. **Strategy scope:** approve S1 (primary) + S2 + S3/S4 as controls, long-only cash equities and ETFs, and no F&O in v1?
6. **Risk defaults:** approve or adjust the §9.2 limits and the §10 acceptance gates.
7. **Time commitment:** are you able to do a daily broker login and a review of the order batch in manual-approval mode?
