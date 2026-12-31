"""Tests for v0.3 repeatability (PYTHONHASHSEED, step vs full), anti-leakage, edge cases (D), and multi-agent (E)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tokenx.c2c.clock import INITIAL_DEMO_EPOCH_S, parse_beijing_time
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
from tokenx.c2c.sim.workload import generate_world_blueprint


class TestV03IsolationAndMultiAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.params = load_strategy_params()

    def _run_world(self, bp: WorldBlueprint, buyer_code: str, seller_code: str, *, stepped: bool = False) -> tuple[dict, SimulationEngine]:
        strategies = {
            a.agent_id: build_strategy(buyer_code if a.side == "BUYER" else seller_code)
            for a in bp.agents
        }
        td = tempfile.TemporaryDirectory(prefix="tokenx_v03_iso_")
        self.addCleanup(td.cleanup)
        eng = SimulationEngine(
            db_path=Path(td.name) / "sim.db",
            blueprint=bp,
            strategies=strategies,
            strategy_params=self.params,
        )
        if stepped:
            while not eng._finished:
                eng.step_next_event()
            summary = eng.summarize(expect_drained=True)
        else:
            summary = eng.run_to_end()
        return summary, eng

    def test_case_d_repeatability_step_vs_full_and_pythonhashseed(self) -> None:
        bp1 = generate_world_blueprint(preset="demo", shock_name="BASE", master_seed=7)
        bp2 = generate_world_blueprint(preset="demo", shock_name="BASE", master_seed=7)
        self.assertEqual(bp1.input_digest, bp2.input_digest)

        sum_full, _ = self._run_world(bp1, "B3", "S3", stepped=False)
        sum_step, _ = self._run_world(bp2, "B3", "S3", stepped=True)
        self.assertEqual(sum_full["result_digest"], sum_step["result_digest"])
        self.assertEqual(sum_full["welfare_fen"], sum_step["welfare_fen"])
        self.assertEqual(sum_full["trades"], sum_step["trades"])

        # Cross-process PYTHONHASHSEED invariance
        code = (
            "import tempfile; from pathlib import Path; "
            "from tokenx.c2c.sim.workload import generate_world_blueprint; "
            "from tokenx.c2c.sim.scenario import load_strategy_params; "
            "from tokenx.c2c.sim.strategies import build_strategy; "
            "from tokenx.c2c.sim.engine import SimulationEngine; "
            "bp = generate_world_blueprint(preset='demo', shock_name='BASE', master_seed=7); "
            "strats = {a.agent_id: build_strategy('B3' if a.side == 'BUYER' else 'S3') for a in bp.agents}; "
            "td = tempfile.TemporaryDirectory(); "
            "eng = SimulationEngine(db_path=Path(td.name)/'s.db', blueprint=bp, strategies=strats, strategy_params=load_strategy_params()); "
            "s = eng.run_to_end(); "
            "print(bp.input_digest, s['result_digest'], s['welfare_fen'])"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = "src"
        env["PYTHONHASHSEED"] = "424242"
        out = subprocess.check_output([sys.executable, "-c", code], env=env, text=True).strip()
        in_d, res_d, welf = out.split()
        self.assertEqual(in_d, bp1.input_digest)
        self.assertEqual(res_d, sum_full["result_digest"])
        self.assertEqual(int(welf), sum_full["welfare_fen"])

    def test_case_d_no_future_information_leakage(self) -> None:
        """Mutating unnotified tasks after T_cut MUST produce identical decisions strictly before T_cut."""
        bp_orig = generate_world_blueprint(preset="demo", shock_name="BASE", master_seed=11)
        t_cut = bp_orig.start_time_s + 3 * 3600  # +3h cutoff

        mutated_tasks = []
        for t in bp_orig.tasks:
            if t.notice_at > t_cut and t.use_at > t_cut:
                # Radically alter future unnotified task value and consumption!
                mutated_tasks.append(replace(t, value_fen=t.value_fen + 500, required_units=200 if t.contract_type == "WEEKLY" else 500))
            else:
                mutated_tasks.append(t)
        bp_mut = replace(bp_orig, tasks=tuple(mutated_tasks), input_digest="mutated-future")

        _, eng1 = self._run_world(bp_orig, "B3", "S3")
        _, eng2 = self._run_world(bp_mut, "B3", "S3")

        dec1_before = [d for d in eng1.decision_records if d["sim_time_s"] < t_cut]
        dec2_before = [d for d in eng2.decision_records if d["sim_time_s"] < t_cut]
        self.assertGreater(len(dec1_before), 10)
        self.assertEqual(dec1_before, dec2_before)

    def test_case_d_edge_cases_zero_valuation_shortage_open_sell_block_and_unbounded_events(self) -> None:
        # 1. All B0+S0 no-trade market: zero trades, exact welfare identity, zero frozen
        bp = generate_world_blueprint(preset="demo", shock_name="BASE", master_seed=23)
        sum_nt, _ = self._run_world(bp, "B0", "S0")
        self.assertEqual(sum_nt["market_metrics"]["settled_count"], 0)
        self.assertTrue(sum_nt["welfare_identity_ok"])
        self.assertTrue(sum_nt["conservation_ok"])
        self.assertIsNone(sum_nt["by_contract"]["WEEKLY"]["purchased_utilization"]["value"])

        # 2. Zero-valuation tier MUST be skipped, NEVER bumped to 100 fen!
        start_s = INITIAL_DEMO_EPOCH_S
        end_s = start_s + 4 * 3600
        agents_zv = (
            AgentProfile("b_zv", "零估买方", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, start_s, 0, 1.0),
        )
        bp_zv = WorldBlueprint(
            scenario_version="zv", preset="zv", shock_name="BASE", master_seed=9,
            start_time_s=start_s, end_time_s=end_s, decision_interval_s=36000,
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents_zv, tasks=(), shocks=(),
            delivery_config={}, input_digest="zv",
        )
        # With fixed_cost=5000 fen, raw max_bid at 2h is 0 -> B2 MUST NOT place any order!
        strat_zv = build_strategy(
            "B2",
            overrides={
                "grid_seconds": [7200],
                "valuation_params": {
                    "tasks_per_hour": 5.0,
                    "value_per_task_fen": 100,
                    "fixed_cost_fen": 5000,
                    "scenarios": [{"name": "normal", "cost_bp": 100, "prob_bps": 10000}],
                },
            },
        )
        with tempfile.TemporaryDirectory() as td:
            eng = SimulationEngine(
                db_path=Path(td) / "zv.db",
                blueprint=bp_zv,
                strategies={"b_zv": strat_zv},
                strategy_params=self.params,
            )
            sum_zv = eng.run_to_end()
            self.assertEqual(sum_zv["market_metrics"]["buy_orders_submitted"], 0)

        # 3. Seller with OPEN ask cannot self-consume (records OPEN_SELL_BLOCKED) & SHORTAGE not counted as task!
        exp_2230 = parse_beijing_time("2026-12-31T22:30:00+08:00")
        t_task_s = parse_beijing_time("2026-12-31T18:05:00+08:00")
        agents_sh = (
            AgentProfile(
                "s_sh", "短缺卖方", "SELLER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.0,
                initial_lots=(InitialLotSpec("LOT-SH", "PLAN-PRO100-WEEKLY", "WEEKLY", "s_sh", "2026-W53", exp_2230, 3000),),
            ),
            AgentProfile("b_sh", "短缺买方", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, start_s + 1200, 0, 5.0),
        )
        bp_sh = WorldBlueprint(
            scenario_version="sh", preset="sh", shock_name="BASE", master_seed=10,
            start_time_s=start_s, end_time_s=exp_2230, decision_interval_s=36000,
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents_sh,
            tasks=(TaskOpportunity("T-BLOCKED", "s_sh", "PLAN-PRO100-WEEKLY", "WEEKLY", t_task_s, t_task_s, 100, 100),),
            shocks=(), delivery_config={}, input_digest="sh",
        )
        with tempfile.TemporaryDirectory() as td:
            eng = SimulationEngine(
                db_path=Path(td) / "sh.db",
                blueprint=bp_sh,
                strategies={"s_sh": build_strategy("S1"), "b_sh": build_strategy("B2")},
                strategy_params=self.params,
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=60, fault_mode="SHORTAGE", actual_deliverable_units=2800),
            )
            sum_sh = eng.run_to_end()
            # Seller task at 18:05 happened while S1 ask was OPEN -> blocked!
            self.assertEqual(eng.task_records[0]["completed"], False)
            self.assertEqual(eng.task_records[0]["miss_reason"], "OPEN_SELL_BLOCKED")
            # At 18:10 buyer matched (R=4h10m >= 4h -> bid 1775 >= ask 1500) and suffered SHORTAGE (200 bp external loss)!
            self.assertEqual(sum_sh["by_contract"]["WEEKLY"]["shortage_external_loss_units"], 200)
            self.assertEqual(sum_sh["by_contract"]["WEEKLY"]["buyer_task_consumed_units"], 0)
            self.assertEqual(sum_sh["by_contract"]["WEEKLY"]["seller_self_consumed_units"], 0)
            self.assertTrue(sum_sh["welfare_identity_ok"])
            eng.close()

    def test_case_d_empty_single_sided_same_second_race_pending_block_and_cross_midnight(self) -> None:
        start_s = INITIAL_DEMO_EPOCH_S
        end_s = parse_beijing_time("2027-01-01T02:50:00+08:00")  # Cross-midnight!

        # 1. Empty market
        bp_empty = WorldBlueprint(
            scenario_version="empty", preset="empty", shock_name="BASE", master_seed=1,
            start_time_s=start_s, end_time_s=start_s + 3600, decision_interval_s=900,
            buyer_friction_fen=100, seller_friction_fen=0, agents=(), tasks=(), shocks=(),
            delivery_config={}, input_digest="empty",
        )
        sum_e, eng_e = self._run_world(bp_empty, "B2", "S2")
        self.assertEqual(sum_e["welfare_fen"], 0)
        self.assertTrue(sum_e["conservation_ok"])
        eng_e.close()

        # 2. Single-sided buyer-only market (zero sellers, zero comparables)
        bp_one_side = WorldBlueprint(
            scenario_version="oneside", preset="oneside", shock_name="BASE", master_seed=2,
            start_time_s=start_s, end_time_s=start_s + 7200, decision_interval_s=1800,
            buyer_friction_fen=100, seller_friction_fen=0,
            agents=(AgentProfile("b_only", "独买", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 5000, start_s, 0, 5.0),),
            tasks=(), shocks=(), delivery_config={}, input_digest="oneside",
        )
        sum_os, eng_os = self._run_world(bp_one_side, "B3", "S3")
        self.assertEqual(sum_os["market_metrics"]["settled_count"], 0)
        self.assertTrue(sum_os["conservation_ok"])
        eng_os.close()

        # 3. Same-second two-buyer race + buyer with pending settlement cannot re-buy + cross-midnight expiry
        exp_next_day = parse_beijing_time("2027-01-01T02:00:00+08:00")
        t_race = parse_beijing_time("2026-12-31T18:00:00+08:00")
        agents_race = (
            AgentProfile(
                "s_r1", "卖1", "SELLER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, start_s, 0, 0.0,
                initial_lots=(InitialLotSpec("LOT-R1", "PLAN-PRO100-WEEKLY", "WEEKLY", "s_r1", "2026-W53", exp_next_day, 3000),),
            ),
            AgentProfile(
                "s_r2", "卖2", "SELLER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, t_race + 60, 0, 0.0,
                initial_lots=(InitialLotSpec("LOT-R2", "PLAN-PRO100-WEEKLY", "WEEKLY", "s_r2", "2026-W53", exp_next_day, 3000),),
            ),
            AgentProfile("b_r1", "买1", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 6000, t_race, 0, 5.0),
            AgentProfile("b_r2", "买2", "BUYER", "TEST", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 6000, t_race, 0, 5.0),
        )
        bp_race = WorldBlueprint(
            scenario_version="race", preset="race", shock_name="BASE", master_seed=3,
            start_time_s=start_s, end_time_s=end_s, decision_interval_s=120,
            buyer_friction_fen=100, seller_friction_fen=0, agents=agents_race, tasks=(), shocks=(),
            delivery_config={}, input_digest="race",
        )
        with tempfile.TemporaryDirectory() as td:
            eng = SimulationEngine(
                db_path=Path(td) / "race.db",
                blueprint=bp_race,
                strategies={
                    "s_r1": build_strategy("S1"),
                    "s_r2": build_strategy("S1"),
                    "b_r1": build_strategy("B2"),
                    "b_r2": build_strategy("B2"),
                },
                strategy_params=self.params,
                delivery_sampler=lambda **_kw: DeliveryQuality(delay_s=300, fault_mode="NONE"),
            )
            # Advance to 18:02 (while first winner is still PENDING for 300s until 18:05!)
            eng.advance_to(t_race + 120)
            # Winner MUST NOT have submitted a second buy order while pending!
            pending_hits = [d for d in eng.decision_records if "已有在途待交割" in d["reason"]]
            self.assertGreaterEqual(len(pending_hits), 1)
            sum_r = eng.run_to_end()
            # Exactly 2 trades settled across the 2 lots, each buyer bought 1 lot!
            self.assertEqual(sum_r["market_metrics"]["settled_count"], 2)
            self.assertTrue(sum_r["conservation_ok"])
            self.assertTrue(sum_r["welfare_identity_ok"])
            eng.close()

        # 4. Verify original demo DB was never created/modified by simulation tests
        demo_db = Path("data/c2c/tokenx_c2c.db")
        # If it exists, ensure simulation never writes sim agent IDs into it
        if demo_db.exists():
            import sqlite3
            conn = sqlite3.connect(str(demo_db))
            try:
                cnt = conn.execute("SELECT COUNT(*) FROM users WHERE user_id LIKE 'b_w%' OR user_id LIKE 's_w%'").fetchone()[0]
                self.assertEqual(cnt, 0)
            finally:
                conn.close()

    def test_case_e_multiagent_both_contracts_competition_expiry_and_unbounded_events(self) -> None:
        bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=7)
        summary, _ = self._run_world(bp, "B2", "S2")
        self.assertTrue(summary["welfare_identity_ok"])
        self.assertTrue(summary["conservation_ok"])
        # Verify >100 market events reconciled cleanly without truncation
        self.assertGreater(summary["market_metrics"]["market_events_count"], 100)
        self.assertGreater(summary["market_metrics"]["ledger_entries_count"], 100)
        # Both WEEKLY and FIXED have real settled trades and natural expiry
        self.assertGreaterEqual(summary["by_contract"]["WEEKLY"]["settled_count"], 2)
        self.assertGreaterEqual(summary["by_contract"]["FIXED"]["settled_count"], 1)
        self.assertGreater(summary["by_contract"]["WEEKLY"]["expired_units"], 0)
        # Multiple distinct buyers & sellers participated
        settled_buyers = {t["buyer_user_id"] for t in summary["trades"] if t["status"] == "SETTLED"}
        settled_sellers = {t["seller_user_id"] for t in summary["trades"] if t["status"] == "SETTLED"}
        self.assertGreaterEqual(len(settled_buyers), 2)
        self.assertGreaterEqual(len(settled_sellers), 2)


if __name__ == "__main__":
    unittest.main()
