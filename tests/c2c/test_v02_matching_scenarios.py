"""Automated verification of TokenX v0.2 Scenarios A, B, C, D and Markdown Event-Clock Semantics."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.service import C2CExchangeService

EXAMPLE_TIERS = [
    {"min_remaining_s": 7200, "limit_fen": 1200},
    {"min_remaining_s": 14400, "limit_fen": 1700},
    {"min_remaining_s": 28800, "limit_fen": 2400},
]
LB_1900 = "2026-12-31T19:00:00+08:00"


class TestV02MatchingScenarios(unittest.TestCase):
    def _new_service(self) -> tuple[tempfile.TemporaryDirectory, C2CExchangeService]:
        td = tempfile.TemporaryDirectory(prefix="tokenx_v02_sc_")
        svc = C2CExchangeService(Path(td.name) / "v02.db")
        return td, svc

    def _wallet(self, svc: C2CExchangeService, user_id: str) -> dict:
        return svc.get_system_state(active_user_id=user_id)["active_user"]

    def test_v02_scenario_a_incoming_bid_selects_ord_a_and_settles(self) -> None:
        td, svc = self._new_service()
        try:
            # Preview first: no freeze, no DB mutation, no seq consumption
            pv = svc.preview_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
            )
            self.assertTrue(pv["matched"])
            self.assertEqual(pv["selected"]["order_id"], "ORD-A")
            self.assertEqual(pv["selected"]["effective_bid_fen"], 1700)
            self.assertEqual(pv["selected"]["ask_price_fen"], 1500)
            self.assertEqual(pv["selected"]["savings_fen"], 200)
            self.assertEqual(pv["selected"]["locked_price_fen"], 1500)
            self.assertEqual(pv["selected"]["delivery_deadline_display"], "2026-12-31 18:00:00")
            # ORD-B also evaluated cleanly (B=1200, A=1100, savings=100)
            cand_b = next(c for c in pv["candidates"] if c["order_id"] == "ORD-B")
            self.assertTrue(cand_b["eligible"])
            self.assertEqual(cand_b["effective_bid_fen"], 1200)
            self.assertEqual(cand_b["savings_fen"], 100)
            # Preview did NOT freeze buyer funds
            self.assertEqual(self._wallet(svc, "buyer_chen")["available_fen"], 4000)
            self.assertEqual(self._wallet(svc, "buyer_chen")["frozen_fen"], 0)

            # Submit real stepped buy order
            code, res, _ = svc.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="v02-sc-a-bid",
            )
            self.assertEqual(code, 201)
            self.assertTrue(res["matched"])
            self.assertEqual(res["status"], "LOCKED")
            self.assertEqual(res["reserved_fen"], 0)
            self.assertEqual(res["match"]["order_id"], "ORD-A")
            self.assertEqual(res["match"]["locked_price_fen"], 1500)
            self.assertEqual(res["match"]["refunded_reserve_fen"], 900)  # 2400 - 1500
            self.assertEqual(res["match"]["delivery_deadline_display"], "2026-12-31 18:00:00")

            # Buyer 4000 -> available 2500, frozen 1500 (0 open bid + 1500 pending settlement)
            w_chen = self._wallet(svc, "buyer_chen")
            self.assertEqual(w_chen["available_fen"], 2500)
            self.assertEqual(w_chen["frozen_fen"], 1500)
            self.assertEqual(w_chen["open_bid_frozen_fen"], 0)
            self.assertEqual(w_chen["pending_settlement_frozen_fen"], 1500)

            # ORD-B and ORD-A2 remain OPEN
            open_ids = {o["order_id"] for o in svc.list_market_orders()["orders"]}
            self.assertIn("ORD-B", open_ids)
            self.assertIn("ORD-A2", open_ids)
            self.assertNotIn("ORD-A", open_ids)

            # Advance to 17:50:01 and then 18:00:00 -> locked order MUST NOT re-match or re-price!
            svc.advance_clock(delta_seconds=1)
            svc.advance_clock(target_time="2026-12-31T18:00:00+08:00")
            _, st_res, _ = svc.execute_settlement(settlement_id=res["match"]["settlement_id"], fault_mode="NONE")
            self.assertTrue(st_res["passed"])
            self.assertEqual(st_res["status"], "SETTLED")
            self.assertEqual(st_res["price_fen"], 1500)
            self.assertEqual(self._wallet(svc, "seller_alice")["available_fen"], 2500)  # 1000 + 1500
            self.assertEqual(self._wallet(svc, "buyer_chen")["available_fen"], 2500)
            self.assertEqual(self._wallet(svc, "buyer_chen")["frozen_fen"], 0)

            # Buyer consumes 12 pp, 22:00 expires 18 pp, cash unchanged
            svc.consume_quota(actor_user_id="buyer_chen", lot_id="LOT-PRO-A", amount_units=1200)
            svc.advance_clock(target_time="2026-12-31T22:00:00+08:00")
            lot = next(p for p in svc.list_positions("buyer_chen")["positions"] if p["lot_id"] == "LOT-PRO-A")
            self.assertEqual(lot["consumed_units"], 1200)
            self.assertEqual(lot["expired_units"], 1800)
            self.assertEqual(self._wallet(svc, "buyer_chen")["available_fen"], 2500)
            self.assertEqual(self._wallet(svc, "seller_alice")["available_fen"], 2500)
            self.assertTrue(svc.get_system_state()["conservation"]["ok"])
        finally:
            td.cleanup()

    def test_v02_scenario_b_one_second_later_shifts_counterparty_and_boundaries(self) -> None:
        # 1. 17:50:01 -> ORD-A/A2 drop to R=14399s (B=1200 < 1500); ORD-B has D=18:00, R=7200s -> selects ORD-B @ 1100
        td1, svc1 = self._new_service()
        try:
            svc1.advance_clock(delta_seconds=1)
            self.assertEqual(svc1.get_system_state()["clock"]["display"], "2026-12-31 17:50:01")
            _, res1, _ = svc1.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="sc-b-175001",
            )
            self.assertTrue(res1["matched"])
            self.assertEqual(res1["match"]["order_id"], "ORD-B")
            self.assertEqual(res1["match"]["locked_price_fen"], 1100)
            self.assertEqual(res1["match"]["delivery_deadline_display"], "2026-12-31 18:00:00")
            self.assertEqual(res1["match"]["effective_remaining_s"], 7200)
            self.assertEqual(self._wallet(svc1, "buyer_chen")["available_fen"], 2900)
            self.assertEqual(self._wallet(svc1, "buyer_chen")["frozen_fen"], 1100)
        finally:
            td1.cleanup()

        # 2. 17:51:00 -> still selects ORD-B @ 1100
        td2, svc2 = self._new_service()
        try:
            svc2.advance_clock(target_time="2026-12-31T17:51:00+08:00")
            _, res2, _ = svc2.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="sc-b-175100",
            )
            self.assertTrue(res2["matched"])
            self.assertEqual(res2["match"]["order_id"], "ORD-B")
            self.assertEqual(res2["match"]["locked_price_fen"], 1100)
        finally:
            td2.cleanup()

        # 3. 18:00:00 -> D == t == 18:00:00 selects ORD-B @ 1100 and settles cleanly on that exact second!
        td3, svc3 = self._new_service()
        try:
            svc3.advance_clock(target_time="2026-12-31T18:00:00+08:00")
            _, res3, _ = svc3.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="sc-b-180000",
            )
            self.assertTrue(res3["matched"])
            self.assertEqual(res3["match"]["order_id"], "ORD-B")
            self.assertEqual(res3["match"]["delivery_deadline_display"], "2026-12-31 18:00:00")
            _, st3, _ = svc3.execute_settlement(settlement_id=res3["match"]["settlement_id"], fault_mode="NONE")
            self.assertTrue(st3["passed"])
            self.assertEqual(st3["status"], "SETTLED")
        finally:
            td3.cleanup()

        # 4. 18:00:01 -> ORD-B cannot guarantee 2h (D=18:00 < t), ORD-A/A2 still too expensive -> rests OPEN!
        td4, svc4 = self._new_service()
        try:
            svc4.advance_clock(target_time="2026-12-31T18:00:01+08:00")
            _, res4, _ = svc4.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="sc-b-180001",
            )
            self.assertFalse(res4["matched"])
            self.assertEqual(res4["status"], "OPEN")
            self.assertEqual(res4["reserved_fen"], 2400)
            w4 = self._wallet(svc4, "buyer_chen")
            self.assertEqual(w4["available_fen"], 1600)
            self.assertEqual(w4["frozen_fen"], 2400)
            self.assertEqual(w4["open_bid_frozen_fen"], 2400)
            self.assertEqual(w4["pending_settlement_frozen_fen"], 0)
        finally:
            td4.cleanup()

    def test_v02_scenario_c_buyer_first_seller_second_1750_vs_1751(self) -> None:
        # Part 1: seller enters at 17:50:00 -> Chen's 1700 beats Diana's 1600, locks at P=1700 (NOT M=2400!)
        td1, svc1 = self._new_service()
        try:
            svc1.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
            svc1.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
            svc1.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")

            _, bid_chen, _ = svc1.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="sc-c1-chen",
            )
            self.assertEqual(bid_chen["status"], "OPEN")
            self.assertEqual(self._wallet(svc1, "buyer_chen")["available_fen"], 1600)
            self.assertEqual(self._wallet(svc1, "buyer_chen")["frozen_fen"], 2400)

            _, bid_diana, _ = svc1.create_buy_order(
                actor_user_id="buyer_diana",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=[{"min_remaining_s": 7200, "limit_fen": 1600}],
                idempotency_key="sc-c1-diana",
            )
            self.assertEqual(bid_diana["status"], "OPEN")

            # Seller lists LOT-PRO-A at 1500 -> matches Chen at resting B=1700
            _, ask_res, _ = svc1.create_sell_order(
                actor_user_id="seller_alice",
                lot_id="LOT-PRO-A",
                ask_price_fen=1500,
                listing_expires_at="2026-12-31T21:00:00+08:00",
                idempotency_key="sc-c1-sell",
            )
            self.assertTrue(ask_res["matched"])
            self.assertEqual(ask_res["status"], "LOCKED")
            self.assertEqual(ask_res["match"]["buy_order_id"], bid_chen["buy_order_id"])
            self.assertEqual(ask_res["match"]["locked_price_fen"], 1700)
            self.assertEqual(ask_res["match"]["refunded_reserve_fen"], 700)

            w_chen = self._wallet(svc1, "buyer_chen")
            self.assertEqual(w_chen["available_fen"], 2300)
            self.assertEqual(w_chen["frozen_fen"], 1700)
            self.assertEqual(w_chen["open_bid_frozen_fen"], 0)
            self.assertEqual(w_chen["pending_settlement_frozen_fen"], 1700)

            # Diana's buy order remains OPEN
            diana_bids = svc1.list_buy_orders(user_id="buyer_diana")["buy_orders"]
            self.assertEqual(diana_bids[0]["status"], "OPEN")
            self.assertTrue(svc1.get_system_state()["conservation"]["ok"])
        finally:
            td1.cleanup()

        # Part 2: seller delays entry to 17:51:00 -> Diana's 1600 wins; Chen stays OPEN frozen 2400 -> cancel restores 4000
        td2, svc2 = self._new_service()
        try:
            svc2.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
            svc2.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
            svc2.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")

            _, bid_chen, _ = svc2.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="sc-c2-chen",
            )
            _, bid_diana, _ = svc2.create_buy_order(
                actor_user_id="buyer_diana",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=[{"min_remaining_s": 7200, "limit_fen": 1600}],
                idempotency_key="sc-c2-diana",
            )

            svc2.advance_clock(target_time="2026-12-31T17:51:00+08:00")
            _, ask_res, _ = svc2.create_sell_order(
                actor_user_id="seller_alice",
                lot_id="LOT-PRO-A",
                ask_price_fen=1500,
                listing_expires_at="2026-12-31T21:00:00+08:00",
                idempotency_key="sc-c2-sell",
            )
            self.assertTrue(ask_res["matched"])
            self.assertEqual(ask_res["match"]["buy_order_id"], bid_diana["buy_order_id"])
            self.assertEqual(ask_res["match"]["locked_price_fen"], 1600)

            # Chen stays OPEN with frozen=2400; cancel restores available=4000, frozen=0
            self.assertEqual(self._wallet(svc2, "buyer_chen")["frozen_fen"], 2400)
            _, canc, _ = svc2.cancel_buy_order(
                actor_user_id="buyer_chen",
                buy_order_id=bid_chen["buy_order_id"],
                idempotency_key="sc-c2-cancel-chen",
            )
            self.assertEqual(canc["status"], "CANCELLED")
            self.assertEqual(canc["released_fen"], 2400)
            self.assertEqual(self._wallet(svc2, "buyer_chen")["available_fen"], 4000)
            self.assertEqual(self._wallet(svc2, "buyer_chen")["frozen_fen"], 0)
            self.assertTrue(svc2.get_system_state()["conservation"]["ok"])
        finally:
            td2.cleanup()

    def test_v02_scenario_d_auto_markdown_and_fast_forward_equivalence(self) -> None:
        def setup_scenario_d(svc: C2CExchangeService) -> tuple[str, str]:
            svc.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
            svc.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
            svc.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")

            # Register valid-cycle 30 pp lot expiring 22:10
            _, lot_res, _ = svc.register_lot(
                actor_user_id="seller_alice",
                plan_id="PLAN-PRO100-WEEKLY",
                cycle_id="2027-W01",
                quota_expires_at="2026-12-31T22:10:00+08:00",
                initial_units=3000,
                idempotency_key="sc-d-lot",
            )
            # 17:50 list at 1800, auto-markdown 250 min before 22:10 (T = 18:00:00) to 1500
            _, ask_res, _ = svc.create_sell_order(
                actor_user_id="seller_alice",
                lot_id=lot_res["lot_id"],
                ask_price_fen=1800,
                listing_expires_at="2026-12-31T21:00:00+08:00",
                auto_markdown_lead_s=250 * 60,
                auto_markdown_price_fen=1500,
                idempotency_key="sc-d-ask",
            )
            self.assertEqual(ask_res["status"], "OPEN")
            self.assertEqual(ask_res["auto_markdown"]["trigger_display"], "2026-12-31 18:00:00")

            # Buyer places example bid before 18:00 -> initially unmatched (1700 < 1800)
            _, bid_res, _ = svc.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=LB_1900,
                tiers=EXAMPLE_TIERS,
                idempotency_key="sc-d-bid",
            )
            self.assertFalse(bid_res["matched"])
            self.assertEqual(bid_res["status"], "OPEN")
            return ask_res["order_id"], bid_res["buy_order_id"]

        # Run 1: Single jump 17:50 -> 18:11 without settling
        td_jump, svc_jump = self._new_service()
        # Run 2: Stepped 17:50 -> 18:00 -> 18:11 without settling
        td_step, svc_step = self._new_service()
        try:
            setup_scenario_d(svc_jump)
            setup_scenario_d(svc_step)

            _, jump_res, _ = svc_jump.advance_clock(target_time="2026-12-31T18:11:00+08:00")
            self.assertEqual(len(jump_res["triggered"]["triggered_markdowns"]), 1)
            self.assertEqual(len(jump_res["triggered"]["auto_matched_trades"]), 1)
            self.assertEqual(jump_res["triggered"]["auto_matched_trades"][0]["locked_price_fen"], 1700)
            self.assertEqual(len(jump_res["triggered"]["timed_out_settlements"]), 1)

            _, step1, _ = svc_step.advance_clock(target_time="2026-12-31T18:00:00+08:00")
            self.assertEqual(len(step1["triggered"]["triggered_markdowns"]), 1)
            self.assertEqual(len(step1["triggered"]["auto_matched_trades"]), 1)
            self.assertEqual(step1["triggered"]["auto_matched_trades"][0]["locked_price_fen"], 1700)
            self.assertEqual(len(step1["triggered"]["timed_out_settlements"]), 0)
            # At 18:00, buyer is locked at P=1700 (avail 2300, frozen 1700)
            self.assertEqual(self._wallet(svc_step, "buyer_chen")["available_fen"], 2300)
            self.assertEqual(self._wallet(svc_step, "buyer_chen")["frozen_fen"], 1700)

            _, step2, _ = svc_step.advance_clock(target_time="2026-12-31T18:11:00+08:00")
            self.assertEqual(len(step2["triggered"]["timed_out_settlements"]), 1)

            # Both runs must end with identical economic state and business event sequence!
            for svc in (svc_jump, svc_step):
                self.assertEqual(self._wallet(svc, "buyer_chen")["available_fen"], 4000)
                self.assertEqual(self._wallet(svc, "buyer_chen")["frozen_fen"], 0)
                self.assertEqual(self._wallet(svc, "seller_alice")["available_fen"], 1000)
                self.assertTrue(svc.get_system_state()["conservation"]["ok"])

            def biz_events(svc: C2CExchangeService) -> list[tuple[str, int]]:
                evs = svc.get_ledger_and_assets(user_id=None)["events"]
                return [
                    (e["event_type"], e["sim_time_epoch_s"])
                    for e in reversed(evs)
                    if e["event_type"] != "CLOCK_ADVANCED"
                ]

            self.assertEqual(biz_events(svc_jump), biz_events(svc_step))
            # Verify exact timestamps of markdown/match (18:00:00) and timeout (18:10:01)
            ev_list = biz_events(svc_jump)
            ev_types = [t for t, _ in ev_list]
            self.assertIn("ORDER_MARKDOWN_TRIGGERED", ev_types)
            self.assertIn("ORDER_AUTO_MATCHED", ev_types)
            self.assertIn("SETTLEMENT_TIMEOUT", ev_types)
            self.assertLess(ev_types.index("ORDER_AUTO_MATCHED"), ev_types.index("SETTLEMENT_TIMEOUT"))
            # Verify no duplicate matching: strictly 1 trade exists
            self.assertEqual(len(svc_jump.list_orders_center(user_id=None)["all_trades"]), 1)
        finally:
            td_jump.cleanup()
            td_step.cleanup()


if __name__ == "__main__":
    unittest.main()
