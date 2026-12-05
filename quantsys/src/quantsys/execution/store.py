"""Operational state in SQLite (WAL). Paper and live data are separated by ``mode``.

The audit table is append-only by convention: the code never updates or deletes rows.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from quantsys.backtest.portfolio import Position

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT NOT NULL,
    event TEXT NOT NULL, payload TEXT);
CREATE TABLE IF NOT EXISTS flags(name TEXT PRIMARY KEY, value TEXT, reason TEXT, actor TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS orders(client_order_id TEXT PRIMARY KEY, mode TEXT NOT NULL, batch_id TEXT,
    created_ts TEXT, signal_date TEXT, strategy TEXT, security_id TEXT, symbol TEXT, side TEXT, qty INTEGER,
    limit_price REAL, stop_price REAL, reference_price REAL, kind TEXT, reason TEXT, status TEXT,
    risk_notes TEXT, broker_order_id TEXT, filled_qty INTEGER DEFAULT 0, avg_fill_price REAL, updated_ts TEXT);
CREATE TABLE IF NOT EXISTS fills(id INTEGER PRIMARY KEY AUTOINCREMENT, client_order_id TEXT, mode TEXT,
    date TEXT, ts TEXT, security_id TEXT, symbol TEXT, side TEXT, qty INTEGER, price REAL, reference_open REAL,
    costs REAL);
CREATE TABLE IF NOT EXISTS positions(mode TEXT, security_id TEXT, symbol TEXT, data TEXT,
    PRIMARY KEY(mode, security_id));
CREATE TABLE IF NOT EXISTS accounts(mode TEXT PRIMARY KEY, initial REAL, cash REAL, peak_equity REAL,
    sod_equity REAL, sow_equity REAL, last_date TEXT, last_equity REAL);
CREATE TABLE IF NOT EXISTS equity(mode TEXT, date TEXT, equity REAL, cash REAL, exposure REAL,
    PRIMARY KEY(mode, date));
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT, security_id TEXT, symbol TEXT,
    entry_date TEXT, exit_date TEXT, entry_price REAL, exit_price REAL, pnl REAL, ret REAL, exit_reason TEXT);
CREATE TABLE IF NOT EXISTS strategies(name TEXT PRIMARY KEY, state TEXT, params TEXT, verdict_path TEXT,
    approved_by TEXT, reason TEXT, updated_ts TEXT);
CREATE TABLE IF NOT EXISTS ai_usage(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, adapter TEXT, model TEXT,
    task TEXT, tokens_in INTEGER, tokens_out INTEGER, cost_inr REAL, ok INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS agent_messages(id TEXT PRIMARY KEY, ts TEXT, type TEXT, sender TEXT,
    correlation_id TEXT, payload TEXT, requires_human INTEGER, model_used TEXT, status TEXT);
"""

MODES = ("PAPER", "LIVE")


class DuplicateOrder(Exception):
    pass


