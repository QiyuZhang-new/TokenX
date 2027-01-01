"""Sections 2.3 & 2.5 tests: B4 ablation variants on identical non-empty Observation + Group D interventions."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.sim.accounting import format_term_label_s
from tokenx.c2c.sim.adapter import NotifiedTaskView, Observation, PublicAskView, RealizedTaskView
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.scenario import load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import apply_world_intervention, generate_world_blueprint


def _make_rich_observation(*, prior_rate: float = 6.0) -> Observation:
    """Build a non-trivial Observation with active notices, realized high-cost history, custom task values, and public asks."""
    start_s = 1_798_710_600
    entry_s = start_s + 300
    now_s = entry_s + 3600  # 1 hour after entry
    trade_end_s = start_s + 9 * 3600
    cons_end_s = start_s + 18 * 3600
    params = load_strategy_params("DYNAMIC")

    # 8 realized tasks in the last hour (rate ~ 8/h > prior 6/h), custom value 112 fen, skewed toward 200bp high cost
    realized = tuple(
        RealizedTaskView(
            task_id=f"T-R-{i}",
            plan_id="PLAN-PRO100-WEEKLY",
            use_at=now_s - 200 - i * 350,
            required_units=200 if i < 6 else 100,
            value_fen=112,
            completed=True,
            miss_reason="",
        )
        for i in range(8)
    )
    # 3 active upcoming advance-notified tasks (outside immediate 15m wait window so wait option > 0 while notices still actively shape near-term value!)
    notified = tuple(
        NotifiedTaskView(
            task_id=f"T-N-{i}",
            plan_id="PLAN-PRO100-WEEKLY",
            use_at=now_s + 1300 + i * 200,
            value_fen=112,
            category="WEEKLY_TASK",
        )
        for i in range(3)
    )
    asks = (
        PublicAskView(
            order_id="ORD-PUB-1",
            ask_price_fen=1600,
            quota_expires_at_s=now_s + 18000,
            listing_expires_at_s=trade_end_s,
            priority_seq=1,
            is_own=False,
        ),
    )
    return Observation(
        now_s=now_s,
        start_time_s=start_s,
        end_time_s=cons_end_s,
        agent_id="wb_05",
        side="BUYER",
        role="WEEKLY_RUSH_BUYER",
        plan_id="PLAN-PRO100-WEEKLY",
        contract_type="WEEKLY",
        package_units=3000,
        rule_version="v2026.12",
        prior_rate_per_hour=prior_rate,
        ask_offset_fen=0,
        available_fen=5000,
        frozen_fen=0,
        open_bid_frozen_fen=0,
        pending_settlement_frozen_fen=0,
        lots=(),
        open_buy_orders=(),
        open_sell_orders=(),
        pending_settlements=(),
        notified_tasks=notified,
        realized_tasks=realized,
        public_asks=asks,
        public_bids_by_expiry={},
        public_settled_trades=(),
        buyer_friction_fen=100,
        strategy_params=params,
        trade_end_s=trade_end_s,
        consumption_end_s=cons_end_s,
        entry_time_s=entry_s,
        market_mode="DYNAMIC",
    )


class TestV041B4AblationsAndGroupD(unittest.TestCase):
    def test_1_b4_four_new_variants_field_by_field_on_identical_nonempty_observation(self) -> None:
        """Verify each B4 switch changes ONLY its specified mechanism on a rich non-empty Observation."""
        obs = _make_rich_observation(prior_rate=6.0)
        outs = {}
        for code in ("B4", "B4_STATIC", "B4_PRIOR_ONLY", "B4_UNIFORM_START", "B4_HOLD_RATE", "B4_NO_WAIT", "B4_2H"):
            intents, trace = build_strategy(code).decide(obs)
            outs[code] = (intents, trace["prediction"])

        p_b4 = outs["B4"][1]
        p_st = outs["B4_STATIC"][1]
        p_po = outs["B4_PRIOR_ONLY"][1]
        p_us = outs["B4_UNIFORM_START"][1]
        p_hr = outs["B4_HOLD_RATE"][1]
        p_nw = outs["B4_NO_WAIT"][1]

        # 1) B4_PRIOR_ONLY vs B4_STATIC: ONLY the 5 rates switch from 5.0 to personal 6.0; value, cost probs, notices, history stay static!
        for k in ("prior_rate_per_hour", "long_rate_per_hour", "short_rate_per_hour", "near_rate_per_hour", "far_rate_per_hour"):
            self.assertEqual(p_st[k], 5.0)
            self.assertEqual(p_po[k], 6.0)
        self.assertEqual(p_po["est_task_value_fen"], p_st["est_task_value_fen"])
        self.assertEqual(p_po["est_task_value_fen"], 100)
        self.assertEqual(p_po["scenario_probs"], p_st["scenario_probs"])
        self.assertEqual(p_po["notified_tasks_count"], 0)
        self.assertEqual(p_po["realized_total"], 0)

        # 2) B4_UNIFORM_START vs B4: ONLY initial prior_rate changes (6.0 -> 5.0); online updates, value (112), cost probs, notices preserved!
        self.assertEqual(p_b4["prior_rate_per_hour"], 6.0)
        self.assertEqual(p_us["prior_rate_per_hour"], 5.0)
        self.assertGreater(p_us["long_rate_per_hour"], 5.0)  # Online shrinkage DID update upward from 5.0 toward realized 8/h!
        self.assertLess(p_us["long_rate_per_hour"], p_b4["long_rate_per_hour"])
        self.assertEqual(p_us["est_task_value_fen"], p_b4["est_task_value_fen"])
        self.assertEqual(p_us["est_task_value_fen"], 112)
        self.assertEqual(p_us["scenario_probs"], p_b4["scenario_probs"])
        self.assertEqual(p_us["notified_tasks_count"], 3)

        # 3) B4_HOLD_RATE vs B4: ONLY arrival rates frozen at personal prior (6.0); notices (3), realized value (112), cost probs preserved!
        for k in ("prior_rate_per_hour", "long_rate_per_hour", "short_rate_per_hour", "near_rate_per_hour", "far_rate_per_hour"):
            self.assertEqual(p_hr[k], 6.0)
        self.assertGreater(p_b4["long_rate_per_hour"], 6.0)  # Full B4 updated rates online!
        self.assertEqual(p_hr["est_task_value_fen"], p_b4["est_task_value_fen"])
        self.assertEqual(p_hr["scenario_probs"], p_b4["scenario_probs"])
        self.assertEqual(p_hr["notified_tasks_count"], p_b4["notified_tasks_count"])
        self.assertEqual(p_hr["realized_total"], p_b4["realized_total"])

        # 4) B4_NO_WAIT vs B4: ONLY wait deduction w_wait_fen == 0; rates, e_delta_v, risk_penalty, notices identical!
        for k in ("prior_rate_per_hour", "long_rate_per_hour", "short_rate_per_hour", "near_rate_per_hour", "far_rate_per_hour", "est_task_value_fen", "scenario_probs", "notified_tasks_count"):
            self.assertEqual(p_nw[k], p_b4[k])
        saw_positive_wait_in_b4 = False
        for h_k, dh_b4 in p_b4["by_horizon"].items():
            dh_nw = p_nw["by_horizon"][h_k]
            self.assertEqual(dh_nw["e_delta_v_fen"], dh_b4["e_delta_v_fen"])
            self.assertEqual(dh_nw["risk_penalty_fen"], dh_b4["risk_penalty_fen"])
            self.assertEqual(dh_nw["w_wait_fen"], 0.0)
            if dh_b4["w_wait_fen"] > 0.0:
                saw_positive_wait_in_b4 = True
        self.assertTrue(saw_positive_wait_in_b4, "Fixture must exercise positive wait option in B4")

    def test_2_group_d_interventions_invariance_ultrashort_and_delay_enforcement(self) -> None:
        """Verify D1/D2/D3/D4 non-intervened fields, D2 N==D0 N, D3 1.5h no truncation, and D4 3600s delay clock."""
        bp0 = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=5001, market_mode="DYNAMIC")
        params = load_strategy_params("DYNAMIC")

        # D1_WRONG_PRIOR: swaps ONLY wb_02's prior 4.0 <-> 6.0
        bp_d1 = apply_world_intervention(bp0, env_name="D1_WRONG_PRIOR", target_buyer_id="wb_02")
        self.assertEqual(bp_d1.metadata["intervention"]["base_blueprint_digest"], bp0.input_digest)
        self.assertNotEqual(bp_d1.input_digest, bp0.input_digest)
        self.assertEqual(bp_d1.tasks, bp0.tasks)
        a_old = next(a for a in bp0.agents if a.agent_id == "wb_02")
        a_new = next(a for a in bp_d1.agents if a.agent_id == "wb_02")
        self.assertEqual({a_old.prior_rate_per_hour, a_new.prior_rate_per_hour}, {4.0, 6.0})

        # D2_SUPPLY_HALF & D2_DEMAND_HALF: exact 12b vs 6s and 6b vs 12s stratified; N economically identical to D0 N!
        bp_d2s = apply_world_intervention(bp0, env_name="D2_SUPPLY_HALF")
        bp_d2d = apply_world_intervention(bp0, env_name="D2_DEMAND_HALF")
        self.assertEqual(len(bp_d2s.metadata["intervention"]["potential_active_buyers"]), 12)
        self.assertEqual(len(bp_d2s.metadata["intervention"]["potential_active_sellers"]), 6)
        self.assertEqual(len(bp_d2d.metadata["intervention"]["potential_active_buyers"]), 6)
        self.assertEqual(len(bp_d2d.metadata["intervention"]["potential_active_sellers"]), 12)

        strats_n = {a.agent_id: build_strategy("B0" if a.side == "BUYER" else "S0") for a in bp0.agents}
        with tempfile.TemporaryDirectory(prefix="tx_v041_d2_") as td:
            e0 = SimulationEngine(db_path=Path(td) / "d0.db", blueprint=bp0, strategies=strats_n, strategy_params=params, record_snapshots=False)
            e2 = SimulationEngine(db_path=Path(td) / "d2.db", blueprint=bp_d2s, strategies=strats_n, strategy_params=params, record_snapshots=False)
            s0, s2 = e0.run_to_end(), e2.run_to_end()
            e0.close()
            e2.close()
        self.assertEqual(s0["welfare_fen"], s2["welfare_fen"])
        self.assertEqual(s0["market_metrics"]["tasks_completed"], s2["market_metrics"]["tasks_completed"])

        # D3_ULTRASHORT: 3h -> 3600s or 5400s, 5h & 9h unchanged, exact term formatting (5400s -> '1.5h', NEVER '2h')
        self.assertEqual(format_term_label_s(3600), "1h")
        self.assertEqual(format_term_label_s(5400), "1.5h")
        self.assertEqual(format_term_label_s(10800), "3h")
        seen_new_terms: set[int] = set()
        for sd in range(5001, 5010):
            b = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=sd, market_mode="DYNAMIC")
            b3 = apply_world_intervention(b, env_name="D3_ULTRASHORT")
            for oa, na in zip(b.agents, b3.agents):
                for ol, nl in zip(oa.initial_lots, na.initial_lots):
                    ot = int(ol.quota_expires_at_s) - int(ol.available_at_s)
                    nt = int(nl.quota_expires_at_s) - int(nl.available_at_s)
                    if ot == 10800:
                        self.assertIn(nt, (3600, 5400))
                        seen_new_terms.add(nt)
                    else:
                        self.assertEqual(nt, ot)
        self.assertEqual(seen_new_terms, {3600, 5400})

        # D4_DELAY_BASE: zero buyer orders before entry_time_s + 3600s, reports remaining_order_window_s & zero-opportunity count
        bp_d4 = apply_world_intervention(bp0, env_name="D4_DELAY_BASE")
        strats_m = {a.agent_id: build_strategy("B4" if a.side == "BUYER" else "S4") for a in bp_d4.agents}
        with tempfile.TemporaryDirectory(prefix="tx_v041_d4_") as td:
            eng = SimulationEngine(db_path=Path(td) / "d4.db", blueprint=bp_d4, strategies=strats_m, strategy_params=params, record_snapshots=False)
            summ = eng.run_to_end()
            eng.close()
        self.assertTrue(summ["conservation_ok"])
        self.assertEqual(summ["intervention_audit"]["buyer_order_delay_s"], 3600)
        for ag in summ["agents"]:
            if ag["side"] == "BUYER" and ag["first_trade_action_s"] is not None:
                self.assertGreaterEqual(int(ag["first_trade_action_s"]), int(ag["entry_time_s"]) + 3600)


if __name__ == "__main__":
    unittest.main()
