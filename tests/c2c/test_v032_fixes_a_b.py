"""Regression tests for TokenX v0.3.2 Fixes A (trade/lot/consumption attribution) and B (fixed-point markdown)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.clock import parse_beijing_time
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.scenario import (
    AgentProfile,
    DeliveryQuality,
    InitialLotSpec,
    TaskOpportunity,
    WorldBlueprint,
    load_scenarios_config,
    load_strategy_params,
)
from tokenx.c2c.sim.strategies import (
    SellerMarkdownStrategy,
    apply_discount_fen,
    build_strategy,
    parse_discount_bps,
)
from tokenx.c2c.sim.web_api import SimManager
from tokenx.c2c.sim.workload import generate_world_blueprint


class TestV032FixesAB(unittest.TestCase):
    def test_a_base_seed_1012_s2_d60_failed_attempt_has_zero_consumption_and_lots_conserve(self) -> None:
        cfg = load_scenarios_config()
        params = load_strategy_params()
        bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=1012, config=cfg)
        strategies = {
            a.agent_id: build_strategy("S2_D60" if a.agent_id == "ws_05" else ("B2" if a.side == "BUYER" else "S2"))
            for a in bp.agents
        }
        with tempfile.TemporaryDirectory(prefix="tx_v032_a1012_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "sim.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=params,
                record_snapshots=False,
            )
            try:
                summ = eng.run_to_end()
            finally:
                eng.close()

        # Must expose full lot-level ledger with 1 row per initial lot
        self.assertIn("lots", summ)
        lots_by_id = {l["lot_id"]: l for l in summ["lots"]}
        self.assertEqual(len(lots_by_id), sum(len(a.initial_lots) for a in bp.agents))

        # Check SIMLOT-WS_05 trades: failed TRD-00000171 (wb_06) MUST have 0 actual payment/friction/consumption/expiry
        ws05_trades = [t for t in summ["trades"] if t["lot_id"] == "SIMLOT-WS_05"]
        failed_ws05 = [t for t in ws05_trades if t["status"] != "SETTLED"]
        settled_ws05 = [t for t in ws05_trades if t["status"] == "SETTLED"]
        self.assertEqual(len(failed_ws05), 1, f"Expected 1 failed attempt on SIMLOT-WS_05, got {ws05_trades}")
        self.assertEqual(len(settled_ws05), 1, f"Expected 1 settled trade on SIMLOT-WS_05, got {ws05_trades}")

        f_tr = failed_ws05[0]
        self.assertEqual(f_tr["buyer_user_id"], "wb_06")
        self.assertEqual(f_tr["failure_code"], "WRONG_CYCLE")
        self.assertEqual(f_tr["price_fen"], 900)
        self.assertEqual(f_tr["actual_paid_fen"], 0)
        self.assertEqual(f_tr["actual_delivered_units"], 0)
        self.assertEqual(f_tr["buyer_friction_fen"], 0)
        self.assertEqual(f_tr["buyer_task_consumed_units"], 0)
        self.assertEqual(f_tr["buyer_tasks_completed"], 0)
        self.assertEqual(f_tr["buyer_task_value_fen"], 0)
        self.assertEqual(f_tr["buyer_expired_units"], 0)
        self.assertEqual(f_tr["expired_units"], 0)

        s_tr = settled_ws05[0]
        self.assertEqual(s_tr["buyer_user_id"], "wb_03")
        self.assertEqual(s_tr["actual_paid_fen"], 900)
        self.assertEqual(s_tr["actual_delivered_units"], 3000)
        self.assertEqual(s_tr["buyer_friction_fen"], 100)
        self.assertEqual(s_tr["buyer_task_consumed_units"], 900)
        self.assertEqual(s_tr["buyer_task_value_fen"], 981)
        self.assertEqual(s_tr["buyer_expired_units"], 2100)
        self.assertEqual(s_tr["expired_units"], 2100)

        # Lot conservation on SIMLOT-WS_05 and ALL lots
        lot_ws05 = lots_by_id["SIMLOT-WS_05"]
        self.assertEqual(lot_ws05["buyer_user_id"], "wb_03")
        self.assertEqual(lot_ws05["settled_trade_id"], s_tr["trade_id"])
        self.assertEqual(lot_ws05["buyer_task_consumed_units"], 900)
        self.assertEqual(lot_ws05["buyer_task_value_fen"], 981)
        self.assertEqual(lot_ws05["expired_units"], 2100)

        for l in summ["lots"]:
            self.assertEqual(
                l["initial_units"],
                l["seller_self_consumed_units"]
                + l["buyer_task_consumed_units"]
                + l["shortage_external_loss_units"]
                + l["expired_units"],
                f"Lot conservation failed for {l['lot_id']}: {l}",
            )

        # NO non-settled trade anywhere in the run may carry positive payment, friction, usage, task value, or expiry!
        for t in summ["trades"]:
            if t["status"] != "SETTLED":
                self.assertEqual(t["actual_paid_fen"], 0)
                self.assertEqual(t["actual_delivered_units"], 0)
                self.assertEqual(t["buyer_friction_fen"], 0)
                self.assertEqual(t["buyer_task_consumed_units"], 0)
                self.assertEqual(t["buyer_task_value_fen"], 0)
                self.assertEqual(t["buyer_expired_units"], 0)
                self.assertEqual(t["expired_units"], 0)

        # Verify wb_06 and wb_03 wallets & utilities match settled trades only
        agents_by_id = {a["agent_id"]: a for a in summ["agents"]}
        wb03 = agents_by_id["wb_03"]
        wb06 = agents_by_id["wb_06"]
        self.assertEqual(wb03["final_frozen_fen"], 0)
        self.assertEqual(wb06["final_frozen_fen"], 0)
        for a in (wb03, wb06):
            self.assertEqual(
                a["net_utility_fen"],
                (a["final_available_fen"] + a["final_frozen_fen"] - a["initial_cash_fen"])
                + a["completed_task_value_fen"]
                - a["friction_fen"],
            )

    def test_a_comprehensive_multi_failure_timeout_shortage_unsold_and_lot_conservation(self) -> None:
        start_s = parse_beijing_time("2026-12-31 17:50:00")
        end_s = start_s + 6 * 3600
        # 4 lots:
        # s1: timeout (attempt 1) + wrong_cycle (attempt 2) -> settles to b1 on attempt 3, partial use + expiry
        # s2: shortage failure (attempt 1) -> seller consumes remainder + expires unsold
        # s3: never listed (S0) -> seller self-use + natural expiry
        # s4 (FIXED): wrong_cycle (attempt 1) -> settles to b2 on attempt 2, partial use + expiry
        agents = (
            AgentProfile("b1", "B1", "BUYER", "WEEKLY_REGULAR_BUYER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 10000, start_s, 0, 5.0, 0),
            AgentProfile("b1_alt", "B1A", "BUYER", "WEEKLY_REGULAR_BUYER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 10000, start_s + 70, 70, 5.0, 0),
            AgentProfile("b2", "B2", "BUYER", "FIXED_REGULAR_BUYER", "FIXED", "PLAN-API-FIXED-A", 6000, 10000, start_s, 0, 2.0, 0),
            AgentProfile(
                "s1", "S1", "SELLER", "WEEKLY_LIGHT_SELLER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 2000, start_s, 0, 0.5, 0,
                initial_lots=(InitialLotSpec("LOT-S1", "PLAN-PRO100-WEEKLY", "WEEKLY", "s1", "C-S1", start_s + 5 * 3600, 3000),),
            ),
            AgentProfile(
                "s2", "S2", "SELLER", "WEEKLY_LIGHT_SELLER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 2000, start_s + 60, 60, 0.5, 0,
                initial_lots=(InitialLotSpec("LOT-S2", "PLAN-PRO100-WEEKLY", "WEEKLY", "s2", "C-S2", start_s + 5 * 3600, 3000),),
            ),
            AgentProfile(
                "s3", "S3", "SELLER", "WEEKLY_LIGHT_SELLER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 2000, start_s, 0, 0.5, 0,
                initial_lots=(InitialLotSpec("LOT-S3", "PLAN-PRO100-WEEKLY", "WEEKLY", "s3", "C-S3", start_s + 4 * 3600, 3000),),
            ),
            AgentProfile(
                "s4", "S4", "SELLER", "FIXED_LIGHT_SELLER", "FIXED", "PLAN-API-FIXED-A", 6000, 2000, start_s, 0, 0.5, 0,
                initial_lots=(InitialLotSpec("LOT-S4", "PLAN-API-FIXED-A", "FIXED", "s4", "C-S4", start_s + 5 * 3600, 6000),),
            ),
        )
        tasks = (
            TaskOpportunity("T-B1-1", "b1", "PLAN-PRO100-WEEKLY", "WEEKLY", start_s + 2400, start_s + 3000, 200, 100, "high"),
            TaskOpportunity("T-B1-2", "b1", "PLAN-PRO100-WEEKLY", "WEEKLY", start_s + 3000, start_s + 3600, 100, 100, "normal"),
            TaskOpportunity("T-S2-1", "s2", "PLAN-PRO100-WEEKLY", "WEEKLY", start_s + 2000, start_s + 2600, 100, 100, "normal"),
            TaskOpportunity("T-S3-1", "s3", "PLAN-PRO100-WEEKLY", "WEEKLY", start_s + 600, start_s + 1200, 200, 100, "high"),
            TaskOpportunity("T-B2-1", "b2", "PLAN-API-FIXED-A", "FIXED", start_s + 2000, start_s + 2400, 500, 150, "fixed_500"),
        )
        bp = WorldBlueprint(
            scenario_version="sim-scenarios-v1.0",
            preset="custom",
            shock_name="BASE",
            master_seed=99,
            start_time_s=start_s,
            end_time_s=end_s,
            decision_interval_s=900,
            buyer_friction_fen=100,
            seller_friction_fen=0,
            agents=agents,
            tasks=tasks,
            shocks=(),
            delivery_config={},
            input_digest="synthetic-a",
        )

        def sampler(*, settlement_id, seller_user_id, lot_id, attempt_index, expected_units, contract_type):
            if lot_id == "LOT-S1":
                if attempt_index == 1:
                    return DeliveryQuality(delay_s=720, fault_mode="NONE")  # TIMEOUT (> 600s)
                if attempt_index == 2:
                    return DeliveryQuality(delay_s=30, fault_mode="WRONG_CYCLE", simulated_cycle_id="BAD-C")
                return DeliveryQuality(delay_s=30, fault_mode="NONE")
            if lot_id == "LOT-S2":
                return DeliveryQuality(delay_s=30, fault_mode="SHORTAGE", actual_deliverable_units=expected_units - 200)
            if lot_id == "LOT-S4":
                if attempt_index == 1:
                    return DeliveryQuality(delay_s=30, fault_mode="WRONG_CYCLE", simulated_cycle_id="BAD-C")
                return DeliveryQuality(delay_s=30, fault_mode="NONE")
            return DeliveryQuality(delay_s=30, fault_mode="NONE")

        strategies = {
            "b1": build_strategy("B2"),
            "b1_alt": build_strategy("B2"),
            "b2": build_strategy("B2"),
            "s1": build_strategy("S1", overrides={"ask_price_fen": 1200}),
            "s2": build_strategy("S1", overrides={"ask_price_fen": 1300}),
            "s3": build_strategy("S0"),
            "s4": build_strategy("S1", overrides={"ask_price_fen": 900}),
        }
        with tempfile.TemporaryDirectory(prefix="tx_v032_acomp_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "sim.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=load_strategy_params(),
                delivery_sampler=sampler,
                record_snapshots=False,
            )
            try:
                summ = eng.run_to_end()
            finally:
                eng.close()

        self.assertTrue(summ["conservation_ok"])
        self.assertTrue(summ["welfare_identity_ok"])
        lots_by_id = {l["lot_id"]: l for l in summ["lots"]}
        self.assertEqual(set(lots_by_id.keys()), {"LOT-S1", "LOT-S2", "LOT-S3", "LOT-S4"})

        # S1 had 2 failed attempts (TIMEOUT + WRONG_CYCLE) + 1 settled
        s1_trades = [t for t in summ["trades"] if t["lot_id"] == "LOT-S1"]
        self.assertEqual(sum(1 for t in s1_trades if t["status"] == "SETTLED"), 1)
        self.assertGreaterEqual(sum(1 for t in s1_trades if t["status"] != "SETTLED"), 2)
        for t in s1_trades:
            if t["status"] != "SETTLED":
                self.assertEqual(t["buyer_task_value_fen"], 0)
                self.assertEqual(t["buyer_task_consumed_units"], 0)
                self.assertEqual(t["buyer_expired_units"], 0)
                self.assertEqual(t["actual_paid_fen"], 0)
                self.assertEqual(t["buyer_friction_fen"], 0)

        # S2 shortage loss (200 bp) + seller self-use (100 bp) + expired (2700 bp) == 3000 bp
        self.assertEqual(lots_by_id["LOT-S2"]["shortage_external_loss_units"], 200)
        self.assertEqual(lots_by_id["LOT-S2"]["seller_self_consumed_units"], 100)
        self.assertEqual(lots_by_id["LOT-S2"]["buyer_task_consumed_units"], 0)
        self.assertEqual(lots_by_id["LOT-S2"]["expired_units"], 2700)

        # S3 unsold: seller self-use 200 bp + expired 2800 bp == 3000 bp
        self.assertEqual(lots_by_id["LOT-S3"]["buyer_user_id"], None)
        self.assertEqual(lots_by_id["LOT-S3"]["seller_self_consumed_units"], 200)
        self.assertEqual(lots_by_id["LOT-S3"]["expired_units"], 2800)

        # S4 FIXED: 1 failed + 1 settled, 500 pts used, 5500 pts expired
        self.assertEqual(lots_by_id["LOT-S4"]["buyer_user_id"], "b2")
        self.assertEqual(lots_by_id["LOT-S4"]["buyer_task_consumed_units"], 500)
        self.assertEqual(lots_by_id["LOT-S4"]["expired_units"], 5500)

    def test_b_exact_fixed_point_discount_bps_and_validation(self) -> None:
        self.assertEqual(parse_discount_bps(0.70), 7000)
        self.assertEqual(parse_discount_bps("0.60"), 6000)
        self.assertEqual(apply_discount_fen(1400, 7000), 980)
        self.assertEqual(apply_discount_fen(1450, 7000), 1015)
        self.assertEqual(apply_discount_fen(1500, 7000), 1050)
        self.assertEqual(apply_discount_fen(1450, 6000), 870)
        self.assertEqual(apply_discount_fen(1500, 6000), 900)
        # Non-integer floor & minimum legal price 1 fen
        self.assertEqual(apply_discount_fen(1455, 7000), 1018)
        self.assertEqual(apply_discount_fen(1, 7000), 1)
        self.assertEqual(apply_discount_fen(2, 1000), 1)

        # Illegal ranges and over-precision rejected
        for bad in (0, 0.0, 1.0, -0.1, 1.25, True, False, 0.70001, 1 / 3, "abc", float("nan")):
            with self.assertRaises(ValueError, msg=f"Expected ValueError for discount={bad!r}"):
                parse_discount_bps(bad)

    def test_b_markdown_1_fen_boundary_immediate_and_restart_and_seed_1007(self) -> None:
        start_s = parse_beijing_time("2026-12-31 17:50:00")
        end_s = start_s + 4 * 3600

        # Case 1: Seller ask 1400 * 0.70 = 980 vs buyer resting bid 979 (1 fen apart -> MUST NOT match!)
        #         vs buyer resting bid 980 (equal -> MUST match at 980!)
        for bid_px, should_match in ((979, False), (980, True)):
            agents = (
                AgentProfile("b1", "B1", "BUYER", "WEEKLY_REGULAR_BUYER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000, start_s, 0, 5.0, 0),
                AgentProfile(
                    "s1", "S1", "SELLER", "WEEKLY_LIGHT_SELLER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 2000, start_s + 10, 10, 0.0, -100,
                    initial_lots=(InitialLotSpec("LOT-S1", "PLAN-PRO100-WEEKLY", "WEEKLY", "s1", "C-S1", start_s + 3 * 3600, 3000),),
                ),
            )
            bp = WorldBlueprint(
                scenario_version="sim-scenarios-v1.0", preset="custom", shock_name="BASE", master_seed=1,
                start_time_s=start_s, end_time_s=end_s, decision_interval_s=900,
                buyer_friction_fen=100, seller_friction_fen=0,
                agents=agents, tasks=(), shocks=(), delivery_config={}, input_digest=f"md-{bid_px}",
            )
            # Custom buyer placing exact single-tier bid_px with H=7200s
            b_strat = build_strategy("B1", overrides={"grid_seconds": [7200], "valuation_params": {
                "tasks_per_hour": 5.0, "value_per_task_fen": 100, "fixed_cost_fen": 1000 - bid_px,
                "scenarios": [{"name": "normal", "cost_bp": 100, "prob_bps": 10000}],
            }, "disable_budget_ratio": True})
            # Note: at 2h (120m), n_s = min(30, 10)=10 -> expected_value=1000 -> max_bid = 1000 - (1000 - bid_px) = bid_px!
            s_strat = SellerMarkdownStrategy(discount_ratio=0.70, overrides={"ask_price_fen": 1400, "lead_seconds": 9000})
            with tempfile.TemporaryDirectory(prefix="tx_v032_b1_") as td:
                eng = SimulationEngine(
                    db_path=Path(td) / "sim.db", blueprint=bp,
                    strategies={"b1": b_strat, "s1": s_strat},
                    strategy_params=load_strategy_params(),
                    delivery_sampler=lambda **kw: DeliveryQuality(delay_s=30, fault_mode="NONE"),
                    record_snapshots=False,
                )
                try:
                    summ = eng.run_to_end()
                finally:
                    eng.close()
            self.assertEqual(len(summ["markdown_events"]), 1)
            self.assertEqual(summ["markdown_events"][0]["new_price_fen"], 980)
            self.assertEqual(summ["markdown_events"][0]["matched_immediately"], should_match)
            if should_match:
                self.assertEqual(summ["market_metrics"]["settled_count"], 1)
                self.assertEqual(summ["trades"][0]["actual_paid_fen"], 980)
            else:
                self.assertEqual(summ["market_metrics"]["settled_count"], 0)

        # Case 2: Immediate post-threshold discounted listing (entry after e_s - lead_s): 1450 * 0.70 == 1015
        agents_imm = (
            AgentProfile("b1", "B1", "BUYER", "WEEKLY_REGULAR_BUYER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000, start_s, 0, 5.0, 0),
            AgentProfile(
                "s1", "S1", "SELLER", "WEEKLY_LIGHT_SELLER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 2000, start_s + 2000, 200, 0.0, -50,
                initial_lots=(InitialLotSpec("LOT-S1", "PLAN-PRO100-WEEKLY", "WEEKLY", "s1", "C-S1", start_s + 3 * 3600, 3000),),
            ),
        )
        bp_imm = WorldBlueprint(
            scenario_version="sim-scenarios-v1.0", preset="custom", shock_name="BASE", master_seed=2,
            start_time_s=start_s, end_time_s=end_s, decision_interval_s=900,
            buyer_friction_fen=100, seller_friction_fen=0,
            agents=agents_imm, tasks=(), shocks=(), delivery_config={}, input_digest="md-imm",
        )
        with tempfile.TemporaryDirectory(prefix="tx_v032_b2_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "sim.db", blueprint=bp_imm,
                strategies={"b1": build_strategy("B0"), "s1": SellerMarkdownStrategy(discount_ratio=0.70, overrides={"ask_price_fen": 1450, "lead_seconds": 9000})},
                strategy_params=load_strategy_params(),
                delivery_sampler=lambda **kw: DeliveryQuality(delay_s=30, fault_mode="NONE"),
                record_snapshots=False,
            )
            try:
                eng.run_to_end()
                place_sells = [d for d in eng.decision_records if d["action"] == "PLACE_SELL"]
            finally:
                eng.close()
        self.assertEqual(len(place_sells), 1)
        self.assertEqual(place_sells[0]["quote"]["ask_price_fen"], 1015)

        # Case 3: Seed 1007 BASE SS_S2_D60 (ws_08): 1450 * 0.60 -> 870, resting bid 900 -> settled at maker price 900
        cfg = load_scenarios_config()
        params = load_strategy_params()
        bp_1007 = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=1007, config=cfg)
        strats_1007 = {
            a.agent_id: build_strategy("S2_D60" if a.agent_id == "ws_08" else ("B2" if a.side == "BUYER" else "S2"))
            for a in bp_1007.agents
        }
        with tempfile.TemporaryDirectory(prefix="tx_v032_b1007_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "sim.db", blueprint=bp_1007, strategies=strats_1007, strategy_params=params, record_snapshots=False
            )
            try:
                summ_1007 = eng.run_to_end()
            finally:
                eng.close()
        md_ws08 = [m for m in summ_1007["markdown_events"] if m["seller_user_id"] == "ws_08"]
        self.assertEqual(len(md_ws08), 1)
        self.assertEqual(md_ws08[0]["original_ask_price_fen"], 1450)
        self.assertEqual(md_ws08[0]["new_price_fen"], 870)
        self.assertEqual(md_ws08[0]["best_bid_at_trigger_fen"], 900)
        self.assertTrue(md_ws08[0]["matched_immediately"])
        self.assertEqual(md_ws08[0]["matched_price_fen"], 900)

        # Case 4: Restart across markdown trigger yields identical markdown price & result_digest
        with tempfile.TemporaryDirectory(prefix="tx_v032_brest_") as td:
            root = Path(td)
            m1 = SimManager(root / "r1", root / "b1")
            c1 = m1.create_run(preset="standard", shock_name="BASE", master_seed=1007, buyer_strategy="B2", seller_strategy="S2", target_agent_id="ws_08", target_strategy="S2_D60")
            rid1 = c1["meta"]["run_id"]
            # Pause at 18:15 (before 18:20 markdown trigger), close & restart, then finish!
            m1.advance_run(rid1, delta_minutes=25)
            m1.close_all()
            m2 = SimManager(root / "r1", root / "b1")
            m2.advance_run(rid1, delta_minutes=600)
            st_restarted = m2.get_run_state(rid1)
            m2.close_all()
        self.assertEqual(st_restarted["summary"]["result_digest"], summ_1007["result_digest"])


if __name__ == "__main__":
    unittest.main()
