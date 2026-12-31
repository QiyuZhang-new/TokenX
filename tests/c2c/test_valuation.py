"""Unit tests for the independent valuation module and C++20 pricing kernel."""

from __future__ import annotations

import unittest

from tokenx.c2c.clock import parse_beijing_time
from tokenx.c2c.errors import ValidationError
from tokenx.c2c.valuation import (
    ValuationInput,
    evaluate_for_order_at_time,
    evaluate_quota,
)


class TestValuationModule(unittest.TestCase):
    def test_scenario_a_weekly_4h(self) -> None:
        res = evaluate_quota(
            ValuationInput(
                contract_type="WEEKLY",
                available_units=3000,  # 30 pp
                available_minutes=240,  # 4 hours
                ask_price_fen=1500,  # 15.00 CNY
                include_curve=True,
                curve_max_minutes=300,
                curve_step_minutes=30,
            )
        )
        self.assertEqual(res["gross_expected_value_fen"], 1875)
        self.assertEqual(res["max_bid_fen"], 1775)
        self.assertEqual(res["max_bid_cny"], "17.75")
        self.assertEqual(res["conservative_max_bid_fen"], 1400)
        self.assertEqual(res["conservative_max_bid_cny"], "14.00")
        self.assertEqual(res["expected_profit_fen"], 275)
        self.assertEqual(res["expected_profit_cny"], "2.75")
        self.assertAlmostEqual(res["expected_usable_units"], 2000.0, places=3)
        self.assertTrue(res["advisory_only"])
        self.assertIn("curve", res)
        # Curve is non-decreasing with remaining time
        pts = res["curve"]
        for i in range(1, len(pts)):
            self.assertGreater(pts[i]["minutes"], pts[i - 1]["minutes"])
            self.assertGreaterEqual(pts[i]["max_bid_fen"], pts[i - 1]["max_bid_fen"])

    def test_scenario_b_weekly_2h(self) -> None:
        res = evaluate_quota(
            ValuationInput(
                contract_type="WEEKLY",
                available_units=3000,
                available_minutes=120,
                ask_price_fen=1100,
            )
        )
        self.assertEqual(res["gross_expected_value_fen"], 1000)
        self.assertEqual(res["max_bid_fen"], 900)
        self.assertEqual(res["max_bid_cny"], "9.00")
        self.assertEqual(res["conservative_max_bid_fen"], 900)
        self.assertEqual(res["expected_profit_fen"], -200)

    def test_scenario_e_fixed_valuation(self) -> None:
        res = evaluate_quota(
            ValuationInput(
                contract_type="FIXED",
                available_units=6000,
                available_minutes=360,
                ask_price_fen=900,
                include_curve=True,
            )
        )
        self.assertEqual(res["gross_expected_value_fen"], 1800)
        self.assertEqual(res["max_bid_fen"], 1700)
        self.assertEqual(res["expected_profit_fen"], 800)
        self.assertEqual(res["expected_usable_units"], 6000.0)

        # Time constrained: 2h * 1000 pts/h = 2000 pts -> gross 6 CNY -> max_bid 5 CNY
        res_2h = evaluate_quota(
            ValuationInput(
                contract_type="FIXED",
                available_units=6000,
                available_minutes=120,
                ask_price_fen=900,
            )
        )
        self.assertEqual(res_2h["max_bid_fen"], 500)
        self.assertEqual(res_2h["expected_profit_fen"], -400)

    def test_custom_params_and_deadline_effective_time(self) -> None:
        t_1750 = parse_beijing_time("2026-12-31T17:50:00+08:00")
        t_2200 = parse_beijing_time("2026-12-31T22:00:00+08:00")
        res = evaluate_for_order_at_time(
            contract_type="WEEKLY",
            quantity_units=3000,
            ask_price_fen=1500,
            now_s=t_1750,
            quota_expires_at_s=t_2200,
            min_remaining_minutes=240,
            params={
                "tasks_per_hour": 10.0,
                "value_per_task_cny": 1.5,
                "fixed_cost_cny": 2.0,
            },
        )
        # At 10 tasks/h for 4h -> time limit = 40 tasks:
        # low (50bp): min(60, 40) = 40; norm (100bp): min(30, 40) = 30; high (200bp): min(15, 40) = 15
        # expected tasks = 0.25*40 + 0.5*30 + 0.25*15 = 28.75 -> gross = 28.75 * 1.5 = 43.125 -> 4313 fen
        self.assertTrue(res["deadline"]["accepted"])
        self.assertEqual(res["effective_remaining_minutes"], 240)
        self.assertEqual(res["max_bid_fen"], 4113)

    def test_invalid_params_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            evaluate_quota(
                ValuationInput(
                    contract_type="WEEKLY",
                    available_units=3000,
                    available_minutes=120,
                    ask_price_fen=1000,
                    params={"tasks_per_hour": -1},
                )
            )
        with self.assertRaises(ValidationError):
            evaluate_quota(
                ValuationInput(
                    contract_type="WEEKLY",
                    available_units=3000,
                    available_minutes=120,
                    ask_price_fen=1000,
                    params={"scenarios": [{"name": "bad", "cost_bp": 0, "prob_bps": 10000}]},
                )
            )


if __name__ == "__main__":
    unittest.main()
