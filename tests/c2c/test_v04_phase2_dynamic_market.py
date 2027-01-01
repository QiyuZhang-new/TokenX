"""Phase 2 tests: DYNAMIC continuous trading market, LEGACY bit-for-bit compatibility, trading-close vs consumption-tail, and 15m opportunity telemetry."""

from __future__ import annotations

import csv
import os
import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.scenario import (
    AgentProfile,
    InitialLotSpec,
    TaskOpportunity,
    WorldBlueprint,
    load_scenarios_config,
    load_strategy_params,
)
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint

REPO_ROOT = Path(__file__).resolve().parents[2]
_V032_FULL_ENV = os.environ.get("TOKENX_V032_FULL_DIR", "")
V032_FULL_DIR = Path(_V032_FULL_ENV) if _V032_FULL_ENV else (REPO_ROOT / "data" / "c2c" / "backtests" / "v032-20261231T130607Z-40-full")


class TestV04Phase2DynamicMarket(unittest.TestCase):
    def test_1_legacy_bit_for_bit_compatibility_with_v032(self) -> None:
        """LEGACY mode preserves exact v0.3.2 input_digest, welfare, locks, settles, and per-agent utilities."""
        params = load_strategy_params("LEGACY")
        expected_rows: dict[tuple[str, int, str], dict[str, str]] = {}
        if (V032_FULL_DIR / "runs.csv").exists():
            with (V032_FULL_DIR / "runs.csv").open("r", encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    expected_rows[(row["shock_name"], int(row["master_seed"]), row["arm_id"])] = row

        for shock, seed in (("BASE", 1001), ("BASE", 1002), ("SLOW_DELIVERY", 1012)):
            bp = generate_world_blueprint(preset="standard", shock_name=shock, master_seed=seed, market_mode="LEGACY")
            self.assertEqual(bp.market_mode, "LEGACY")
            self.assertEqual(bp.scenario_version, "sim-scenarios-v1.0")
            self.assertEqual(bp.effective_trade_end_s, bp.end_time_s)
            strategies = {
                a.agent_id: build_strategy("B2" if a.side == "BUYER" else "S2")
                for a in bp.agents
            }
            with tempfile.TemporaryDirectory(prefix="tx_v04_leg_") as td:
                eng = SimulationEngine(
                    db_path=Path(td) / "leg.db",
                    blueprint=bp,
                    strategies=strategies,
                    strategy_params=params,
                    record_snapshots=False,
                )
                try:
                    summary = eng.run_to_end()
                finally:
                    eng.close()
            self.assertTrue(summary["conservation_ok"])
            self.assertTrue(summary["welfare_identity_ok"])
            self.assertEqual(summary["early_entry_violation_count"], 0)
            self.assertEqual(summary["consumption_window_split"]["post_close"]["tasks_total"], 0)
            if (shock, seed, "REF_B2_S2") in expected_rows:
                ref = expected_rows[(shock, seed, "REF_B2_S2")]
                self.assertEqual(bp.input_digest, ref["input_digest"], f"LEGACY input_digest drifted on {shock}/{seed}")
                self.assertEqual(summary["welfare_fen"], int(ref["welfare_fen"]), f"LEGACY welfare drifted on {shock}/{seed}")
                self.assertEqual(summary["market_metrics"]["locked_count"], int(ref["locked_count"]))
                self.assertEqual(summary["market_metrics"]["settled_count"], int(ref["settled_count"]))
                self.assertEqual(summary["market_metrics"]["settled_volume_fen"], int(ref["settled_volume_fen"]))

    def test_2_dynamic_4wave_stratified_entry_and_no_id_pinning(self) -> None:
        """DYNAMIC assigns 4 balanced stratified waves across roles without pinning IDs; works for demo/standard/stress."""
        cfg = load_scenarios_config("DYNAMIC")
        waves = cfg["entry_waves_seconds"]
        self.assertEqual(len(waves), 4)

        wb01_waves = set()
        ws01_waves = set()
        for seed in range(1001, 1021):
            bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=seed, market_mode="DYNAMIC")
            self.assertEqual(bp.market_mode, "DYNAMIC")
            self.assertEqual(bp.scenario_version, "sim-scenarios-v2.0-dynamic")
            self.assertEqual(bp.effective_trade_end_s - bp.start_time_s, 9 * 3600)
            self.assertEqual(bp.effective_consumption_end_s - bp.start_time_s, 18 * 3600)
            self.assertEqual(len(bp.agents), 24)

            by_stratum_wave: dict[tuple[str, str, int], int] = {}
            by_role_wave: dict[tuple[str, int], int] = {}
            for a in bp.agents:
                self.assertIsNotNone(a.entry_wave)
                w = int(a.entry_wave)
                lo, hi = waves[w]
                offset = a.entry_time_s - bp.start_time_s
                self.assertGreaterEqual(offset, lo)
                self.assertLessEqual(offset, hi)
                by_stratum_wave[(a.contract_type, a.side, w)] = by_stratum_wave.get((a.contract_type, a.side, w), 0) + 1
                by_role_wave[(a.role, w)] = by_role_wave.get((a.role, w), 0) + 1
                if a.agent_id == "wb_01":
                    wb01_waves.add(w)
                if a.agent_id == "ws_01":
                    ws01_waves.add(w)

            # Standard 24: each wave gets 2 WEEKLY buyers (1 reg + 1 rush), 2 WEEKLY sellers, 1 FIXED buyer, 1 FIXED seller
            for w in range(4):
                self.assertEqual(by_stratum_wave[("WEEKLY", "BUYER", w)], 2)
                self.assertEqual(by_stratum_wave[("WEEKLY", "SELLER", w)], 2)
                self.assertEqual(by_stratum_wave[("FIXED", "BUYER", w)], 1)
                self.assertEqual(by_stratum_wave[("FIXED", "SELLER", w)], 1)
                self.assertEqual(by_role_wave[("WEEKLY_REGULAR_BUYER", w)], 1)
                self.assertEqual(by_role_wave[("WEEKLY_RUSH_BUYER", w)], 1)

        # Agent IDs are NOT fixed to a single wave across seeds
        self.assertGreaterEqual(len(wb01_waves), 3)
        self.assertGreaterEqual(len(ws01_waves), 3)

        # Non-divisible presets (demo=12, stress=48) also build cleanly
        for preset_name in ("demo", "stress"):
            bp_p = generate_world_blueprint(preset=preset_name, shock_name="BASE", master_seed=7, market_mode="DYNAMIC")
            for a in bp_p.agents:
                self.assertIsNotNone(a.entry_wave)
                lo, hi = waves[int(a.entry_wave)]
                self.assertTrue(lo <= (a.entry_time_s - bp_p.start_time_s) <= hi)

    def test_3_seller_lot_entry_term_hiding_and_expiry_immutability(self) -> None:
        """Each seller enters with 1 lot: available_at = entry_at, expires_at = entry_at + {3,5,9}h, hidden before entry, E immutable."""
        bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=11, market_mode="DYNAMIC")
        expected_expiry: dict[str, int] = {}
        expected_avail: dict[str, int] = {}
        for a in bp.agents:
            if a.side == "SELLER":
                self.assertEqual(len(a.initial_lots), 1)
                lot = a.initial_lots[0]
                self.assertEqual(lot.available_at_s, a.entry_time_s)
                term_s = lot.quota_expires_at_s - lot.available_at_s
                self.assertIn(term_s, (3 * 3600, 5 * 3600, 9 * 3600))
                expected_expiry[lot.lot_id] = lot.quota_expires_at_s
                expected_avail[lot.lot_id] = lot.available_at_s
            else:
                self.assertEqual(len(a.initial_lots), 0)

        params = load_strategy_params("DYNAMIC")
        strategies = {a.agent_id: build_strategy("B2" if a.side == "BUYER" else "S2") for a in bp.agents}
        with tempfile.TemporaryDirectory(prefix="tx_v04_dyn_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "dyn.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=params,
                record_snapshots=False,
            )
            try:
                # Before a late wave seller enters, their observation hides their unentered lot
                late_seller = max((a for a in bp.agents if a.side == "SELLER"), key=lambda x: x.entry_time_s)
                self.assertGreater(late_seller.entry_time_s, bp.start_time_s + 3600)
                obs_before = eng.adapter.build_observation(
                    agent=late_seller,
                    now_s=bp.start_time_s + 600,
                    start_time_s=bp.start_time_s,
                    end_time_s=bp.end_time_s,
                    notified_tasks=[],
                    realized_tasks=[],
                    buyer_friction_fen=bp.buyer_friction_fen,
                    strategy_params=params,
                    trade_end_s=bp.effective_trade_end_s,
                    consumption_end_s=bp.effective_consumption_end_s,
                    market_mode="DYNAMIC",
                )
                self.assertEqual(len(obs_before.lots), 0)

                summary = eng.run_to_end()
            finally:
                eng.close()

        self.assertTrue(summary["conservation_ok"])
        self.assertTrue(summary["welfare_identity_ok"])
        self.assertEqual(summary["early_entry_violation_count"], 0)
        for lot_row in summary["lots"]:
            lid = lot_row["lot_id"]
            self.assertEqual(lot_row["quota_expires_at_s"], expected_expiry[lid])
            self.assertEqual(lot_row["available_at_s"], expected_avail[lid])
            self.assertIn(lot_row["entry_term_s"], (3 * 3600, 5 * 3600, 9 * 3600))
        for tr_row in summary["trades"]:
            lid = tr_row["lot_id"]
            self.assertEqual(tr_row["quota_expires_at_s"], expected_expiry[lid])
            self.assertLess(tr_row["locked_at_s"], bp.effective_trade_end_s)
            self.assertEqual(tr_row["lock_remaining_s"], expected_expiry[lid] - tr_row["locked_at_s"])
            self.assertEqual(tr_row["guaranteed_remaining_s"], tr_row["effective_remaining_s"])
            if tr_row["status"] == "SETTLED":
                self.assertEqual(tr_row["post_settlement_usable_s"], expected_expiry[lid] - tr_row["executed_at_s"])
            else:
                self.assertEqual(tr_row["post_settlement_usable_s"], 0)

    def test_4_trading_close_unfreezes_open_orders_while_consumption_tail_continues(self) -> None:
        """Deterministic fixture: OPEN orders cancel at +9h, locked delivery before +9h settles & consumes during +9h..+18h."""
        start_s = 1798710600  # 2026-12-31 17:50+08:00
        trade_end_s = start_s + 9 * 3600
        end_s = start_s + 18 * 3600

        # Buyer 1 enters at 8h40m, matches Seller 1 (lot E = 8h40m + 9h = 17h40m), consumes post-close at +10h and +11h.
        # Buyer 2 enters at 8h45m with low bid -> remains OPEN until trading close -> cancelled & unfrozen at +9h!
        entry_late = start_s + 8 * 3600 + 2400
        lot1 = InitialLotSpec(
            lot_id="SIMLOT-WS_01",
            plan_id="PLAN-PRO100-WEEKLY",
            contract_type="WEEKLY",
            seller_user_id="ws_01",
            cycle_id="2026-W53-WS_01",
            quota_expires_at_s=entry_late + 9 * 3600,
            initial_units=3000,
            available_at_s=entry_late,
        )
        lot2 = InitialLotSpec(
            lot_id="SIMLOT-WS_02",
            plan_id="PLAN-PRO100-WEEKLY",
            contract_type="WEEKLY",
            seller_user_id="ws_02",
            cycle_id="2026-W53-WS_02",
            quota_expires_at_s=entry_late + 9 * 3600,
            initial_units=3000,
            available_at_s=entry_late,
        )
        agents = (
            AgentProfile(
                agent_id="wb_01", display_name="晚入买方1", side="BUYER", role="WEEKLY_RUSH_BUYER",
                contract_type="WEEKLY", plan_id="PLAN-PRO100-WEEKLY", package_units=3000,
                initial_cash_fen=4000, entry_time_s=entry_late + 120, decision_phase_s=0,
                prior_rate_per_hour=5.0, entry_wave=3,
            ),
            AgentProfile(
                agent_id="wb_02", display_name="未成交买方2", side="BUYER", role="WEEKLY_REGULAR_BUYER",
                contract_type="WEEKLY", plan_id="PLAN-PRO100-WEEKLY", package_units=3000,
                initial_cash_fen=4000, entry_time_s=entry_late + 300, decision_phase_s=0,
                prior_rate_per_hour=3.0, entry_wave=3,
            ),
            AgentProfile(
                agent_id="ws_01", display_name="晚入卖方1", side="SELLER", role="WEEKLY_LIGHT_SELLER",
                contract_type="WEEKLY", plan_id="PLAN-PRO100-WEEKLY", package_units=3000,
                initial_cash_fen=1000, entry_time_s=entry_late, decision_phase_s=0,
                prior_rate_per_hour=0.0, initial_lots=(lot1,), entry_wave=3,
            ),
            AgentProfile(
                agent_id="ws_02", display_name="高价未成交卖方2", side="SELLER", role="WEEKLY_LIGHT_SELLER",
                contract_type="WEEKLY", plan_id="PLAN-PRO100-WEEKLY", package_units=3000,
                initial_cash_fen=1000, entry_time_s=entry_late, decision_phase_s=0,
                prior_rate_per_hour=0.0, initial_lots=(lot2,), entry_wave=3,
            ),
        )
        # Post-close tasks for wb_01 at +10h and +11h (strictly after trade_end_s!)
        tasks = (
            TaskOpportunity("TSK-POST-1", "wb_01", "PLAN-PRO100-WEEKLY", "WEEKLY", trade_end_s + 1800, trade_end_s + 3600, 100, 100, "normal", False),
            TaskOpportunity("TSK-POST-2", "wb_01", "PLAN-PRO100-WEEKLY", "WEEKLY", trade_end_s + 5400, trade_end_s + 7200, 100, 100, "normal", False),
        )
        bp = WorldBlueprint(
            scenario_version="sim-scenarios-v2.0-dynamic",
            preset="custom",
            shock_name="DEADLINE_RUSH",
            master_seed=999,
            start_time_s=start_s,
            end_time_s=end_s,
            decision_interval_s=900,
            buyer_friction_fen=100,
            seller_friction_fen=0,
            agents=agents,
            tasks=tasks,
            shocks=(),
            delivery_config={"delay_choices_s": [300], "delay_probs": [1.0], "shortage_prob": 0.0, "wrong_cycle_prob": 0.0},
            input_digest="deterministic-tail-fixture",
            market_mode="DYNAMIC",
            trade_end_s=trade_end_s,
        )
        params = load_strategy_params("DYNAMIC")
        strategies = {
            "wb_01": build_strategy("B2"),
            "wb_02": build_strategy("B1", overrides={"valuation_params": {"tasks_per_hour": 0.5, "value_per_task_fen": 100, "fixed_cost_fen": 100, "scenarios": [{"name": "low", "cost_bp": 50, "prob_bps": 2500}, {"name": "normal", "cost_bp": 100, "prob_bps": 5000}, {"name": "high", "cost_bp": 200, "prob_bps": 2500}]}}),
            "ws_01": build_strategy("S1", overrides={"ask_price_fen": 1200}),
            "ws_02": build_strategy("S1", overrides={"ask_price_fen": 3500}),
        }
        with tempfile.TemporaryDirectory(prefix="tx_v04_close_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "close.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=params,
                record_snapshots=False,
            )
            try:
                summary = eng.run_to_end()
                sim_ev_kinds = [e["kind"] for e in eng.sim_events]
            finally:
                eng.close()

        self.assertIn("TRADING_CLOSE", sim_ev_kinds)
        self.assertEqual(summary["market_metrics"]["settled_count"], 1)
        tr0 = summary["trades"][0]
        # Trade legally locked inside the final 2h of the 9h trading window!
        self.assertGreaterEqual(tr0["locked_at_s"], trade_end_s - 7200)
        self.assertLess(tr0["locked_at_s"], trade_end_s)
        # Post-close tasks were completed on the purchased lot!
        split = summary["consumption_window_split"]
        self.assertEqual(split["post_close"]["tasks_completed"], 2)
        self.assertEqual(split["post_close"]["task_value_completed_fen"], 200)
        self.assertEqual(summary["terminal_drain"]["total_frozen_fen_end"], 0)
        self.assertTrue(summary["conservation_ok"])
        self.assertTrue(summary["welfare_identity_ok"])

    def test_5_dynamic_shocks_crn_and_intraday_opportunities(self) -> None:
        """DYNAMIC maintains CRN across shocks, SELLER_RETURN strictly post-entry, late trades, and 36 15m opportunity bins."""
        base_bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=7, market_mode="DYNAMIC")
        ret_bp = generate_world_blueprint(preset="standard", shock_name="SELLER_RETURN", master_seed=7, market_mode="DYNAMIC")
        rush_bp = generate_world_blueprint(preset="standard", shock_name="DEADLINE_RUSH", master_seed=7, market_mode="DYNAMIC")
        heavy_bp = generate_world_blueprint(preset="standard", shock_name="HEAVY_USE", master_seed=7, market_mode="DYNAMIC")
        slow_bp = generate_world_blueprint(preset="standard", shock_name="SLOW_DELIVERY", master_seed=7, market_mode="DYNAMIC")

        # Across ALL 5 shocks for same seed, agent rosters, entry times, cash, and initial lots are IDENTICAL!
        for other in (ret_bp, rush_bp, heavy_bp, slow_bp):
            self.assertEqual(base_bp.agents, other.agents)
        # Same (DYNAMIC, shock, seed) -> identical input_digest!
        self.assertEqual(
            base_bp.input_digest,
            generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=7, market_mode="DYNAMIC").input_digest,
        )

        # SELLER_RETURN windows start strictly >= affected seller's entry_time_s + 1800
        agents_by_id = {a.agent_id: a for a in ret_bp.agents}
        self.assertGreater(len(ret_bp.shocks), 0)
        for sh in ret_bp.shocks:
            self.assertEqual(len(sh.affected_agents), 1)
            sid = sh.affected_agents[0]
            self.assertGreaterEqual(sh.trigger_at_s, agents_by_id[sid].entry_time_s + 1800)

        # DEADLINE_RUSH window is exact last 2h of 9h trading window
        self.assertEqual(rush_bp.shocks[0].trigger_at_s, rush_bp.effective_trade_end_s - 7200)
        self.assertEqual(rush_bp.shocks[0].end_at_s, rush_bp.effective_trade_end_s)

        # Run DYNAMIC DEADLINE_RUSH seed=7 with B2+S2 and verify real post-+1h & late-window trades + 36 bins
        params = load_strategy_params("DYNAMIC")
        strategies = {a.agent_id: build_strategy("B2" if a.side == "BUYER" else "S2") for a in rush_bp.agents}
        with tempfile.TemporaryDirectory(prefix="tx_v04_rush_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "rush.db",
                blueprint=rush_bp,
                strategies=strategies,
                strategy_params=params,
                record_snapshots=False,
            )
            try:
                summary = eng.run_to_end()
            finally:
                eng.close()

        self.assertEqual(len(summary["intraday_15m_bins"]), 36)
        self.assertGreater(summary["opportunity_records_count"], 0)
        self.assertGreater(summary["market_metrics"]["settled_count"], 0)
        # Legal trades occur well after +1h (because waves 2, 3, 4 enter at +2h, +4.5h, +7h!)
        lock_offsets = [tr["locked_at_s"] - rush_bp.start_time_s for tr in summary["trades"]]
        self.assertTrue(any(off >= 3600 for off in lock_offsets), f"Expected trades after +1h, got {lock_offsets}")
        self.assertTrue(any(off >= 7 * 3600 for off in lock_offsets), f"Expected trades in final 2h, got {lock_offsets}")
        # Shock window telemetry present with pre/in/post breakdown
        swa = summary["shock_window_activity"]
        self.assertEqual(swa["shock_name"], "DEADLINE_RUSH")
        self.assertIn("PRE_SHOCK", swa["market_wide"])
        self.assertIn("IN_SHOCK", swa["market_wide"])
        self.assertIn("POST_SHOCK", swa["market_wide"])


if __name__ == "__main__":
    unittest.main()
