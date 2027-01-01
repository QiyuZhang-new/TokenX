"""Exogenous world blueprint, task opportunity generator, and delivery quality streams (LEGACY & DYNAMIC)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, replace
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


def _legacy_agent_digest_dict(a: AgentProfile) -> dict[str, Any]:
    """Preserve exact v0.3.2 LEGACY input_digest schema (excludes v0.4 optional fields when None)."""
    d = asdict(a)
    d.pop("entry_wave", None)
    for l in d["initial_lots"]:
        l.pop("available_at_s", None)
    return d


def _assign_dynamic_entry_waves(
    roster_specs: list[tuple[str, str, str]],
    *,
    num_waves: int,
    master_seed: int,
    version: str,
    preset: str,
    roles_cfg: dict[str, Any],
) -> dict[str, int]:
    """Stratified balanced random wave assignment by (contract_type, side) balancing roles without pinning IDs."""
    by_stratum_role: dict[tuple[str, str, str], list[str]] = {}
    for aid, _, role_name in roster_specs:
        rc = roles_cfg[role_name]
        key = (str(rc["contract_type"]), str(rc["side"]), role_name)
        by_stratum_role.setdefault(key, []).append(aid)

    wave_by_agent: dict[str, int] = {}
    # Assign balanced wave counts per (contract_type, side), balancing roles across waves and rotating remainders cleanly
    strata = sorted({(k[0], k[1]) for k in by_stratum_role})
    for ctype, side in strata:
        role_names = sorted(k[2] for k in by_stratum_role if k[0] == ctype and k[1] == side)
        rng_stratum = substream(master_seed, version, preset, "dynamic_entry_waves", ctype, side)
        wave_order = list(range(num_waves))
        rng_stratum.shuffle(wave_order)
        cursor = 0
        for rname in role_names:
            aids = list(by_stratum_role[(ctype, side, rname)])
            rng_r = substream(master_seed, version, preset, "dynamic_entry_waves_role", ctype, side, rname)
            rng_r.shuffle(aids)
            for aid in aids:
                wave_by_agent[aid] = wave_order[cursor % num_waves]
                cursor += 1
    return wave_by_agent


def generate_world_blueprint(
    *,
    preset: str = "standard",
    shock_name: str = "BASE",
    master_seed: int = 1001,
    config: dict[str, Any] | None = None,
    market_mode: str | None = None,
) -> WorldBlueprint:
    """Generate a fully strategy-independent exogenous market world with CRN across shocks.

    Supports both:
      - LEGACY (sim-scenarios-v1.0): 100% bit-for-bit identical to v0.3.2.
      - DYNAMIC (sim-scenarios-v2.0-dynamic): 4-wave stratified entry over 9h trading window + 18h consumption tail.
    """
    if config is not None:
        cfg = config
        eff_mode = str(market_mode or cfg.get("market_mode") or "LEGACY").strip().upper()
    else:
        eff_mode = str(market_mode or "LEGACY").strip().upper()
        cfg = load_scenarios_config(eff_mode)

    if preset not in cfg["presets"]:
        raise ValueError(f"Unknown preset: {preset}")
    if shock_name not in cfg["shocks"]:
        raise ValueError(f"Unknown shock: {shock_name}")

    is_dynamic = (eff_mode == "DYNAMIC")
    version = str(cfg["config_version"])
    start_s = parse_beijing_time(cfg["start_time_iso"])
    trading_window_s = int(cfg.get("trading_window_hours", cfg["window_hours"])) * 3600
    consumption_window_s = int(cfg.get("consumption_window_hours", cfg["window_hours"])) * 3600
    trade_end_s = start_s + trading_window_s
    end_s = start_s + consumption_window_s
    slot_s = int(cfg["slot_seconds"])
    num_slots = consumption_window_s // slot_s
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

    entry_waves_cfg: list[list[int]] = list(cfg.get("entry_waves_seconds", []))
    wave_by_agent: dict[str, int] = {}
    if is_dynamic:
        if not entry_waves_cfg:
            entry_waves_cfg = [[0, 1200], [7200, 10800], [16200, 19800], [25200, 28800]]
        wave_by_agent = _assign_dynamic_entry_waves(
            roster_specs,
            num_waves=len(entry_waves_cfg),
            master_seed=master_seed,
            version=version,
            preset=preset,
            roles_cfg=cfg["roles"],
        )

    agents: list[AgentProfile] = []
    for idx, (agent_id, display_name, role_name) in enumerate(roster_specs):
        r_cfg = cfg["roles"][role_name]
        ctype = str(r_cfg["contract_type"])
        plan_cfg = cfg["plans"][ctype]
        rng_a = substream(master_seed, version, preset, "agent_init", agent_id)

        lo_cash, hi_cash = int(r_cfg["cash_range_fen"][0]), int(r_cfg["cash_range_fen"][1])
        cash_steps = max(1, (hi_cash - lo_cash) // 100)
        init_cash = lo_cash + rng_a.randint(0, cash_steps) * 100

        if is_dynamic:
            wave_idx = wave_by_agent[agent_id]
            w_lo, w_hi = int(entry_waves_cfg[wave_idx][0]), int(entry_waves_cfg[wave_idx][1])
            entry_offset = rng_a.randint(w_lo, w_hi)
            entry_wave: int | None = wave_idx
        else:
            entry_offset = rng_a.randint(0, 18) * 60 + rng_a.randint(0, 59)
            entry_wave = None

        entry_time_s = start_s + entry_offset
        decision_phase = rng_a.randint(0, decision_interval_s - 1)
        ask_offset = 0
        lots: list[InitialLotSpec] = []

        if r_cfg["side"] == "SELLER":
            exp_choices = [int(h) for h in r_cfg["expiry_hours_choices"]]
            exp_hours = exp_choices[(idx + rng_a.randint(0, len(exp_choices) - 1)) % len(exp_choices)]
            ask_choices = [int(x) for x in r_cfg["ask_offset_choices_fen"]]
            ask_offset = ask_choices[rng_a.randint(0, len(ask_choices) - 1)]
            # In DYNAMIC, lot available_at = entry_time_s and absolute expiry = entry_time_s + sampled term!
            # In LEGACY, available_at = start_s and absolute expiry = start_s + sampled term (unchanged!).
            lot_avail_s = entry_time_s if is_dynamic else None
            lot_exp_s = (entry_time_s if is_dynamic else start_s) + exp_hours * 3600
            lots.append(
                InitialLotSpec(
                    lot_id=f"SIMLOT-{agent_id.upper()}",
                    plan_id=str(plan_cfg["plan_id"]),
                    contract_type=ctype,
                    seller_user_id=agent_id,
                    cycle_id=f"2026-W53-{agent_id.upper()}" if ctype == "WEEKLY" else f"API-202612-{agent_id.upper()}",
                    quota_expires_at_s=lot_exp_s,
                    initial_units=int(plan_cfg["package_units"]),
                    rule_version=str(plan_cfg["rule_version"]),
                    available_at_s=lot_avail_s,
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
                entry_time_s=entry_time_s,
                decision_phase_s=decision_phase,
                prior_rate_per_hour=float(r_cfg["prior_rate_per_hour"]),
                ask_offset_fen=ask_offset,
                initial_lots=tuple(lots),
                entry_wave=entry_wave,
            )
        )

    agents_by_id = {a.agent_id: a for a in agents}

    # Determine exogenous shock targets & windows (independent of strategy!)
    shocks: list[ShockEventSpec] = []
    rush_affected: set[str] = set()
    rush_start_s = trade_end_s
    rush_end_s = trade_end_s
    seller_return_windows: dict[str, tuple[int, int]] = {}

    if shock_name == "DEADLINE_RUSH":
        buyers = [a.agent_id for a in agents if a.side == "BUYER"]
        rng_sh = substream(master_seed, version, preset, "shock_targets", "DEADLINE_RUSH")
        k = max(1, int(round(len(buyers) * float(shock_cfg["affected_buyer_fraction"]))))
        chosen = sorted(rng_sh.sample(buyers, k))
        rush_affected = set(chosen)
        # Last 2 hours of the 9h trading window (both LEGACY and DYNAMIC!)
        rush_start_s = trade_end_s - int(shock_cfg["window_last_seconds"])
        rush_end_s = trade_end_s
        shocks.append(
            ShockEventSpec(
                shock_id="SHK-DEADLINE-RUSH",
                shock_name="DEADLINE_RUSH",
                trigger_at_s=rush_start_s,
                end_at_s=rush_end_s,
                affected_agents=tuple(chosen),
                summary=(
                    f"尾盘赶工冲击：{len(chosen)} 名买家在交易窗口最后 2 小时任务到达率骤升"
                    if is_dynamic
                    else f"尾盘赶工冲击：{len(chosen)} 名买家最后 2 小时任务到达率骤升"
                ),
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
            if is_dynamic:
                # Exogenously generated AFTER each affected seller's entry_time_s (never ex-post selected!)
                d_lo = int(shock_cfg.get("post_entry_min_delay_seconds", 1800))
                d_hi = int(shock_cfg.get("post_entry_max_delay_seconds", 9000))
                w_start = agents_by_id[sid].entry_time_s + rng_w.randint(d_lo, d_hi)
                w_end = min(end_s, w_start + dur_s)
            else:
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
            if (
                shock_name == "DEADLINE_RUSH"
                and agent.agent_id in rush_affected
                and rush_start_s <= use_at < rush_end_s
            ):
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

            # Buyers have tasks only after entry + 10m; in DYNAMIC sellers only have tasks after entry_time_s
            if agent.side == "BUYER" and use_at < agent.entry_time_s + 600:
                continue
            if is_dynamic and agent.side == "SELLER" and use_at < agent.entry_time_s:
                continue

            outcome = _pick_weighted(u_consume, outcomes)
            has_advance_notice = u_notice < notice_prob
            min_notice_s = agent.entry_time_s if is_dynamic else start_s
            notice_at = max(min_notice_s, use_at - notice_lead) if has_advance_notice else use_at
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

    if is_dynamic:
        digest_payload = {
            "market_mode": "DYNAMIC",
            "scenario_version": version,
            "preset": preset,
            "shock_name": shock_name,
            "master_seed": master_seed,
            "start_time_s": start_s,
            "trade_end_s": trade_end_s,
            "end_time_s": end_s,
            "buyer_friction_fen": buyer_friction_fen,
            "seller_friction_fen": seller_friction_fen,
            "agents": [asdict(a) for a in agents],
            "tasks": [asdict(t) for t in tasks],
            "shocks": [asdict(s) for s in shocks],
            "delivery_config": delivery_cfg,
        }
    else:
        # EXACT v0.3.2 LEGACY digest schema -> 100% bit-for-bit identical input_digest!
        digest_payload = {
            "scenario_version": version,
            "preset": preset,
            "shock_name": shock_name,
            "master_seed": master_seed,
            "start_time_s": start_s,
            "end_time_s": end_s,
            "buyer_friction_fen": buyer_friction_fen,
            "seller_friction_fen": seller_friction_fen,
            "agents": [_legacy_agent_digest_dict(a) for a in agents],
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
        market_mode=eff_mode,
        trade_end_s=trade_end_s if is_dynamic else None,
    )


INTERVENTION_SUBSTREAM_VERSION = "v041-intervention-v1"


def apply_world_intervention(
    base_bp: WorldBlueprint,
    *,
    env_name: str,
    target_buyer_id: str | None = None,
) -> WorldBlueprint:
    """Apply a frozen, exogenous Group D intervention on top of a common base WorldBlueprint.

    Guarantees:
      - Uses dedicated named PRNG substreams (INTERVENTION_SUBSTREAM_VERSION); NEVER redraws the base world.
      - Preserves base_blueprint_digest, intervention_snapshot_digest, and effective_input_digest in metadata.
      - Explicitly asserts field-by-field equality for ALL non-intervened fields against base_bp.
      - For non-intervened environments (D0_BASE / D4_SELLER_RETURN / NONE), returns base_bp with untouched input_digest.
    """
    env = str(env_name or "").strip().upper()
    if env in ("", "NONE", "D0_BASE", "D4_SELLER_RETURN"):
        return base_bp

    if base_bp.market_mode != "DYNAMIC":
        raise ValueError(f"Group D intervention {env} requires DYNAMIC market_mode, got {base_bp.market_mode}")

    new_agents: list[AgentProfile] = list(base_bp.agents)
    intervention_snapshot: dict[str, Any] = {
        "intervention_version": INTERVENTION_SUBSTREAM_VERSION,
        "env_name": env,
        "base_blueprint_digest": base_bp.input_digest,
    }
    extra_meta: dict[str, Any] = {}

    if env == "D1_WRONG_PRIOR":
        if not target_buyer_id:
            raise ValueError("D1_WRONG_PRIOR requires explicit target_buyer_id")
        found = False
        updated_agents: list[AgentProfile] = []
        old_prior = None
        new_prior = None
        for a in base_bp.agents:
            if a.agent_id == target_buyer_id:
                if a.side != "BUYER" or a.contract_type != "WEEKLY":
                    raise ValueError(f"D1_WRONG_PRIOR target {target_buyer_id} must be WEEKLY BUYER")
                old_prior = float(a.prior_rate_per_hour)
                if abs(old_prior - 4.0) < 1e-9:
                    new_prior = 6.0
                elif abs(old_prior - 6.0) < 1e-9:
                    new_prior = 4.0
                else:
                    raise ValueError(f"D1_WRONG_PRIOR expects prior 4.0 or 6.0, got {old_prior} for {target_buyer_id}")
                updated_agents.append(replace(a, prior_rate_per_hour=new_prior))
                found = True
            else:
                updated_agents.append(a)
        if not found:
            raise ValueError(f"D1_WRONG_PRIOR target {target_buyer_id} not found in blueprint")
        new_agents = updated_agents
        intervention_snapshot.update(
            {
                "target_buyer_id": target_buyer_id,
                "old_prior_rate_per_hour": old_prior,
                "new_prior_rate_per_hour": new_prior,
            }
        )
        extra_meta = {
            "target_buyer_id": target_buyer_id,
            "old_prior_rate_per_hour": old_prior,
            "new_prior_rate_per_hour": new_prior,
            "forced_strategy_overrides": {},
            "buyer_order_delay_s": 0,
        }

    elif env in ("D2_SUPPLY_HALF", "D2_DEMAND_HALF"):
        target_side = "SELLER" if env == "D2_SUPPLY_HALF" else "BUYER"
        forced_code = "S0" if target_side == "SELLER" else "B0"
        by_stratum: dict[tuple[str, str], list[str]] = {}
        for a in base_bp.agents:
            if a.side == target_side:
                by_stratum.setdefault((a.contract_type, a.role), []).append(a.agent_id)
        forced_overrides: dict[str, str] = {}
        for (ctype, role) in sorted(by_stratum.keys()):
            aids = sorted(by_stratum[(ctype, role)])
            k_inact = len(aids) // 2
            rng_m = substream(
                base_bp.master_seed,
                INTERVENTION_SUBSTREAM_VERSION,
                env,
                "participant_mask",
                ctype,
                role,
            )
            chosen = sorted(rng_m.sample(aids, k_inact))
            for aid in chosen:
                forced_overrides[aid] = forced_code
        forced_overrides = dict(sorted(forced_overrides.items()))
        active_buyers = sorted(a.agent_id for a in base_bp.agents if a.side == "BUYER" and a.agent_id not in forced_overrides)
        active_sellers = sorted(a.agent_id for a in base_bp.agents if a.side == "SELLER" and a.agent_id not in forced_overrides)
        inactive_agents = sorted(forced_overrides.keys())
        intervention_snapshot.update(
            {
                "target_side": target_side,
                "forced_strategy_overrides": forced_overrides,
                "potential_active_buyers": active_buyers,
                "potential_active_sellers": active_sellers,
                "inactive_agents": inactive_agents,
            }
        )
        extra_meta = {
            "forced_strategy_overrides": forced_overrides,
            "potential_active_buyers": active_buyers,
            "potential_active_sellers": active_sellers,
            "inactive_agents": inactive_agents,
            "buyer_order_delay_s": 0,
        }

    elif env == "D3_ULTRASHORT":
        updated_agents = []
        replaced_lots: dict[str, dict[str, int]] = {}
        for a in base_bp.agents:
            if not a.initial_lots:
                updated_agents.append(a)
                continue
            new_lots: list[InitialLotSpec] = []
            for lot in a.initial_lots:
                avail_s = int(lot.available_at_s) if lot.available_at_s is not None else int(base_bp.start_time_s)
                entry_term_s = int(lot.quota_expires_at_s) - avail_s
                if entry_term_s == 10800:
                    rng_u = substream(
                        base_bp.master_seed,
                        INTERVENTION_SUBSTREAM_VERSION,
                        "D3_ULTRASHORT",
                        "ultrashort_term",
                        lot.lot_id,
                    )
                    new_term_s = int(rng_u.choice([3600, 5400]))
                    new_exp_s = avail_s + new_term_s
                    new_lots.append(replace(lot, quota_expires_at_s=new_exp_s))
                    replaced_lots[lot.lot_id] = {
                        "old_term_s": 10800,
                        "new_term_s": new_term_s,
                        "available_at_s": avail_s,
                        "old_expires_at_s": int(lot.quota_expires_at_s),
                        "new_expires_at_s": new_exp_s,
                    }
                else:
                    new_lots.append(lot)
            updated_agents.append(replace(a, initial_lots=tuple(new_lots)))
        new_agents = updated_agents
        replaced_lots = dict(sorted(replaced_lots.items()))
        intervention_snapshot.update({"replaced_lots": replaced_lots})
        extra_meta = {
            "replaced_lots": replaced_lots,
            "forced_strategy_overrides": {},
            "buyer_order_delay_s": 0,
        }

    elif env in ("D4_DELAY_BASE", "D4_DELAY_SELLER_RETURN"):
        delay_s = 3600
        trade_end = base_bp.effective_trade_end_s
        buyer_windows: dict[str, dict[str, int]] = {}
        for a in base_bp.agents:
            if a.side == "BUYER":
                unlock_s = int(a.entry_time_s) + delay_s
                rem_w = max(0, int(trade_end) - unlock_s)
                buyer_windows[a.agent_id] = {
                    "entry_time_s": int(a.entry_time_s),
                    "order_unlock_time_s": unlock_s,
                    "remaining_order_window_s": rem_w,
                }
        intervention_snapshot.update(
            {
                "buyer_order_delay_s": delay_s,
                "buyer_order_windows": buyer_windows,
            }
        )
        extra_meta = {
            "buyer_order_delay_s": delay_s,
            "buyer_order_windows": buyer_windows,
            "forced_strategy_overrides": {},
        }

    else:
        raise ValueError(f"Unknown Group D intervention env_name: {env_name!r}")

    # Strict field-by-field non-intervened invariance assertion against base_bp!
    assert len(new_agents) == len(base_bp.agents)
    for old_a, new_a in zip(base_bp.agents, new_agents):
        if env == "D1_WRONG_PRIOR" and old_a.agent_id == target_buyer_id:
            assert replace(new_a, prior_rate_per_hour=old_a.prior_rate_per_hour) == old_a, (
                f"D1 mutated non-prior field on {old_a.agent_id}"
            )
        elif env == "D3_ULTRASHORT":
            assert replace(new_a, initial_lots=old_a.initial_lots) == old_a, (
                f"D3 mutated non-lot agent field on {old_a.agent_id}"
            )
            assert len(new_a.initial_lots) == len(old_a.initial_lots)
            for old_l, new_l in zip(old_a.initial_lots, new_a.initial_lots):
                avail_s = int(old_l.available_at_s) if old_l.available_at_s is not None else int(base_bp.start_time_s)
                if int(old_l.quota_expires_at_s) - avail_s == 10800:
                    assert replace(new_l, quota_expires_at_s=old_l.quota_expires_at_s) == old_l
                    assert (int(new_l.quota_expires_at_s) - avail_s) in (3600, 5400)
                else:
                    assert new_l == old_l, f"D3 mutated non-3h lot {old_l.lot_id}"
        else:
            assert new_a == old_a, f"{env} mutated agent {old_a.agent_id}"

    intervention_snapshot_digest = canonical_sha256(intervention_snapshot)
    effective_digest_payload = {
        "market_mode": "DYNAMIC",
        "scenario_version": base_bp.scenario_version,
        "preset": base_bp.preset,
        "shock_name": base_bp.shock_name,
        "master_seed": base_bp.master_seed,
        "start_time_s": base_bp.start_time_s,
        "trade_end_s": base_bp.effective_trade_end_s,
        "end_time_s": base_bp.end_time_s,
        "buyer_friction_fen": base_bp.buyer_friction_fen,
        "seller_friction_fen": base_bp.seller_friction_fen,
        "agents": [asdict(a) for a in new_agents],
        "tasks": [asdict(t) for t in base_bp.tasks],
        "shocks": [asdict(s) for s in base_bp.shocks],
        "delivery_config": base_bp.delivery_config,
        "intervention_snapshot": intervention_snapshot,
    }
    effective_input_digest = canonical_sha256(effective_digest_payload)

    new_meta = dict(base_bp.metadata)
    new_meta["intervention"] = {
        "env_name": env,
        "intervention_version": INTERVENTION_SUBSTREAM_VERSION,
        "base_blueprint_digest": base_bp.input_digest,
        "intervention_snapshot": intervention_snapshot,
        "intervention_snapshot_digest": intervention_snapshot_digest,
        "effective_input_digest": effective_input_digest,
        "non_intervened_fields_verified": True,
        **extra_meta,
    }
    return replace(
        base_bp,
        agents=tuple(new_agents),
        input_digest=effective_input_digest,
        metadata=new_meta,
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
                f"多主体仿真世界初始化完成（mode={blueprint.market_mode}, preset={blueprint.preset}, shock={blueprint.shock_name}, seed={blueprint.master_seed}）",
                json.dumps(blueprint.to_manifest_summary(), ensure_ascii=False),
                now_s,
            ),
        )

    return seeder
