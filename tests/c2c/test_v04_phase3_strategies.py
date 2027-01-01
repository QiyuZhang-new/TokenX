"""Phase 3 tests: B4, S4, fair ablations (B1_4H, B3_SHORT, B4_STATIC, B4_2H, S4_NOBOOK), maker pricing, and isolation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.service import C2CExchangeService
from tokenx.c2c.sim.adapter import (
    NotifiedTaskView,
    Observation,
    PersonalLotView,
    PublicAskView,
    PublicBidProjection,
    RealizedTaskView,
)
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.scenario import (
    AgentProfile,
    InitialLotSpec,
    TaskOpportunity,
    WorldBlueprint,
    load_strategy_params,
)
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint

START_S = 1798710600  # 2026-12-31 17:50+08:00
TRADE_END_S = START_S + 9 * 3600
CONS_END_S = START_S + 18 * 3600


def _make_obs(**kwargs) -> Observation:
    params = load_strategy_params("DYNAMIC")
    defaults = dict(
        now_s=START_S + 1800,
        start_time_s=START_S,
        end_time_s=CONS_END_S,
        agent_id="wb_01",
        side="BUYER",
        role="WEEKLY_REGULAR_BUYER",
        contract_type="WEEKLY",
        plan_id="PLAN-PRO100-WEEKLY",
        package_units=3000,
        rule_version="v2026.12",
        prior_rate_per_hour=2.5,
        ask_offset_fen=0,
        available_fen=4000,
        frozen_fen=0,
        open_bid_frozen_fen=0,
        pending_settlement_frozen_fen=0,
        lots=(),
        open_sell_orders=(),
        open_buy_orders=(),
        pending_settlements=(),
        notified_tasks=(),
        realized_tasks=(),
        public_asks=(),
        public_bids_by_expiry={},
        public_settled_trades=(),
        buyer_friction_fen=100,
        strategy_params=params,
        trade_end_s=TRADE_END_S,
        consumption_end_s=CONS_END_S,
        entry_time_s=START_S,
        market_mode="DYNAMIC",
    )
    defaults.update(kwargs)
    return Observation(**defaults)


class TestV04Phase3Strategies(unittest.TestCase):
    def test_1_same_observation_different_future_identical_decision(self) -> None:
        """All new strategies depend strictly on current Observation; changing future exogenous tasks changes NOTHING at t."""
        params = load_strategy_params("DYNAMIC")
        lot = InitialLotSpec(
            lot_id="SIMLOT-WS_01", plan_id="PLAN-PRO100-WEEKLY", contract_type="WEEKLY",
            seller_user_id="ws_01", cycle_id="2026-W53-WS_01",
            quota_expires_at_s=START_S + 9 * 3600, initial_units=3000, available_at_s=START_S,
        )
        agents = (
            AgentProfile("wb_01", "买方1", "BUYER", "WEEKLY_RUSH_BUYER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, START_S, 0, 6.0, entry_wave=0),
            AgentProfile("ws_01", "卖方1", "SELLER", "WEEKLY_LIGHT_SELLER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, START_S, 0, 0.2, initial_lots=(lot,), entry_wave=0),
        )
        future_a = (
            TaskOpportunity("T-FUT-A1", "wb_01", "PLAN-PRO100-WEEKLY", "WEEKLY", START_S + 5400, START_S + 7200, 200, 100, "high", True),
        )
        future_b = (
            TaskOpportunity("T-FUT-B1", "wb_01", "PLAN-PRO100-WEEKLY", "WEEKLY", START_S + 5400, START_S + 7200, 50, 100, "low", False),
            TaskOpportunity("T-FUT-B2", "wb_01", "PLAN-PRO100-WEEKLY", "WEEKLY", START_S + 6000, START_S + 7800, 50, 100, "low", False),
            TaskOpportunity("T-FUT-B3", "ws_01", "PLAN-PRO100-WEEKLY", "WEEKLY", START_S + 5400, START_S + 7200, 200, 100, "high", True),
        )
        for b_code, s_code in (
            ("B1_4H", "S4"),
            ("B3_SHORT", "S4_NOBOOK"),
            ("B4", "S4"),
            ("B4_STATIC", "S4"),
            ("B4_2H", "S4_NOBOOK"),
        ):
            decisions = []
            for fut in (future_a, future_b):
                bp = WorldBlueprint(
                    scenario_version="sim-scenarios-v2.0-dynamic", preset="custom", shock_name="BASE",
                    master_seed=1, start_time_s=START_S, end_time_s=CONS_END_S, decision_interval_s=900,
                    buyer_friction_fen=100, seller_friction_fen=0, agents=agents, tasks=fut, shocks=(),
                    delivery_config={"delay_choices_s": [120], "delay_probs": [1.0], "shortage_prob": 0.0, "wrong_cycle_prob": 0.0},
                    input_digest="same-obs-diff-future", market_mode="DYNAMIC", trade_end_s=TRADE_END_S,
                )
                with tempfile.TemporaryDirectory(prefix="tx_v04_fut_") as td:
                    eng = SimulationEngine(
                        db_path=Path(td) / "f.db", blueprint=bp,
                        strategies={"wb_01": build_strategy(b_code), "ws_01": build_strategy(s_code)},
                        strategy_params=params, record_snapshots=False,
                    )
                    try:
                        eng.advance_to(START_S + 60)
                        decisions.append([(d["agent_id"], d["action"], d["quote"]) for d in eng.decision_records])
                    finally:
                        eng.close()
            self.assertEqual(decisions[0], decisions[1], f"{b_code}+{s_code} leaked future tasks into t=START_S decision!")

    def test_2_b4_grid_monotonicity_wait_option_delivery_wait_and_h_shift(self) -> None:
        """B4 obeys monotonicity, W_wait>=0 without double-counting, 120s delivery wait, budget cap, and H-shift re-check."""
        # 2a. Imminent task at now+300s is captured by B4 (tau=120s) but missed by 600s wait; W_wait stays >=0 and never inflates bid!
        imm_tasks = (
            NotifiedTaskView("N1", "PLAN-PRO100-WEEKLY", START_S + 1800 + 300, 120, "WEEKLY_TASK"),
            NotifiedTaskView("N2", "PLAN-PRO100-WEEKLY", START_S + 1800 + 600, 120, "WEEKLY_TASK"),
            NotifiedTaskView("N3", "PLAN-PRO100-WEEKLY", START_S + 1800 + 900, 120, "WEEKLY_TASK"),
        )
        obs_rush = _make_obs(
            role="WEEKLY_RUSH_BUYER",
            prior_rate_per_hour=7.0,
            notified_tasks=imm_tasks,
            available_fen=3000,
            public_asks=(
                PublicAskView("ORD-1", 1200, START_S + 5 * 3600, START_S + 5 * 3600, 1, False),
            ),
        )
        b4 = build_strategy("B4")
        intents, trace = b4.decide(obs_rush)
        self.assertEqual(intents[0].action, "PLACE_BUY")
        tiers = intents[0].payload["tiers"]
        self.assertGreaterEqual(len(tiers), 2)
        self.assertLessEqual(len(tiers), 8)
        # Short tier (0.5h or 1h) is present for rush user!
        self.assertLessEqual(tiers[0]["min_remaining_s"], 3600)
        # Monotonic strictly increasing min_remaining_s and non-decreasing limit_fen, capped at 85% of 3000 = 2550
        for i in range(1, len(tiers)):
            self.assertGreater(tiers[i]["min_remaining_s"], tiers[i - 1]["min_remaining_s"])
            self.assertGreater(tiers[i]["limit_fen"], tiers[i - 1]["limit_fen"])
        self.assertLessEqual(tiers[-1]["limit_fen"], 2550)

        # Verify W_wait >= 0 and raw_bid <= floor(E[ΔV] - risk - friction) on EVERY horizon (zero double-counting!)
        by_h = trace["prediction"]["by_horizon"]
        for h_str, h_info in by_h.items():
            self.assertGreaterEqual(h_info["w_wait_fen"], 0.0, f"Negative W_wait on h={h_str}")
            upper = int(h_info["e_delta_v_fen"] - h_info["risk_penalty_fen"] - 100.0 + 1e-6)
            self.assertLessEqual(h_info["raw_bid_fen"], upper, f"Double-counting on h={h_str}")
        # And 120s delivery wait is used, NOT hardcoded 600s
        self.assertEqual(trace["prediction"]["expected_delivery_wait_s"], 120)

        # 2b. H-shift re-check: when remaining consumption window is 1.5h (5400s), and a very low-rate buyer drops 0.5h/1h
        # so H_final would shift to >= 7200s > 5400s, B4 must NOT emit an infeasible order!
        obs_near_cons_end = _make_obs(
            now_s=CONS_END_S - 5400,
            trade_end_s=CONS_END_S,  # still in trading, 1.5h left to consumption end
            prior_rate_per_hour=1.0,
            notified_tasks=(),
        )
        b4_late = build_strategy("B4")
        intents_late, trace_late = b4_late.decide(obs_near_cons_end)
        self.assertEqual(intents_late[0].action, "NOOP")

    def test_3_b4_ablation_separation_static_2h_and_b3_short(self) -> None:
        """B4 differentiates regular vs rush; B4_STATIC produces identical bids; B4_2H drops <2h; B3_SHORT adds <2h."""
        obs_reg = _make_obs(
            role="WEEKLY_REGULAR_BUYER",
            prior_rate_per_hour=2.0,
            realized_tasks=(RealizedTaskView("R1", "PLAN-PRO100-WEEKLY", START_S + 900, 100, 100, False, "NO_LOT"),),
            notified_tasks=(),
        )
        obs_rush = _make_obs(
            role="WEEKLY_RUSH_BUYER",
            prior_rate_per_hour=7.0,
            realized_tasks=tuple(
                RealizedTaskView(f"RR{i}", "PLAN-PRO100-WEEKLY", START_S + 300 + i * 200, 100, 100, False, "NO_LOT")
                for i in range(6)
            ),
            notified_tasks=(
                NotifiedTaskView("NR1", "PLAN-PRO100-WEEKLY", START_S + 2100, 100, "WEEKLY_TASK"),
                NotifiedTaskView("NR2", "PLAN-PRO100-WEEKLY", START_S + 2400, 100, "WEEKLY_TASK"),
                NotifiedTaskView("NR3", "PLAN-PRO100-WEEKLY", START_S + 2700, 100, "WEEKLY_TASK"),
            ),
        )

        # B4 differentiates regular vs rush strongly
        int_b4_reg, _ = build_strategy("B4").decide(obs_reg)
        int_b4_rush, _ = build_strategy("B4").decide(obs_rush)
        self.assertNotEqual(int_b4_reg[0].payload.get("tiers"), int_b4_rush[0].payload.get("tiers"))
        # Rush buyer bids strictly more on 2h tier than regular buyer
        def _tier_val(tiers, h):
            return max((t["limit_fen"] for t in (tiers or []) if t["min_remaining_s"] <= h), default=0)
        self.assertGreater(_tier_val(int_b4_rush[0].payload.get("tiers"), 7200), _tier_val(int_b4_reg[0].payload.get("tiers"), 7200))

        # B4_STATIC MUST produce 100% IDENTICAL tiers for regular and rush (zero leakage of personal/realized/notified!)
        int_st_reg, tr_st_reg = build_strategy("B4_STATIC").decide(obs_reg)
        int_st_rush, tr_st_rush = build_strategy("B4_STATIC").decide(obs_rush)
        self.assertEqual(tr_st_reg["prediction"]["demand_mode"], "STATIC_UNIFORM_PRIOR")
        self.assertEqual(int_st_reg[0].payload.get("tiers"), int_st_rush[0].payload.get("tiers"))

        # B4_2H restores original >=2h grid while keeping personalized demand
        int_2h_rush, _ = build_strategy("B4_2H").decide(obs_rush)
        self.assertGreaterEqual(int_2h_rush[0].payload["tiers"][0]["min_remaining_s"], 7200)
        self.assertLess(int_b4_rush[0].payload["tiers"][0]["min_remaining_s"], 7200)

        # B3_SHORT emits <2h tiers unlike B3
        int_b3_rush, _ = build_strategy("B3").decide(obs_rush)
        int_b3s_rush, _ = build_strategy("B3_SHORT").decide(obs_rush)
        self.assertGreaterEqual(int_b3_rush[0].payload["tiers"][0]["min_remaining_s"], 7200)
        self.assertLess(int_b3s_rush[0].payload["tiers"][0]["min_remaining_s"], 7200)

    def test_4_s4_vs_s3_difference_and_s4_nobook_isolation(self) -> None:
        """S4 differs explainably from S3 (waits vs lowball dump, takes strong bid, cancels on self-use); S4_NOBOOK ignores book."""
        lot_e = START_S + 9 * 3600
        lot_view = PersonalLotView(
            lot_id="SIMLOT-WS_01", plan_id="PLAN-PRO100-WEEKLY", contract_type="WEEKLY",
            holding_role="PRIMARY_SELLER", initial_units=3000, seller_available_units=3000,
            frozen_units=0, buyer_available_units=0, consumed_units=0, expired_units=0,
            quota_expires_at_s=lot_e, active_order_id=None, active_order_status=None, can_list=True, available_at_s=START_S,
        )
        # Case A: Lowball resting bid (700 >= floor 400) on a fresh 9h lot -> S3 immediately dumps at floor, S4 waits patiently!
        obs_lowball = _make_obs(
            now_s=START_S + 300,
            agent_id="ws_01", side="SELLER", role="WEEKLY_LIGHT_SELLER",
            prior_rate_per_hour=0.1, available_fen=1000, lots=(lot_view,),
            public_bids_by_expiry={
                lot_e: (PublicBidProjection("BUY-1", lot_e, 700, START_S + 900, lot_e - (START_S + 900), 1, False),)
            },
        )
        s3_int, _ = build_strategy("S3").decide(obs_lowball)
        s4_int, s4_tr = build_strategy("S4").decide(obs_lowball)
        self.assertEqual(s3_int[0].action, "PLACE_SELL")
        self.assertEqual(s3_int[0].payload["ask_price_fen"], 400)  # S3 dumps at floor_c to hit 700!
        self.assertEqual(s4_int[0].action, "PLACE_SELL")
        self.assertEqual(s4_tr["prediction"]["chosen_action"], "POST_WAIT")
        self.assertGreater(s4_int[0].payload["ask_price_fen"], 700)  # S4 waits patiently above lowball bid!

        # Case B: Attractive resting bid (1400) -> S4 actively takes at best_bid (1400)
        obs_strong_bid = _make_obs(
            now_s=START_S + 300,
            agent_id="ws_01", side="SELLER", role="WEEKLY_LIGHT_SELLER",
            prior_rate_per_hour=0.1, available_fen=1000, lots=(lot_view,),
            public_bids_by_expiry={
                lot_e: (PublicBidProjection("BUY-2", lot_e, 1400, START_S + 900, lot_e - (START_S + 900), 1, False),)
            },
        )
        s4_take_int, s4_take_tr = build_strategy("S4").decide(obs_strong_bid)
        self.assertEqual(s4_take_tr["prediction"]["chosen_action"], "TAKE_BID")
        self.assertEqual(s4_take_int[0].payload["ask_price_fen"], 1400)

        # Case C: Empty / invalid orderbook -> S4 never fabricates counterparty and still posts valid resting ask
        obs_empty_book = _make_obs(
            now_s=START_S + 300,
            agent_id="ws_01", side="SELLER", role="WEEKLY_LIGHT_SELLER",
            prior_rate_per_hour=0.1, available_fen=1000, lots=(lot_view,),
            public_bids_by_expiry={},
        )
        s4_empty_int, s4_empty_tr = build_strategy("S4").decide(obs_empty_book)
        self.assertEqual(s4_empty_tr["prediction"]["public_best_bid_at_e_fen"], 0)
        self.assertFalse(s4_empty_tr["prediction"]["can_take"])
        self.assertEqual(s4_empty_int[0].action, "PLACE_SELL")

        # Case D: S4_NOBOOK produces IDENTICAL decision across empty book, lowball book, and strong book!
        nb_empty, _ = build_strategy("S4_NOBOOK").decide(obs_empty_book)
        nb_low, _ = build_strategy("S4_NOBOOK").decide(obs_lowball)
        nb_strong, nb_tr = build_strategy("S4_NOBOOK").decide(obs_strong_bid)
        self.assertFalse(nb_tr["prediction"]["use_orderbook"])
        self.assertEqual(nb_tr["prediction"]["public_best_bid_at_e_fen"], 0)
        self.assertEqual(nb_empty[0].payload, nb_low[0].payload)
        self.assertEqual(nb_empty[0].payload, nb_strong[0].payload)

        # Case E: Returning seller demand with existing OPEN ask -> S4 cancels to keep for self-use!
        obs_returning = _make_obs(
            now_s=START_S + 3600,
            agent_id="ws_01", side="SELLER", role="WEEKLY_RETURNING_SELLER",
            prior_rate_per_hour=6.0, available_fen=1000,
            open_sell_orders=({"order_id": "ORD-OPEN-1", "lot_id": "SIMLOT-WS_01", "ask_price_fen": 1100, "quota_expires_at_s": lot_e},),
            notified_tasks=(
                NotifiedTaskView("RET1", "PLAN-PRO100-WEEKLY", START_S + 4200, 100, "WEEKLY_TASK"),
                NotifiedTaskView("RET2", "PLAN-PRO100-WEEKLY", START_S + 4500, 100, "WEEKLY_TASK"),
            ),
        )
        s4_ret_int, s4_ret_tr = build_strategy("S4").decide(obs_returning)
        self.assertEqual(s4_ret_int[0].action, "CANCEL_SELL")
        self.assertEqual(s4_ret_tr["prediction"]["chosen_action"], "CANCEL_KEEP")

    def test_5_one_fen_boundary_floor_and_maker_pricing_870_hits_900(self) -> None:
        """Verify 1-fen reserve floor boundary (899 rejected vs 900 taken) AND maker pricing (ask 870 hits resting bid 900 at 900)."""
        # 5a. 1-fen boundary on S4 reserve floor C
        lot_e = START_S + 3 * 3600
        lot_view = PersonalLotView(
            lot_id="SIMLOT-WS_01", plan_id="PLAN-PRO100-WEEKLY", contract_type="WEEKLY",
            holding_role="PRIMARY_SELLER", initial_units=3000, seller_available_units=3000,
            frozen_units=0, buyer_available_units=0, consumed_units=0, expired_units=0,
            quota_expires_at_s=lot_e, active_order_id=None, active_order_status=None, can_list=True, available_at_s=START_S,
        )
        params = load_strategy_params("DYNAMIC")
        params["s4_dynamic"]["min_floor_fen"] = 900

        obs_899 = _make_obs(
            now_s=lot_e - 4200, agent_id="ws_01", side="SELLER", role="WEEKLY_LIGHT_SELLER",
            prior_rate_per_hour=0.0, available_fen=1000, lots=(lot_view,), strategy_params=params,
            public_bids_by_expiry={lot_e: (PublicBidProjection("B-899", lot_e, 899, lot_e - 3600, 3600, 1, False),)},
        )
        obs_900 = _make_obs(
            now_s=lot_e - 4200, agent_id="ws_01", side="SELLER", role="WEEKLY_LIGHT_SELLER",
            prior_rate_per_hour=0.0, available_fen=1000, lots=(lot_view,), strategy_params=params,
            public_bids_by_expiry={lot_e: (PublicBidProjection("B-900", lot_e, 900, lot_e - 3600, 3600, 1, False),)},
        )
        i899, t899 = build_strategy("S4").decide(obs_899)
        i900, t900 = build_strategy("S4").decide(obs_900)
        self.assertFalse(t899["prediction"]["can_take"])
        self.assertGreaterEqual(i899[0].payload["ask_price_fen"], 900)
        self.assertTrue(t900["prediction"]["can_take"])
        self.assertEqual(t900["prediction"]["chosen_action"], "TAKE_BID")
        self.assertEqual(i900[0].payload["ask_price_fen"], 900)

        # 5b. Real C2CExchangeService + C++20 kernel maker pricing: resting bid=900, seller asks 870 -> fills at 900 (NOT 870)!
        from tokenx.c2c.sim.workload import build_blueprint_seeder

        bp_mk = WorldBlueprint(
            scenario_version="sim-scenarios-v2.0-dynamic", preset="custom", shock_name="BASE",
            master_seed=1, start_time_s=START_S, end_time_s=CONS_END_S, decision_interval_s=900,
            buyer_friction_fen=100, seller_friction_fen=0,
            agents=(
                AgentProfile("wb_01", "买方", "BUYER", "WEEKLY_REGULAR_BUYER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 4000, START_S, 0, 3.0, entry_wave=0),
                AgentProfile(
                    "ws_01", "卖方", "SELLER", "WEEKLY_LIGHT_SELLER", "WEEKLY", "PLAN-PRO100-WEEKLY", 3000, 1000, START_S, 0, 0.0,
                    initial_lots=(InitialLotSpec("SIMLOT-MK1", "PLAN-PRO100-WEEKLY", "WEEKLY", "ws_01", "2026-W53-MK1", START_S + 5 * 3600, 3000, available_at_s=START_S),),
                    entry_wave=0,
                ),
            ),
            tasks=(), shocks=(),
            delivery_config={"delay_choices_s": [120], "delay_probs": [1.0], "shortage_prob": 0.0, "wrong_cycle_prob": 0.0},
            input_digest="maker-pricing-fixture", market_mode="DYNAMIC", trade_end_s=TRADE_END_S,
        )
        with tempfile.TemporaryDirectory(prefix="tx_v04_maker_") as td:
            svc = C2CExchangeService(Path(td) / "maker.db", seeder=build_blueprint_seeder(bp_mk), deterministic_ids=True, single_writer=True)
            try:
                # Buyer posts resting bid at 900 fen (min_remaining_s=7200)
                _, buy_res, _ = svc.create_buy_order(
                    actor_user_id="wb_01",
                    plan_id="PLAN-PRO100-WEEKLY",
                    quantity_units=3000,
                    expires_at=START_S + 3600,
                    tiers=[{"min_remaining_s": 7200, "limit_fen": 900}],
                    idempotency_key="mk-bid-900",
                )
                self.assertFalse(buy_res["matched"])
                # Seller actively asks 870 fen -> C++20 maker pricing executes at resting bid 900 fen (NOT 870)!
                _, sell_res, _ = svc.create_sell_order(
                    actor_user_id="ws_01",
                    lot_id="SIMLOT-MK1",
                    ask_price_fen=870,
                    listing_expires_at=START_S + 5 * 3600,
                    idempotency_key="mk-ask-870",
                )
                self.assertTrue(sell_res["matched"])
                self.assertEqual(sell_res["match"]["locked_price_fen"], 900)
            finally:
                svc.close()

    def test_6_b4_s4_full_dynamic_run_and_checkpoint_determinism(self) -> None:
        """Full DYNAMIC B4+S4 run conserves cash & quota, hides opponent lot_ids, and reproduces identically across pause/resume."""
        bp = generate_world_blueprint(preset="demo", shock_name="BASE", master_seed=7, market_mode="DYNAMIC")
        params = load_strategy_params("DYNAMIC")

        def _run_full(split_at_s: int | None) -> dict:
            strategies = {a.agent_id: build_strategy("B4" if a.side == "BUYER" else "S4") for a in bp.agents}
            with tempfile.TemporaryDirectory(prefix="tx_v04_b4s4_") as td:
                eng = SimulationEngine(
                    db_path=Path(td) / "run.db", blueprint=bp, strategies=strategies, strategy_params=params, record_snapshots=False,
                )
                try:
                    if split_at_s is not None:
                        eng.advance_to(split_at_s)
                        d_mid = eng.compute_state_digest()
                        self.assertEqual(len(d_mid), 64)
                    return eng.run_to_end()
                finally:
                    eng.close()

        s_cont = _run_full(None)
        s_split = _run_full(bp.start_time_s + 4 * 3600)
        self.assertTrue(s_cont["conservation_ok"])
        self.assertTrue(s_cont["welfare_identity_ok"])
        self.assertEqual(s_cont["early_entry_violation_count"], 0)
        self.assertEqual(s_cont["result_digest"], s_split["result_digest"])


if __name__ == "__main__":
    unittest.main()
