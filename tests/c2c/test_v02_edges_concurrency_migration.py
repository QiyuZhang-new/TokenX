"""Tests for TokenX v0.2 Scenario E, FIFO/large-volume seq, isolation, concurrency, rollback, restart & v0.1 migration."""

from __future__ import annotations

import asyncio
import concurrent.futures
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

import httpx

from tokenx.c2c.api import create_app
from tokenx.c2c.clock import INITIAL_DEMO_EPOCH_S, parse_beijing_time
from tokenx.c2c.errors import ConflictError, ValidationError
from tokenx.c2c.service import C2CExchangeService

LB_1900 = "2026-12-31T19:00:00+08:00"


class TestV02EdgesConcurrencyMigration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokenx_v02_edge_")
        self.db_path = Path(self._tmp.name) / "edge.db"
        self.svc = C2CExchangeService(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wallet(self, user_id: str) -> dict:
        return self.svc.get_system_state(active_user_id=user_id)["active_user"]

    def test_scenario_e_fixed_single_tier_matches_ord_e_excludes_ord_e2(self) -> None:
        _, res, _ = self.svc.create_buy_order(
            actor_user_id="buyer_diana",
            plan_id="PLAN-API-FIXED-A",
            quantity_units=6000,
            expires_at=LB_1900,
            tiers=[{"min_remaining_s": 6 * 3600, "limit_fen": 1000}],
            idempotency_key="sc-e-fixed-bid",
        )
        self.assertTrue(res["matched"])
        self.assertEqual(res["match"]["order_id"], "ORD-E")
        self.assertEqual(res["match"]["locked_price_fen"], 900)
        self.assertEqual(res["match"]["refunded_reserve_fen"], 100)  # 1000 - 900
        # ORD-E2 (1050) stays OPEN
        open_ids = {o["order_id"] for o in self.svc.list_market_orders()["orders"]}
        self.assertIn("ORD-E2", open_ids)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_same_price_fifo_and_cancel_relist_loses_priority(self) -> None:
        # Initially ORD-A (seq lower) beats ORD-A2. Cancel ORD-A and re-list -> now ORD-A2 MUST win!
        self.svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
        _, relisted, _ = self.svc.create_sell_order(
            actor_user_id="seller_alice",
            lot_id="LOT-PRO-A",
            ask_price_fen=1500,
            listing_expires_at="2026-12-31T21:00:00+08:00",
            idempotency_key="relist-a",
        )
        self.assertEqual(relisted["status"], "OPEN")

        _, bid, _ = self.svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=LB_1900,
            tiers=[{"min_remaining_s": 14400, "limit_fen": 1700}],
            idempotency_key="fifo-bid",
        )
        self.assertTrue(bid["matched"])
        # ORD-A2 kept its earlier priority_seq and MUST win over the re-listed LOT-PRO-A!
        self.assertEqual(bid["match"]["order_id"], "ORD-A2")

    def test_large_same_second_volume_no_priority_seq_wraparound(self) -> None:
        # Create >1,100 same-second FIXED lots & sell orders at the exact same price and verify strict FIFO (no % 1000 wrap!)
        self.svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-E")
        self.svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-E2")

        # Bulk-insert 1,100 same-second orders using real monotonic priority_seq (simulating >1000 orders/sec)
        created_order_ids: list[str] = []
        with self.svc.db.write_tx() as conn:
            now_s = self.svc._get_now(conn)
            exp_s = parse_beijing_time("2027-01-01T00:00:00+08:00")
            l_exp = parse_beijing_time("2026-12-31T23:00:00+08:00")
            for i in range(1100):
                lot_id = f"LOT-BULK-{i:04d}"
                ord_id = f"ORD-BULK-{i:04d}"
                p_seq = self.svc._next_seq(conn)
                conn.execute(
                    """
                    INSERT INTO quota_lots (
                        lot_id, plan_id, contract_type, seller_user_id, buyer_user_id,
                        plan_tier, shared_pool_key, model_scope, cycle_id, rule_version,
                        quota_expires_at_s, initial_units, seller_available_units, frozen_units,
                        buyer_available_units, consumed_units, seller_consumed_units, buyer_consumed_units,
                        expired_units, source_type, created_at_epoch_s, updated_at_epoch_s
                    ) VALUES (?, 'PLAN-API-FIXED-A', 'FIXED', 'seller_alice', NULL, 'API Standard', '', '通用推理 API 明确点数包',
                              ?, 'v2026.12', ?, 6000, 6000, 0, 0, 0, 0, 0, 0, 'PRIMARY_GRANT', ?, ?)
                    """,
                    (lot_id, f"BULK-{i}", exp_s, now_s, now_s),
                )
                # Intentionally put wrapped created_at_ms to prove matcher uses priority_seq, NOT created_at_ms!
                conn.execute(
                    """
                    INSERT INTO sell_orders (
                        order_id, lot_id, seller_user_id, plan_id, contract_type,
                        quantity_units, ask_price_fen, listing_expires_at_s, quota_expires_at_s,
                        status, cancel_reason, scenario_tag, created_at_ms, updated_at_s,
                        priority_seq, original_ask_price_fen, markdown_count
                    ) VALUES (?, ?, 'seller_alice', 'PLAN-API-FIXED-A', 'FIXED', 6000, 900, ?, ?,
                              'OPEN', '', 'bulk', ?, ?, ?, 900, 0)
                    """,
                    (ord_id, lot_id, l_exp, exp_s, now_s * 1000 + (p_seq % 1000), now_s, p_seq),
                )
                created_order_ids.append(ord_id)

        # Matching MUST pick ORD-BULK-0000 (the very first one), NOT ORD-BULK-1000!
        _, bid, _ = self.svc.create_buy_order(
            actor_user_id="buyer_diana",
            plan_id="PLAN-API-FIXED-A",
            quantity_units=6000,
            expires_at=LB_1900,
            tiers=[{"min_remaining_s": 3600, "limit_fen": 1000}],
            idempotency_key="bulk-fifo-bid",
        )
        self.assertTrue(bid["matched"])
        self.assertEqual(bid["match"]["order_id"], created_order_ids[0])
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_quantity_and_rule_version_isolation_and_self_trade_skip(self) -> None:
        # 1. Different quantity (2500 bp vs 3000 bp) does NOT match
        _, bid_qty, _ = self.svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=2500,
            expires_at=LB_1900,
            tiers=[{"min_remaining_s": 3600, "limit_fen": 2000}],
            idempotency_key="iso-qty",
        )
        self.assertFalse(bid_qty["matched"])
        self.svc.cancel_buy_order(
            actor_user_id="buyer_chen",
            buy_order_id=bid_qty["buy_order_id"],
            idempotency_key="iso-qty-c",
        )

        # 2. Different rule_version on LOT-PRO-A does NOT match (skips ORD-A, matches ORD-A2!)
        with self.svc.db.write_tx() as conn:
            conn.execute("UPDATE quota_lots SET rule_version = 'v2027.99' WHERE lot_id = 'LOT-PRO-A'")
        _, bid_rule, _ = self.svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=LB_1900,
            tiers=[{"min_remaining_s": 14400, "limit_fen": 1700}],
            idempotency_key="iso-rule",
        )
        self.assertTrue(bid_rule["matched"])
        self.assertEqual(bid_rule["match"]["order_id"], "ORD-A2")

        # 3. Self-trade skipped without blocking eligible counterparty (seller_alice places bid -> skips own ORD-E, matches ORD-E2!)
        # Give seller_alice enough balance? Wait: seller_alice has 1000 fen; let's list ORD-E2 at 950 or let seller_bob bid!
        # seller_bob owns ORD-E2 (1050) and has 2000 fen -> seller_bob bids 1100 for 6000 pts -> matches ORD-E (seller_alice, 900)!
        # Even better: cancel ORD-E, let seller_bob hold ORD-E2 (1050), seller_charlie lists LOT-FIX-E3 at 1080,
        # seller_bob bids 1100 -> MUST skip own ORD-E2 (cheaper!) and match seller_charlie's 1080!
        self.svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-E")
        _, c_lot, _ = self.svc.register_lot(
            actor_user_id="seller_charlie",
            plan_id="PLAN-API-FIXED-A",
            cycle_id="API-C-SELF",
            quota_expires_at="2027-01-01T00:00:00+08:00",
            initial_units=6000,
            idempotency_key="self-c-lot",
        )
        _, c_ord, _ = self.svc.create_sell_order(
            actor_user_id="seller_charlie",
            lot_id=c_lot["lot_id"],
            ask_price_fen=1080,
            idempotency_key="self-c-ord",
        )
        _, bob_bid, _ = self.svc.create_buy_order(
            actor_user_id="seller_bob",
            plan_id="PLAN-API-FIXED-A",
            quantity_units=6000,
            expires_at=LB_1900,
            tiers=[{"min_remaining_s": 3600, "limit_fen": 1100}],
            idempotency_key="self-bob-bid",
        )
        self.assertTrue(bob_bid["matched"])
        self.assertEqual(bob_bid["match"]["order_id"], c_ord["order_id"])
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_buy_order_expiry_release_and_invalid_inputs(self) -> None:
        # Invalid float / non-increasing / decreasing / expired / invalid markdown rejected
        with self.assertRaises(ValidationError):
            self.svc.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=[{"min_remaining_s": 7200, "limit_fen": 1200.5}],
                idempotency_key="bad-float",
            )
        with self.assertRaises(ValidationError):
            self.svc.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at="2026-12-31T17:50:00+08:00",  # Lb == now -> expired
                tiers=[{"min_remaining_s": 7200, "limit_fen": 1200}],
                idempotency_key="bad-exp",
            )
        # Invalid markdown: trigger T <= now or new_price >= original
        with self.assertRaises(ValidationError):
            self.svc.create_sell_order(
                actor_user_id="seller_bob",
                lot_id="LOT-CODE-FREE",
                ask_price_fen=1500,
                auto_markdown_lead_s=60,
                auto_markdown_price_fen=1500,
                idempotency_key="bad-md-price",
            )

        # Resting buy order expires at Lb -> full M released!
        self.svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
        self.svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
        self.svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")

        _, bid, _ = self.svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at="2026-12-31T18:05:00+08:00",
            tiers=[{"min_remaining_s": 7200, "limit_fen": 1500}],
            idempotency_key="exp-bid",
        )
        self.assertEqual(self._wallet("buyer_chen")["frozen_fen"], 1500)
        _, clk, _ = self.svc.advance_clock(target_time="2026-12-31T18:05:00+08:00")
        self.assertEqual(len(clk["triggered"]["expired_buy_orders"]), 1)
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 4000)
        self.assertEqual(self._wallet("buyer_chen")["frozen_fen"], 0)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_concurrency_races_two_buyers_two_sellers_and_manual_vs_auto(self) -> None:
        # 1. Two buyers race for a single sell order (ORD-E) via auto-matching -> strictly 1 matches, 1 rests OPEN
        self.svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-E2")
        b1 = threading.Barrier(2)

        def buyer_race(uid: str) -> bool:
            b1.wait()
            _, r, _ = self.svc.create_buy_order(
                actor_user_id=uid,
                plan_id="PLAN-API-FIXED-A",
                quantity_units=6000,
                expires_at=LB_1900,
                tiers=[{"min_remaining_s": 3600, "limit_fen": 1000}],
                idempotency_key=f"race-b-{uid}",
            )
            return bool(r["matched"])

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            flags = list(pool.map(buyer_race, ["buyer_chen", "buyer_diana"]))
        self.assertEqual(flags.count(True), 1)
        self.assertEqual(flags.count(False), 1)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

        # 2. Two sellers race for one resting buy order -> strictly 1 matches, 1 rests OPEN
        self.svc.reset_market()
        self.svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
        self.svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
        self.svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")
        self.svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=LB_1900,
            tiers=[{"min_remaining_s": 14400, "limit_fen": 1700}],
            idempotency_key="race-resting-bid",
        )
        b2 = threading.Barrier(2)

        def seller_race(args: tuple[str, str]) -> bool:
            uid, lid = args
            b2.wait()
            _, r, _ = self.svc.create_sell_order(
                actor_user_id=uid,
                lot_id=lid,
                ask_price_fen=1500,
                idempotency_key=f"race-s-{uid}",
            )
            return bool(r["matched"])

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            s_flags = list(pool.map(seller_race, [("seller_alice", "LOT-PRO-A"), ("seller_charlie", "LOT-PRO-A2")]))
        self.assertEqual(s_flags.count(True), 1)
        self.assertEqual(s_flags.count(False), 1)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

        # 3. Manual buy_sell_order races with auto-matching create_buy_order on single OPEN ORD-A
        self.svc.reset_market()
        self.svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
        self.svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")
        b3 = threading.Barrier(2)

        def run_manual() -> str:
            b3.wait()
            try:
                self.svc.buy_sell_order(actor_user_id="buyer_diana", order_id="ORD-A", min_remaining_minutes=240)
                return "LOCKED_ORD_A"
            except ConflictError:
                return "CONFLICT"

        def run_auto() -> str:
            b3.wait()
            _, r, _ = self.svc.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=[{"min_remaining_s": 14400, "limit_fen": 1700}],
                idempotency_key="race-auto-vs-manual",
            )
            return "LOCKED_ORD_A" if r["matched"] else "RESTED"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_m = pool.submit(run_manual)
            f_a = pool.submit(run_auto)
            outcomes = [f_m.result(), f_a.result()]
        self.assertEqual(outcomes.count("LOCKED_ORD_A"), 1)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_auto_matched_settlement_shortage_preserves_2pp_consumed_and_no_relist(self) -> None:
        _, res, _ = self.svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=LB_1900,
            tiers=[
                {"min_remaining_s": 7200, "limit_fen": 1200},
                {"min_remaining_s": 14400, "limit_fen": 1700},
                {"min_remaining_s": 28800, "limit_fen": 2400},
            ],
            idempotency_key="short-auto-bid",
        )
        self.assertTrue(res["matched"])
        _, st, _ = self.svc.execute_settlement(
            settlement_id=res["match"]["settlement_id"],
            fault_mode="SHORTAGE",
            actual_deliverable_units=2800,
        )
        self.assertFalse(st["passed"])
        self.assertEqual(st["failure_code"], "QUOTA_SHORTAGE")
        # Buyer refunded P=1500 ONCE -> back to full 4000, frozen 0
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 4000)
        self.assertEqual(self._wallet("buyer_chen")["frozen_fen"], 0)
        # Seller lot keeps 200 bp consumed (NOT restored!), 2800 seller_available
        lot = next(p for p in self.svc.list_positions("seller_alice")["positions"] if p["lot_id"] == "LOT-PRO-A")
        self.assertEqual(lot["consumed_units"], 200)
        self.assertEqual(lot["seller_available_units"], 2800)
        # Both orders terminal, NOT re-listed
        bid_row = self.svc.list_buy_orders(user_id="buyer_chen")["buy_orders"][0]
        self.assertEqual(bid_row["status"], "FAILED")
        self.assertEqual(bid_row["reserved_fen"], 0)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_v01_schema_database_upgrade_migration_preserves_state(self) -> None:
        """Build a genuine v0.1 SQLite DB (without v0.2 columns/tables) and upgrade cleanly to v0.2."""
        with tempfile.TemporaryDirectory(prefix="tokenx_v01_mig_") as td:
            v1_db = Path(td) / "legacy_v01.db"
            conn = sqlite3.connect(str(v1_db))
            now_s = INITIAL_DEMO_EPOCH_S
            exp_2200 = parse_beijing_time("2026-12-31T22:00:00+08:00")
            l_2100 = parse_beijing_time("2026-12-31T21:00:00+08:00")
            d_1800 = now_s + 600
            # Exact v0.1 tables (NO buy_orders, NO buy_order_tiers, NO trade_match_details, NO priority_seq/markdown cols!)
            conn.executescript(
                f"""
                CREATE TABLE market_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    current_time_epoch_s INTEGER NOT NULL,
                    initial_total_cash_fen INTEGER NOT NULL,
                    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
                    env_label TEXT NOT NULL DEFAULT 'SIMULATED',
                    reset_count INTEGER NOT NULL DEFAULT 0,
                    seq_counter INTEGER NOT NULL DEFAULT 10,
                    updated_at_epoch_s INTEGER NOT NULL
                );
                CREATE TABLE users (user_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, role TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '', created_at_epoch_s INTEGER NOT NULL);
                CREATE TABLE wallets (user_id TEXT PRIMARY KEY, initial_fen INTEGER NOT NULL, available_fen INTEGER NOT NULL, frozen_fen INTEGER NOT NULL, updated_at_epoch_s INTEGER NOT NULL);
                CREATE TABLE token_plans (plan_id TEXT PRIMARY KEY, name TEXT NOT NULL, vendor_label TEXT NOT NULL, contract_type TEXT NOT NULL, plan_tier TEXT NOT NULL, shared_pool_key TEXT NOT NULL DEFAULT '', model_scope TEXT NOT NULL, cycle_total_units INTEGER NOT NULL, unit_label TEXT NOT NULL, token_equiv_per_unit INTEGER NOT NULL DEFAULT 0, rule_version TEXT NOT NULL);
                CREATE TABLE quota_lots (
                    lot_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, contract_type TEXT NOT NULL, seller_user_id TEXT NOT NULL, buyer_user_id TEXT,
                    plan_tier TEXT NOT NULL, shared_pool_key TEXT NOT NULL DEFAULT '', model_scope TEXT NOT NULL, cycle_id TEXT NOT NULL, rule_version TEXT NOT NULL,
                    quota_expires_at_s INTEGER NOT NULL, initial_units INTEGER NOT NULL, seller_available_units INTEGER NOT NULL, frozen_units INTEGER NOT NULL,
                    buyer_available_units INTEGER NOT NULL, consumed_units INTEGER NOT NULL, seller_consumed_units INTEGER NOT NULL DEFAULT 0, buyer_consumed_units INTEGER NOT NULL DEFAULT 0,
                    expired_units INTEGER NOT NULL, source_type TEXT NOT NULL DEFAULT 'PRIMARY_GRANT', created_at_epoch_s INTEGER NOT NULL, updated_at_epoch_s INTEGER NOT NULL
                );
                CREATE TABLE sell_orders (
                    order_id TEXT PRIMARY KEY, lot_id TEXT NOT NULL, seller_user_id TEXT NOT NULL, plan_id TEXT NOT NULL, contract_type TEXT NOT NULL,
                    quantity_units INTEGER NOT NULL, ask_price_fen INTEGER NOT NULL, listing_expires_at_s INTEGER NOT NULL, quota_expires_at_s INTEGER NOT NULL,
                    status TEXT NOT NULL, cancel_reason TEXT NOT NULL DEFAULT '', scenario_tag TEXT NOT NULL DEFAULT '', created_at_ms INTEGER NOT NULL,
                    locked_at_s INTEGER, closed_at_s INTEGER, updated_at_s INTEGER NOT NULL
                );
                CREATE TABLE trades (
                    trade_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, lot_id TEXT NOT NULL, seller_user_id TEXT NOT NULL, buyer_user_id TEXT NOT NULL,
                    contract_type TEXT NOT NULL, quantity_units INTEGER NOT NULL, price_fen INTEGER NOT NULL, min_remaining_s INTEGER NOT NULL,
                    accepted_at_s INTEGER NOT NULL, delivery_deadline_at_s INTEGER NOT NULL, quota_expires_at_s INTEGER NOT NULL,
                    status TEXT NOT NULL, failure_code TEXT NOT NULL DEFAULT '', failure_reason TEXT NOT NULL DEFAULT '', settled_at_s INTEGER, updated_at_s INTEGER NOT NULL
                );
                CREATE TABLE settlements (
                    settlement_id TEXT PRIMARY KEY, trade_id TEXT NOT NULL UNIQUE, order_id TEXT NOT NULL, lot_id TEXT NOT NULL, seller_user_id TEXT NOT NULL, buyer_user_id TEXT NOT NULL,
                    expected_original_units INTEGER NOT NULL, expected_quantity_units INTEGER NOT NULL, expected_plan_tier TEXT NOT NULL, expected_shared_pool_key TEXT NOT NULL,
                    expected_cycle_id TEXT NOT NULL, expected_rule_version TEXT NOT NULL, expected_quota_expires_at_s INTEGER NOT NULL, delivery_deadline_at_s INTEGER NOT NULL,
                    price_fen INTEGER NOT NULL, status TEXT NOT NULL, actual_deliverable_units INTEGER, actual_cycle_id TEXT NOT NULL DEFAULT '', actual_rule_version TEXT NOT NULL DEFAULT '',
                    verification_json TEXT NOT NULL DEFAULT '[]', failure_code TEXT NOT NULL DEFAULT '', failure_reason TEXT NOT NULL DEFAULT '', executed_at_s INTEGER,
                    created_at_s INTEGER NOT NULL, updated_at_s INTEGER NOT NULL
                );
                CREATE TABLE ledger_entries (
                    entry_id INTEGER PRIMARY KEY AUTOINCREMENT, entry_type TEXT NOT NULL, action TEXT NOT NULL, user_id TEXT NOT NULL, counterparty_user_id TEXT,
                    lot_id TEXT, order_id TEXT, trade_id TEXT, settlement_id TEXT, delta_available INTEGER NOT NULL DEFAULT 0, delta_frozen INTEGER NOT NULL DEFAULT 0,
                    delta_consumed INTEGER NOT NULL DEFAULT 0, delta_expired INTEGER NOT NULL DEFAULT 0, balance_available_after INTEGER NOT NULL, balance_frozen_after INTEGER NOT NULL,
                    unit_label TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', sim_time_epoch_s INTEGER NOT NULL, created_seq INTEGER NOT NULL
                );
                CREATE TABLE market_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL, actor_user_id TEXT, order_id TEXT, trade_id TEXT, settlement_id TEXT,
                    lot_id TEXT, summary TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{{}}', sim_time_epoch_s INTEGER NOT NULL
                );
                CREATE TABLE idempotency_keys (
                    idempotency_key TEXT NOT NULL, operation TEXT NOT NULL, actor_user_id TEXT NOT NULL, request_hash TEXT NOT NULL,
                    status_code INTEGER NOT NULL, response_json TEXT NOT NULL, created_at_epoch_s INTEGER NOT NULL,
                    PRIMARY KEY (idempotency_key, operation, actor_user_id)
                );

                INSERT INTO market_state VALUES (1, {now_s}, 5000, 'Asia/Shanghai', 'SIMULATED', 0, 10, {now_s});
                INSERT INTO users VALUES ('s1', '老卖家', 'SELLER', '', {now_s}), ('b1', '老买家', 'BUYER', '', {now_s});
                -- b1 has 1500 frozen in a pending legacy manual settlement!
                INSERT INTO wallets VALUES ('s1', 1000, 1000, 0, {now_s}), ('b1', 4000, 2500, 1500, {now_s});
                INSERT INTO token_plans VALUES ('PLAN-PRO100-WEEKLY', 'ChatGPT Pro 100（模拟）', 'OpenAI-Sim', 'WEEKLY', 'Pro 100', 'pool1', 'scope1', 10000, 'bp', 500, 'v2026.12');
                INSERT INTO quota_lots VALUES
                    ('LOT-OLD-LOCKED', 'PLAN-PRO100-WEEKLY', 'WEEKLY', 's1', NULL, 'Pro 100', 'pool1', 'scope1', '2026-W53', 'v2026.12', {exp_2200}, 3000, 0, 3000, 0, 0, 0, 0, 0, 'PRIMARY_GRANT', {now_s}, {now_s}),
                    ('LOT-OLD-OPEN', 'PLAN-PRO100-WEEKLY', 'WEEKLY', 's1', NULL, 'Pro 100', 'pool1', 'scope1', '2027-W01', 'v2026.12', {exp_2200}, 3000, 3000, 0, 0, 0, 0, 0, 0, 'PRIMARY_GRANT', {now_s}, {now_s});
                INSERT INTO sell_orders VALUES
                    ('ORD-OLD-LOCKED', 'LOT-OLD-LOCKED', 's1', 'PLAN-PRO100-WEEKLY', 'WEEKLY', 3000, 1500, {l_2100}, {exp_2200}, 'LOCKED', '', '', {(now_s - 600) * 1000}, {now_s}, NULL, {now_s}),
                    ('ORD-OLD-OPEN', 'LOT-OLD-OPEN', 's1', 'PLAN-PRO100-WEEKLY', 'WEEKLY', 3000, 1400, {l_2100}, {exp_2200}, 'OPEN', '', '', {(now_s - 300) * 1000}, NULL, NULL, {now_s});
                INSERT INTO trades VALUES ('TRD-OLD', 'ORD-OLD-LOCKED', 'LOT-OLD-LOCKED', 's1', 'b1', 'WEEKLY', 3000, 1500, 14400, {now_s}, {d_1800}, {exp_2200}, 'PENDING_SETTLEMENT', '', '', NULL, {now_s});
                INSERT INTO settlements VALUES ('STL-OLD', 'TRD-OLD', 'ORD-OLD-LOCKED', 'LOT-OLD-LOCKED', 's1', 'b1', 3000, 3000, 'Pro 100', 'pool1', '2026-W53', 'v2026.12', {exp_2200}, {d_1800}, 1500, 'PENDING', NULL, '', '', '[]', '', '', NULL, {now_s}, {now_s});
                """
            )
            conn.commit()
            conn.close()

            # Upgrade by instantiating v0.2 service (twice to verify repeatability/idempotency!)
            svc_up = C2CExchangeService(v1_db)
            svc_up = C2CExchangeService(v1_db)

            st = svc_up.get_system_state(active_user_id="b1")
            self.assertTrue(st["conservation"]["ok"])
            self.assertEqual(st["active_user"]["available_fen"], 2500)
            self.assertEqual(st["active_user"]["frozen_fen"], 1500)
            self.assertEqual(st["active_user"]["pending_settlement_frozen_fen"], 1500)
            self.assertEqual(st["active_user"]["open_bid_frozen_fen"], 0)

            # Settle legacy v0.1 pending settlement cleanly
            _, set_old, _ = svc_up.execute_settlement(settlement_id="STL-OLD", fault_mode="NONE")
            self.assertTrue(set_old["passed"])
            self.assertEqual(svc_up.get_system_state(active_user_id="s1")["active_user"]["available_fen"], 2500)

            # Now match a new v0.2 stepped buy order against the migrated legacy OPEN order ORD-OLD-OPEN (1400)!
            _, bid_new, _ = svc_up.create_buy_order(
                actor_user_id="b1",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=[{"min_remaining_s": 14400, "limit_fen": 1600}],
                idempotency_key="post-mig-bid",
            )
            self.assertTrue(bid_new["matched"])
            self.assertEqual(bid_new["match"]["order_id"], "ORD-OLD-OPEN")
            self.assertEqual(bid_new["match"]["locked_price_fen"], 1400)
            self.assertTrue(svc_up.get_system_state()["conservation"]["ok"])

    def test_v02_http_api_idempotency_and_book_projection(self) -> None:
        app = create_app(db_path=self.db_path)

        async def run() -> None:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # Missing Idempotency-Key on new buy-order endpoint MUST return 400
                r_no_key = await client.post(
                    "/api/c2c/buy-orders",
                    headers={"X-User-Id": "buyer_chen"},
                    json={
                        "plan_id": "PLAN-PRO100-WEEKLY",
                        "quantity_units": 3000,
                        "expires_at": LB_1900,
                        "tiers": [{"min_remaining_s": 7200, "limit_fen": 1000}],
                    },
                )
                self.assertEqual(r_no_key.status_code, 400)

                # With Idempotency-Key -> creates OPEN resting bid, replay returns exact cached response
                payload = {
                    "plan_id": "PLAN-PRO100-WEEKLY",
                    "quantity_units": 3000,
                    "expires_at": LB_1900,
                    "tiers": [
                        {"min_remaining_s": 7200, "limit_fen": 1000},
                        {"min_remaining_s": 14400, "limit_fen": 1400},
                    ],
                }
                r1 = await client.post(
                    "/api/c2c/buy-orders",
                    headers={"X-User-Id": "buyer_chen", "Idempotency-Key": "http-bid-k1"},
                    json=payload,
                )
                self.assertEqual(r1.status_code, 201)
                r2 = await client.post(
                    "/api/c2c/buy-orders",
                    headers={"X-User-Id": "buyer_chen", "Idempotency-Key": "http-bid-k1"},
                    json=payload,
                )
                self.assertEqual(r2.status_code, 201)
                self.assertEqual(r2.headers.get("X-Idempotent-Replay"), "true")
                self.assertEqual(r1.json()["buy_order_id"], r2.json()["buy_order_id"])

                # Conflicting payload with same key -> 409
                r_conf = await client.post(
                    "/api/c2c/buy-orders",
                    headers={"X-User-Id": "buyer_chen", "Idempotency-Key": "http-bid-k1"},
                    json={**payload, "tiers": [{"min_remaining_s": 7200, "limit_fen": 1050}]},
                )
                self.assertEqual(r_conf.status_code, 409)

                # Cross-expiry book projection at 22:00 counts multi-tier bid ONCE with B=1400
                r_book_22 = await client.get(
                    "/api/c2c/market/book?plan_id=PLAN-PRO100-WEEKLY&quantity_units=3000&reference_expiry_at=2026-12-31T22:00:00%2B08:00"
                )
                self.assertEqual(r_book_22.status_code, 200)
                bk22 = r_book_22.json()
                self.assertEqual(len(bk22["bids_for_reference_expiry"]), 1)
                self.assertEqual(bk22["bids_for_reference_expiry"][0]["effective_bid_fen"], 1400)

                # At 20:00 counts same bid ONCE with B=1000
                r_book_20 = await client.get(
                    "/api/c2c/market/book?plan_id=PLAN-PRO100-WEEKLY&quantity_units=3000&reference_expiry_at=2026-12-31T20:00:00%2B08:00"
                )
                self.assertEqual(r_book_20.status_code, 200)
                bk20 = r_book_20.json()
                self.assertEqual(len(bk20["bids_for_reference_expiry"]), 1)
                self.assertEqual(bk20["bids_for_reference_expiry"][0]["effective_bid_fen"], 1000)

        asyncio.run(run())

    def test_exception_rollback_leaves_no_partial_state(self) -> None:
        # Inject an exception mid-transaction (after buyer M is frozen & buy_order inserted, before commit)
        orig_lock = self.svc._lock_pair_in_tx

        def failing_lock(*args, **kwargs):
            raise RuntimeError("injected crash during match lock")

        self.svc._lock_pair_in_tx = failing_lock  # type: ignore[method-assign]
        try:
            with self.assertRaises(RuntimeError):
                self.svc.create_buy_order(
                    actor_user_id="buyer_chen",
                    plan_id="PLAN-PRO100-WEEKLY",
                    quantity_units=3000,
                    expires_at=LB_1900,
                    tiers=[{"min_remaining_s": 14400, "limit_fen": 1700}],
                    idempotency_key="rollback-test-key",
                )
        finally:
            self.svc._lock_pair_in_tx = orig_lock  # type: ignore[method-assign]

        # Entire transaction MUST have rolled back cleanly: 0 buy_orders, 0 frozen cash, ORD-A still OPEN!
        self.assertEqual(self.svc.list_buy_orders(user_id="buyer_chen")["count"], 0)
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 4000)
        self.assertEqual(self._wallet("buyer_chen")["frozen_fen"], 0)
        open_ids = {o["order_id"] for o in self.svc.list_market_orders()["orders"]}
        self.assertIn("ORD-A", open_ids)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_v02_restart_recovery_and_no_duplicate_markdown_trigger(self) -> None:
        # Set up an OPEN stepped bid + an OPEN markdown ask, restart before T, advance past T, restart again
        self.svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
        self.svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
        self.svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")

        _, lot_r, _ = self.svc.register_lot(
            actor_user_id="seller_alice",
            plan_id="PLAN-PRO100-WEEKLY",
            cycle_id="2027-W02",
            quota_expires_at="2026-12-31T22:10:00+08:00",
            initial_units=3000,
            idempotency_key="rst-lot",
        )
        _, ask_r, _ = self.svc.create_sell_order(
            actor_user_id="seller_alice",
            lot_id=lot_r["lot_id"],
            ask_price_fen=1800,
            listing_expires_at="2026-12-31T21:00:00+08:00",
            auto_markdown_lead_s=250 * 60,
            auto_markdown_price_fen=1500,
            idempotency_key="rst-ask",
        )
        _, bid_r, _ = self.svc.create_buy_order(
            actor_user_id="buyer_chen",
            plan_id="PLAN-PRO100-WEEKLY",
            quantity_units=3000,
            expires_at=LB_1900,
            tiers=[
                {"min_remaining_s": 7200, "limit_fen": 1200},
                {"min_remaining_s": 14400, "limit_fen": 1700},
                {"min_remaining_s": 28800, "limit_fen": 2400},
            ],
            idempotency_key="rst-bid",
        )

        # Restart 1 before markdown triggers: open bid, tiers, reserve, markdown schedule all persist!
        restarted1 = C2CExchangeService(self.db_path)
        bids1 = restarted1.list_buy_orders(user_id="buyer_chen")["buy_orders"]
        self.assertEqual(len(bids1), 1)
        self.assertEqual(len(bids1[0]["tiers"]), 3)
        self.assertEqual(bids1[0]["reserved_fen"], 2400)

        # Advance to 18:00:00 -> markdown triggers ONCE and matches!
        _, clk1, _ = restarted1.advance_clock(target_time="2026-12-31T18:00:00+08:00")
        self.assertEqual(len(clk1["triggered"]["triggered_markdowns"]), 1)
        self.assertEqual(len(clk1["triggered"]["auto_matched_trades"]), 1)

        # Restart 2 after markdown triggered and advance 1 minute -> MUST NOT re-trigger markdown!
        restarted2 = C2CExchangeService(self.db_path)
        _, clk2, _ = restarted2.advance_clock(delta_minutes=1)
        self.assertEqual(len(clk2["triggered"]["triggered_markdowns"]), 0)
        self.assertEqual(len(clk2["triggered"]["auto_matched_trades"]), 0)
        self.assertEqual(len(restarted2.list_orders_center(user_id=None)["all_trades"]), 1)
        self.assertTrue(restarted2.get_system_state()["conservation"]["ok"])


if __name__ == "__main__":
    unittest.main()
