"""Strategy lifecycle (Phase A s.5.2): RESEARCH -> PAPER -> VALIDATED -> LIVE_MANUAL -> LIVE_AUTO,
with SUSPENDED / RETIRED reachable from anywhere. Promotions are human CLI actions and
must also pass deterministic gates; agents cannot call this module (test-enforced)."""

from __future__ import annotations

import json
from pathlib import Path

from quantsys.execution.store import StateStore

STATES = ("RESEARCH", "PAPER", "VALIDATED", "LIVE_MANUAL", "LIVE_AUTO", "SUSPENDED", "RETIRED")
TRADES_IN = {"PAPER": {"PAPER", "VALIDATED", "LIVE_MANUAL", "LIVE_AUTO"}, "LIVE": {"LIVE_MANUAL", "LIVE_AUTO"}}
MIN_PAPER_SESSIONS = 60
MIN_LIVE_MANUAL_SESSIONS = 40


class PromotionRefused(Exception):
    pass


def _verdict(path: str | None) -> dict:
    if not path or not Path(path).exists():
        raise PromotionRefused("a passing validation verdict JSON is required (`quantsys validate` writes one under reports/validation/; pass it with --verdict)")
    v = json.loads(Path(path).read_text())
    if not v.get("passed"):
        raise PromotionRefused(f"verdict for {v.get('strategy')} did not pass validation")
    if v.get("synthetic"):
        raise PromotionRefused("verdict was produced on synthetic data")
    return v


def promote(store: StateStore, name: str, to: str, actor: str, reason: str, params: dict | None = None,
            verdict_path: str | None = None) -> None:
    if to not in STATES:
        raise PromotionRefused(f"unknown state {to}")
    if not reason.strip():
        raise PromotionRefused("a reason is required")
    cur = store.strategy(name)
    params = params if params is not None else (json.loads(cur["params"]) if cur else {})
    state = cur["state"] if cur else "RESEARCH"
    vpath = verdict_path or (cur["verdict_path"] if cur else None)
    if to in ("VALIDATED", "LIVE_MANUAL", "LIVE_AUTO"):
        v = _verdict(vpath)
        if v.get("strategy") != name:
            raise PromotionRefused("verdict is for a different strategy")
    if to == "LIVE_MANUAL":
        if state not in ("PAPER", "VALIDATED"):
            raise PromotionRefused(f"LIVE_MANUAL requires PAPER/VALIDATED first (now {state})")
        n = len(store.equity_curve("PAPER"))
        if n < MIN_PAPER_SESSIONS:
            raise PromotionRefused(f"needs >= {MIN_PAPER_SESSIONS} paper sessions (have {n})")
    if to == "LIVE_AUTO":
        if state != "LIVE_MANUAL":
            raise PromotionRefused("LIVE_AUTO requires LIVE_MANUAL first")
        n = len(store.equity_curve("LIVE"))
        if n < MIN_LIVE_MANUAL_SESSIONS:
            raise PromotionRefused(f"needs >= {MIN_LIVE_MANUAL_SESSIONS} live-manual sessions (have {n})")
    store.set_strategy(name, to, params, actor, reason, vpath)


def can_trade(store: StateStore, name: str, mode: str) -> tuple[bool, str]:
    cur = store.strategy(name)
    if cur is None:
        return False, f"{name} is not registered (`quantsys strategy promote {name} --to PAPER`)"
    if cur["state"] not in TRADES_IN[mode]:
        return False, f"{name} is {cur['state']}; {mode} trading needs one of {sorted(TRADES_IN[mode])}"
    return True, "ok"
