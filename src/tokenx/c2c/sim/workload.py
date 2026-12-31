"""Exogenous world blueprint, task opportunity generator, and delivery quality streams."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from typing import Any

from tokenx.c2c.clock import parse_beijing_time
from tokenx.c2c.sim.rng import canonical_sha256, substream
from tokenx.c2c.sim.scenario import (
    DEFAULT_PLANS_META,
    AgentProfile,
    DeliveryQuality,
    InitialLotSpec,
    ShockEventSpec,
    TaskOpportunity,
    WorldBlueprint,
    load_scenarios_config,
)


def _pick_weighted(u: float, outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    cum = 0.0
    for item in outcomes:
        cum += float(item["prob"])
        if u < cum:
            return item
    return outcomes[-1]


def generate_world_blueprint(
    *,
    preset: str = "standard",
    shock_name: str = "BASE",
    master_seed: int = 1001,
    config: dict[str, Any] | None = None,
) -> WorldBlueprint:
    """Generate a fully strategy-independent exogenous market world with CRN across shocks."""
    cfg = config or load_scenarios_config()
    if preset not in cfg["presets"]:
        raise ValueError(f"Unknown preset: {preset}")
    if shock_name not in cfg["shocks"]:
        raise ValueError(f"Unknown shock: {shock_name}")

    version = str(cfg["config_version"])
    start_s = parse_beijing_time(cfg["start_time_iso"])
    window_s = int(cfg["window_hours"]) * 3600
    end_s = start_s + window_s
    slot_s = int(cfg["slot_seconds"])
    num_slots = window_s // slot_s
    decision_interval_s = int(cfg["decision_interval_seconds"])
    buyer_friction_fen = int(cfg["buyer_friction_fen"])
    seller_friction_fen = int(cfg["seller_friction_fen"])

    p_cfg = cfg["presets"][preset]
    shock_cfg = cfg["shocks"][shock_name]

    # Build deterministic agent roster (shared across all shocks for same master_seed & preset)
    roster_specs: list[tuple[str, str, str]] = []
    wb = int(p_cfg["weekly_buyers"])
    ws = int(p_cfg["weekly_sellers"])
    fb = int(p_cfg["fixed_buyers"])
    fs = int(p_cfg["fixed_sellers"])

    for i in range(wb):
        role = "WEEKLY_REGULAR_BUYER" if i < (wb // 2) else "WEEKLY_RUSH_BUYER"
        roster_specs.append((f"wb_{i + 1:02d}", f"周额度买方{i + 1:02d}", role))
    for i in range(ws):
        role = "WEEKLY_LIGHT_SELLER" if i < (ws // 2) else "WEEKLY_RETURNING_SELLER"
        roster_specs.append((f"ws_{i + 1:02d}", f"周额度卖方{i + 1:02d}", role))
    for i in range(fb):
        role = "FIXED_REGULAR_BUYER" if i < max(1, fb // 2) else "FIXED_RUSH_BUYER"
        roster_specs.append((f"fb_{i + 1:02d}", f"点数买方{i + 1:02d}", role))
    for i in range(fs):
        role = "FIXED_LIGHT_SELLER" if i < max(1, fs // 2) else "FIXED_RETURNING_SELLER"
        roster_specs.append((f"fs_{i + 1:02d}", f"点数卖方{i + 1:02d}", role))

    agents: list[AgentProfile] = []
    for idx, (agent_id, display_name, role_name) in enumerate(roster_specs):
        r_cfg = cfg["roles"][role_name]
        ctype = str(r_cfg["contract_type"])
        plan_cfg = cfg["plans"][ctype]
        rng_a = substream(master_seed, version, preset, "agent_init", agent_id)

        lo_cash, hi_cash = int(r_cfg["cash_range_fen"][0]), int(r_cfg["cash_range_fen"][1])
        # Quantize initial cash cleanly to 100 fen increments
        cash_steps = max(1, (hi_cash - lo_cash) // 100)
        init_cash = lo_cash + rng_a.randint(0, cash_steps) * 100

        # Stagger initial entry within first 20 minutes and phase within 15-min interval
        entry_offset = rng_a.randint(0, 18) * 60 + rng_a.randint(0, 59)
        decision_phase = rng_a.randint(0, decision_interval_s - 1)
        ask_offset = 0
        lots: list[InitialLotSpec] = []

        if r_cfg["side"] == "SELLER":
            exp_choices = [int(h) for h in r_cfg["expiry_hours_choices"]]
            # Guarantee balanced mix of short/mid/long expiries across sellers using index + deterministic jitter
            exp_hours = exp_choices[(idx + rng_a.randint(0, len(exp_choices) - 1)) % len(exp_choices)]
            ask_choices = [int(x) for x in r_cfg["ask_offset_choices_fen"]]
            ask_offset = ask_choices[rng_a.randint(0, len(ask_choices) - 1)]
            lots.append(
                InitialLotSpec(
                    lot_id=f"SIMLOT-{agent_id.upper()}",
                    plan_id=str(plan_cfg["plan_id"]),
                    contract_type=ctype,
                    seller_user_id=agent_id,
                    cycle_id=f"2026-W53-{agent_id.upper()}" if ctype == "WEEKLY" else f"API-202612-{agent_id.upper()}",
                    quota_expires_at_s=start_s + exp_hours * 3600,
                    initial_units=int(plan_cfg["package_units"]),
                    rule_version=str(plan_cfg["rule_version"]),
                )
            )

        agents.append(
            AgentProfile(
                agent_id=agent_id,
                display_name=display_name,
                side=str(r_cfg["side"]),
                role=role_name,
                contract_type=ctype,
                plan_id=str(plan_cfg["plan_id"]),
                package_units=int(plan_cfg["package_units"]),
                initial_cash_fen=init_cash,
                entry_time_s=start_s + entry_offset,
                decision_phase_s=decision_phase,
                prior_rate_per_hour=float(r_cfg["prior_rate_per_hour"]),
                ask_offset_fen=ask_offset,
                initial_lots=tuple(lots),
            )
        )

    # Determine exogenous shock targets & windows (independent of strategy!)
    shocks: list[ShockEventSpec] = []
    rush_affected: set[str] = set()
    rush_start_s = end_s
    seller_return_windows: dict[str, tuple[int, int]] = {}

    if shock_name == "DEADLINE_RUSH":
        buyers = [a.agent_id for a in agents if a.side == "BUYER"]
        rng_sh = substream(master_seed, version, preset, "shock_targets", "DEADLINE_RUSH")
        k = max(1, int(round(len(buyers) * float(shock_cfg["affected_buyer_fraction"]))))
        chosen = sorted(rng_sh.sample(buyers, k))
        rush_affected = set(chosen)
        rush_start_s = end_s - int(shock_cfg["window_last_seconds"])
        shocks.append(
            ShockEventSpec(
                shock_id="SHK-DEADLINE-RUSH",
                shock_name="DEADLINE_RUSH",
                trigger_at_s=rush_start_s,
                end_at_s=end_s,
                affected_agents=tuple(chosen),
                summary=f"尾盘赶工冲击：{len(chosen)} 名买家最后 2 小时任务到达率骤升",
            )
        )
    elif shock_name == "SELLER_RETURN":
        sellers = [a.agent_id for a in agents if a.side == "SELLER"]
        rng_sh = substream(master_seed, version, preset, "shock_targets", "SELLER_RETURN")
        k = max(1, int(round(len(sellers) * float(shock_cfg["affected_seller_fraction"]))))
        chosen = sorted(rng_sh.sample(sellers, k))
        dur_s = int(shock_cfg["duration_seconds"])
        for sid in chosen:
            rng_w = substream(master_seed, version, preset, "seller_return_win", sid)
            # Trigger randomly between +1h and +5h from market start
            w_start = start_s + rng_w.randint(3600, 5 * 3600)
            w_end = min(end_s, w_start + dur_s)
            seller_return_windows[sid] = (w_start, w_end)
            shocks.append(
                ShockEventSpec(
                    shock_id=f"SHK-RET-{sid.upper()}",
                    shock_name="SELLER_RETURN",
                    trigger_at_s=w_start,
                    end_at_s=w_end,
                    affected_agents=(sid,),
                    summary=f"卖家返工冲击：{sid} 在窗口内突发高强度自用需求",
                )
            )
    elif shock_name == "HEAVY_USE":
        shocks.append(
            ShockEventSpec(
                shock_id="SHK-HEAVY-USE",
                shock_name="HEAVY_USE",
                trigger_at_s=start_s,
                end_at_s=end_s,
                affected_agents=tuple(a.agent_id for a in agents if a.contract_type == "WEEKLY"),
                summary="高耗量冲击：WEEKLY 实际 200 bp 高消耗情景概率升至 50%",
            )
        )
    elif shock_name == "SLOW_DELIVERY":
        shocks.append(
            ShockEventSpec(
                shock_id="SHK-SLOW-DELIVERY",
                shock_name="SLOW_DELIVERY",
                trigger_at_s=start_s,
                end_at_s=end_s,
                affected_agents=tuple(a.agent_id for a in agents if a.side == "SELLER"),
                summary="慢交割与故障冲击：交割延迟含 720s 超时且短缺/错期概率升高",
            )
        )

    # Pre-generate complete exogenous task table using slot-level common random numbers
    tasks: list[TaskOpportunity] = []
    weekly_outcomes = (
        shock_cfg["weekly_consumption_outcomes"]
        if shock_name == "HEAVY_USE"
        else cfg["plans"]["WEEKLY"]["consumption_outcomes"]
    )

    for agent in agents:
        r_cfg = cfg["roles"][agent.role]
        plan_cfg = cfg["plans"][agent.contract_type]
        base_rate = float(r_cfg["base_rate_per_hour"])
        # Bounded personal base-rate & value perturbation (fixed across shocks!)
        rng_p = substream(master_seed, version, preset, "agent_demand_perturb", agent.agent_id)
        rate_mult = rng_p.uniform(0.90, 1.12)
        val_jit = r_cfg.get("value_jitter_fen", [0, 0])
        personal_val = int(plan_cfg["task_value_fen"]) + rng_p.randint(int(val_jit[0]), int(val_jit[1]))
        personal_val = max(50, personal_val)

        notice_lead = int(plan_cfg["notice_lead_seconds"])
        notice_prob = float(plan_cfg["notice_probability"])
        outcomes = weekly_outcomes if agent.contract_type == "WEEKLY" else plan_cfg["consumption_outcomes"]

        for slot_idx in range(num_slots):
            slot_start = start_s + slot_idx * slot_s
            rng_slot = substream(master_seed, version, preset, "task_slot", agent.agent_id, slot_idx)
            u_arrive = rng_slot.random()
            sec_in_slot = rng_slot.randint(15, slot_s - 1)
            u_consume = rng_slot.random()
            u_notice = rng_slot.random()
            use_at = slot_start + sec_in_slot

            eff_rate = base_rate * rate_mult
            from_shock = False
            if shock_name == "DEADLINE_RUSH" and agent.agent_id in rush_affected and use_at >= rush_start_s:
                eff_rate = float(
                    shock_cfg["weekly_rush_rate"] if agent.contract_type == "WEEKLY" else shock_cfg["fixed_rush_rate"]
                )
                from_shock = True
            elif shock_name == "SELLER_RETURN" and agent.agent_id in seller_return_windows:
                w_start, w_end = seller_return_windows[agent.agent_id]
                if w_start <= use_at < w_end:
                    eff_rate = float(
                        shock_cfg["weekly_return_rate"]
                        if agent.contract_type == "WEEKLY"
                        else shock_cfg["fixed_return_rate"]
                    )
                    from_shock = True

            prob_slot = min(1.0, eff_rate / (3600.0 / slot_s))
            if u_arrive >= prob_slot:
                continue

            # For buyers, skip tasks before their earliest possible entry + 15m so initial tasks remain realistic
            if agent.side == "BUYER" and use_at < agent.entry_time_s + 600:
                continue

            outcome = _pick_weighted(u_consume, outcomes)
            has_advance_notice = u_notice < notice_prob
            notice_at = max(start_s, use_at - notice_lead) if has_advance_notice else use_at
            tasks.append(
                TaskOpportunity(
                    task_id=f"TSK-{agent.agent_id.upper()}-{slot_idx:03d}",
                    agent_id=agent.agent_id,
                    plan_id=agent.plan_id,
                    contract_type=agent.contract_type,
                    notice_at=notice_at,
                    use_at=use_at,
                    required_units=int(outcome["units"]),
                    value_fen=personal_val,
                    category=str(outcome["name"]),
                    from_shock=from_shock,
                )
            )

    tasks.sort(key=lambda t: (t.use_at, t.notice_at, t.task_id))

    delivery_cfg = dict(cfg["delivery_base"])
    if shock_name == "SLOW_DELIVERY":
        delivery_cfg["delay_choices_s"] = list(shock_cfg["delay_choices_s"])
        delivery_cfg["delay_probs"] = list(shock_cfg["delay_probs"])
        delivery_cfg["shortage_prob"] = float(shock_cfg["shortage_prob"])
        delivery_cfg["wrong_cycle_prob"] = float(shock_cfg["wrong_cycle_prob"])

    digest_payload = {
        "scenario_version": version,
        "preset": preset,
        "shock_name": shock_name,
        "master_seed": master_seed,
        "start_time_s": start_s,
        "end_time_s": end_s,
        "buyer_friction_fen": buyer_friction_fen,
        "seller_friction_fen": seller_friction_fen,
        "agents": [asdict(a) for a in agents],
        "tasks": [asdict(t) for t in tasks],
        "shocks": [asdict(s) for s in shocks],
        "delivery_config": delivery_cfg,
    }
    input_digest = canonical_sha256(digest_payload)

    return WorldBlueprint(
        scenario_version=version,
        preset=preset,
        shock_name=shock_name,
        master_seed=master_seed,
        start_time_s=start_s,
        end_time_s=end_s,
        decision_interval_s=decision_interval_s,
        buyer_friction_fen=buyer_friction_fen,
        seller_friction_fen=seller_friction_fen,
        agents=tuple(agents),
        tasks=tuple(tasks),
        shocks=tuple(shocks),
        delivery_config=delivery_cfg,
        input_digest=input_digest,
        metadata={
            "synthetic_disclaimer": cfg["synthetic_disclaimer"],
            "shock_label": shock_cfg["label"],
            "shock_description": shock_cfg["description"],
        },
    )


def sample_delivery_quality(
    blueprint: WorldBlueprint,
    *,
    seller_user_id: str,
    lot_id: str,
    attempt_index: int,
    expected_units: int,
    contract_type: str,
) -> DeliveryQuality:
    """Exogenous delivery latency & fault stream keyed strictly by (seed, seller, lot, attempt)."""
    override = blueprint.metadata.get("delivery_override")
    if isinstance(override, dict):
        return DeliveryQuality(
            delay_s=int(override.get("delay_s", 120)),
            fault_mode=str(override.get("fault_mode", "NONE")),
            actual_deliverable_units=override.get("actual_deliverable_units"),
            simulated_cycle_id=override.get("simulated_cycle_id"),
        )

    rng_d = substream(
        blueprint.master_seed,
        blueprint.scenario_version,
        blueprint.preset,
        "delivery_quality",
        seller_user_id,
        lot_id,
        int(attempt_index),
    )
    u_delay = rng_d.random()
    u_fault = rng_d.random()

    d_cfg = blueprint.delivery_config
    delay_choices = [int(x) for x in d_cfg["delay_choices_s"]]
    delay_probs = [float(x) for x in d_cfg["delay_probs"]]
    delay_s = delay_choices[-1]
    cum = 0.0
    for d_val, p_val in zip(delay_choices, delay_probs):
        cum += p_val
        if u_delay < cum:
            delay_s = d_val
            break

    short_p = float(d_cfg.get("shortage_prob", 0.0))
    wrong_p = float(d_cfg.get("wrong_cycle_prob", 0.0))
    if u_fault < short_p:
        short_delta = 200 if contract_type == "WEEKLY" else 500
        actual = max(0, expected_units - short_delta)
        return DeliveryQuality(delay_s=delay_s, fault_mode="SHORTAGE", actual_deliverable_units=actual)
    if u_fault < short_p + wrong_p:
        return DeliveryQuality(delay_s=delay_s, fault_mode="WRONG_CYCLE", simulated_cycle_id="2027-W01-MISMATCH")
    return DeliveryQuality(delay_s=delay_s, fault_mode="NONE")


def build_blueprint_seeder(blueprint: WorldBlueprint):
    """Create an atomic SQLite seeder callable for C2CExchangeService using blueprint's initial state."""

    def seeder(conn: sqlite3.Connection) -> None:
        now_s = blueprint.start_time_s
        initial_total_cash_fen = sum(a.initial_cash_fen for a in blueprint.agents)
        conn.execute(
            """
            INSERT INTO market_state (
                id, current_time_epoch_s, initial_total_cash_fen, timezone, env_label,
                reset_count, seq_counter, updated_at_epoch_s
            ) VALUES (1, ?, ?, 'Asia/Shanghai', 'SIMULATED_BACKTEST', 0, 0, ?)
            """,
            (now_s, initial_total_cash_fen, now_s),
        )

        plan_map = {p["plan_id"]: p for p in DEFAULT_PLANS_META}
        for p in DEFAULT_PLANS_META:
            conn.execute(
                """
                INSERT INTO token_plans (
                    plan_id, name, vendor_label, contract_type, plan_tier, shared_pool_key,
                    model_scope, cycle_total_units, unit_label, token_equiv_per_unit, rule_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["plan_id"],
                    p["name"],
                    p["vendor_label"],
                    p["contract_type"],
                    p["plan_tier"],
                    p["shared_pool_key"],
                    p["model_scope"],
                    p["cycle_total_units"],
                    p["unit_label"],
                    p["token_equiv_per_unit"],
                    p["rule_version"],
                ),
            )

        seq = 0
        for agent in blueprint.agents:
            conn.execute(
                "INSERT INTO users (user_id, display_name, role, bio, created_at_epoch_s) VALUES (?, ?, ?, ?, ?)",
                (agent.agent_id, agent.display_name, agent.side, agent.role, now_s),
            )
            conn.execute(
                "INSERT INTO wallets (user_id, initial_fen, available_fen, frozen_fen, updated_at_epoch_s) VALUES (?, ?, ?, 0, ?)",
                (agent.agent_id, agent.initial_cash_fen, agent.initial_cash_fen, now_s),
            )
            seq += 1
            conn.execute(
                """
                INSERT INTO ledger_entries (
                    entry_type, action, user_id, delta_available, delta_frozen,
                    balance_available_after, balance_frozen_after, unit_label, note, sim_time_epoch_s, created_seq
                ) VALUES ('CASH', 'INIT_BALANCE', ?, ?, 0, ?, 0, '分', ?, ?, ?)
                """,
                (
                    agent.agent_id,
                    agent.initial_cash_fen,
                    agent.initial_cash_fen,
                    f"仿真初始资金 {agent.initial_cash_fen / 100:.2f} 元",
                    now_s,
                    seq,
                ),
            )
            for lot in agent.initial_lots:
                pm = plan_map[lot.plan_id]
                conn.execute(
                    """
                    INSERT INTO quota_lots (
                        lot_id, plan_id, contract_type, seller_user_id, buyer_user_id,
                        plan_tier, shared_pool_key, model_scope, cycle_id, rule_version,
                        quota_expires_at_s, initial_units, seller_available_units, frozen_units,
                        buyer_available_units, consumed_units, seller_consumed_units, buyer_consumed_units,
                        expired_units, source_type, created_at_epoch_s, updated_at_epoch_s
                    ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, 'PRIMARY_GRANT', ?, ?)
                    """,
                    (
                        lot.lot_id,
                        lot.plan_id,
                        lot.contract_type,
                        lot.seller_user_id,
                        pm["plan_tier"],
                        pm["shared_pool_key"],
                        pm["model_scope"],
                        lot.cycle_id,
                        lot.rule_version,
                        lot.quota_expires_at_s,
                        lot.initial_units,
                        lot.initial_units,
                        now_s,
                        now_s,
                    ),
                )
                seq += 1
                conn.execute(
                    """
                    INSERT INTO ledger_entries (
                        entry_type, action, user_id, lot_id, delta_available, delta_frozen,
                        balance_available_after, balance_frozen_after, unit_label, note, sim_time_epoch_s, created_seq
                    ) VALUES ('QUOTA', 'REGISTER_LOT', ?, ?, ?, 0, ?, 0, ?, ?, ?, ?)
                    """,
                    (
                        lot.seller_user_id,
                        lot.lot_id,
                        lot.initial_units,
                        lot.initial_units,
                        pm["unit_label"],
                        f"仿真初始批次 {pm['name']}（周期 {lot.cycle_id}）",
                        now_s,
                        seq,
                    ),
                )

        conn.execute("UPDATE market_state SET seq_counter = ? WHERE id = 1", (seq,))
        conn.execute(
            """
            INSERT INTO market_events (event_type, summary, payload_json, sim_time_epoch_s)
            VALUES ('SIM_WORLD_INITIALIZED', ?, ?, ?)
            """,
            (
                f"多主体仿真世界初始化完成（preset={blueprint.preset}, shock={blueprint.shock_name}, seed={blueprint.master_seed}）",
                json.dumps(blueprint.to_manifest_summary(), ensure_ascii=False),
                now_s,
            ),
        )

    return seeder
