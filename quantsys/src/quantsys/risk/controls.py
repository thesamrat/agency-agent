"""Operator controls: limit acceptance, kill switch, halts, live arming.

These functions are called from the CLI by a human. Agents never call them (agent code
does not import this module; a test enforces that).
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

from quantsys.execution.store import StateStore
from quantsys.risk.engine import LimitsNotAccepted, RiskLimits

LIVE_ENV = "QUANTSYS_LIVE_ENABLED"
ARM_PHRASE = "I UNDERSTAND THIS SENDS REAL ORDERS"


def accept_limits(store: StateStore, path: Path | None, actor: str, reason: str) -> str:
    if not reason.strip():
        raise ValueError("a reason is required")
    limits, h = RiskLimits.load(path)
    store.set_flag("risk_limits_hash", h, reason, actor)
    store.audit(actor, "risk_limits_accepted", {"hash": h, "limits": limits.model_dump()})
    return h


def load_verified_limits(store: StateStore, path: Path | None = None) -> RiskLimits:
    limits, h = RiskLimits.load(path)
    accepted = store.get_flag("risk_limits_hash")
    if accepted != h:
        raise LimitsNotAccepted(
            "risk_limits.yaml differs from the accepted version (or none accepted). Review it, then run "
            "`quantsys risk accept-limits --reason ...`")
    return limits


def kill_file(data_root: Path) -> Path:
    return Path(data_root) / "KILL"


def kill_active(store: StateStore, data_root: Path | None = None) -> bool:
    return store.get_flag("kill") == "1" or (data_root is not None and kill_file(data_root).exists())


def set_kill(store: StateStore, on: bool, actor: str, reason: str) -> None:
    if not reason.strip():
        raise ValueError("a reason is required")
    store.set_flag("kill", "1" if on else "0", reason, actor)


def halted(store: StateStore) -> bool:
    return store.get_flag("halted") == "1"


def set_halt(store: StateStore, on: bool, actor: str, reason: str) -> None:
    store.set_flag("halted", "1" if on else "0", reason, actor)


def arm_live(store: StateStore, phrase: str, actor: str, today: dt.date | None = None) -> None:
    if phrase != ARM_PHRASE:
        raise PermissionError("arming phrase does not match")
    if os.environ.get(LIVE_ENV) != "1":
        raise PermissionError(f"set {LIVE_ENV}=1 in the environment to enable live trading")
    store.set_flag("live_armed", str(today or dt.date.today()), "armed for today's session", actor)


def live_allowed(store: StateStore, today: dt.date | None = None) -> tuple[bool, str]:
    if os.environ.get(LIVE_ENV) != "1":
        return False, f"{LIVE_ENV} is not 1"
    if store.get_flag("live_armed") != str(today or dt.date.today()):
        return False, "live trading not armed for today (`quantsys live arm`)"
    if kill_active(store):
        return False, "kill switch active"
    return True, "ok"
