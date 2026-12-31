"""SQLite persistence layer with WAL mode, strict constraints, v0.1->v0.2 migration, and BEGIN IMMEDIATE transactions."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

CURRENT_SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at_s INTEGER NOT NULL
);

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
    updated_at_s INTEGER NOT NULL,
    priority_seq INTEGER NOT NULL DEFAULT 0,
    original_ask_price_fen INTEGER NOT NULL DEFAULT 0,
    auto_markdown_lead_s INTEGER,
    auto_markdown_trigger_at_s INTEGER,
    auto_markdown_price_fen INTEGER,
    auto_markdown_triggered_at_s INTEGER,
    markdown_count INTEGER NOT NULL DEFAULT 0 CHECK (markdown_count IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_sell_orders_active_lot
    ON sell_orders(lot_id)
    WHERE status IN ('OPEN', 'LOCKED');

CREATE INDEX IF NOT EXISTS idx_sell_orders_status ON sell_orders(status);

CREATE TABLE IF NOT EXISTS buy_orders (
    buy_order_id TEXT PRIMARY KEY,
    buyer_user_id TEXT NOT NULL REFERENCES users(user_id),
    plan_id TEXT NOT NULL REFERENCES token_plans(plan_id),
    contract_type TEXT NOT NULL CHECK (contract_type IN ('FIXED', 'WEEKLY')),
    plan_tier TEXT NOT NULL,
    shared_pool_key TEXT NOT NULL DEFAULT '',
    model_scope TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    quantity_units INTEGER NOT NULL CHECK (quantity_units > 0),
    min_remaining_s INTEGER NOT NULL CHECK (min_remaining_s > 0),
    max_limit_fen INTEGER NOT NULL CHECK (max_limit_fen > 0),
    reserved_fen INTEGER NOT NULL CHECK (reserved_fen >= 0),
    expires_at_s INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'LOCKED', 'SETTLED', 'CANCELLED', 'EXPIRED', 'FAILED', 'TIMEOUT')),
    cancel_reason TEXT NOT NULL DEFAULT '',
    priority_seq INTEGER NOT NULL CHECK (priority_seq > 0),
    created_at_s INTEGER NOT NULL,
    locked_at_s INTEGER,
    closed_at_s INTEGER,
    updated_at_s INTEGER NOT NULL,
    CHECK ((status = 'OPEN' AND reserved_fen = max_limit_fen) OR (status != 'OPEN' AND reserved_fen = 0))
);

CREATE TABLE IF NOT EXISTS buy_order_tiers (
    buy_order_id TEXT NOT NULL REFERENCES buy_orders(buy_order_id) ON DELETE CASCADE,
    tier_index INTEGER NOT NULL CHECK (tier_index >= 0 AND tier_index < 8),
    min_remaining_s INTEGER NOT NULL CHECK (min_remaining_s > 0),
    limit_fen INTEGER NOT NULL CHECK (limit_fen > 0),
    PRIMARY KEY (buy_order_id, tier_index),
    UNIQUE (buy_order_id, min_remaining_s)
);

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

CREATE TABLE IF NOT EXISTS trade_match_details (
    trade_id TEXT PRIMARY KEY REFERENCES trades(trade_id),
    sell_order_id TEXT NOT NULL UNIQUE REFERENCES sell_orders(order_id),
    buy_order_id TEXT UNIQUE REFERENCES buy_orders(buy_order_id),
    match_mode TEXT NOT NULL CHECK (match_mode IN ('MANUAL_BUY', 'AUTO_BID_TAKER', 'AUTO_ASK_TAKER', 'AUTO_MARKDOWN_TAKER')),
    taker_side TEXT NOT NULL CHECK (taker_side IN ('BID', 'ASK', 'MANUAL')),
    matched_at_s INTEGER NOT NULL,
    ask_price_at_match_fen INTEGER NOT NULL CHECK (ask_price_at_match_fen > 0),
    effective_bid_at_match_fen INTEGER,
    locked_price_fen INTEGER NOT NULL CHECK (locked_price_fen > 0),
    buyer_max_reserved_fen INTEGER,
    refunded_reserve_fen INTEGER NOT NULL DEFAULT 0 CHECK (refunded_reserve_fen >= 0),
    savings_fen INTEGER NOT NULL DEFAULT 0,
    effective_remaining_s INTEGER NOT NULL CHECK (effective_remaining_s >= 0),
    matched_tier_index INTEGER,
    matched_tier_min_remaining_s INTEGER,
    matched_tier_limit_fen INTEGER,
    delivery_deadline_at_s INTEGER NOT NULL,
    quota_expires_at_s INTEGER NOT NULL,
    rule_version TEXT NOT NULL
);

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

V2_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_sell_orders_priority ON sell_orders(status, priority_seq);
CREATE INDEX IF NOT EXISTS idx_sell_orders_markdown ON sell_orders(status, markdown_count, auto_markdown_trigger_at_s);
CREATE INDEX IF NOT EXISTS idx_buy_orders_status_priority ON buy_orders(status, priority_seq);
CREATE INDEX IF NOT EXISTS idx_buy_orders_compat ON buy_orders(status, plan_id, contract_type, quantity_units, rule_version);
CREATE INDEX IF NOT EXISTS idx_buy_orders_expires ON buy_orders(status, expires_at_s);
CREATE INDEX IF NOT EXISTS idx_buy_orders_buyer ON buy_orders(buyer_user_id, status);
CREATE INDEX IF NOT EXISTS idx_trade_match_buy_order ON trade_match_details(buy_order_id);
"""

