"""SQLite persistence layer with WAL mode, strict constraints, and BEGIN IMMEDIATE transactions."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS market_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    current_time_epoch_s INTEGER NOT NULL,
    initial_total_cash_fen INTEGER NOT NULL CHECK (initial_total_cash_fen >= 0),
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    env_label TEXT NOT NULL DEFAULT 'SIMULATED',
    reset_count INTEGER NOT NULL DEFAULT 0,
    seq_counter INTEGER NOT NULL DEFAULT 0,
    updated_at_epoch_s INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('SELLER', 'BUYER', 'BOTH')),
    bio TEXT NOT NULL DEFAULT '',
    created_at_epoch_s INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS wallets (
    user_id TEXT PRIMARY KEY REFERENCES users(user_id),
    initial_fen INTEGER NOT NULL CHECK (initial_fen >= 0),
    available_fen INTEGER NOT NULL CHECK (available_fen >= 0),
    frozen_fen INTEGER NOT NULL CHECK (frozen_fen >= 0),
    updated_at_epoch_s INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS token_plans (
    plan_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    vendor_label TEXT NOT NULL,
    contract_type TEXT NOT NULL CHECK (contract_type IN ('FIXED', 'WEEKLY')),
    plan_tier TEXT NOT NULL,
    shared_pool_key TEXT NOT NULL DEFAULT '',
    model_scope TEXT NOT NULL,
    cycle_total_units INTEGER NOT NULL CHECK (cycle_total_units > 0),
    unit_label TEXT NOT NULL,
    token_equiv_per_unit INTEGER NOT NULL DEFAULT 0,
    rule_version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quota_lots (
    lot_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES token_plans(plan_id),
    contract_type TEXT NOT NULL CHECK (contract_type IN ('FIXED', 'WEEKLY')),
    seller_user_id TEXT NOT NULL REFERENCES users(user_id),
    buyer_user_id TEXT REFERENCES users(user_id),
    plan_tier TEXT NOT NULL,
    shared_pool_key TEXT NOT NULL DEFAULT '',
    model_scope TEXT NOT NULL,
    cycle_id TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    quota_expires_at_s INTEGER NOT NULL,
    initial_units INTEGER NOT NULL CHECK (initial_units > 0),
    seller_available_units INTEGER NOT NULL CHECK (seller_available_units >= 0),
    frozen_units INTEGER NOT NULL CHECK (frozen_units >= 0),
    buyer_available_units INTEGER NOT NULL CHECK (buyer_available_units >= 0),
    consumed_units INTEGER NOT NULL CHECK (consumed_units >= 0),
    seller_consumed_units INTEGER NOT NULL DEFAULT 0 CHECK (seller_consumed_units >= 0),
    buyer_consumed_units INTEGER NOT NULL DEFAULT 0 CHECK (buyer_consumed_units >= 0),
    expired_units INTEGER NOT NULL CHECK (expired_units >= 0),
    source_type TEXT NOT NULL DEFAULT 'PRIMARY_GRANT' CHECK (source_type IN ('PRIMARY_GRANT')),
    created_at_epoch_s INTEGER NOT NULL,
    updated_at_epoch_s INTEGER NOT NULL,
    CHECK (consumed_units = seller_consumed_units + buyer_consumed_units),
    CHECK (seller_available_units + frozen_units + buyer_available_units + consumed_units + expired_units = initial_units)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_quota_lots_shared_pool_cycle
    ON quota_lots(seller_user_id, shared_pool_key, cycle_id)
    WHERE shared_pool_key != '';

CREATE TABLE IF NOT EXISTS sell_orders (
    order_id TEXT PRIMARY KEY,
    lot_id TEXT NOT NULL REFERENCES quota_lots(lot_id),
    seller_user_id TEXT NOT NULL REFERENCES users(user_id),
    plan_id TEXT NOT NULL REFERENCES token_plans(plan_id),
    contract_type TEXT NOT NULL CHECK (contract_type IN ('FIXED', 'WEEKLY')),
    quantity_units INTEGER NOT NULL CHECK (quantity_units > 0),
    ask_price_fen INTEGER NOT NULL CHECK (ask_price_fen > 0),
    listing_expires_at_s INTEGER NOT NULL,
    quota_expires_at_s INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'LOCKED', 'SETTLED', 'CANCELLED', 'EXPIRED', 'FAILED')),
    cancel_reason TEXT NOT NULL DEFAULT '',
    scenario_tag TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL,
    locked_at_s INTEGER,
    closed_at_s INTEGER,
    updated_at_s INTEGER NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_sell_orders_active_lot
    ON sell_orders(lot_id)
    WHERE status IN ('OPEN', 'LOCKED');

CREATE INDEX IF NOT EXISTS idx_sell_orders_status ON sell_orders(status);

CREATE TABLE IF NOT EXISTS trades (
    trade_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES sell_orders(order_id),
    lot_id TEXT NOT NULL REFERENCES quota_lots(lot_id),
    seller_user_id TEXT NOT NULL REFERENCES users(user_id),
    buyer_user_id TEXT NOT NULL REFERENCES users(user_id),
    contract_type TEXT NOT NULL CHECK (contract_type IN ('FIXED', 'WEEKLY')),
    quantity_units INTEGER NOT NULL CHECK (quantity_units > 0),
    price_fen INTEGER NOT NULL CHECK (price_fen > 0),
    min_remaining_s INTEGER NOT NULL CHECK (min_remaining_s >= 0),
    accepted_at_s INTEGER NOT NULL,
    delivery_deadline_at_s INTEGER NOT NULL,
    quota_expires_at_s INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING_SETTLEMENT', 'SETTLED', 'FAILED', 'TIMEOUT')),
    failure_code TEXT NOT NULL DEFAULT '',
    failure_reason TEXT NOT NULL DEFAULT '',
    settled_at_s INTEGER,
    updated_at_s INTEGER NOT NULL,
    CHECK (seller_user_id != buyer_user_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_trades_order_id ON trades(order_id);

CREATE TABLE IF NOT EXISTS settlements (
    settlement_id TEXT PRIMARY KEY,
    trade_id TEXT NOT NULL UNIQUE REFERENCES trades(trade_id),
    order_id TEXT NOT NULL REFERENCES sell_orders(order_id),
    lot_id TEXT NOT NULL REFERENCES quota_lots(lot_id),
    seller_user_id TEXT NOT NULL REFERENCES users(user_id),
    buyer_user_id TEXT NOT NULL REFERENCES users(user_id),
    expected_original_units INTEGER NOT NULL,
    expected_quantity_units INTEGER NOT NULL,
    expected_plan_tier TEXT NOT NULL,
    expected_shared_pool_key TEXT NOT NULL,
    expected_cycle_id TEXT NOT NULL,
    expected_rule_version TEXT NOT NULL,
    expected_quota_expires_at_s INTEGER NOT NULL,
    delivery_deadline_at_s INTEGER NOT NULL,
    price_fen INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'SETTLED', 'FAILED', 'TIMEOUT')),
    actual_deliverable_units INTEGER,
    actual_cycle_id TEXT NOT NULL DEFAULT '',
    actual_rule_version TEXT NOT NULL DEFAULT '',
    verification_json TEXT NOT NULL DEFAULT '[]',
    failure_code TEXT NOT NULL DEFAULT '',
    failure_reason TEXT NOT NULL DEFAULT '',
    executed_at_s INTEGER,
    created_at_s INTEGER NOT NULL,
    updated_at_s INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_type TEXT NOT NULL CHECK (entry_type IN ('CASH', 'QUOTA')),
    action TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    counterparty_user_id TEXT,
    lot_id TEXT,
    order_id TEXT,
    trade_id TEXT,
    settlement_id TEXT,
    delta_available INTEGER NOT NULL DEFAULT 0,
    delta_frozen INTEGER NOT NULL DEFAULT 0,
    delta_consumed INTEGER NOT NULL DEFAULT 0,
    delta_expired INTEGER NOT NULL DEFAULT 0,
    balance_available_after INTEGER NOT NULL,
    balance_frozen_after INTEGER NOT NULL,
    unit_label TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    sim_time_epoch_s INTEGER NOT NULL,
    created_seq INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ledger_user ON ledger_entries(user_id, entry_id DESC);

CREATE TABLE IF NOT EXISTS market_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    actor_user_id TEXT,
    order_id TEXT,
    trade_id TEXT,
    settlement_id TEXT,
    lot_id TEXT,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    sim_time_epoch_s INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_id ON market_events(event_id DESC);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key TEXT NOT NULL,
    operation TEXT NOT NULL,
    actor_user_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at_epoch_s INTEGER NOT NULL,
    PRIMARY KEY (idempotency_key, operation, actor_user_id)
);
"""


class Database:
    """SQLite database manager with strict WAL transactions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 10000;")
        if str(self.db_path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    def _init_schema(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    @contextmanager
    def read_tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN DEFERRED;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def clear_all_tables(self, conn: sqlite3.Connection) -> None:
        # Delete in dependency-safe reverse order inside an active write_tx.
        for table in (
            "idempotency_keys",
            "market_events",
            "ledger_entries",
            "settlements",
            "trades",
            "sell_orders",
            "quota_lots",
            "token_plans",
            "wallets",
            "users",
            "market_state",
        ):
            conn.execute(f"DELETE FROM {table};")
        conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('ledger_entries', 'market_events');")
