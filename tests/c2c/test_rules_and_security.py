"""Tests for domain invariants, authorization, anti-abuse, and shared pool uniqueness."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.errors import ConflictError, ForbiddenError, ValidationError
from tokenx.c2c.service import C2CExchangeService


class TestRulesAndSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokenx_rules_")
        self.svc = C2CExchangeService(Path(self._tmp.name) / "rules.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_forbid_self_trade(self) -> None:
        with self.assertRaises(ForbiddenError) as ctx:
            self.svc.buy_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
        self.assertEqual(ctx.exception.code, "SELF_TRADE_FORBIDDEN")

    def test_forbid_duplicate_listing_and_unauthorized_listing(self) -> None:
        # LOT-PRO-A already has OPEN order ORD-A
        with self.assertRaises(ConflictError) as ctx:
            self.svc.create_sell_order(actor_user_id="seller_alice", lot_id="LOT-PRO-A", ask_price_fen=1500)
        self.assertEqual(ctx.exception.code, "DUPLICATE_LISTING")

        # Another user cannot list seller_bob's unlisted lot
        with self.assertRaises(ForbiddenError) as ctx:
            self.svc.create_sell_order(actor_user_id="seller_alice", lot_id="LOT-CODE-FREE", ask_price_fen=1000)
        self.assertEqual(ctx.exception.code, "NOT_LOT_OWNER")

    def test_forbid_secondary_resale_and_duplicate_sale(self) -> None:
        _, buy_res, _ = self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-A")
        self.svc.execute_settlement(settlement_id=buy_res["settlement_id"])

        # Buyer tries to resell purchased lot -> forbidden
        with self.assertRaises(ForbiddenError) as ctx:
            self.svc.create_sell_order(actor_user_id="buyer_chen", lot_id="LOT-PRO-A", ask_price_fen=1600)
        self.assertEqual(ctx.exception.code, "RESALE_FORBIDDEN")

        # Original seller tries to sell sold lot again -> rejected
        with self.assertRaises(ConflictError) as ctx:
            self.svc.create_sell_order(actor_user_id="seller_alice", lot_id="LOT-PRO-A", ask_price_fen=1500)
        self.assertEqual(ctx.exception.code, "LOT_UNAVAILABLE")

    def test_forbid_cancel_locked_or_unauthorized_cancel(self) -> None:
        # Buyer cannot cancel seller's order
        with self.assertRaises(ForbiddenError):
            self.svc.cancel_sell_order(actor_user_id="buyer_chen", order_id="ORD-A")

        # Seller can cancel OPEN order ORD-A2
        code, res, _ = self.svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
        self.assertEqual(code, 200)
        self.assertEqual(res["status"], "CANCELLED")

        # Once locked by buyer, seller cannot cancel ORD-A
        self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-A")
        with self.assertRaises(ConflictError) as ctx:
            self.svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
        self.assertEqual(ctx.exception.code, "ORDER_ALREADY_LOCKED")

    def test_forbid_over_consumption_and_unauthorized_consumption(self) -> None:
        _, buy_res, _ = self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-E")
        self.svc.execute_settlement(settlement_id=buy_res["settlement_id"])

        # Seller cannot consume buyer's settled lot
        with self.assertRaises(ForbiddenError):
            self.svc.consume_quota(actor_user_id="seller_alice", lot_id="LOT-FIX-E", amount_units=100)

        # Buyer cannot consume more than 6000
        with self.assertRaises(ValidationError) as ctx:
            self.svc.consume_quota(actor_user_id="buyer_chen", lot_id="LOT-FIX-E", amount_units=6001)
        self.assertEqual(ctx.exception.code, "OVER_CONSUMPTION")

    def test_forbid_insufficient_funds(self) -> None:
        # seller_bob creates an expensive listing (45 CNY), buyer_chen only has 40 CNY
        _, ord_res, _ = self.svc.create_sell_order(
            actor_user_id="seller_bob",
            lot_id="LOT-CODE-FREE",
            ask_price_fen=4500,
        )
        with self.assertRaises(ValidationError) as ctx:
            self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id=ord_res["order_id"])
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_FUNDS")

    def test_forbid_deadline_before_now_and_expired_trade(self) -> None:
        # At 17:50, ORD-A expires at 22:00 (4h10m). Requesting H=5h (300m) => D = 17:00 < 17:50 -> rejected!
        with self.assertRaises(ValidationError) as ctx:
            self.svc.buy_sell_order(
                actor_user_id="buyer_chen",
                order_id="ORD-A",
                min_remaining_minutes=300,
            )
        self.assertEqual(ctx.exception.code, "DEADLINE_BEFORE_NOW")

        # Advance past ORD-B listing expiry (19:30)
        self.svc.advance_clock(target_time="2026-12-31T19:35:00+08:00")
        with self.assertRaises(ConflictError):
            self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-B")

    def test_forbid_duplicate_settlement(self) -> None:
        _, buy_res, _ = self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-A")
        self.svc.execute_settlement(settlement_id=buy_res["settlement_id"])
        with self.assertRaises(ConflictError) as ctx:
            self.svc.execute_settlement(settlement_id=buy_res["settlement_id"])
        self.assertEqual(ctx.exception.code, "DUPLICATE_SETTLEMENT")

    def test_shared_pool_chatgpt_codex_registered_once_per_cycle(self) -> None:
        # seller_alice already has ChatGPT Pro 100 in pool 'openai_pro100_chatgpt_codex' for cycle '2026-W53'.
        # Registering Codex Pro 100 (same shared pool) in '2026-W53' MUST be rejected!
        with self.assertRaises(ConflictError) as ctx:
            self.svc.register_lot(
                actor_user_id="seller_alice",
                plan_id="PLAN-CODEX100-WEEKLY",
                cycle_id="2026-W53",
                quota_expires_at="2026-12-31T22:00:00+08:00",
                initial_units=2000,
            )
        self.assertEqual(ctx.exception.code, "SHARED_POOL_DUPLICATE")

        # Registering in a different cycle ('2027-W01') is allowed
        code, res, _ = self.svc.register_lot(
            actor_user_id="seller_alice",
            plan_id="PLAN-CODEX100-WEEKLY",
            cycle_id="2027-W01",
            quota_expires_at="2027-01-07T22:00:00+08:00",
            initial_units=2000,
        )
        self.assertEqual(code, 201)
        self.assertEqual(res["cycle_id"], "2027-W01")


if __name__ == "__main__":
    unittest.main()
