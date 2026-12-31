"""Regression tests for TokenX v0.3.1 Bugs A (entry time enforcement) and B (notice & counterparty isolation)."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from tokenx.c2c.clock import INITIAL_DEMO_EPOCH_S, parse_beijing_time
from tokenx.c2c.sim.adapter import Intent, Observation
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.scenario import (
    AgentProfile,
    DeliveryQuality,
    InitialLotSpec,
    TaskOpportunity,
    WorldBlueprint,
    load_strategy_params,
)
from tokenx.c2c.sim.strategies import BaseStrategy, build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint


class SpyStrategy(BaseStrategy):
    """Wraps an inner strategy and snapshots every Observation received."""

    def __init__(self, inner: BaseStrategy) -> None:
        super().__init__()
        self.inner = inner
        self.name = inner.name
        self.observations: list[Observation] = []

    def decide(self, obs: Observation) -> tuple[list[Intent], dict[str, Any]]:
        self.observations.append(obs)
        return self.inner.decide(obs)


class TestV031FixesAB(unittest.TestCase):
    def setUp(self) -> None:
        self.params = load_strategy_params()

    # ------------------------------------------------------------------
    # Bug A: Entry-time enforcement across notice/periodic/entry/step
    # ------------------------------------------------------------------
    def test_a_standard_base_seed_1001_ws03_no_early_trade(self) -> None:
        bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=1001)
        ws03 = next(a for a in bp.agents if a.agent_id == "ws_03")
        strategies = {
            a.agent_id: build_strategy("B2" if a.side == "BUYER" else "S2")
            for a in bp.agents
        }
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_a1_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "sim.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=self.params,
            )
            try:
                summary = eng.run_to_end()
                audit = eng.service.export_full_audit()
            finally:
                eng.close()

        # No decision or order by ANY agent may occur strictly before entry_time_s
        entry_by_id = {a.agent_id: a.entry_time_s for a in bp.agents}
        for d in eng.decision_records:
            self.assertGreaterEqual(
                d["sim_time_s"],
                entry_by_id[d["agent_id"]],
                f"Early decision by {d['agent_id']} at {d['sim_time_s']} < entry {entry_by_id[d['agent_id']]}",
            )
        for o in audit["sell_orders"]:
            created_s = int(o["created_at_ms"]) // 1000
            self.assertGreaterEqual(
                created_s,
                entry_by_id[o["seller_user_id"]],
                f"Early sell order {o['order_id']} by {o['seller_user_id']} at {created_s} < {entry_by_id[o['seller_user_id']]}",
            )
        for b in audit["buy_orders"]:
            self.assertGreaterEqual(
                int(b["created_at_s"]),
                entry_by_id[b["buyer_user_id"]],
                f"Early buy order {b['buy_order_id']} by {b['buyer_user_id']} at {b['created_at_s']} < {entry_by_id[b['buyer_user_id']]}",
            )

        # Specifically check ws_03 audit fields
        self.assertEqual(summary.get("early_entry_violation_count"), 0)
        ws03_row = next(a for a in summary["agents"] if a["agent_id"] == "ws_03")
        self.assertEqual(ws03_row["entry_time_s"], ws03.entry_time_s)
        self.assertEqual(ws03_row["early_action_violations"], 0)
        if ws03_row["first_trade_action_s"] is not None:
            self.assertGreaterEqual(ws03_row["first_trade_action_s"], ws03.entry_time_s)

    def test_a_boundaries_before_exact_entry_multiple_notices_and_pre_entry_self_use(self) -> None:
        start_s = INITIAL_DEMO_EPOCH_S  # 17:50:00
        t_1755 = parse_beijing_time("2026-12-31T17:55:00+08:00")
        t_1805 = parse_beijing_time("2026-12-31T18:05:00+08:00")
        t_1809_59 = parse_beijing_time("2026-12-31T18:09:59+08:00")
        t_entry = parse_beijing_time("2026-12-31T18:10:00+08:00")
        t_1815 = parse_beijing_time("2026-12-31T18:15:00+08:00")
        t_1819_59 = parse_beijing_time("2026-12-31T18:19:59+08:00")
        t_1820 = parse_beijing_time("2026-12-31T18:20:00+08:00")
        exp_2300 = parse_beijing_time("2026-12-31T23:00:00+08:00")

        agents = (
            AgentProfile(
                "s_late", "晚入场卖方", "SELLER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000,
                entry_time_s=t_entry, decision_phase_s=0, prior_rate_per_hour=1.0,
                initial_lots=(InitialLotSpec("LOT-SLATE", "PLAN-PRO100-WEEKLY", "WEEKLY", "s_late", "2026-W53", exp_2300, 3000),),
            ),
            AgentProfile(
                "b_late", "晚入场买方", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000,
                entry_time_s=t_entry, decision_phase_s=0, prior_rate_per_hour=5.0,
            ),
        )
        tasks = (
            # Pre-entry seller self-use task (notice 17:55, use 18:05 < entry 18:10) -> must STILL execute self-use!
            TaskOpportunity("T-S-PRE", "s_late", "PLAN-PRO100-WEEKLY", "WEEKLY", t_1755, t_1805, 100, 100, "normal"),
            # Pre-entry buyer missed task (notice 17:55, use 18:05 < entry 18:10) -> must STILL record missed demand!
            TaskOpportunity("T-B-PRE", "b_late", "PLAN-PRO100-WEEKLY", "WEEKLY", t_1755, t_1805, 100, 100, "normal"),
            # Pre-entry advance notices whose use_at is AFTER entry (18:15 and 18:19:59, plus notice at exact entry 18:10)
            TaskOpportunity("T-B-N1", "b_late", "PLAN-PRO100-WEEKLY", "WEEKLY", t_1805, t_1815, 100, 100, "low"),
            TaskOpportunity("T-B-N2", "b_late", "PLAN-PRO100-WEEKLY", "WEEKLY", t_1809_59, t_1819_59, 200, 100, "high"),
            TaskOpportunity("T-B-N3", "b_late", "PLAN-PRO100-WEEKLY", "WEEKLY", t_entry, t_1820, 100, 100, "normal"),
        )
        bp = WorldBlueprint(
            scenario_version="test-a", preset="test-a", shock_name="BASE", master_seed=1,
            start_time_s=start_s, end_time_s=exp_2300, decision_interval_s=1200,  # 20m -> periodic lands right on 18:10!
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents, tasks=tasks, shocks=(),
            delivery_config={}, input_digest="test-a",
        )

        spy_s = SpyStrategy(build_strategy("S1"))
        spy_b = SpyStrategy(build_strategy("B2"))
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_ab_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "full.db",
                blueprint=bp,
                strategies={"s_late": spy_s, "b_late": spy_b},
                strategy_params=self.params,
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=60, fault_mode="NONE"),
            )
            try:
                summary_full = eng.run_to_end()
            finally:
                eng.close()

        # 1. Neither spy was called strictly before 18:10:00 (not at 17:55, 18:05, or 18:09:59!)
        self.assertTrue(all(o.now_s >= t_entry for o in spy_s.observations))
        self.assertTrue(all(o.now_s >= t_entry for o in spy_b.observations))

        # 2. Exactly ONE decision at exact entry 18:10:00 even though entry + periodic + notice coincide!
        b_at_entry = [o for o in spy_b.observations if o.now_s == t_entry]
        self.assertEqual(len(b_at_entry), 1)
        # 3. At 18:10:00, buyer sees all 3 upcoming notices (N1, N2, N3) and NOT the already-used T-B-PRE!
        seen_ids = {nt.task_id for nt in b_at_entry[0].notified_tasks}
        self.assertEqual(seen_ids, {"T-B-N1", "T-B-N2", "T-B-N3"})
        # 4. Pre-entry self-use executed at 18:05 -> seller completed T-S-PRE, buyer recorded missed T-B-PRE
        rec_by_id = {r["task_id"]: r for r in eng.task_records}
        self.assertTrue(rec_by_id["T-S-PRE"]["completed"])
        self.assertFalse(rec_by_id["T-B-PRE"]["completed"])
        # 5. Buyer was allowed to trade right at entry 18:10:00!
        b_actions = [d for d in eng.decision_records if d["agent_id"] == "b_late" and d["action"] == "PLACE_BUY"]
        self.assertGreaterEqual(len(b_actions), 1)
        self.assertEqual(b_actions[0]["sim_time_s"], t_entry)
        self.assertEqual(summary_full["early_entry_violation_count"], 0)

        # 6. Step-by-step equivalence matches run_to_end bit-for-bit
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_as_") as td:
            eng_step = SimulationEngine(
                db_path=Path(td) / "step.db",
                blueprint=bp,
                strategies={"s_late": build_strategy("S1"), "b_late": build_strategy("B2")},
                strategy_params=self.params,
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=60, fault_mode="NONE"),
            )
            try:
                while not eng_step._finished:
                    eng_step.step_next_event()
                summary_step = eng_step.summarize(expect_drained=True)
            finally:
                eng_step.close()
        self.assertEqual(summary_full["result_digest"], summary_step["result_digest"])

    # ------------------------------------------------------------------
    # Bug B.1: Advance notice hides real consumption & outcome label
    # ------------------------------------------------------------------
    def test_b1_notice_hides_consumption_and_category_until_use_at(self) -> None:
        start_s = INITIAL_DEMO_EPOCH_S  # 17:50
        t_notice = parse_beijing_time("2026-12-31T17:55:00+08:00")
        t_use = parse_beijing_time("2026-12-31T18:05:00+08:00")
        t_end = parse_beijing_time("2026-12-31T18:40:00+08:00")

        def run_with_task(units: int, cat: str) -> tuple[list[Observation], list[dict[str, Any]]]:
            bp = WorldBlueprint(
                scenario_version="test-b1", preset="test-b1", shock_name="BASE", master_seed=7,
                start_time_s=start_s, end_time_s=t_end, decision_interval_s=900,
                buyer_friction_fen=100, seller_friction_fen=0,
                agents=(AgentProfile("b1", "买1", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000, start_s, 0, 5.0),),
                tasks=(TaskOpportunity("T-SECRET", "b1", "PLAN-PRO100-WEEKLY", "WEEKLY", t_notice, t_use, units, 100, cat),),
                shocks=(), delivery_config={}, input_digest=f"b1-{units}",
            )
            spy = SpyStrategy(build_strategy("B3"))
            with tempfile.TemporaryDirectory(prefix="tokenx_v031_b1_") as td:
                eng = SimulationEngine(
                    db_path=Path(td) / "sim.db",
                    blueprint=bp,
                    strategies={"b1": spy},
                    strategy_params=self.params,
                )
                try:
                    eng.run_to_end()
                finally:
                    eng.close()
            return spy.observations, eng.decision_records

        obs_low, dec_low = run_with_task(50, "low")
        obs_high, dec_high = run_with_task(200, "high")

        # Every Observation strictly BEFORE t_use must be 100% identical (including NotifiedTaskView.category!)
        pre_low = [o for o in obs_low if o.now_s < t_use]
        pre_high = [o for o in obs_high if o.now_s < t_use]
        self.assertGreaterEqual(len(pre_low), 2)
        self.assertEqual(len(pre_low), len(pre_high))
        for ol, oh in zip(pre_low, pre_high):
            self.assertEqual(ol, oh, "Observation before use_at leaked hidden task consumption/category!")
            for nt in ol.notified_tasks:
                d_nt = asdict(nt)
                self.assertEqual(set(d_nt.keys()), {"task_id", "plan_id", "use_at", "value_fen", "category"})
                self.assertEqual(nt.category, "WEEKLY_TASK")
                self.assertNotIn(nt.category.lower(), ("low", "normal", "high"))

        # Decisions strictly before t_use must match identically
        self.assertEqual(
            [d for d in dec_low if d["sim_time_s"] < t_use],
            [d for d in dec_high if d["sim_time_s"] < t_use],
        )

        # AFTER t_use, agent's own realized_tasks MUST accurately record 50 vs 200 (even when missed!)
        post_low = [o for o in obs_low if o.now_s > t_use]
        post_high = [o for o in obs_high if o.now_s > t_use]
        self.assertGreaterEqual(len(post_low), 1)
        self.assertEqual(post_low[0].realized_tasks[0].required_units, 50)
        self.assertEqual(post_high[0].realized_tasks[0].required_units, 200)

    # ------------------------------------------------------------------
    # Bug B.2: Post-settlement seller MUST NOT observe buyer's live balance / consumption
    # ------------------------------------------------------------------
    def test_b2_seller_cannot_observe_buyer_post_settlement_consumption(self) -> None:
        start_s = INITIAL_DEMO_EPOCH_S  # 17:50
        t_settle_exp = parse_beijing_time("2026-12-31T22:50:00+08:00")
        t_1800 = parse_beijing_time("2026-12-31T18:00:00+08:00")

        def run_with_buyer_tasks(buyer_tasks: tuple[TaskOpportunity, ...]) -> tuple[list[Observation], list[Observation], dict[str, Any]]:
            agents = (
                AgentProfile(
                    "s1", "卖1", "SELLER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.5,
                    initial_lots=(InitialLotSpec("LOT-ISO", "PLAN-PRO100-WEEKLY", "WEEKLY", "s1", "2026-W53", t_settle_exp, 3000),),
                ),
                AgentProfile("b1", "买1", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000, start_s + 60, 0, 5.0),
            )
            bp = WorldBlueprint(
                scenario_version="test-b2", preset="test-b2", shock_name="BASE", master_seed=9,
                start_time_s=start_s, end_time_s=t_settle_exp, decision_interval_s=900,
                buyer_friction_fen=100, seller_friction_fen=0, agents=agents, tasks=buyer_tasks, shocks=(),
                delivery_config={}, input_digest=f"b2-{len(buyer_tasks)}",
            )
            spy_s = SpyStrategy(build_strategy("S1"))
            spy_b = SpyStrategy(build_strategy("B2"))
            with tempfile.TemporaryDirectory(prefix="tokenx_v031_b2_") as td:
                eng = SimulationEngine(
                    db_path=Path(td) / "sim.db",
                    blueprint=bp,
                    strategies={"s1": spy_s, "b1": spy_b},
                    strategy_params=self.params,
                    delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=60, fault_mode="NONE"),
                )
                try:
                    summ = eng.run_to_end()
                finally:
                    eng.close()
            return spy_s.observations, spy_b.observations, summ

        heavy_buyer_tasks = tuple(
            TaskOpportunity(
                f"T-B-{i}", "b1", "PLAN-PRO100-WEEKLY", "WEEKLY",
                t_1800 + i * 300, t_1800 + i * 300, 200, 100, "high",
            )
            for i in range(1, 10)  # Consumes 1800 bp!
        )
        s_obs_heavy, b_obs_heavy, summ_heavy = run_with_buyer_tasks(heavy_buyer_tasks)
        s_obs_zero, b_obs_zero, summ_zero = run_with_buyer_tasks(())

        # Both runs MUST settle the trade cleanly around 17:52!
        self.assertEqual(summ_heavy["market_metrics"]["settled_count"], 1)
        self.assertEqual(summ_zero["market_metrics"]["settled_count"], 1)
        self.assertEqual(summ_heavy["by_contract"]["WEEKLY"]["buyer_task_consumed_units"], 1800)
        self.assertEqual(summ_zero["by_contract"]["WEEKLY"]["buyer_task_consumed_units"], 0)

        # Seller's FULL Observation stream across the entire run MUST be 100% identical!
        self.assertEqual(len(s_obs_heavy), len(s_obs_zero))
        self.assertGreater(len(s_obs_heavy), 5)
        for o1, o2 in zip(s_obs_heavy, s_obs_zero):
            self.assertEqual(o1, o2, f"Seller observation at {o1.now_s} leaked buyer's private consumption!")
            if o1.now_s >= t_1800:
                # After settlement, seller MUST NOT see the settled lot at all!
                self.assertEqual(o1.lots, (), f"Settled lot still exposed in seller Observation at {o1.now_s}: {o1.lots}")
                # Seller CAN still see anonymous settled trade history
                self.assertEqual(len(o1.public_settled_trades), 1)

        # Meanwhile, buyer STILL accurately sees their own purchased lot balance!
        b_post = [o for o in b_obs_heavy if o.now_s >= parse_beijing_time("2026-12-31T19:00:00+08:00")]
        self.assertGreaterEqual(len(b_post), 1)
        self.assertEqual(len(b_post[0].lots), 1)
        self.assertEqual(b_post[0].lots[0].holding_role, "PURCHASED")
        self.assertEqual(b_post[0].lots[0].buyer_available_units, 1200)


if __name__ == "__main__":
    unittest.main()
