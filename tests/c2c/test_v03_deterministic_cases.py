"""Deterministic hand-verifiable acceptance cases A, B, B-ext, and C for TokenX v0.3."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.clock import INITIAL_DEMO_EPOCH_S, parse_beijing_time
from tokenx.c2c.seed import seed_demo_data
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.scenario import (
    AgentProfile,
    DeliveryQuality,
    InitialLotSpec,
    TaskOpportunity,
    WorldBlueprint,
    load_strategy_params,
)
from tokenx.c2c.sim.strategies import build_strategy


class TestV03DeterministicCases(unittest.TestCase):
    def setUp(self) -> None:
        self.params = load_strategy_params()

    # ------------------------------------------------------------------
    # Case A: Hand-verifiable buyer comparison (PASS vs FLAT vs TERM, 10 vs 20 tasks)
    # ------------------------------------------------------------------
    def _run_case_a(self, strategy_code: str, num_tasks: int) -> dict:
        start_s = INITIAL_DEMO_EPOCH_S  # 2026-12-31 17:50:00
        end_s = parse_beijing_time("2026-12-31T22:00:00+08:00")
        lb_1900 = parse_beijing_time("2026-12-31T19:00:00+08:00")
        first_task_s = parse_beijing_time("2026-12-31T18:06:00+08:00")

        tasks = tuple(
            TaskOpportunity(
                task_id=f"CA-TSK-{i + 1:02d}",
                agent_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                contract_type="WEEKLY",
                notice_at=first_task_s + i * 720,
                use_at=first_task_s + i * 720,
                required_units=100,
                value_fen=100,
            )
            for i in range(num_tasks)
        )

        # Match v0.2 seed_demo_data users cleanly
        agents = (
            AgentProfile("seller_alice", "林知秋", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.0),
            AgentProfile("seller_bob", "陈墨白", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 2000, start_s, 0, 0.0),
            AgentProfile("seller_charlie", "周延安", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1500, start_s, 0, 0.0),
            AgentProfile("buyer_chen", "苏沐晨", "BUYER", "TARGET", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, start_s, 0, 5.0),
            AgentProfile("buyer_diana", "顾清河", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000, start_s, 0, 0.0),
        )
        bp = WorldBlueprint(
            scenario_version="case-a-v1",
            preset="case_a",
            shock_name="BASE",
            master_seed=1,
            start_time_s=start_s,
            end_time_s=end_s,
            decision_interval_s=36000,  # single entry decision at 17:50:00
            buyer_friction_fen=100,
            seller_friction_fen=0,
            agents=agents,
            tasks=tasks,
            shocks=(),
            delivery_config={},
            input_digest=f"case-a-{num_tasks}",
        )

        overrides = {
            "grid_seconds": [7200, 14400],
            "disable_budget_ratio": True,
            "fixed_expires_at_s": lb_1900,
            "ignore_window_end": True,
        }
        strategies = {
            "seller_alice": build_strategy("S0"),
            "seller_bob": build_strategy("S0"),
            "seller_charlie": build_strategy("S0"),
            "buyer_diana": build_strategy("B0"),
            "buyer_chen": build_strategy(strategy_code, overrides=overrides),
        }

        def fixed_1800_delivery(**_kwargs) -> DeliveryQuality:
            return DeliveryQuality(delay_s=600, fault_mode="NONE")  # 17:50 + 600s = 18:00:00

        with tempfile.TemporaryDirectory(prefix="tokenx_case_a_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "case_a.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=self.params,
                custom_seeder=lambda conn: seed_demo_data(conn, reset_count=0),
                delivery_sampler=fixed_1800_delivery,
            )
            return eng.run_to_end()

    def test_case_a_buyer_10_vs_20_tasks_and_breakeven(self) -> None:
        # 10 tasks: PASS=0, FLAT=-200 (ORD-B @ 1100), TERM=-600 (ORD-A @ 1500), TERM - FLAT = -400
        r10_pass = self._run_case_a("B0", 10)
        r10_flat = self._run_case_a("B1", 10)
        r10_term = self._run_case_a("B2", 10)

        u10_pass = next(a for a in r10_pass["agents"] if a["agent_id"] == "buyer_chen")
        u10_flat = next(a for a in r10_flat["agents"] if a["agent_id"] == "buyer_chen")
        u10_term = next(a for a in r10_term["agents"] if a["agent_id"] == "buyer_chen")

        self.assertEqual(u10_pass["net_utility_fen"], 0)
        self.assertEqual(u10_flat["net_utility_fen"], -200)
        self.assertEqual(u10_flat["settled_spent_fen"], 1100)
        self.assertEqual(u10_flat["tasks_completed"], 10)
        self.assertEqual(r10_flat["trades"][0]["sell_order_id"], "ORD-B")

        self.assertEqual(u10_term["net_utility_fen"], -600)
        self.assertEqual(u10_term["settled_spent_fen"], 1500)
        self.assertEqual(u10_term["tasks_completed"], 10)
        self.assertEqual(r10_term["trades"][0]["sell_order_id"], "ORD-A")
        self.assertEqual(u10_term["net_utility_fen"] - u10_flat["net_utility_fen"], -400)

        # 20 tasks: PASS=0, FLAT=-200 (10 completed, 2000 bp expired), TERM=+400 (20 completed, 1000 bp expired), TERM - FLAT = +600
        r20_pass = self._run_case_a("B0", 20)
        r20_flat = self._run_case_a("B1", 20)
        r20_term = self._run_case_a("B2", 20)

        u20_pass = next(a for a in r20_pass["agents"] if a["agent_id"] == "buyer_chen")
        u20_flat = next(a for a in r20_flat["agents"] if a["agent_id"] == "buyer_chen")
        u20_term = next(a for a in r20_term["agents"] if a["agent_id"] == "buyer_chen")

        self.assertEqual(u20_pass["net_utility_fen"], 0)
        self.assertEqual(u20_flat["net_utility_fen"], -200)
        self.assertEqual(u20_flat["tasks_completed"], 10)
        self.assertEqual(u20_flat["expired_units"], 2000)

        self.assertEqual(u20_term["net_utility_fen"], 400)
        self.assertEqual(u20_term["tasks_completed"], 20)
        self.assertEqual(u20_term["expired_units"], 1000)
        self.assertEqual(u20_term["net_utility_fen"] - u20_flat["net_utility_fen"], 600)

        # Threshold verification: +4 tasks offsets 400 fen spread (ties FLAT at -200); +5th task beats FLAT (-100 > -200)
        u14_term = next(a for a in self._run_case_a("B2", 14)["agents"] if a["agent_id"] == "buyer_chen")
        u15_term = next(a for a in self._run_case_a("B2", 15)["agents"] if a["agent_id"] == "buyer_chen")
        self.assertEqual(u14_term["net_utility_fen"], -200)
        self.assertEqual(u15_term["net_utility_fen"], -100)

    # ------------------------------------------------------------------
    # Case B: Markdown delivery scheduling (120s, 600s, 601s; step vs jump; D=t, E, dup)
    # ------------------------------------------------------------------
    def _run_case_b(self, delay_s: int, *, stepped: bool = False) -> tuple[dict, dict]:
        start_s = INITIAL_DEMO_EPOCH_S
        target_1811 = parse_beijing_time("2026-12-31T18:11:00+08:00")
        end_s = parse_beijing_time("2026-12-31T22:15:00+08:00")

        agents = (
            AgentProfile("seller_alice", "林知秋", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.0),
            AgentProfile("seller_bob", "陈墨白", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 2000, start_s, 0, 0.0),
            AgentProfile("seller_charlie", "周延安", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1500, start_s, 0, 0.0),
            AgentProfile("buyer_chen", "苏沐晨", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, start_s, 0, 0.0),
            AgentProfile("buyer_diana", "顾清河", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000, start_s, 0, 0.0),
        )
        bp = WorldBlueprint(
            scenario_version="case-b-v1",
            preset="case_b",
            shock_name="BASE",
            master_seed=2,
            start_time_s=start_s,
            end_time_s=end_s,
            decision_interval_s=36000,
            buyer_friction_fen=100,
            seller_friction_fen=0,
            agents=agents,
            tasks=(),
            shocks=(),
            delivery_config={},
            input_digest=f"case-b-{delay_s}",
        )
        strategies = {a.agent_id: build_strategy("B0" if a.side == "BUYER" else "S0") for a in agents}

        with tempfile.TemporaryDirectory(prefix="tokenx_case_b_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "case_b.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=self.params,
                custom_seeder=lambda conn: seed_demo_data(conn, reset_count=0),
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=delay_s, fault_mode="NONE"),
            )
            # Replicate v0.2 Scenario D setup at 17:50:00
            eng.service.cancel_sell_order(actor_user_id="seller_alice", order_id="ORD-A")
            eng.service.cancel_sell_order(actor_user_id="seller_charlie", order_id="ORD-A2")
            eng.service.cancel_sell_order(actor_user_id="seller_bob", order_id="ORD-B")
            _, lot_r, _ = eng.service.register_lot(
                actor_user_id="seller_alice",
                plan_id="PLAN-PRO100-WEEKLY",
                cycle_id="2027-W01",
                quota_expires_at="2026-12-31T22:10:00+08:00",
                initial_units=3000,
                idempotency_key="cb-lot",
            )
            eng.service.create_sell_order(
                actor_user_id="seller_alice",
                lot_id=lot_r["lot_id"],
                ask_price_fen=1800,
                listing_expires_at="2026-12-31T21:00:00+08:00",
                auto_markdown_lead_s=250 * 60,
                auto_markdown_price_fen=1500,
                idempotency_key="cb-ask",
            )
            eng.service.create_buy_order(
                actor_user_id="buyer_chen",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at="2026-12-31T19:00:00+08:00",
                tiers=[
                    {"min_remaining_s": 7200, "limit_fen": 1200},
                    {"min_remaining_s": 14400, "limit_fen": 1700},
                    {"min_remaining_s": 28800, "limit_fen": 2400},
                ],
                idempotency_key="cb-bid",
            )

            if stepped:
                while eng._current_s < target_1811:
                    nxt_ts, _, _ = eng._next_event_timestamp(target_1811)
                    if nxt_ts is None:
                        eng.advance_to(target_1811)
                        break
                    eng.step_next_event()
            else:
                eng.advance_to(target_1811)

            chen_state = eng.service.get_system_state(active_user_id="buyer_chen")["active_user"]
            summary = eng.summarize(expect_drained=False)
            return chen_state, summary

    def test_case_b_delivery_delays_and_step_equivalence(self) -> None:
        # 120s: settles at 18:02:00, buyer_chen avail=2300, frozen=0
        chen_120_jump, sum_120_jump = self._run_case_b(120, stepped=False)
        chen_120_step, sum_120_step = self._run_case_b(120, stepped=True)
        self.assertEqual(chen_120_jump["available_fen"], 2300)
        self.assertEqual(chen_120_jump["frozen_fen"], 0)
        self.assertEqual(sum_120_jump["trades"][0]["status"], "SETTLED")
        self.assertEqual(sum_120_jump["trades"][0]["executed_at_s"], parse_beijing_time("2026-12-31T18:02:00+08:00"))
        self.assertEqual(chen_120_step["available_fen"], 2300)
        self.assertEqual(sum_120_jump["trades"], sum_120_step["trades"])

        # 600s: settles at exact D = 18:10:00
        chen_600, sum_600 = self._run_case_b(600, stepped=False)
        self.assertEqual(chen_600["available_fen"], 2300)
        self.assertEqual(chen_600["frozen_fen"], 0)
        self.assertEqual(sum_600["trades"][0]["status"], "SETTLED")
        self.assertEqual(sum_600["trades"][0]["executed_at_s"], parse_beijing_time("2026-12-31T18:10:00+08:00"))

        # 601s: times out at 18:10:01, buyer restored to 4000, receipt skipped!
        chen_601, sum_601 = self._run_case_b(601, stepped=False)
        self.assertEqual(chen_601["available_fen"], 4000)
        self.assertEqual(chen_601["frozen_fen"], 0)
        self.assertEqual(sum_601["trades"][0]["status"], "TIMEOUT")

    def test_case_b_boundaries_d_eq_t_and_duplicate_receipt(self) -> None:
        # Zero-delay delivery when D == t (18:00:00 matching ORD-B expiring 20:00:00 with H=2h)
        start_s = parse_beijing_time("2026-12-31T18:00:00+08:00")
        exp_2000 = parse_beijing_time("2026-12-31T20:00:00+08:00")
        agents = (
            AgentProfile(
                "s1", "卖方", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.0,
                initial_lots=(InitialLotSpec("LOT-DT", "PLAN-PRO100-WEEKLY", "WEEKLY", "s1", "2026-W53", exp_2000, 3000),),
            ),
            AgentProfile("b1", "买方", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, start_s, 0, 0.0),
        )
        bp = WorldBlueprint(
            scenario_version="case-b-dt", preset="dt", shock_name="BASE", master_seed=3,
            start_time_s=start_s, end_time_s=exp_2000 + 60, decision_interval_s=36000,
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents, tasks=(), shocks=(),
            delivery_config={}, input_digest="dt",
        )
        strategies = {
            "s1": build_strategy("S1", overrides={"ask_price_fen": 1100}),
            "b1": build_strategy("B2", overrides={"grid_seconds": [7200], "disable_budget_ratio": True, "ignore_window_end": True}),
        }
        with tempfile.TemporaryDirectory(prefix="tokenx_dt_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "dt.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=self.params,
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=0, fault_mode="NONE"),
            )
            # Make sure seller lists first at 18:00:00, then buyer bids at 18:00:00 -> D == t == 18:00:00 settles at 18:00:00!
            eng.service.create_sell_order(actor_user_id="s1", lot_id="LOT-DT", ask_price_fen=1100, listing_expires_at=exp_2000, idempotency_key="dt-s")
            _, b_res, _ = eng.service.create_buy_order(
                actor_user_id="b1",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=exp_2000,
                tiers=[{"min_remaining_s": 7200, "limit_fen": 1200}],
                idempotency_key="dt-b",
            )
            self.assertTrue(b_res["matched"])
            st_id = b_res["match"]["settlement_id"]
            eng._schedule_receipt_for_settlement(st_id, start_s)
            # Push a duplicate receipt 10s later -> must skip cleanly without double-settle!
            eng._push(start_s + 10, 1, "RECEIPT", {"settlement_id": st_id, "delay_s": 10, "fault_mode": "NONE"})
            summary = eng.run_to_end()
            self.assertEqual(summary["trades"][0]["status"], "SETTLED")
            self.assertEqual(summary["trades"][0]["executed_at_s"], start_s)
            self.assertTrue(any(r["outcome"] == "SKIPPED_TERMINAL" for r in eng.receipt_records))
            eng.close()

        # Receipt arriving at exact E fails (quota expires at E, t < E required); and markdown == buy expiry (expiry runs first!)
        t_start = parse_beijing_time("2026-12-31T17:50:00+08:00")
        t_exp_e = parse_beijing_time("2026-12-31T17:55:00+08:00")
        agents_e = (
            AgentProfile(
                "se", "卖E", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, t_start, 0, 0.0,
                initial_lots=(InitialLotSpec("LOT-E-BOUND", "PLAN-PRO100-WEEKLY", "WEEKLY", "se", "2026-W53", t_exp_e, 3000),),
            ),
            AgentProfile("be", "买E", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, t_start, 0, 0.0),
        )
        bp_e = WorldBlueprint(
            scenario_version="case-b-ebound", preset="eb", shock_name="BASE", master_seed=4,
            start_time_s=t_start, end_time_s=t_exp_e + 60, decision_interval_s=36000,
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents_e, tasks=(), shocks=(),
            delivery_config={}, input_digest="eb",
        )
        with tempfile.TemporaryDirectory(prefix="tokenx_eb_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "eb.db",
                blueprint=bp_e,
                strategies={"se": build_strategy("S0"), "be": build_strategy("B0")},
                strategy_params=self.params,
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=300, fault_mode="NONE"),  # arrives at exact E=17:55!
            )
            _, s_res, _ = eng.service.create_sell_order(
                actor_user_id="se", lot_id="LOT-E-BOUND", ask_price_fen=1000, listing_expires_at=t_exp_e, idempotency_key="eb-s"
            )
            _, b_res, _ = eng.service.buy_sell_order(
                actor_user_id="be", order_id=s_res["order_id"], min_remaining_minutes=0, idempotency_key="eb-b"
            )
            eng._schedule_receipt_for_settlement(b_res["settlement_id"], t_start)
            sum_eb = eng.run_to_end()
            # At exact E, exchange internal expiry fires BEFORE receipt -> settlement MUST NOT settle!
            self.assertNotEqual(sum_eb["trades"][0]["status"], "SETTLED")
            self.assertTrue(sum_eb["conservation_ok"])
            eng.close()

        # Markdown trigger T == buy order expiry Lb (18:00:00): expiry runs BEFORE markdown -> zero match!
        t_1800 = parse_beijing_time("2026-12-31T18:00:00+08:00")
        t_2200 = parse_beijing_time("2026-12-31T22:00:00+08:00")
        agents_md = (
            AgentProfile(
                "sm", "卖MD", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, t_start, 0, 0.0,
                initial_lots=(InitialLotSpec("LOT-MD-EQ", "PLAN-PRO100-WEEKLY", "WEEKLY", "sm", "2026-W53", t_2200, 3000),),
            ),
            AgentProfile("bm", "买MD", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, t_start, 0, 0.0),
        )
        bp_md = WorldBlueprint(
            scenario_version="case-b-mdeq", preset="mdeq", shock_name="BASE", master_seed=5,
            start_time_s=t_start, end_time_s=t_2200 + 60, decision_interval_s=36000,
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents_md, tasks=(), shocks=(),
            delivery_config={}, input_digest="mdeq",
        )
        with tempfile.TemporaryDirectory(prefix="tokenx_mdeq_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "mdeq.db",
                blueprint=bp_md,
                strategies={"sm": build_strategy("S0"), "bm": build_strategy("B0")},
                strategy_params=self.params,
            )
            eng.service.create_sell_order(
                actor_user_id="sm",
                lot_id="LOT-MD-EQ",
                ask_price_fen=2000,
                listing_expires_at=t_2200,
                auto_markdown_trigger_at=t_1800,
                auto_markdown_price_fen=1000,
                idempotency_key="mdeq-s",
            )
            eng.service.create_buy_order(
                actor_user_id="bm",
                plan_id="PLAN-PRO100-WEEKLY",
                quantity_units=3000,
                expires_at=t_1800,  # Same second as markdown trigger T!
                tiers=[{"min_remaining_s": 7200, "limit_fen": 1500}],
                idempotency_key="mdeq-b",
            )
            sum_md = eng.run_to_end()
            self.assertEqual(sum_md["market_metrics"]["locked_count"], 0)
            self.assertEqual(sum_md["market_metrics"]["markdown_triggered_count"], 1)
            self.assertTrue(sum_md["conservation_ok"])
            eng.close()

    # ------------------------------------------------------------------
    # Case B-ext: Markdown price threshold (1050, 901 fail; 900, 850 both match at P=900!)
    # ------------------------------------------------------------------
    def test_case_b_ext_markdown_threshold_maker_pricing(self) -> None:
        start_s = INITIAL_DEMO_EPOCH_S  # 17:50
        exp_2030 = parse_beijing_time("2026-12-31T20:30:00+08:00")
        t_1800 = parse_beijing_time("2026-12-31T18:00:00+08:00")
        t_1802 = parse_beijing_time("2026-12-31T18:02:00+08:00")

        for target_price, expect_match in ((1050, False), (901, False), (900, True), (850, True)):
            agents = (
                AgentProfile(
                    "s1", "卖方", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.0,
                    initial_lots=(InitialLotSpec("LOT-BEXT", "PLAN-PRO100-WEEKLY", "WEEKLY", "s1", "2026-W53", exp_2030, 3000),),
                ),
                AgentProfile("b1", "买方", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, start_s, 0, 0.0),
            )
            bp = WorldBlueprint(
                scenario_version="case-bext", preset="bext", shock_name="BASE", master_seed=4,
                start_time_s=start_s, end_time_s=exp_2030, decision_interval_s=36000,
                buyer_friction_fen=100, seller_friction_fen=0, agents=agents, tasks=(), shocks=(),
                delivery_config={}, input_digest=f"bext-{target_price}",
            )
            strategies = {"s1": build_strategy("S0"), "b1": build_strategy("B0")}
            with tempfile.TemporaryDirectory(prefix="tokenx_bext_") as td:
                eng = SimulationEngine(
                    db_path=Path(td) / "bext.db",
                    blueprint=bp,
                    strategies=strategies,
                    strategy_params=self.params,
                    delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=120, fault_mode="NONE"),
                )
                # Seller lists 1500, markdown at 18:00 (150 min before 20:30) to target_price
                eng.service.create_sell_order(
                    actor_user_id="s1",
                    lot_id="LOT-BEXT",
                    ask_price_fen=1500,
                    listing_expires_at=exp_2030,
                    auto_markdown_lead_s=150 * 60,
                    auto_markdown_price_fen=target_price,
                    idempotency_key="bext-s",
                )
                # Buyer rests TERM 2-tier curve [(7200, 900), (14400, 1775)]
                eng.service.create_buy_order(
                    actor_user_id="b1",
                    plan_id="PLAN-PRO100-WEEKLY",
                    quantity_units=3000,
                    expires_at="2026-12-31T19:00:00+08:00",
                    tiers=[{"min_remaining_s": 7200, "limit_fen": 900}, {"min_remaining_s": 14400, "limit_fen": 1775}],
                    idempotency_key="bext-b",
                )
                summary = eng.run_to_end()
                if expect_match:
                    self.assertEqual(len(summary["trades"]), 1, f"target={target_price} should match")
                    tr = summary["trades"][0]
                    self.assertEqual(tr["status"], "SETTLED")
                    self.assertEqual(tr["price_fen"], 900)  # Resting maker bid price = 900 even for 850!
                    self.assertEqual(tr["locked_at_s"], t_1800)
                    self.assertEqual(tr["executed_at_s"], t_1802)
                else:
                    self.assertEqual(len(summary["trades"]), 0, f"target={target_price} should NOT match")

    # ------------------------------------------------------------------
    # Case C: Seller opportunity cost (80 fen/task vs 300 fen/task)
    # ------------------------------------------------------------------
    def _run_case_c(self, seller_task_value_fen: int, seller_strategy: str) -> dict:
        start_s = INITIAL_DEMO_EPOCH_S
        exp_2200 = parse_beijing_time("2026-12-31T22:00:00+08:00")
        first_s = parse_beijing_time("2026-12-31T18:06:00+08:00")

        seller_tasks = [
            TaskOpportunity(
                task_id=f"CC-S-{i + 1:02d}",
                agent_id="s1",
                plan_id="PLAN-PRO100-WEEKLY",
                contract_type="WEEKLY",
                notice_at=first_s + i * 1800,
                use_at=first_s + i * 1800,
                required_units=100,
                value_fen=seller_task_value_fen,
            )
            for i in range(6)
        ]
        buyer_tasks = [
            TaskOpportunity(
                task_id=f"CC-B-{i + 1:02d}",
                agent_id="b1",
                plan_id="PLAN-PRO100-WEEKLY",
                contract_type="WEEKLY",
                notice_at=first_s + i * 720,
                use_at=first_s + i * 720,
                required_units=100,
                value_fen=100,
            )
            for i in range(20)
        ]
        agents = (
            AgentProfile(
                "s1", "卖方", "SELLER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.0,
                initial_lots=(InitialLotSpec("LOT-CC", "PLAN-PRO100-WEEKLY", "WEEKLY", "s1", "2026-W53", exp_2200, 3000),),
            ),
            AgentProfile("b1", "买方", "BUYER", "SEED", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, start_s, 0, 5.0),
        )
        bp = WorldBlueprint(
            scenario_version="case-c", preset="case_c", shock_name="BASE", master_seed=5,
            start_time_s=start_s, end_time_s=exp_2200, decision_interval_s=36000,
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents,
            tasks=tuple(sorted(seller_tasks + buyer_tasks, key=lambda t: (t.use_at, t.task_id))),
            shocks=(), delivery_config={}, input_digest=f"case-c-{seller_task_value_fen}",
        )
        strategies = {
            "s1": build_strategy(seller_strategy, overrides={"ask_price_fen": 1500}),
            "b1": build_strategy("B2", overrides={"grid_seconds": [7200, 14400], "disable_budget_ratio": True, "ignore_window_end": True}),
        }
        with tempfile.TemporaryDirectory(prefix="tokenx_case_c_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "case_c.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=self.params,
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=600, fault_mode="NONE"),
            )
            # Ensure seller lists at 17:50:00 before buyer bids so P = A = 1500 cleanly when selling
            if seller_strategy == "S1":
                eng.service.create_sell_order(actor_user_id="s1", lot_id="LOT-CC", ask_price_fen=1500, listing_expires_at=exp_2200, idempotency_key="cc-s")
            return eng.run_to_end()

    def test_case_c_seller_opportunity_cost_80_vs_300(self) -> None:
        # 80 fen/task: seller gains +1020 vs HOLD, buyer gains +400, market welfare gains +1420
        hold_80 = self._run_case_c(80, "S0")
        sell_80 = self._run_case_c(80, "S1")
        s_hold_80 = next(a for a in hold_80["agents"] if a["agent_id"] == "s1")["net_utility_fen"]
        s_sell_80 = next(a for a in sell_80["agents"] if a["agent_id"] == "s1")["net_utility_fen"]
        b_sell_80 = next(a for a in sell_80["agents"] if a["agent_id"] == "b1")["net_utility_fen"]
        self.assertEqual(s_sell_80 - s_hold_80, 1020)
        self.assertEqual(b_sell_80, 400)
        self.assertEqual(sell_80["welfare_fen"] - hold_80["welfare_fen"], 1420)

        # 300 fen/task: seller loses -300 vs HOLD, buyer still gains +400, market welfare still gains +100!
        hold_300 = self._run_case_c(300, "S0")
        sell_300 = self._run_case_c(300, "S1")
        s_hold_300 = next(a for a in hold_300["agents"] if a["agent_id"] == "s1")["net_utility_fen"]
        s_sell_300 = next(a for a in sell_300["agents"] if a["agent_id"] == "s1")["net_utility_fen"]
        b_sell_300 = next(a for a in sell_300["agents"] if a["agent_id"] == "b1")["net_utility_fen"]
        self.assertEqual(s_sell_300 - s_hold_300, -300)
        self.assertEqual(b_sell_300, 400)
        self.assertEqual(sell_300["welfare_fen"] - hold_300["welfare_fen"], 100)


if __name__ == "__main__":
    unittest.main()
