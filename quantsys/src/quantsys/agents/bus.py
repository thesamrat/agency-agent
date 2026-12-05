"""Typed agent messages over the SQLite state store (blackboard + work queue)."""

from __future__ import annotations

import json
import uuid
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

from quantsys.execution.store import StateStore, now_ts

MessageType = Literal["Hypothesis", "RegimeState", "MarketAnalysis", "Opportunity", "RiskReview", "Alert",
                      "SuspensionRecommendation", "PerformanceReport", "ExperimentProposal",
                      "ValidationVerdict", "HumanTask"]


class AgentMessage(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    type: MessageType
    sender: str
    correlation_id: str | None = None
    payload: dict = Field(default_factory=dict)
    requires_human: bool = False
    model_used: str = "none"
    status: Literal["new", "claimed", "done", "failed", "awaiting_ai", "awaiting_human"] = "new"


class MessageBus:
    def __init__(self, store: StateStore):
        self.store = store

    def publish(self, msg: AgentMessage) -> str:
        self.store.conn.execute(
            "INSERT INTO agent_messages(id, ts, type, sender, correlation_id, payload, requires_human, model_used, "
            "status) VALUES (?,?,?,?,?,?,?,?,?)",
            (msg.id, now_ts(), msg.type, msg.sender, msg.correlation_id,
             json.dumps(msg.payload, default=str, sort_keys=True), int(msg.requires_human), msg.model_used,
             msg.status))
        return msg.id

    def claim(self, msg_type: str) -> AgentMessage | None:
        """Atomically claim the oldest new message of a type."""
        with self.store.tx() as c:
            r = c.execute("SELECT * FROM agent_messages WHERE type=? AND status='new' ORDER BY ts, id LIMIT 1",
                          (msg_type,)).fetchone()
            if r is None:
                return None
            c.execute("UPDATE agent_messages SET status='claimed' WHERE id=?", (r["id"],))
        return self._row(r, status="claimed")

    def set_status(self, msg_id: str, status: str) -> None:
        self.store.conn.execute("UPDATE agent_messages SET status=? WHERE id=?", (status, msg_id))

    def messages(self, msg_type: str | None = None, status: str | None = None, limit: int = 200) -> pd.DataFrame:
        q, p = "SELECT * FROM agent_messages WHERE 1=1", []
        if msg_type:
            q += " AND type=?"
            p.append(msg_type)
        if status:
            q += " AND status=?"
            p.append(status)
        return pd.read_sql_query(q + " ORDER BY ts DESC LIMIT ?", self.store.conn, params=[*p, limit])

    @staticmethod
    def _row(r, **override) -> AgentMessage:
        d = dict(r)
        d.update(override)
        return AgentMessage(id=d["id"], type=d["type"], sender=d["sender"], correlation_id=d["correlation_id"],
                            payload=json.loads(d["payload"]), requires_human=bool(d["requires_human"]),
                            model_used=d["model_used"], status=d["status"])