SELL_ORDER_V2_COLUMNS: list[tuple[str, str]] = [
    ("priority_seq", "INTEGER NOT NULL DEFAULT 0"),
    ("original_ask_price_fen", "INTEGER NOT NULL DEFAULT 0"),
    ("auto_markdown_lead_s", "INTEGER"),
    ("auto_markdown_trigger_at_s", "INTEGER"),
    ("auto_markdown_price_fen", "INTEGER"),
    ("auto_markdown_triggered_at_s", "INTEGER"),
    ("markdown_count", "INTEGER NOT NULL DEFAULT 0"),
]


class Database:
    """SQLite database manager with strict WAL transactions and repeatable migrations."""

    def __init__(self, db_path: str | Path, *, single_writer: bool = False) -> None:
        self.db_path = Path(db_path)
        self._single_writer = bool(single_writer)
        self._lock = threading.RLock()
        self._persistent_conn: sqlite3.Connection | None = None
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema_and_migrate()
        if self._single_writer:
            self._persistent_conn = self.connect()

    def close(self) -> None:
        with self._lock:
            if self._persistent_conn is not None:
                try:
                    self._persistent_conn.close()
                finally:
                    self._persistent_conn = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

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

    def _init_schema_and_migrate(self) -> None:
        conn = self.connect()
        try:
            # Create base tables if missing (existing v0.1 tables are left intact)
            conn.executescript(SCHEMA_SQL)
            # Run incremental idempotent migrations inside an atomic transaction
            conn.execute("BEGIN IMMEDIATE;")
            try:
                self._migrate_v1_to_v2_in_tx(conn)
                conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            # Create v0.2 indexes after any newly added columns exist
            conn.executescript(V2_INDEXES_SQL)
        finally:
            conn.close()

    def _migrate_v1_to_v2_in_tx(self, conn: sqlite3.Connection) -> None:
        existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(sell_orders)").fetchall()}
        for col_name, col_def in SELL_ORDER_V2_COLUMNS:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE sell_orders ADD COLUMN {col_name} {col_def};")

        # Backfill original_ask_price_fen on legacy sell_orders without altering ask_price_fen
        conn.execute(
            "UPDATE sell_orders SET original_ask_price_fen = ask_price_fen WHERE original_ask_price_fen = 0;"
        )

        # Deterministically backfill priority_seq on legacy sell_orders ordered by (created_at_ms ASC, order_id ASC)
        unranked = conn.execute(
            "SELECT order_id FROM sell_orders WHERE priority_seq = 0 ORDER BY created_at_ms ASC, order_id ASC"
        ).fetchall()
        if unranked:
            state_row = conn.execute("SELECT seq_counter FROM market_state WHERE id = 1").fetchone()
            max_existing = int(
                conn.execute("SELECT COALESCE(MAX(priority_seq), 0) FROM sell_orders").fetchone()[0]
            )
            cur_seq = max(int(state_row["seq_counter"]) if state_row else 0, max_existing)
            for row in unranked:
                cur_seq += 1
                conn.execute(
                    "UPDATE sell_orders SET priority_seq = ? WHERE order_id = ?",
                    (cur_seq, row["order_id"]),
                )
            if state_row is not None:
                conn.execute("UPDATE market_state SET seq_counter = ? WHERE id = 1", (cur_seq,))

        # Record schema migration version idempotently using deterministic simulated clock (or 0 before seeding)
        state_time_row = conn.execute("SELECT current_time_epoch_s FROM market_state WHERE id = 1").fetchone()
        applied_ts = int(state_time_row["current_time_epoch_s"]) if state_time_row else 0
        conn.execute(
            """
            INSERT OR IGNORE INTO schema_migrations (version, description, applied_at_s)
            VALUES (1, 'v0.1 baseline C2C quota market', ?)
            """,
            (applied_ts,),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO schema_migrations (version, description, applied_at_s)
            VALUES (2, 'v0.2 bidirectional stepped bids, cross-expiry auto matching, auto markdown', ?)
            """,
            (applied_ts,),
        )

    @contextmanager
    def read_tx(self) -> Iterator[sqlite3.Connection]:
        if self._single_writer:
            with self._lock:
                if self._persistent_conn is None:
                    self._persistent_conn = self.connect()
                conn = self._persistent_conn
                try:
                    conn.execute("BEGIN DEFERRED;")
                    yield conn
                    conn.execute("COMMIT;")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                    raise
            return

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
        if self._single_writer:
            with self._lock:
                if self._persistent_conn is None:
                    self._persistent_conn = self.connect()
                conn = self._persistent_conn
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    yield conn
                    conn.execute("COMMIT;")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                    raise
            return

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
        # Delete in strict FK-safe reverse dependency order inside an active write_tx.
        for table in (
            "idempotency_keys",
            "market_events",
            "ledger_entries",
            "trade_match_details",
            "settlements",
            "trades",
            "buy_order_tiers",
            "buy_orders",
            "sell_orders",
            "quota_lots",
            "token_plans",
            "wallets",
            "users",
            "market_state",
        ):
            conn.execute(f"DELETE FROM {table};")
        conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('ledger_entries', 'market_events');")
