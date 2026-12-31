"""End-to-end tests for Classroom Demo Scenarios A, B, C, D, E and Order Book Priority."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.service import C2CExchangeService


class TestExchangeScenarios(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="tokenx_test_")
        self.db_path = Path(self._tmp.name) / "test.db"
        self.svc = C2CExchangeService(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wallet(self, user_id: str) -> dict:
        st = self.svc.get_system_state(active_user_id=user_id)
        return st["active_user"]

    def test_price_time_priority_ranking(self) -> None:
        mkt = self.svc.list_market_orders()
        by_id = {o["order_id"]: o for o in mkt["orders"]}
        # Same spec, same price (15 CNY): ORD-A (17:40) ranks ahead of ORD-A2 (17:45)
        self.assertEqual(by_id["ORD-A"]["spec_rank"], 1)
        self.assertEqual(by_id["ORD-A2"]["spec_rank"], 2)
        self.assertLess(by_id["ORD-A"]["priority_index"], by_id["ORD-A2"]["priority_index"])

        # Same spec, different price: ORD-E (9.00 CNY, 17:38) ranks ahead of ORD-E2 (10.50 CNY, 17:35)
        self.assertEqual(by_id["ORD-E"]["spec_rank"], 1)
        self.assertEqual(by_id["ORD-E2"]["spec_rank"], 2)
        self.assertLess(by_id["ORD-E"]["priority_index"], by_id["ORD-E2"]["priority_index"])

    def test_scenario_a_full_lifecycle(self) -> None:
        # Valuation check at 17:50 with H = 4h
        ev = self.svc.evaluate_order("ORD-A", min_remaining_minutes=240)
        self.assertEqual(ev["valuation"]["max_bid_fen"], 1775)
        self.assertEqual(ev["valuation"]["conservative_max_bid_fen"], 1400)
        self.assertEqual(ev["valuation"]["expected_profit_fen"], 275)
        self.assertEqual(ev["times"]["delivery_deadline_display"], "2026-12-31 18:00:00")

        # Buyer (40 CNY) buys ORD-A (15 CNY)
        code, buy_res, _ = self.svc.buy_sell_order(
            actor_user_id="buyer_chen",
            order_id="ORD-A",
            min_remaining_minutes=240,
        )
        self.assertEqual(code, 200)
        self.assertEqual(buy_res["buyer_available_fen"], 2500)
        self.assertEqual(buy_res["buyer_frozen_fen"], 1500)

        # Advance clock to 18:00:00 (exact D) -> still valid for settlement!
        _, clk1, _ = self.svc.advance_clock(delta_minutes=10)
        self.assertEqual(clk1["current_display"], "2026-12-31 18:00:00")
        self.assertEqual(len(clk1["triggered"]["timed_out_settlements"]), 0)

        # Execute normal settlement
        _, st_res, _ = self.svc.execute_settlement(settlement_id=buy_res["settlement_id"], fault_mode="NONE")
        self.assertTrue(st_res["passed"])
        self.assertEqual(st_res["status"], "SETTLED")
        self.assertEqual(len(st_res["checks"]), 7)
        self.assertTrue(all(c["passed"] for c in st_res["checks"]))

        # Verify post-settlement wallets
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 2500)
        self.assertEqual(self._wallet("buyer_chen")["frozen_fen"], 0)
        self.assertEqual(self._wallet("seller_alice")["available_fen"], 2500)  # 10 + 15 = 25 CNY

        # Buyer consumes 12 pp (1200 bp)
        _, cons, _ = self.svc.consume_quota(actor_user_id="buyer_chen", lot_id="LOT-PRO-A", amount_units=1200)
        self.assertEqual(cons["remaining_available_units"], 1800)

        # Advance clock to 22:00:00 -> remaining 18 pp expires automatically
        _, clk2, _ = self.svc.advance_clock(target_time="2026-12-31T22:00:00+08:00")
        self.assertTrue(any(x["lot_id"] == "LOT-PRO-A" and x["buyer_expired_units"] == 1800 for x in clk2["triggered"]["expired_lots"]))

        pos = self.svc.list_positions("buyer_chen")["positions"]
        lot = next(p for p in pos if p["lot_id"] == "LOT-PRO-A")
        self.assertEqual(lot["consumed_units"], 1200)
        self.assertEqual(lot["expired_units"], 1800)
        self.assertEqual(lot["buyer_available_units"], 0)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_scenario_b_two_hours_remaining(self) -> None:
        ev = self.svc.evaluate_order("ORD-B", min_remaining_minutes=120)
        self.assertEqual(ev["times"]["effective_remaining_minutes"], 120)
        self.assertEqual(ev["valuation"]["max_bid_fen"], 900)
        self.assertEqual(ev["valuation"]["max_bid_cny"], "9.00")

    def test_scenario_c_shortage_28pp_cancels_and_refunds(self) -> None:
        _, buy_res, _ = self.svc.buy_sell_order(
            actor_user_id="buyer_chen",
            order_id="ORD-A",
            min_remaining_minutes=240,
        )
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 2500)

        _, st_res, _ = self.svc.execute_settlement(
            settlement_id=buy_res["settlement_id"],
            fault_mode="SHORTAGE",
            actual_deliverable_units=2800,
        )
        self.assertFalse(st_res["passed"])
        self.assertEqual(st_res["status"], "FAILED")
        self.assertEqual(st_res["failure_code"], "QUOTA_SHORTAGE")
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 4000)
        self.assertEqual(self._wallet("buyer_chen")["frozen_fen"], 0)
        self.assertEqual(self._wallet("seller_alice")["available_fen"], 1000)

        # Verify seller lot conservation: 2800 seller_available + 200 consumed = 3000 initial
        pos = self.svc.list_positions("seller_alice")["positions"]
        lot = next(p for p in pos if p["lot_id"] == "LOT-PRO-A")
        self.assertEqual(lot["seller_available_units"], 2800)
        self.assertEqual(lot["consumed_units"], 200)
        self.assertEqual(lot["frozen_units"], 0)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_scenario_d_timeout_1801_auto_cancels_and_unfreezes(self) -> None:
        _, buy_res, _ = self.svc.buy_sell_order(
            actor_user_id="buyer_chen",
            order_id="ORD-A",
            min_remaining_minutes=240,
        )
        self.assertEqual(buy_res["delivery_deadline_display"], "2026-12-31 18:00:00")

        # Advance 11 minutes -> 18:01:00 (> 18:00:00)
        _, clk, _ = self.svc.advance_clock(delta_minutes=11)
        self.assertEqual(clk["current_display"], "2026-12-31 18:01:00")
        self.assertEqual(len(clk["triggered"]["timed_out_settlements"]), 1)
        self.assertEqual(clk["triggered"]["timed_out_settlements"][0]["settlement_id"], buy_res["settlement_id"])

        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 4000)
        self.assertEqual(self._wallet("buyer_chen")["frozen_fen"], 0)

        # Seller quota unfrozen back to 3000 bp
        pos = self.svc.list_positions("seller_alice")["positions"]
        lot = next(p for p in pos if p["lot_id"] == "LOT-PRO-A")
        self.assertEqual(lot["seller_available_units"], 3000)
        self.assertEqual(lot["frozen_units"], 0)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_scenario_e_fixed_6000_points(self) -> None:
        _, buy_res, _ = self.svc.buy_sell_order(
            actor_user_id="buyer_diana",
            order_id="ORD-E",
            min_remaining_minutes=0,
        )
        _, st_res, _ = self.svc.execute_settlement(settlement_id=buy_res["settlement_id"], fault_mode="NONE")
        self.assertTrue(st_res["passed"])
        self.assertEqual(self._wallet("seller_alice")["available_fen"], 1900)  # 10 + 9 = 19 CNY

        _, cons, _ = self.svc.consume_quota(actor_user_id="buyer_diana", lot_id="LOT-FIX-E", amount_units=4200)
        self.assertEqual(cons["remaining_available_units"], 1800)

        self.svc.advance_clock(target_time="2027-01-01T00:00:00+08:00")
        pos = self.svc.list_positions("buyer_diana")["positions"]
        lot = next(p for p in pos if p["lot_id"] == "LOT-FIX-E")
        self.assertEqual(lot["consumed_units"], 4200)
        self.assertEqual(lot["expired_units"], 1800)
        self.assertEqual(lot["buyer_available_units"], 0)
        # Seller still keeps full 9 CNY
        self.assertEqual(self._wallet("seller_alice")["available_fen"], 1900)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])

    def test_wrong_cycle_and_rule_change_settlement_failures(self) -> None:
        # Wrong cycle
        _, buy1, _ = self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-A", min_remaining_minutes=60)
        _, st1, _ = self.svc.execute_settlement(settlement_id=buy1["settlement_id"], fault_mode="WRONG_CYCLE")
        self.assertFalse(st1["passed"])
        self.assertEqual(st1["failure_code"], "WRONG_CYCLE")
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 4000)

        # Rule version change
        _, buy2, _ = self.svc.buy_sell_order(actor_user_id="buyer_chen", order_id="ORD-A2", min_remaining_minutes=60)
        _, st2, _ = self.svc.execute_settlement(settlement_id=buy2["settlement_id"], fault_mode="RULE_CHANGE")
        self.assertFalse(st2["passed"])
        self.assertEqual(st2["failure_code"], "RULE_VERSION_MISMATCH")
        self.assertEqual(self._wallet("buyer_chen")["available_fen"], 4000)
        self.assertTrue(self.svc.get_system_state()["conservation"]["ok"])


if __name__ == "__main__":
    unittest.main()
