"""Model-independent LLM access with fallback chains and a hard budget.

Design rules (Phase A, section 6):
* Nothing in the trading path depends on a model. Every caller must handle ``None``.
* Local models (Ollama) first; paid APIs only if configured *and* within budget.
* Prices are configuration, never hard-coded. Default monthly paid budget is 0.
* API keys are read from environment variables at call time; never stored or logged.
* No consumer-account automation: free chat tiers are used by a human via exported
  research packets (``HumanTask`` messages), never by scripts.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

import yaml

from quantsys.agents.bus import AgentMessage, MessageBus
from quantsys.execution.store import StateStore

DEFAULT_AGENTS_FILE = Path(__file__).resolve().parents[3] / "config" / "agents.yaml"


@dataclass
class ModelResult:
    text: str
    adapter: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_inr: float = 0.0
    latency_ms: int = 0
    parsed: dict | None = None


class ModelAdapter(Protocol):
    name: str
    model: str
    paid: bool

    def available(self) -> bool: ...
    def estimate_cost(self, prompt_chars: int, max_tokens: int) -> float: ...
    def complete(self, system: str, prompt: str, max_tokens: int, timeout: float) -> ModelResult: ...


class NullAdapter:
    name, model, paid = "null", "none", False

    def available(self) -> bool:
        return False

    def estimate_cost(self, prompt_chars, max_tokens):
        return 0.0

    def complete(self, system, prompt, max_tokens, timeout):
        raise RuntimeError("no model configured")


@dataclass
class _Priced:
    inr_per_mtok_in: float = 0.0
    inr_per_mtok_out: float = 0.0

    def cost(self, tin: int, tout: int) -> float:
        return tin / 1e6 * self.inr_per_mtok_in + tout / 1e6 * self.inr_per_mtok_out

    def estimate_cost(self, prompt_chars: int, max_tokens: int) -> float:
        return self.cost(prompt_chars // 4 + 1, max_tokens)


class OllamaAdapter(_Priced):
    paid = False

    def __init__(self, model: str = "qwen2.5:7b-instruct", base_url: str = "http://127.0.0.1:11434", session=None):
        super().__init__()
        if session is None:
            import requests

            session = requests.Session()
        self.name, self.model, self.base, self.session = "ollama", model, base_url.rstrip("/"), session

    def available(self) -> bool:
        try:
            r = self.session.get(f"{self.base}/api/tags", timeout=2)
            return r.status_code == 200 and any(m.get("name", "").startswith(self.model.split(":")[0])
                                                for m in r.json().get("models", []))
        except Exception:
            return False

    def complete(self, system, prompt, max_tokens, timeout):
        t = time.monotonic()
        r = self.session.post(f"{self.base}/api/chat", timeout=timeout, json={
            "model": self.model, "stream": False, "options": {"num_predict": max_tokens, "temperature": 0.2},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        r.raise_for_status()
        d = r.json()
        return ModelResult(d["message"]["content"], self.name, self.model, d.get("prompt_eval_count", 0),
                           d.get("eval_count", 0), 0.0, int((time.monotonic() - t) * 1000))


class OpenAICompatibleAdapter(_Priced):
    """Any provider exposing an OpenAI-style /chat/completions endpoint."""
    paid = True

    def __init__(self, name: str, model: str, base_url: str, api_key_env: str, inr_per_mtok_in: float,
                 inr_per_mtok_out: float, session=None):
        super().__init__(inr_per_mtok_in, inr_per_mtok_out)
        if session is None:
            import requests

            session = requests.Session()
        self.name, self.model, self.base, self.key_env, self.session = name, model, base_url.rstrip("/"), api_key_env, session

    def available(self) -> bool:
        return bool(os.environ.get(self.key_env)) and bool(self.model)

    def complete(self, system, prompt, max_tokens, timeout):
        t = time.monotonic()
        r = self.session.post(f"{self.base}/chat/completions", timeout=timeout,
                              headers={"Authorization": f"Bearer {os.environ[self.key_env]}"},
                              json={"model": self.model, "max_tokens": max_tokens, "temperature": 0.2,
                                    "messages": [{"role": "system", "content": system},
                                                 {"role": "user", "content": prompt}]})
        r.raise_for_status()
        d = r.json()
        u = d.get("usage", {})
        tin, tout = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        return ModelResult(d["choices"][0]["message"]["content"], self.name, self.model, tin, tout,
                           self.cost(tin, tout), int((time.monotonic() - t) * 1000))


class AnthropicAdapter(_Priced):
    """Claude via the Anthropic Messages API (requires an API key; a consumer chat
    subscription does not provide one)."""
    paid = True

    def __init__(self, model: str, inr_per_mtok_in: float, inr_per_mtok_out: float,
                 api_key_env: str = "ANTHROPIC_API_KEY", base_url: str = "https://api.anthropic.com", session=None):
        super().__init__(inr_per_mtok_in, inr_per_mtok_out)
        if session is None:
            import requests

            session = requests.Session()
        self.name, self.model, self.key_env, self.base, self.session = "anthropic", model, api_key_env, base_url, session

    def available(self) -> bool:
        return bool(os.environ.get(self.key_env)) and bool(self.model)

    def complete(self, system, prompt, max_tokens, timeout):
        t = time.monotonic()
        r = self.session.post(f"{self.base}/v1/messages", timeout=timeout,
                              headers={"x-api-key": os.environ[self.key_env], "anthropic-version": "2023-06-01"},
                              json={"model": self.model, "max_tokens": max_tokens, "system": system,
                                    "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        d = r.json()
        text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
        u = d.get("usage", {})
        tin, tout = u.get("input_tokens", 0), u.get("output_tokens", 0)
        return ModelResult(text, self.name, self.model, tin, tout, self.cost(tin, tout),
                           int((time.monotonic() - t) * 1000))


@dataclass
class Budget:
    monthly_inr: float = 0.0
    daily_inr: float = 0.0


class BudgetManager:
    def __init__(self, store: StateStore, budget: Budget):
        self.store, self.budget = store, budget

    def allows(self, adapter: ModelAdapter, est_cost: float, now: dt.datetime | None = None) -> bool:
        if not adapter.paid:
            return True
        now = now or dt.datetime.now(dt.timezone.utc)
        month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        day = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        return (self.store.ai_spend(month) + est_cost <= self.budget.monthly_inr
                and self.store.ai_spend(day) + est_cost <= self.budget.daily_inr)


@dataclass
class ModelRouter:
    store: StateStore
    chains: dict[str, list[ModelAdapter]]
    budget: BudgetManager
    timeout: float = 60.0
    fallback_to_human: bool = True
    log: list[str] = field(default_factory=list)

    def run(self, task: str, system: str, prompt: str, max_tokens: int = 600,
            validate: Callable[[str], bool] | None = None) -> ModelResult | None:
        for a in self.chains.get(task, []):
            if not a.available():
                self.log.append(f"{a.name}: unavailable")
                continue
            est = a.estimate_cost(len(system) + len(prompt), max_tokens)
            if not self.budget.allows(a, est):
                self.log.append(f"{a.name}: over budget")
                continue
            try:
                res = a.complete(system, prompt, max_tokens, self.timeout)
            except Exception as e:
                self.store.record_ai_usage(adapter=a.name, model=a.model, task=task, tokens_in=0, tokens_out=0,
                                           cost_inr=0.0, ok=0, error=type(e).__name__)
                self.log.append(f"{a.name}: error {type(e).__name__}")
                continue
            ok = validate(res.text) if validate else True
            self.store.record_ai_usage(adapter=a.name, model=a.model, task=task, tokens_in=res.tokens_in,
                                       tokens_out=res.tokens_out, cost_inr=res.cost_inr, ok=int(ok),
                                       error=None if ok else "failed validation")
            if ok:
                return res
            self.log.append(f"{a.name}: output failed validation")
        if self.fallback_to_human:
            MessageBus(self.store).publish(AgentMessage(
                type="HumanTask", sender="model_router", requires_human=True, status="awaiting_human",
                payload={"task": task, "system": system, "prompt": prompt,
                         "instructions": "Optional: paste into a chat assistant you use, review the answer, "
                                         "and record it with `quantsys agents import-response`."}))
        return None


def load_router(store: StateStore, path: Path | None = None) -> ModelRouter:
    """Build a router from ``config/agents.yaml``. Missing or empty config -> no models."""
    path = Path(path) if path else DEFAULT_AGENTS_FILE
    cfg = yaml.safe_load(path.read_text()) if path.exists() else {}
    cfg = cfg or {}
    adapters: dict[str, ModelAdapter] = {"null": NullAdapter()}
    for name, a in (cfg.get("adapters") or {}).items():
        kind = a.get("kind")
        if kind == "ollama":
            adapters[name] = OllamaAdapter(a.get("model", "qwen2.5:7b-instruct"), a.get("base_url", "http://127.0.0.1:11434"))
        elif kind == "openai_compatible":
            adapters[name] = OpenAICompatibleAdapter(name, a.get("model", ""), a["base_url"], a["api_key_env"],
                                                     float(a.get("inr_per_mtok_in", 0)), float(a.get("inr_per_mtok_out", 0)))
        elif kind == "anthropic":
            adapters[name] = AnthropicAdapter(a.get("model", ""), float(a.get("inr_per_mtok_in", 0)),
                                              float(a.get("inr_per_mtok_out", 0)), a.get("api_key_env", "ANTHROPIC_API_KEY"))
    chains = {task: [adapters[n] for n in names if n in adapters] for task, names in (cfg.get("chains") or {}).items()}
    b = cfg.get("budget") or {}
    return ModelRouter(store, chains, BudgetManager(store, Budget(float(b.get("monthly_inr", 0)), float(b.get("daily_inr", 0)))),
                       fallback_to_human=bool(cfg.get("fallback_to_human", False)))


def facts_only_validator(facts: dict) -> Callable[[str], bool]:
    """Reject commentary that promises returns or invents tickers not in the facts."""
    banned = ("guarantee", "sure shot", "risk-free", "cannot lose", "100% ")
    known = {str(s).upper() for s in facts.get("symbols", [])}

    def ok(text: str) -> bool:
        low = text.lower()
        if any(b in low for b in banned) or not text.strip():
            return False
        import re

        tickers = set(re.findall(r"\b[A-Z][A-Z0-9&-]{2,}\b", text))
        unknown = {t for t in tickers if t not in known and t not in ALLOWED_WORDS}
        return len(unknown) <= 2
    return ok


ALLOWED_WORDS = {"NIFTY", "NSE", "BSE", "ATR", "RSI", "SMA", "DMA", "ETF", "INR", "TREND_UP", "TREND_DOWN",
                 "HIGH_VOL", "RANGE", "TOP_N", "WATCH", "SETUP", "BREAKOUT", "NEW_HIGH", "SYNTHETIC", "PAPER",
                 "LIVE", "VIX", "RBI", "GDP", "CPI", "AND", "THE", "FOR", "NOT"}


def dumps_facts(facts: dict) -> str:
    return json.dumps(facts, default=str, indent=1)[:12_000]