def now_ts() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class StateStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)

    def close(self):
        self.conn.close()

    def tx(self):
        """Context manager for one atomic transaction."""
        return _Tx(self.conn)

    # --- audit and flags --------------------------------------------------------------
    def audit(self, actor: str, event: str, payload: dict | None = None) -> None:
        self.conn.execute("INSERT INTO audit(ts, actor, event, payload) VALUES (?,?,?,?)",
                          (now_ts(), actor, event, json.dumps(payload or {}, default=str, sort_keys=True)))

    def audit_log(self, limit: int = 200) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", self.conn, params=(limit,))

    def set_flag(self, name: str, value: str | None, reason: str, actor: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO flags(name, value, reason, actor, ts) VALUES (?,?,?,?,?)",
                          (name, value, reason, actor, now_ts()))
        self.audit(actor, f"flag:{name}", {"value": value, "reason": reason})

    def get_flag(self, name: str) -> str | None:
        r = self.conn.execute("SELECT value FROM flags WHERE name=?", (name,)).fetchone()
        return r["value"] if r else None

    def flags(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM flags", self.conn)

    # --- orders and fills ---------------------------------------------------------------
    def insert_order(self, row: dict) -> None:
        cols = ",".join(row)
        try:
            self.conn.execute(f"INSERT INTO orders({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        except sqlite3.IntegrityError as e:
            raise DuplicateOrder(row.get("client_order_id")) from e

    def order_exists(self, client_order_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM orders WHERE client_order_id=?", (client_order_id,)).fetchone() is not None

    def update_order(self, client_order_id: str, **fields) -> None:
        fields["updated_ts"] = now_ts()
        sets = ",".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE orders SET {sets} WHERE client_order_id=?", [*fields.values(), client_order_id])

    def orders(self, mode: str, status: str | tuple | None = None, batch_id: str | None = None) -> pd.DataFrame:
        q, p = "SELECT * FROM orders WHERE mode=?", [mode]
        if status:
            st = (status,) if isinstance(status, str) else tuple(status)
            q += f" AND status IN ({','.join('?' * len(st))})"
            p += list(st)
        if batch_id:
            q += " AND batch_id=?"
            p.append(batch_id)
        return pd.read_sql_query(q + " ORDER BY created_ts, client_order_id", self.conn, params=p)

    def orders_on(self, mode: str, signal_date: str) -> int:
        return self.conn.execute("SELECT count(*) FROM orders WHERE mode=? AND signal_date=? AND status!='REJECTED'",
                                 (mode, signal_date)).fetchone()[0]

    def add_fill(self, row: dict) -> None:
        cols = ",".join(row)
        self.conn.execute(f"INSERT INTO fills({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))

    def fills(self, mode: str) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM fills WHERE mode=? ORDER BY id", self.conn, params=(mode,))

    # --- positions, account, equity -------------------------------------------------------
    def positions(self, mode: str) -> dict[str, Position]:
        out = {}
        for r in self.conn.execute("SELECT security_id, data FROM positions WHERE mode=?", (mode,)):
            d = json.loads(r["data"])
            d["entry_date"] = pd.Timestamp(d["entry_date"])
            out[r["security_id"]] = Position(**d)
        return out

    def save_position(self, mode: str, pos: Position, symbol: str) -> None:
        d = asdict(pos)
        d["entry_date"] = str(pd.Timestamp(d["entry_date"]).date())
        self.conn.execute("INSERT OR REPLACE INTO positions(mode, security_id, symbol, data) VALUES (?,?,?,?)",
                          (mode, pos.security_id, symbol, json.dumps(d)))

    def delete_position(self, mode: str, security_id: str) -> None:
        self.conn.execute("DELETE FROM positions WHERE mode=? AND security_id=?", (mode, security_id))

    def positions_frame(self, mode: str) -> pd.DataFrame:
        rows = [dict(security_id=sid, **{k: v for k, v in asdict(p).items() if k != "security_id"})
                for sid, p in self.positions(mode).items()]
        sym = dict(self.conn.execute("SELECT security_id, symbol FROM positions WHERE mode=?", (mode,)).fetchall())
        df = pd.DataFrame(rows)
        if not df.empty:
            df.insert(1, "symbol", df.security_id.map(sym))
        return df

    def account(self, mode: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM accounts WHERE mode=?", (mode,)).fetchone()
        return dict(r) if r else None

    def save_account(self, mode: str, **a) -> None:
        cur = self.account(mode) or {}
        cur.update(a, mode=mode)
        cols = ["mode", "initial", "cash", "peak_equity", "sod_equity", "sow_equity", "last_date", "last_equity"]
        self.conn.execute(f"INSERT OR REPLACE INTO accounts({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          [cur.get(c) for c in cols])

    def record_equity(self, mode: str, date: str, equity: float, cash: float, exposure: float) -> None:
        self.conn.execute("INSERT OR REPLACE INTO equity(mode, date, equity, cash, exposure) VALUES (?,?,?,?,?)",
                          (mode, date, equity, cash, exposure))

    def equity_curve(self, mode: str) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM equity WHERE mode=? ORDER BY date", self.conn, params=(mode,))

    def add_trade(self, mode: str, row: dict) -> None:
        row = {**row, "mode": mode}
        cols = ",".join(row)
        self.conn.execute(f"INSERT INTO trades({cols}) VALUES ({','.join('?' * len(row))})",
                          [str(v.date()) if isinstance(v, pd.Timestamp) else v for v in row.values()])

    def trades(self, mode: str) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM trades WHERE mode=? ORDER BY id", self.conn, params=(mode,))

    # --- strategy registry -----------------------------------------------------------------
    def strategy(self, name: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM strategies WHERE name=?", (name,)).fetchone()
        return dict(r) if r else None

    def set_strategy(self, name: str, state: str, params: dict, actor: str, reason: str,
                     verdict_path: str | None = None) -> None:
        self.conn.execute("INSERT OR REPLACE INTO strategies(name, state, params, verdict_path, approved_by, reason, "
                          "updated_ts) VALUES (?,?,?,?,?,?,?)",
                          (name, state, json.dumps(params, sort_keys=True), verdict_path, actor, reason, now_ts()))
        self.audit(actor, "strategy_state", {"name": name, "state": state, "params": params, "reason": reason})

    def strategies(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM strategies ORDER BY name", self.conn)

    # --- AI usage and agent messages --------------------------------------------------------
    def record_ai_usage(self, **row) -> None:
        row.setdefault("ts", now_ts())
        cols = ",".join(row)
        self.conn.execute(f"INSERT INTO ai_usage({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))

    def ai_usage(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM ai_usage ORDER BY id", self.conn)

    def ai_spend(self, since_ts: str, adapter: str | None = None) -> float:
        q, p = "SELECT coalesce(sum(cost_inr),0) FROM ai_usage WHERE ts>=?", [since_ts]
        if adapter:
            q += " AND adapter=?"
            p.append(adapter)
        return float(self.conn.execute(q, p).fetchone()[0])


class _Tx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
