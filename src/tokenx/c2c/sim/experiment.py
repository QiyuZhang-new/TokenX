"""Paired backtest runner, fixed-seed bootstrap inference, code-fingerprinted checkpoint/resume, and full audit export."""

from __future__ import annotations

import copy
import csv
import io
import json
import math
import os
import random
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.accounting import format_term_label_s
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.rng import (
    AUDIT_SCHEMA_VERSION,
    ENGINE_VERSION,
    PROGRESS_SCHEMA_VERSION,
    atomic_write_text,
    canonical_sha256,
    compute_code_fingerprint,
    derive_seed,
    get_git_status_info,
    substream,
)
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import apply_world_intervention, generate_world_blueprint

ALL_SHOCKS = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")
MARKET_WIDE_ARMS: tuple[tuple[str, str, str], ...] = (
    ("MW_B0_S0", "B0", "S0"),
    ("MW_B1_S1", "B1", "S1"),
    ("MW_B2_S1", "B2", "S1"),
    ("MW_B2_S2", "B2", "S2"),
    ("MW_B3_S2", "B3", "S2"),
    ("MW_B3_S3", "B3", "S3"),
)
DYNAMIC_MARKET_WIDE_ARMS: tuple[tuple[str, str, str], ...] = (
    ("MW_B0_S0", "B0", "S0"),
    ("MW_B1_S1", "B1", "S1"),
    ("MW_B2_S2", "B2", "S2"),
    ("MW_B3_S3", "B3", "S3"),
    ("MW_B4_S2", "B4", "S2"),
    ("MW_B2_S4", "B2", "S4"),
    ("MW_B4_S4", "B4", "S4"),
)
DYNAMIC_SINGLE_BUYER_CODES: tuple[str, ...] = ("B1_4H", "B3", "B3_SHORT", "B4", "B4_STATIC", "B4_2H")
DYNAMIC_SINGLE_SELLER_CODES: tuple[str, ...] = ("S2_D60", "S3", "S4", "S4_NOBOOK")

# Group B (5 supplemental ablation arms on 3001..3120 BASE)
GROUP_B_SINGLE_BUYER_CODES: tuple[str, ...] = (
    "B4_PRIOR_ONLY",
    "B4_UNIFORM_START",
    "B4_HOLD_RATE",
    "B4_NO_WAIT",
)

# Group C (10 arms across 5 shocks on brand-new OOS 4001..4120)
GROUP_C_ARMS: tuple[tuple[str, str, str, str, str | None, str | None], ...] = (
    # (arm_id, experiment, bg_buyer, bg_seller, target_buyer_strategy, target_seller_strategy)
    ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
    ("REF_B2_S2", "reference", "B2", "S2", None, None),
    ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
    ("SB_B4_STATIC", "single_buyer", "B2", "S2", "B4_STATIC", None),
    ("SB_B4_HOLD_RATE", "single_buyer", "B2", "S2", "B4_HOLD_RATE", None),
    ("SS_S3", "single_seller", "B2", "S2", None, "S3"),
    ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
    ("MW_B4_S2", "market_wide", "B4", "S2", None, None),
    ("MW_B2_S4", "market_wide", "B2", "S4", None, None),
    ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
)

# Group D (36 jobs per seed across 8 environments on brand-new 5001..5064)
GROUP_D_ENV_SPECS: tuple[tuple[str, str, tuple[tuple[str, str, str, str, str | None, str | None], ...]], ...] = (
    (
        "D0_BASE",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
            ("SB_B4_STATIC", "single_buyer", "B2", "S2", "B4_STATIC", None),
            ("SB_B4_PRIOR_ONLY", "single_buyer", "B2", "S2", "B4_PRIOR_ONLY", None),
            ("SB_B4_UNIFORM_START", "single_buyer", "B2", "S2", "B4_UNIFORM_START", None),
            ("SB_B4_HOLD_RATE", "single_buyer", "B2", "S2", "B4_HOLD_RATE", None),
            ("SB_B4_2H", "single_buyer", "B2", "S2", "B4_2H", None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
            ("MW_B4_2H_S4", "market_wide", "B4_2H", "S4", None, None),
        ),
    ),
    (
        "D1_WRONG_PRIOR",
        "BASE",
        (
            ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
            ("SB_B4_HOLD_RATE", "single_buyer", "B2", "S2", "B4_HOLD_RATE", None),
        ),
    ),
    (
        "D2_SUPPLY_HALF",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D2_DEMAND_HALF",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D3_ULTRASHORT",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SB_B4", "single_buyer", "B2", "S2", "B4", None),
            ("SB_B4_2H", "single_buyer", "B2", "S2", "B4_2H", None),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
            ("MW_B4_2H_S4", "market_wide", "B4_2H", "S4", None, None),
        ),
    ),
    (
        "D4_SELLER_RETURN",
        "SELLER_RETURN",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D4_DELAY_BASE",
        "BASE",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
    (
        "D4_DELAY_SELLER_RETURN",
        "SELLER_RETURN",
        (
            ("MW_B0_S0", "market_wide", "B0", "S0", None, None),
            ("REF_B2_S2", "reference", "B2", "S2", None, None),
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_S4", "market_wide", "B4", "S4", None, None),
        ),
    ),
)

# Group E (9 supplemental jobs per seed across D0_BASE & D3_ULTRASHORT on 5001..5064 = 576 runs)
GROUP_E_ENV_SPECS: tuple[tuple[str, str, tuple[tuple[str, str, str, str, str | None, str | None], ...]], ...] = (
    (
        "D0_BASE",
        "BASE",
        (
            ("SS_S4", "single_seller", "B2", "S2", None, "S4"),
            ("MW_B4_1H_S4", "market_wide", "B4_1H", "S4", None, None),
        ),
    ),
    (
        "D3_ULTRASHORT",
        "BASE",
        (
            ("MW_B4_S2", "market_wide", "B4", "S2", None, None),
            ("MW_B4_2H_S2", "market_wide", "B4_2H", "S2", None, None),
            ("MW_B4_S3", "market_wide", "B4", "S3", None, None),
            ("MW_B4_2H_S3", "market_wide", "B4_2H", "S3", None, None),
            ("SB_B4_S4", "single_buyer", "B2", "S4", "B4", None),
            ("SB_B4_2H_S4", "single_buyer", "B2", "S4", "B4_2H", None),
            ("MW_B4_1H_S4", "market_wide", "B4_1H", "S4", None, None),
        ),
    ),
)

# Per-process exogenous world cache keyed strictly by full effective config digest + world parameters
# (NEVER mixes strategy arm or software version into PRNG substreams; returns isolated defensive copies of mutable dicts)
_WORLD_CACHE: dict[tuple[str, str, str, str, int, str, str], Any] = {}


def _clone_blueprint_safe(bp: Any) -> Any:
    """Return a defensively isolated copy of mutable dicts on a frozen WorldBlueprint."""
    return replace(
        bp,
        delivery_config=copy.deepcopy(bp.delivery_config),
        metadata=copy.deepcopy(bp.metadata),
    )


def _get_cached_world(
    *,
    preset: str,
    shock_name: str,
    master_seed: int,
    scenarios_cfg: dict[str, Any],
    market_mode: str = "LEGACY",
    env_name: str = "",
    target_buyer_id: str | None = None,
) -> Any:
    mm = str(market_mode).strip().upper()
    cfg_digest = canonical_sha256(scenarios_cfg)
    env_norm = str(env_name or "").strip().upper()
    tb_key = str(target_buyer_id or "") if env_norm == "D1_WRONG_PRIOR" else ""
    base_key = (mm, cfg_digest, str(preset), str(shock_name), int(master_seed), "", "")
    base_bp = _WORLD_CACHE.get(base_key)
    if base_bp is None:
        base_bp = generate_world_blueprint(
            preset=preset,
            shock_name=shock_name,
            master_seed=int(master_seed),
            config=copy.deepcopy(scenarios_cfg),
            market_mode=mm,
        )
        if len(_WORLD_CACHE) > 512:
            _WORLD_CACHE.clear()
        _WORLD_CACHE[base_key] = base_bp

    if env_norm in ("", "NONE", "D0_BASE", "D4_SELLER_RETURN"):
        return _clone_blueprint_safe(base_bp)

    full_key = (mm, cfg_digest, str(preset), str(shock_name), int(master_seed), env_norm, tb_key)
    bp = _WORLD_CACHE.get(full_key)
    if bp is None:
        bp = apply_world_intervention(
            _clone_blueprint_safe(base_bp),
            env_name=env_norm,
            target_buyer_id=target_buyer_id,
        )
        if len(_WORLD_CACHE) > 512:
            _WORLD_CACHE.clear()
        _WORLD_CACHE[full_key] = bp
    return _clone_blueprint_safe(bp)


def _safe_ratio(num: int | float, den: int | float, zero_reason: str) -> dict[str, Any]:
    if den == 0:
        return {"value": None, "numerator": num, "denominator": den, "null_reason": zero_reason}
    return {"value": round(float(num) / float(den), 6), "numerator": num, "denominator": den, "null_reason": None}


@dataclass(frozen=True)
class RunJob:
    run_key: str
    experiment: str
    shock_name: str
    master_seed: int
    preset: str
    arm_id: str
    bg_buyer: str
    bg_seller: str
    target_buyer_id: str | None = None
    target_buyer_strategy: str | None = None
    target_seller_id: str | None = None
    target_seller_strategy: str | None = None
    keep_artifacts: bool = False
    artifact_dir: str | None = None
    market_mode: str = "LEGACY"
    env_name: str = ""


def get_code_version() -> str:
    return str(get_git_status_info()["git_head"])


def select_target_agents(
    preset: str,
    master_seed: int,
    scenarios_cfg: dict[str, Any] | None = None,
    *,
    market_mode: str = "LEGACY",
) -> tuple[str, str]:
    """Deterministically assign 1 target WEEKLY buyer & 1 target WEEKLY seller by seed rotation BEFORE running."""
    cfg = scenarios_cfg or load_scenarios_config(market_mode)
    p_cfg = cfg["presets"][preset]
    wb = int(p_cfg["weekly_buyers"])
    ws = int(p_cfg["weekly_sellers"])
    if wb <= 0 or ws <= 0:
        raise ValueError(f"Preset {preset} must have at least 1 WEEKLY buyer and 1 WEEKLY seller")
    w_buyers = [f"wb_{i + 1:02d}" for i in range(wb)]
    w_sellers = [f"ws_{i + 1:02d}" for i in range(ws)]
    tb = w_buyers[int(master_seed) % len(w_buyers)]
    ts = w_sellers[int(master_seed) % len(w_sellers)]
    return tb, ts


def _reject_nonfinite_constant(token: str) -> Any:
    raise ValueError(f"JSON 包含非法非有限数值: {token!r}")


def _strict_json_loads(raw_text: str) -> Any:
    """Parse JSON strictly rejecting duplicate keys and NaN/Infinity constants."""

    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"JSON 包含重复键: {k!r}")
            out[k] = v
        return out

    return json.loads(
        raw_text,
        object_pairs_hook=_no_dups,
        parse_constant=_reject_nonfinite_constant,
    )


def _strict_int(val: Any, field_name: str, rkey: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(
            f"断点记录类型校验失败 [run_key={rkey}] 字段 {field_name}: expected=int, actual={type(val).__name__}({val!r})"
        )
    return int(val)


def _assert_finite_tree(obj: Any, path: str, rkey: str) -> None:
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(
                f"断点记录含非有限浮点值 [run_key={rkey}] 字段 {path}: actual={obj!r}"
            )
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _assert_finite_tree(v, f"{path}.{k}", rkey)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _assert_finite_tree(v, f"{path}[{i}]", rkey)


def _compute_canonical_economic_digest(rec: dict[str, Any]) -> str:
    """Independently recompute result_digest from a run record's pure economic fields (excludes wall-clock/paths)."""
    payload = {
        "engine_version": rec["engine_version"],
        "synthetic_data": True,
        "market_mode": rec.get("market_mode", "LEGACY"),
        "scenario_version": rec["scenario_version"],
        "preset": rec["preset"],
        "shock_name": rec["shock_name"],
        "master_seed": int(rec["master_seed"]),
        "start_time_s": int(rec["start_time_s"]),
        "trade_end_s": int(rec["trade_end_s"]),
        "consumption_end_s": int(rec["consumption_end_s"]),
        "input_digest": rec["input_digest"],
        "strategy_map": dict(sorted(rec["strategy_map"].items())),
        "welfare_fen": int(rec["welfare_fen"]),
        "completed_task_value_fen": int(rec["completed_task_value_fen"]),
        "friction_fen": int(rec["friction_fen"]),
        "welfare_identity_ok": bool(rec["welfare_identity_ok"]),
        "conservation_ok": bool(rec["conservation_ok"]),
        "early_entry_violation_count": int(rec["early_entry_violation_count"]),
        "terminal_drain": rec["terminal_drain"],
        "by_side": rec["by_side"],
        "by_contract": rec["by_contract"],
        "consumption_window_split": rec["consumption_window_split"],
        "delivery_rates_4way": rec["delivery_rates_4way"],
        "retry_lot_outcomes": rec["retry_lot_outcomes"],
        "agents": rec["agents"],
        "lots": rec["lots"],
        "trades": rec["trades"],
    }
    return canonical_sha256(payload)


def _compute_record_integrity_digest(rec: dict[str, Any]) -> str:
    """Compute canonical integrity digest over ALL reusable economic, dynamic & audit fields (excludes elapsed_s/has_saved_artifacts)."""
    payload = {
        "progress_schema_version": PROGRESS_SCHEMA_VERSION,
        "engine_version": rec["engine_version"],
        "market_mode": rec.get("market_mode", "LEGACY"),
        "scenario_version": rec["scenario_version"],
        "env_name": rec.get("env_name", ""),
        "run_key": rec["run_key"],
        "experiment": rec["experiment"],
        "shock_name": rec["shock_name"],
        "master_seed": int(rec["master_seed"]),
        "preset": rec["preset"],
        "arm_id": rec["arm_id"],
        "bg_buyer": rec["bg_buyer"],
        "bg_seller": rec["bg_seller"],
        "target_buyer_id": rec["target_buyer_id"],
        "target_buyer_strategy": rec["target_buyer_strategy"],
        "target_seller_id": rec["target_seller_id"],
        "target_seller_strategy": rec["target_seller_strategy"],
        "strategy_map": dict(sorted(rec["strategy_map"].items())),
        "input_digest": rec["input_digest"],
        "result_digest": rec["result_digest"],
        "welfare_fen": int(rec["welfare_fen"]),
        "completed_task_value_fen": int(rec["completed_task_value_fen"]),
        "friction_fen": int(rec["friction_fen"]),
        "early_entry_violation_count": int(rec["early_entry_violation_count"]),
        "terminal_drain": rec["terminal_drain"],
        "by_side": rec["by_side"],
        "market_metrics": rec["market_metrics"],
        "by_contract": rec["by_contract"],
        "consumption_window_split": rec["consumption_window_split"],
        "delivery_rates_4way": rec["delivery_rates_4way"],
        "retry_lot_outcomes": rec["retry_lot_outcomes"],
        "agents": rec["agents"],
        "lots": rec["lots"],
        "trades": rec["trades"],
        "markdown_events": rec["markdown_events"],
        "intraday_15m_bins": rec.get("intraday_15m_bins", []),
        "shock_window_activity": rec.get("shock_window_activity", {}),
        "opportunity_events": rec.get("opportunity_events", []),
        "order_intervals": rec.get("order_intervals", {}),
        "intervention_audit": rec.get("intervention_audit"),
    }
    return canonical_sha256(payload)


def _expected_strategy_map_for_job(job: RunJob, bp: Any) -> dict[str, str]:
    interv = bp.metadata.get("intervention") if isinstance(bp.metadata, dict) else None
    forced = dict(interv.get("forced_strategy_overrides", {})) if isinstance(interv, dict) else {}
    out: dict[str, str] = {}
    for a in bp.agents:
        code = job.bg_buyer if a.side == "BUYER" else job.bg_seller
        if job.target_buyer_id and a.agent_id == job.target_buyer_id and job.target_buyer_strategy:
            code = job.target_buyer_strategy
        if job.target_seller_id and a.agent_id == job.target_seller_id and job.target_seller_strategy:
            code = job.target_seller_strategy
        if a.agent_id in forced:
            code = str(forced[a.agent_id])
        out[a.agent_id] = build_strategy(code).name
    return dict(sorted(out.items()))


def _validate_resumed_run_record(
    rkey: str,
    rec: Any,
    job: RunJob,
    expected_bp: Any,
) -> None:
    """Deeply validate a saved progress.json run record before trusting/reusing it on --resume."""

    def _fail(field_name: str, expected: Any, actual: Any) -> None:
        raise ValueError(
            f"断点记录内容校验失败 [run_key={rkey}] 字段 {field_name}: expected={expected!r}, actual={actual!r}"
        )

    if not isinstance(rec, dict):
        _fail("<record>", "dict", type(rec).__name__)
    _assert_finite_tree(rec, "record", rkey)

    required_fields = (
        "engine_version", "market_mode", "scenario_version", "start_time_s", "trade_end_s", "consumption_end_s",
        "run_key", "experiment", "shock_name",
        "master_seed", "preset", "arm_id", "bg_buyer", "bg_seller",
        "target_buyer_id", "target_buyer_strategy", "target_seller_id", "target_seller_strategy",
        "strategy_map", "input_digest", "result_digest", "record_integrity_digest",
        "welfare_fen", "completed_task_value_fen", "friction_fen",
        "welfare_identity_ok", "conservation_ok", "early_entry_violation_count",
        "terminal_drain", "by_side", "market_metrics", "by_contract",
        "consumption_window_split", "delivery_rates_4way", "retry_lot_outcomes",
        "agents", "lots", "trades", "markdown_events",
        "intraday_15m_bins", "shock_window_activity", "opportunity_events", "order_intervals",
    )
    for fld in required_fields:
        if fld not in rec:
            _fail(fld, "<present>", "<missing>")

    # Metadata & job alignment (reject bool-as-int!)
    _strict_int(rec["master_seed"], "master_seed", rkey)
    _strict_int(rec["welfare_fen"], "welfare_fen", rkey)
    _strict_int(rec["completed_task_value_fen"], "completed_task_value_fen", rkey)
    _strict_int(rec["friction_fen"], "friction_fen", rkey)
    _strict_int(rec["early_entry_violation_count"], "early_entry_violation_count", rkey)

    for fld, exp_val in (
        ("engine_version", ENGINE_VERSION),
        ("market_mode", job.market_mode),
        ("scenario_version", expected_bp.scenario_version),
        ("env_name", job.env_name),
        ("run_key", job.run_key),
        ("experiment", job.experiment),
        ("shock_name", job.shock_name),
        ("master_seed", job.master_seed),
        ("preset", job.preset),
        ("arm_id", job.arm_id),
        ("bg_buyer", job.bg_buyer),
        ("bg_seller", job.bg_seller),
        ("target_buyer_id", job.target_buyer_id),
        ("target_buyer_strategy", job.target_buyer_strategy),
        ("target_seller_id", job.target_seller_id),
        ("target_seller_strategy", job.target_seller_strategy),
        ("input_digest", expected_bp.input_digest),
    ):
        actual_val = rec.get(fld, "") if fld == "env_name" else rec.get(fld)
        if actual_val != exp_val:
            _fail(fld, exp_val, actual_val)

    exp_smap = _expected_strategy_map_for_job(job, expected_bp)
    if not isinstance(rec["strategy_map"], dict) or dict(sorted(rec["strategy_map"].items())) != exp_smap:
        _fail("strategy_map", exp_smap, rec["strategy_map"])

    # Terminal drain & negative-count checks (NEVER trust boolean flags alone!)
    td = rec["terminal_drain"]
    if not isinstance(td, dict):
        _fail("terminal_drain", "dict", type(td).__name__)
    for tfld in ("open_sell_orders_end", "open_buy_orders_end", "pending_settlements_end", "total_frozen_fen_end"):
        if int(td.get(tfld, -1)) != 0:
            _fail(f"terminal_drain.{tfld}", 0, td.get(tfld))
    if int(rec["early_entry_violation_count"]) != 0:
        _fail("early_entry_violation_count", 0, rec["early_entry_violation_count"])

    # Recompute agents, two-sided sums, and welfare identity independently!
    agents = rec["agents"]
    if not isinstance(agents, list) or len(agents) != len(expected_bp.agents):
        _fail("agents.length", len(expected_bp.agents), len(agents) if isinstance(agents, list) else type(agents).__name__)
    expected_agents = {a.agent_id: a for a in expected_bp.agents}
    seen_agents: set[str] = set()
    sum_u = 0
    sum_comp_val = 0
    sum_fric = 0
    side_u = {"BUYER": 0, "SELLER": 0}
    side_neg = {"BUYER": 0, "SELLER": 0}
    agent_settled_buys: dict[str, int] = {}
    agent_settled_sells: dict[str, int] = {}
    agent_spent: dict[str, int] = {}
    agent_rev: dict[str, int] = {}
    for a in agents:
        aid = a.get("agent_id")
        if aid not in expected_agents or aid in seen_agents:
            _fail("agents.agent_id", "<unique expected agent>", aid)
        seen_agents.add(aid)
        bp_a = expected_agents[aid]
        if int(a["initial_cash_fen"]) != int(bp_a.initial_cash_fen):
            _fail(f"agents[{aid}].initial_cash_fen", bp_a.initial_cash_fen, a["initial_cash_fen"])
        if int(a["final_frozen_fen"]) != 0:
            _fail(f"agents[{aid}].final_frozen_fen", 0, a["final_frozen_fen"])
        if int(a["final_available_fen"]) < 0 or int(a["friction_fen"]) < 0 or int(a["tasks_completed"]) < 0:
            _fail(f"agents[{aid}].non_negative", ">=0", (a["final_available_fen"], a["friction_fen"], a["tasks_completed"]))
        if int(a["entry_time_s"]) != int(bp_a.entry_time_s):
            _fail(f"agents[{aid}].entry_time_s", bp_a.entry_time_s, a["entry_time_s"])
        if int(a["early_action_violations"]) != 0:
            _fail(f"agents[{aid}].early_action_violations", 0, a["early_action_violations"])
        fta = a.get("first_trade_action_s")
        if fta is not None and int(fta) < int(bp_a.entry_time_s):
            _fail(f"agents[{aid}].first_trade_action_s", f">={bp_a.entry_time_s}", fta)
        u_calc = (int(a["final_available_fen"]) + int(a["final_frozen_fen"]) - int(a["initial_cash_fen"])) + int(a["completed_task_value_fen"]) - int(a["friction_fen"])
        if u_calc != int(a["net_utility_fen"]):
            _fail(f"agents[{aid}].net_utility_fen", u_calc, a["net_utility_fen"])
        sum_u += u_calc
        sum_comp_val += int(a["completed_task_value_fen"])
        sum_fric += int(a["friction_fen"])
        side_u[bp_a.side] += u_calc
        if u_calc < 0:
            side_neg[bp_a.side] += 1
        agent_settled_buys[aid] = int(a["settled_buys"])
        agent_settled_sells[aid] = int(a["settled_sells"])
        agent_spent[aid] = int(a["settled_spent_fen"])
        agent_rev[aid] = int(a["settled_revenue_fen"])

    if sum_u != int(rec["welfare_fen"]):
        _fail("welfare_fen", sum_u, rec["welfare_fen"])
    if sum_comp_val != int(rec["completed_task_value_fen"]):
        _fail("completed_task_value_fen", sum_comp_val, rec["completed_task_value_fen"])
    if sum_fric != int(rec["friction_fen"]):
        _fail("friction_fen", sum_fric, rec["friction_fen"])
    if sum_comp_val - sum_fric != sum_u:
        _fail("welfare_identity", sum_comp_val - sum_fric, sum_u)
    for side_k in ("BUYER", "SELLER"):
        if int(rec["by_side"][side_k]["utility_sum_fen"]) != side_u[side_k]:
            _fail(f"by_side.{side_k}.utility_sum_fen", side_u[side_k], rec["by_side"][side_k]["utility_sum_fen"])
        if int(rec["by_side"][side_k]["negative_utility_count"]) != side_neg[side_k]:
            _fail(f"by_side.{side_k}.negative_utility_count", side_neg[side_k], rec["by_side"][side_k]["negative_utility_count"])

    # Recompute lots & per-contract physical conservation
    expected_lots = {lot.lot_id: lot for a in expected_bp.agents for lot in a.initial_lots}
    lots = rec["lots"]
    if not isinstance(lots, list) or len(lots) != len(expected_lots):
        _fail("lots.length", len(expected_lots), len(lots) if isinstance(lots, list) else type(lots).__name__)
    lots_map: dict[str, dict[str, Any]] = {}
    lot_tv_sum = 0
    for l in lots:
        lid = l.get("lot_id")
        if lid not in expected_lots or lid in lots_map:
            _fail("lots.lot_id", "<unique expected lot>", lid)
        lots_map[lid] = l
        exp_l = expected_lots[lid]
        if int(l["initial_units"]) != int(exp_l.initial_units):
            _fail(f"lots[{lid}].initial_units", exp_l.initial_units, l["initial_units"])
        parts = (
            int(l["seller_self_consumed_units"]),
            int(l["buyer_task_consumed_units"]),
            int(l["shortage_external_loss_units"]),
            int(l["expired_units"]),
        )
        if any(x < 0 for x in parts) or sum(parts) != int(l["initial_units"]):
            _fail(f"lots[{lid}].conservation", int(l["initial_units"]), parts)
        lot_tv_sum += int(l["seller_self_task_value_fen"]) + int(l["buyer_task_value_fen"])
    if lot_tv_sum != sum_comp_val:
        _fail("lots.task_value_sum", sum_comp_val, lot_tv_sum)

    # Recompute trades attribution & consistency with lots, agents, and market_metrics
    trades = rec["trades"]
    if not isinstance(trades, list):
        _fail("trades", "list", type(trades).__name__)
    mm = rec["market_metrics"]
    if len(trades) != int(mm["locked_count"]):
        _fail("market_metrics.locked_count", len(trades), mm["locked_count"])
    seen_tids: set[str] = set()
    t_buyer_cnt: Counter[str] = Counter()
    t_seller_cnt: Counter[str] = Counter()
    t_buyer_spent: Counter[str] = Counter()
    t_seller_rev: Counter[str] = Counter()
    settled_lot_seen: set[str] = set()
    settled_cnt = 0
    settled_vol = 0
    for t in trades:
        tid = t.get("trade_id")
        if not tid or tid in seen_tids:
            _fail("trades.trade_id", "<unique trade_id>", tid)
        seen_tids.add(tid)
        lid = t.get("lot_id")
        if lid not in lots_map:
            _fail(f"trades[{tid}].lot_id", "<known lot_id>", lid)
        lrow = lots_map[lid]
        if t.get("status") == "SETTLED":
            if lid in settled_lot_seen:
                _fail(f"trades[{tid}].lot_id", "<at most 1 settled per lot>", lid)
            settled_lot_seen.add(lid)
            if lrow["buyer_user_id"] != t["buyer_user_id"] or lrow["settled_trade_id"] != tid:
                _fail(f"trades[{tid}].holder", (lrow["buyer_user_id"], lrow["settled_trade_id"]), (t["buyer_user_id"], tid))
            if int(t["actual_paid_fen"]) != int(t["price_fen"]) or int(t["actual_delivered_units"]) != int(t["quantity_units"]):
                _fail(f"trades[{tid}].settled_actuals", (t["price_fen"], t["quantity_units"]), (t["actual_paid_fen"], t["actual_delivered_units"]))
            if (
                int(t["buyer_task_consumed_units"]) != int(lrow["buyer_task_consumed_units"])
                or int(t["buyer_task_value_fen"]) != int(lrow["buyer_task_value_fen"])
                or int(t["buyer_expired_units"]) != int(lrow["expired_units"])
            ):
                _fail(f"trades[{tid}].lot_attribution", lrow, t)
            settled_cnt += 1
            settled_vol += int(t["actual_paid_fen"])
            t_buyer_cnt[t["buyer_user_id"]] += 1
            t_seller_cnt[t["seller_user_id"]] += 1
            t_buyer_spent[t["buyer_user_id"]] += int(t["actual_paid_fen"])
            t_seller_rev[t["seller_user_id"]] += int(t["actual_paid_fen"])
        else:
            for zf in (
                "actual_paid_fen", "actual_delivered_units", "buyer_friction_fen",
                "buyer_task_consumed_units", "buyer_tasks_completed",
                "buyer_task_value_fen", "buyer_expired_units", "expired_units",
            ):
                if int(t.get(zf, -1)) != 0:
                    _fail(f"trades[{tid}].{zf}", 0, t.get(zf))

    if settled_cnt != int(mm["settled_count"]):
        _fail("market_metrics.settled_count", settled_cnt, mm["settled_count"])
    if settled_vol != int(mm["settled_volume_fen"]):
        _fail("market_metrics.settled_volume_fen", settled_vol, mm["settled_volume_fen"])
    for aid in expected_agents:
        if t_buyer_cnt[aid] != agent_settled_buys[aid] or t_seller_cnt[aid] != agent_settled_sells[aid]:
            _fail(f"agents[{aid}].settled_counts", (t_buyer_cnt[aid], t_seller_cnt[aid]), (agent_settled_buys[aid], agent_settled_sells[aid]))
        if t_buyer_spent[aid] != agent_spent[aid] or t_seller_rev[aid] != agent_rev[aid]:
            _fail(f"agents[{aid}].settled_cash", (t_buyer_spent[aid], t_seller_rev[aid]), (agent_spent[aid], agent_rev[aid]))

    mds = rec["markdown_events"]
    if not isinstance(mds, list) or len(mds) != int(mm["markdown_triggered_count"]):
        _fail("markdown_events.length", mm["markdown_triggered_count"], len(mds) if isinstance(mds, list) else type(mds).__name__)

    # Recompute consumption_window_split, delivery_rates_4way, retry_lot_outcomes & full task split from blueprint + raw indices
    cws = rec["consumption_window_split"]
    if not isinstance(cws, dict) or "in_trading" not in cws or "post_close" not in cws:
        _fail("consumption_window_split", "<in_trading+post_close dict>", type(cws).__name__)
    trade_end_bp = int(expected_bp.effective_trade_end_s)
    if _strict_int(cws.get("trade_end_s"), "consumption_window_split.trade_end_s", rkey) != trade_end_bp:
        _fail("consumption_window_split.trade_end_s", trade_end_bp, cws.get("trade_end_s"))
    if _strict_int(cws.get("consumption_end_s"), "consumption_window_split.consumption_end_s", rkey) != int(expected_bp.effective_consumption_end_s):
        _fail("consumption_window_split.consumption_end_s", int(expected_bp.effective_consumption_end_s), cws.get("consumption_end_s"))

    exp_in_tot = 0
    exp_post_tot = 0
    exp_in_vtot = 0
    exp_post_vtot = 0
    exp_agent_tot: Counter[str] = Counter()
    for t_obj in expected_bp.tasks:
        exp_agent_tot[t_obj.agent_id] += 1
        if int(t_obj.use_at) < trade_end_bp:
            exp_in_tot += 1
            exp_in_vtot += int(t_obj.value_fen)
        else:
            exp_post_tot += 1
            exp_post_vtot += int(t_obj.value_fen)
    if _strict_int(cws["in_trading"]["tasks_total"], "consumption_window_split.in_trading.tasks_total", rkey) != exp_in_tot:
        _fail("consumption_window_split.in_trading.tasks_total", exp_in_tot, cws["in_trading"]["tasks_total"])
    if _strict_int(cws["post_close"]["tasks_total"], "consumption_window_split.post_close.tasks_total", rkey) != exp_post_tot:
        _fail("consumption_window_split.post_close.tasks_total", exp_post_tot, cws["post_close"]["tasks_total"])
    if _strict_int(cws["in_trading"]["task_value_total_fen"], "consumption_window_split.in_trading.task_value_total_fen", rkey) != exp_in_vtot:
        _fail("consumption_window_split.in_trading.task_value_total_fen", exp_in_vtot, cws["in_trading"]["task_value_total_fen"])
    if _strict_int(cws["post_close"]["task_value_total_fen"], "consumption_window_split.post_close.task_value_total_fen", rkey) != exp_post_vtot:
        _fail("consumption_window_split.post_close.task_value_total_fen", exp_post_vtot, cws["post_close"]["task_value_total_fen"])

    in_tc = _strict_int(cws["in_trading"]["tasks_completed"], "consumption_window_split.in_trading.tasks_completed", rkey)
    post_tc = _strict_int(cws["post_close"]["tasks_completed"], "consumption_window_split.post_close.tasks_completed", rkey)
    if in_tc + post_tc != _strict_int(mm["tasks_completed"], "market_metrics.tasks_completed", rkey):
        _fail("consumption_window_split.tasks_completed_sum", mm["tasks_completed"], in_tc + post_tc)
    if in_tc != _strict_int(mm["in_trading_tasks_completed"], "market_metrics.in_trading_tasks_completed", rkey):
        _fail("market_metrics.in_trading_tasks_completed", in_tc, mm["in_trading_tasks_completed"])
    if post_tc != _strict_int(mm["post_close_tasks_completed"], "market_metrics.post_close_tasks_completed", rkey):
        _fail("market_metrics.post_close_tasks_completed", post_tc, mm["post_close_tasks_completed"])
    in_tv = _strict_int(cws["in_trading"]["task_value_completed_fen"], "consumption_window_split.in_trading.task_value_completed_fen", rkey)
    post_tv = _strict_int(cws["post_close"]["task_value_completed_fen"], "consumption_window_split.post_close.task_value_completed_fen", rkey)
    if in_tv + post_tv != sum_comp_val:
        _fail("consumption_window_split.task_value_sum", sum_comp_val, in_tv + post_tv)
    if in_tv != _strict_int(mm["in_trading_task_value_fen"], "market_metrics.in_trading_task_value_fen", rkey):
        _fail("market_metrics.in_trading_task_value_fen", in_tv, mm["in_trading_task_value_fen"])
    if post_tv != _strict_int(mm["post_close_task_value_fen"], "market_metrics.post_close_task_value_fen", rkey):
        _fail("market_metrics.post_close_task_value_fen", post_tv, mm["post_close_task_value_fen"])

    # Verify per-agent task totals & in_trading/post_close sums match raw completed_task_indices!
    oi_raw = rec.get("order_intervals")
    if isinstance(oi_raw, dict) and "completed_task_indices" in oi_raw:
        cti = oi_raw["completed_task_indices"]
        if not isinstance(cti, list) or len(cti) != len(set(cti)):
            _fail("order_intervals.completed_task_indices", "<unique int list>", cti)
        exp_in_c = 0
        exp_post_c = 0
        exp_in_cv = 0
        exp_post_cv = 0
        exp_ag_in_c: Counter[str] = Counter()
        exp_ag_post_c: Counter[str] = Counter()
        exp_ag_in_v: Counter[str] = Counter()
        exp_ag_post_v: Counter[str] = Counter()
        for idx_raw in cti:
            t_idx = _strict_int(idx_raw, "order_intervals.completed_task_indices[]", rkey)
            if t_idx < 0 or t_idx >= len(expected_bp.tasks):
                _fail("order_intervals.completed_task_indices[]", f"0..{len(expected_bp.tasks)-1}", t_idx)
            t_obj = expected_bp.tasks[t_idx]
            if int(t_obj.use_at) < trade_end_bp:
                exp_in_c += 1
                exp_in_cv += int(t_obj.value_fen)
                exp_ag_in_c[t_obj.agent_id] += 1
                exp_ag_in_v[t_obj.agent_id] += int(t_obj.value_fen)
            else:
                exp_post_c += 1
                exp_post_cv += int(t_obj.value_fen)
                exp_ag_post_c[t_obj.agent_id] += 1
                exp_ag_post_v[t_obj.agent_id] += int(t_obj.value_fen)
        if in_tc != exp_in_c:
            _fail("consumption_window_split.in_trading.tasks_completed", exp_in_c, in_tc)
        if post_tc != exp_post_c:
            _fail("consumption_window_split.post_close.tasks_completed", exp_post_c, post_tc)
        if in_tv != exp_in_cv:
            _fail("consumption_window_split.in_trading.task_value_completed_fen", exp_in_cv, in_tv)
        if post_tv != exp_post_cv:
            _fail("consumption_window_split.post_close.task_value_completed_fen", exp_post_cv, post_tv)
        for a in agents:
            aid = a["agent_id"]
            if _strict_int(a["tasks_total"], f"agents[{aid}].tasks_total", rkey) != exp_agent_tot[aid]:
                _fail(f"agents[{aid}].tasks_total", exp_agent_tot[aid], a["tasks_total"])
            if _strict_int(a["in_trading_tasks_completed"], f"agents[{aid}].in_trading_tasks_completed", rkey) != exp_ag_in_c[aid]:
                _fail(f"agents[{aid}].in_trading_tasks_completed", exp_ag_in_c[aid], a["in_trading_tasks_completed"])
            if _strict_int(a["post_close_tasks_completed"], f"agents[{aid}].post_close_tasks_completed", rkey) != exp_ag_post_c[aid]:
                _fail(f"agents[{aid}].post_close_tasks_completed", exp_ag_post_c[aid], a["post_close_tasks_completed"])
            if _strict_int(a["in_trading_task_value_fen"], f"agents[{aid}].in_trading_task_value_fen", rkey) != exp_ag_in_v[aid]:
                _fail(f"agents[{aid}].in_trading_task_value_fen", exp_ag_in_v[aid], a["in_trading_task_value_fen"])
            if _strict_int(a["post_close_task_value_fen"], f"agents[{aid}].post_close_task_value_fen", rkey) != exp_ag_post_v[aid]:
                _fail(f"agents[{aid}].post_close_task_value_fen", exp_ag_post_v[aid], a["post_close_task_value_fen"])
    elif job.market_mode == "DYNAMIC":
        _fail("order_intervals.completed_task_indices", "<present list>", "<missing>")

    d4 = rec["delivery_rates_4way"]
    uniq_lck_lots = len({str(t["lot_id"]) for t in trades})
    uniq_set_lots = len(settled_lot_seen)
    uniq_lck_buyers = len({str(t["buyer_user_id"]) for t in trades})
    uniq_set_buyers = len({str(t["buyer_user_id"]) for t in trades if t.get("status") == "SETTLED"})
    for dfld, dexp in (
        ("unique_locked_lots_count", uniq_lck_lots),
        ("unique_settled_lots_count", uniq_set_lots),
        ("unique_locked_buyers_count", uniq_lck_buyers),
        ("unique_settled_buyers_count", uniq_set_buyers),
    ):
        if _strict_int(d4.get(dfld), f"delivery_rates_4way.{dfld}", rkey) != dexp:
            _fail(f"delivery_rates_4way.{dfld}", dexp, d4.get(dfld))
    if d4["by_attempt"]["numerator"] != settled_cnt or d4["by_attempt"]["denominator"] != len(trades):
        _fail("delivery_rates_4way.by_attempt", (settled_cnt, len(trades)), d4["by_attempt"])

    # Verify EVERY field of DYNAMIC intraday_15m_bins & shock_window_activity directly from blueprint + raw events!
    # Defeats forged integrity digests (e.g., eligible_buyers_in_bin 3->999 or 3->2 with recomputed digest)!
    if job.market_mode == "DYNAMIC":
        bins = rec["intraday_15m_bins"]
        trade_dur_s = max(900, int(expected_bp.effective_trade_end_s) - int(expected_bp.start_time_s))
        exp_num_bins = max(1, (trade_dur_s + 899) // 900)
        if not isinstance(bins, list) or len(bins) != exp_num_bins:
            _fail("intraday_15m_bins.length", exp_num_bins, len(bins) if isinstance(bins, list) else type(bins).__name__)
        if not isinstance(oi_raw, dict):
            _fail("order_intervals", "dict", type(oi_raw).__name__)
        for req_oi in ("sells", "buys", "lot_seller_first_consume_s", "affected_decision_quotes", "affected_completed_tasks_in_window"):
            if req_oi not in oi_raw:
                _fail(f"order_intervals.{req_oi}", "<present>", "<missing>")
        sells_iv = oi_raw["sells"]
        buys_iv = oi_raw["buys"]
        first_cons = oi_raw["lot_seller_first_consume_s"]
        if not isinstance(sells_iv, list) or not isinstance(buys_iv, list) or not isinstance(first_cons, dict):
            _fail("order_intervals.types", "(list, list, dict)", (type(sells_iv).__name__, type(buys_iv).__name__, type(first_cons).__name__))

        interv_bp = expected_bp.metadata.get("intervention") if isinstance(expected_bp.metadata, dict) else None
        delay_s = int(interv_bp.get("buyer_order_delay_s", 0)) if isinstance(interv_bp, dict) else 0
        buyer_spends: dict[str, list[tuple[int, int]]] = defaultdict(list)
        attempts_by_lot: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for t in trades:
            attempts_by_lot[str(t["lot_id"])].append(t)
            if t.get("status") == "SETTLED" and t.get("executed_at_s") is not None:
                buyer_spends[str(t["buyer_user_id"])].append((int(t["executed_at_s"]), int(t["actual_paid_fen"])))

        seen_bin_idx: set[int] = set()
        tr_by_bin: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for t in trades:
            bi_t = max(0, min(exp_num_bins - 1, (int(t["locked_at_s"]) - int(expected_bp.start_time_s)) // 900))
            tr_by_bin[bi_t].append(t)
        opps_ev = rec["opportunity_events"]
        if not isinstance(opps_ev, list):
            _fail("opportunity_events", "list", type(opps_ev).__name__)
        opps_by_bi: dict[int, list[list[Any]]] = defaultdict(list)
        for ev in opps_ev:
            if not isinstance(ev, list) or len(ev) != 12:
                _fail("opportunity_events.row", "12-element list", ev)
            bi_o = max(0, min(exp_num_bins - 1, _strict_int(ev[1], "opportunity_events.bin_index", rkey)))
            opps_by_bi[bi_o].append(ev)

        for b in bins:
            bi = _strict_int(b.get("bin_index"), "intraday_15m_bins.bin_index", rkey)
            if bi < 0 or bi >= exp_num_bins or bi in seen_bin_idx:
                _fail("intraday_15m_bins.bin_index", f"unique in 0..{exp_num_bins - 1}", bi)
            seen_bin_idx.add(bi)
            b_start = int(expected_bp.start_time_s) + bi * 900
            b_end = min(int(expected_bp.effective_trade_end_s), b_start + 900)
            exp_new_b = sum(1 for a in expected_bp.agents if a.side == "BUYER" and b_start <= a.entry_time_s < b_end)
            exp_new_s = sum(1 for a in expected_bp.agents if a.side == "SELLER" and b_start <= a.entry_time_s < b_end)
            exp_cum_b = sum(1 for a in expected_bp.agents if a.side == "BUYER" and a.entry_time_s < b_end)
            exp_cum_s = sum(1 for a in expected_bp.agents if a.side == "SELLER" and a.entry_time_s < b_end)

            exp_sellable = 0
            exp_es_ids: set[str] = set()
            for lr in lots:
                lid = str(lr["lot_id"])
                if int(lr["available_at_s"]) >= b_end or int(lr["quota_expires_at_s"]) <= b_start:
                    continue
                if lr.get("settled_at_s") is not None and int(lr["settled_at_s"]) < b_start:
                    continue
                fc = first_cons.get(lid)
                if fc is not None and int(fc) < b_start:
                    continue
                exp_sellable += 1
                exp_es_ids.add(str(lr["seller_user_id"]))

            exp_eb = sum(
                1
                for a in expected_bp.agents
                if a.side == "BUYER"
                and int(a.entry_time_s) + delay_s < b_end
                and (int(a.initial_cash_fen) - sum(p for te, p in buyer_spends.get(a.agent_id, []) if te < b_start)) > 0
            )
            exp_oa = sum(1 for _, s0, s1 in sells_iv if int(s0) < b_end and int(s1) >= b_start)
            exp_ob = sum(1 for _, b0, b1 in buys_iv if int(b0) < b_end and int(b1) >= b_start)
            exp_rs = len({str(sid) for sid, s0, s1 in sells_iv if int(s0) < b_end and int(s1) >= b_start})
            exp_rb = len({str(bid) for bid, b0, b1 in buys_iv if int(b0) < b_end and int(b1) >= b_start})

            bin_evs = opps_by_bi[bi]
            exp_act_b = len({str(ev[2]) for ev in bin_evs if str(ev[3]) == "BUYER"})
            exp_act_s = len({str(ev[2]) for ev in bin_evs if str(ev[3]) == "SELLER"})
            cat_exp = Counter(str(ev[7]) for ev in bin_evs)
            comp_sp = [int(ev[8]) for ev in bin_evs if ev[8] is not None]
            uncr_sp = [int(ev[8]) for ev in bin_evs if str(ev[7]) == "PRICE_NOT_CROSSING" and ev[8] is not None]
            exp_min_sp = min(comp_sp) if comp_sp else None
            exp_min_uncr = min(uncr_sp) if uncr_sp else None

            exp_locks = len(tr_by_bin[bi])
            exp_set = sum(1 for x in tr_by_bin[bi] if x.get("status") == "SETTLED")
            exp_fr = dict(Counter(str(x["failure_code"]) for x in tr_by_bin[bi] if x.get("status") != "SETTLED"))

            for b_fld, b_exp in (
                ("bin_start_offset_s", bi * 900),
                ("bin_end_offset_s", b_end - int(expected_bp.start_time_s)),
                ("new_entries", exp_new_b + exp_new_s),
                ("new_buyers", exp_new_b),
                ("new_sellers", exp_new_s),
                ("active_buyers", exp_cum_b),
                ("active_sellers", exp_cum_s),
                ("cumulative_entered_buyers", exp_cum_b),
                ("cumulative_entered_sellers", exp_cum_s),
                ("acting_buyers_in_bin", exp_act_b),
                ("acting_sellers_in_bin", exp_act_s),
                ("eligible_buyers_in_bin", exp_eb),
                ("eligible_sellers_in_bin", len(exp_es_ids)),
                ("resting_order_buyers_in_bin", exp_rb),
                ("resting_order_sellers_in_bin", exp_rs),
                ("sellable_lots", exp_sellable),
                ("open_bids", exp_ob),
                ("open_asks", exp_oa),
                ("spread_samples_count", len(comp_sp)),
                ("spread_zero_count", sum(1 for x in comp_sp if x == 0)),
                ("uncrossed_spread_samples_count", len(uncr_sp)),
                ("cancels_reprices", int(cat_exp.get("CANCEL_OR_REPRICE", 0))),
                ("locks", exp_locks),
                ("settled", exp_set),
                ("delivery_failed", exp_locks - exp_set),
            ):
                got_v = _strict_int(b.get(b_fld), f"intraday_15m_bins[{bi}].{b_fld}", rkey)
                if got_v != b_exp:
                    _fail(f"intraday_15m_bins[{bi}].{b_fld}", b_exp, got_v)
            if b.get("best_compatible_spread_fen") != exp_min_sp:
                _fail(f"intraday_15m_bins[{bi}].best_compatible_spread_fen", exp_min_sp, b.get("best_compatible_spread_fen"))
            if b.get("uncrossed_compatible_spread_min_fen") != exp_min_uncr:
                _fail(f"intraday_15m_bins[{bi}].uncrossed_compatible_spread_min_fen", exp_min_uncr, b.get("uncrossed_compatible_spread_min_fen"))
            if dict(b.get("failed_by_reason") or {}) != exp_fr:
                _fail(f"intraday_15m_bins[{bi}].failed_by_reason", exp_fr, b.get("failed_by_reason"))
            obc = b.get("opportunities_by_category") or {}
            for cname in ("CROSSED_LOCKED", "PRICE_NOT_CROSSING", "TERM_INCOMPATIBLE", "ONE_SIDED_ONLY", "CONTRACT_MISMATCH", "CANCEL_OR_REPRICE"):
                if _strict_int(obc.get(cname), f"intraday_15m_bins[{bi}].opportunities_by_category.{cname}", rkey) != int(cat_exp.get(cname, 0)):
                    _fail(f"intraday_15m_bins[{bi}].opportunities_by_category.{cname}", int(cat_exp.get(cname, 0)), obc.get(cname))

        # Full semantic verification of shock_window_activity (market_wide + affected_agents + affected_agent_exposure)!
        swa = rec["shock_window_activity"]
        if not isinstance(swa, dict) or swa.get("shock_name") != expected_bp.shock_name:
            _fail("shock_window_activity.shock_name", expected_bp.shock_name, swa.get("shock_name") if isinstance(swa, dict) else type(swa).__name__)
        mw_phases = swa.get("market_wide") or {}
        aff_phases = swa.get("affected_agents") or {}
        if expected_bp.shocks:
            exp_m_start = min(int(s.trigger_at_s) for s in expected_bp.shocks)
            exp_m_end = max(int(s.end_at_s) for s in expected_bp.shocks)
            exp_aff_win = {aid: (int(s.trigger_at_s), int(s.end_at_s)) for s in expected_bp.shocks for aid in s.affected_agents}
            exp_aff_ids = set(exp_aff_win.keys())
            if swa.get("market_earliest_shock_s") != exp_m_start or swa.get("market_latest_shock_end_s") != exp_m_end:
                _fail("shock_window_activity.bounds", (exp_m_start, exp_m_end), (swa.get("market_earliest_shock_s"), swa.get("market_latest_shock_end_s")))
            if _strict_int(swa.get("affected_agent_count"), "shock_window_activity.affected_agent_count", rkey) != len(exp_aff_ids):
                _fail("shock_window_activity.affected_agent_count", len(exp_aff_ids), swa.get("affected_agent_count"))
            exp_ph_set = {"PRE_SHOCK", "IN_SHOCK", "POST_SHOCK"}
            if set(mw_phases.keys()) != exp_ph_set:
                _fail("shock_window_activity.market_wide.phases", sorted(exp_ph_set), sorted(mw_phases.keys()))
            if set(aff_phases.keys()) != exp_ph_set:
                _fail("shock_window_activity.affected_agents.phases", sorted(exp_ph_set), sorted(aff_phases.keys()))

            m_bounds = {
                "PRE_SHOCK": (int(expected_bp.start_time_s), exp_m_start),
                "IN_SHOCK": (exp_m_start, exp_m_end),
                "POST_SHOCK": (exp_m_end, trade_end_bp + 1),
            }
            for ph in ("PRE_SHOCK", "IN_SHOCK", "POST_SHOCK"):
                lo_m, hi_m = m_bounds[ph]
                pm_tr = [t for t in trades if lo_m <= int(t["locked_at_s"]) < hi_m]
                pm_opps = [ev for ev in opps_ev if str(ev[10]) == ph]
                pm_pres = sum(1 for a in expected_bp.agents if a.entry_time_s < hi_m)
                pm_got = mw_phases[ph]
                pm_lk, pm_st = len(pm_tr), sum(1 for x in pm_tr if x.get("status") == "SETTLED")
                for pf, pe in (
                    ("present_agents", pm_pres),
                    ("locks", pm_lk),
                    ("settled", pm_st),
                    ("delivery_failed", pm_lk - pm_st),
                ):
                    if _strict_int(pm_got.get(pf), f"shock_window_activity.market_wide.{ph}.{pf}", rkey) != pe:
                        _fail(f"shock_window_activity.market_wide.{ph}.{pf}", pe, pm_got.get(pf))
                if dict(pm_got.get("order_actions") or {}) != dict(Counter(str(ev[5]) for ev in pm_opps)):
                    _fail(f"shock_window_activity.market_wide.{ph}.order_actions", dict(Counter(str(ev[5]) for ev in pm_opps)), pm_got.get("order_actions"))
                if dict(pm_got.get("opportunities_by_category") or {}) != dict(Counter(str(ev[7]) for ev in pm_opps)):
                    _fail(f"shock_window_activity.market_wide.{ph}.opportunities_by_category", dict(Counter(str(ev[7]) for ev in pm_opps)), pm_got.get("opportunities_by_category"))
                exp_pm_fr = dict(Counter(str(x["failure_code"]) for x in pm_tr if x.get("status") != "SETTLED"))
                if dict(pm_got.get("failed_by_reason") or {}) != exp_pm_fr:
                    _fail(f"shock_window_activity.market_wide.{ph}.failed_by_reason", exp_pm_fr, pm_got.get("failed_by_reason"))

                # affected_agents phase
                pa_tr = []
                for t in trades:
                    if t["buyer_user_id"] not in exp_aff_ids and t["seller_user_id"] not in exp_aff_ids:
                        continue
                    lt = int(t["locked_at_s"])
                    for chk_id in (t["buyer_user_id"], t["seller_user_id"]):
                        if chk_id in exp_aff_win:
                            a0, a1 = exp_aff_win[chk_id]
                            tph = "PRE_SHOCK" if lt < a0 else ("IN_SHOCK" if lt < a1 else "POST_SHOCK")
                            if tph == ph:
                                pa_tr.append(t)
                                break
                pa_opps = [ev for ev in opps_ev if str(ev[11]) == ph and str(ev[2]) in exp_aff_ids]
                pa_got = aff_phases[ph]
                pa_lk, pa_st = len(pa_tr), sum(1 for x in pa_tr if x.get("status") == "SETTLED")
                for pf, pe in (
                    ("present_agents", len(exp_aff_ids)),
                    ("locks", pa_lk),
                    ("settled", pa_st),
                    ("delivery_failed", pa_lk - pa_st),
                ):
                    if _strict_int(pa_got.get(pf), f"shock_window_activity.affected_agents.{ph}.{pf}", rkey) != pe:
                        _fail(f"shock_window_activity.affected_agents.{ph}.{pf}", pe, pa_got.get(pf))
                if dict(pa_got.get("order_actions") or {}) != dict(Counter(str(ev[5]) for ev in pa_opps)):
                    _fail(f"shock_window_activity.affected_agents.{ph}.order_actions", dict(Counter(str(ev[5]) for ev in pa_opps)), pa_got.get("order_actions"))
                if dict(pa_got.get("opportunities_by_category") or {}) != dict(Counter(str(ev[7]) for ev in pa_opps)):
                    _fail(f"shock_window_activity.affected_agents.{ph}.opportunities_by_category", dict(Counter(str(ev[7]) for ev in pa_opps)), pa_got.get("opportunities_by_category"))
                exp_pa_fr = dict(Counter(str(x["failure_code"]) for x in pa_tr if x.get("status") != "SETTLED"))
                if dict(pa_got.get("failed_by_reason") or {}) != exp_pa_fr:
                    _fail(f"shock_window_activity.affected_agents.{ph}.failed_by_reason", exp_pa_fr, pa_got.get("failed_by_reason"))

            # Recompute affected_agent_exposure per-agent & aggregated counters from raw events!
            lot_by_seller = {str(l["seller_user_id"]): l for l in lots}
            sells_by_s: dict[str, list[tuple[int, int]]] = defaultdict(list)
            for sid, s0, s1 in sells_iv:
                sells_by_s[str(sid)].append((int(s0), int(s1)))
            buys_by_b: dict[str, list[tuple[int, int]]] = defaultdict(list)
            for bid_u, b0, b1 in buys_iv:
                buys_by_b[str(bid_u)].append((int(b0), int(b1)))
            aff_dec_q = oi_raw.get("affected_decision_quotes") or {}
            aff_comp_t = oi_raw.get("affected_completed_tasks_in_window") or {}
            exp_per_agent: list[dict[str, Any]] = []
            for aid in sorted(exp_aff_ids):
                a0, a1 = exp_aff_win[aid]
                side_a = expected_agents[aid].side
                starts_after_close = a0 >= trade_end_bp
                already_settled = False
                already_self_consumed = False
                already_expired = False
                locked_pending = False
                open_listed = False
                unsold_unlisted = False
                if side_a == "SELLER" and aid in lot_by_seller:
                    lr = lot_by_seller[aid]
                    lid = str(lr["lot_id"])
                    if lr.get("settled_at_s") is not None and int(lr["settled_at_s"]) <= a0:
                        already_settled = True
                    elif int(lr["quota_expires_at_s"]) <= a0:
                        already_expired = True
                    elif first_cons.get(lid) is not None and int(first_cons[lid]) <= a0:
                        already_self_consumed = True
                    else:
                        for tr_r in attempts_by_lot.get(lid, []):
                            lt_s = int(tr_r["locked_at_s"])
                            ex_s = int(tr_r["executed_at_s"]) if tr_r.get("executed_at_s") is not None else (int(tr_r["delivery_deadline_at_s"]) + 1)
                            if lt_s <= a0 < ex_s:
                                locked_pending = True
                                break
                        if not locked_pending:
                            for s0, s1 in sells_by_s.get(aid, []):
                                if s0 <= a0 < s1:
                                    open_listed = True
                                    break
                            if not open_listed and int(lr["available_at_s"]) <= a0:
                                unsold_unlisted = True
                has_unsold_listable = (not starts_after_close) and (unsold_unlisted or open_listed)
                win_end_t = min(a1, trade_end_bp)
                if side_a == "SELLER":
                    had_open_win = (not starts_after_close) and any(s0 < win_end_t and s1 > a0 for s0, s1 in sells_by_s.get(aid, []))
                else:
                    had_open_win = (not starts_after_close) and any(b0 < win_end_t and b1 > a0 for b0, b1 in buys_by_b.get(aid, []))
                own_opps = [ev for ev in opps_ev if str(ev[2]) == aid and a0 <= int(ev[0]) < a1]
                two_sided = any(str(ev[7]) in ("CROSSED_LOCKED", "PRICE_NOT_CROSSING") for ev in own_opps)
                cancelled_w = any(str(ev[5]) in ("CANCEL_BUY", "CANCEL_SELL") and int(ev[6]) == 1 for ev in own_opps)
                placed_w = any(str(ev[5]) in ("PLACE_BUY", "PLACE_SELL") and int(ev[6]) == 1 for ev in own_opps)
                relisted_w = cancelled_w and placed_w
                seen_c = False
                seq_relisted_w = False
                for ev in own_opps:
                    if str(ev[5]) in ("CANCEL_BUY", "CANCEL_SELL") and int(ev[6]) == 1:
                        seen_c = True
                    elif seen_c and str(ev[5]) in ("PLACE_BUY", "PLACE_SELL") and int(ev[6]) == 1:
                        seq_relisted_w = True
                        break
                repriced_w = any(str(ev[5]) == "AUTO_MARKDOWN" for ev in own_opps)
                if not repriced_w and relisted_w:
                    dq_info = aff_dec_q.get(aid) or {}
                    prev_h = dq_info.get("pre_last_quote_hash")
                    for wq in dq_info.get("window_place_quotes", []):
                        if prev_h is None or wq[2] != prev_h:
                            repriced_w = True
                            break
                w_tr = [tr_r for tr_r in trades if (tr_r["buyer_user_id"] == aid or tr_r["seller_user_id"] == aid) and a0 <= int(tr_r["locked_at_s"]) < a1]
                locked_w = len(w_tr) > 0
                settled_w = any(tr_r.get("status") == "SETTLED" for tr_r in w_tr)
                self_used_w = len(aff_comp_t.get(aid) or []) > 0
                true_rep_a = (not starts_after_close) and (has_unsold_listable or had_open_win or side_a == "BUYER") and two_sided
                exp_per_agent.append(
                    {
                        "agent_id": aid,
                        "side": side_a,
                        "window_start_s": a0,
                        "window_end_s": a1,
                        "shock_starts_at_or_after_close": starts_after_close,
                        "already_settled_before_shock": already_settled,
                        "already_self_consumed_before_shock": already_self_consumed,
                        "already_expired_before_shock": already_expired,
                        "locked_pending_delivery_at_shock": locked_pending,
                        "open_order_listed_at_shock": open_listed,
                        "unsold_full_unlisted_lot_at_shock": unsold_unlisted,
                        "has_unsold_listable_lot_at_shock": has_unsold_listable,
                        "had_open_order_in_window": had_open_win,
                        "encountered_two_sided_compatible_quote": two_sided,
                        "cancelled_in_window": cancelled_w,
                        "relisted_in_window": relisted_w,
                        "sequential_relisted_in_window": seq_relisted_w,
                        "repriced_in_window": repriced_w,
                        "locked_in_window": locked_w,
                        "settled_in_window": settled_w,
                        "self_used_in_window": self_used_w,
                        "true_repricing_testable": true_rep_a,
                    }
                )
            exp_aae = {
                "affected_count": len(exp_per_agent),
                "shock_starts_at_or_after_close_count": sum(1 for x in exp_per_agent if x["shock_starts_at_or_after_close"]),
                "already_settled_before_shock_count": sum(1 for x in exp_per_agent if x["already_settled_before_shock"]),
                "already_self_consumed_before_shock_count": sum(1 for x in exp_per_agent if x["already_self_consumed_before_shock"]),
                "already_expired_before_shock_count": sum(1 for x in exp_per_agent if x["already_expired_before_shock"]),
                "locked_pending_delivery_at_shock_count": sum(1 for x in exp_per_agent if x["locked_pending_delivery_at_shock"]),
                "open_order_listed_at_shock_count": sum(1 for x in exp_per_agent if x["open_order_listed_at_shock"]),
                "unsold_full_unlisted_lot_at_shock_count": sum(1 for x in exp_per_agent if x["unsold_full_unlisted_lot_at_shock"]),
                "has_unsold_listable_lot_at_shock_count": sum(1 for x in exp_per_agent if x["has_unsold_listable_lot_at_shock"]),
                "had_open_order_in_window_count": sum(1 for x in exp_per_agent if x["had_open_order_in_window"]),
                "encountered_two_sided_compatible_quote_count": sum(1 for x in exp_per_agent if x["encountered_two_sided_compatible_quote"]),
                "cancelled_in_window_count": sum(1 for x in exp_per_agent if x["cancelled_in_window"]),
                "relisted_in_window_count": sum(1 for x in exp_per_agent if x["relisted_in_window"]),
                "sequential_relisted_in_window_count": sum(1 for x in exp_per_agent if x["sequential_relisted_in_window"]),
                "repriced_in_window_count": sum(1 for x in exp_per_agent if x["repriced_in_window"]),
                "locked_in_window_count": sum(1 for x in exp_per_agent if x["locked_in_window"]),
                "settled_in_window_count": sum(1 for x in exp_per_agent if x["settled_in_window"]),
                "self_used_in_window_count": sum(1 for x in exp_per_agent if x["self_used_in_window"]),
                "true_repricing_testable_agents_count": sum(1 for x in exp_per_agent if x["true_repricing_testable"]),
                "true_repricing_testable": sum(1 for x in exp_per_agent if x["true_repricing_testable"]) > 0,
            }
            got_aae = swa.get("affected_agent_exposure") or {}
            for ek, ev_exp in exp_aae.items():
                if got_aae.get(ek) != ev_exp:
                    _fail(f"shock_window_activity.affected_agent_exposure.{ek}", ev_exp, got_aae.get(ek))
            if got_aae.get("per_agent") != exp_per_agent:
                _fail("shock_window_activity.affected_agent_exposure.per_agent", exp_per_agent, got_aae.get("per_agent"))
            if bool(swa.get("true_repricing_testable")) != exp_aae["true_repricing_testable"]:
                _fail("shock_window_activity.true_repricing_testable", exp_aae["true_repricing_testable"], swa.get("true_repricing_testable"))
        else:
            if set(mw_phases.keys()) != {"NO_SHOCK"}:
                _fail("shock_window_activity.market_wide.phases", ["NO_SHOCK"], sorted(mw_phases.keys()))
            ns = mw_phases["NO_SHOCK"]
            if _strict_int(ns.get("locks"), "shock_window_activity.market_wide.NO_SHOCK.locks", rkey) != len(trades):
                _fail("shock_window_activity.market_wide.NO_SHOCK.locks", len(trades), ns.get("locks"))
            if _strict_int(ns.get("settled"), "shock_window_activity.market_wide.NO_SHOCK.settled", rkey) != settled_cnt:
                _fail("shock_window_activity.market_wide.NO_SHOCK.settled", settled_cnt, ns.get("settled"))
            if _strict_int(ns.get("delivery_failed"), "shock_window_activity.market_wide.NO_SHOCK.delivery_failed", rkey) != (len(trades) - settled_cnt):
                _fail("shock_window_activity.market_wide.NO_SHOCK.delivery_failed", len(trades) - settled_cnt, ns.get("delivery_failed"))
            if bool(swa.get("true_repricing_testable")):
                _fail("shock_window_activity.true_repricing_testable", False, swa.get("true_repricing_testable"))

    # Recompute canonical economic result_digest AND record_integrity_digest!
    recomputed_res_digest = _compute_canonical_economic_digest(rec)
    if rec["result_digest"] != recomputed_res_digest:
        _fail("result_digest", recomputed_res_digest, rec["result_digest"])
    recomputed_rec_digest = _compute_record_integrity_digest(rec)
    if rec["record_integrity_digest"] != recomputed_rec_digest:
        _fail("record_integrity_digest", recomputed_rec_digest, rec["record_integrity_digest"])


def execute_single_job(job: RunJob, scenarios_cfg: dict[str, Any], strategy_params: dict[str, Any]) -> dict[str, Any]:
    """Execute one completely isolated simulation world on its own SQLite file (single writer)."""
    t0 = time.perf_counter()
    bp = _get_cached_world(
        preset=job.preset,
        shock_name=job.shock_name,
        master_seed=job.master_seed,
        scenarios_cfg=scenarios_cfg,
        market_mode=job.market_mode,
        env_name=job.env_name,
        target_buyer_id=job.target_buyer_id,
    )
    interv = bp.metadata.get("intervention") if isinstance(bp.metadata, dict) else None
    forced_overrides = dict(interv.get("forced_strategy_overrides", {})) if isinstance(interv, dict) else {}
    strategies: dict[str, Any] = {}
    for a in bp.agents:
        code = job.bg_buyer if a.side == "BUYER" else job.bg_seller
        if job.target_buyer_id and a.agent_id == job.target_buyer_id and job.target_buyer_strategy:
            code = job.target_buyer_strategy
        if job.target_seller_id and a.agent_id == job.target_seller_id and job.target_seller_strategy:
            code = job.target_seller_strategy
        if a.agent_id in forced_overrides:
            code = str(forced_overrides[a.agent_id])
        strategies[a.agent_id] = build_strategy(code)

    if job.keep_artifacts and job.artifact_dir:
        out_dir = Path(job.artifact_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        db_path = out_dir / "sim.db"
        for p_clean in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            if p_clean.exists():
                p_clean.unlink()
        eng = SimulationEngine(
            db_path=db_path,
            blueprint=bp,
            strategies=strategies,
            strategy_params=strategy_params,
            record_snapshots=True,
        )
        try:
            summary = eng.run_to_end()
            eng.export_jsonl_logs(out_dir)
            atomic_write_text(
                out_dir / "input_manifest.json",
                json.dumps(
                    {
                        "engine_version": ENGINE_VERSION,
                        "market_mode": bp.market_mode,
                        "env_name": job.env_name,
                        "run_key": job.run_key,
                        "preset": bp.preset,
                        "shock_name": bp.shock_name,
                        "master_seed": bp.master_seed,
                        "scenario_version": bp.scenario_version,
                        "input_digest": bp.input_digest,
                        "intervention": interv,
                        "strategy_map": summary["strategy_map"],
                        "agent_count": len(bp.agents),
                        "task_count": len(bp.tasks),
                        "shocks": [
                            {"shock_id": s.shock_id, "shock_name": s.shock_name, "trigger_at_s": s.trigger_at_s, "end_at_s": s.end_at_s, "summary": s.summary}
                            for s in bp.shocks
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
        finally:
            eng.close()
    else:
        with tempfile.TemporaryDirectory(prefix="tokenx_bt_") as td:
            eng = SimulationEngine(
                db_path=Path(td) / "sim.db",
                blueprint=bp,
                strategies=strategies,
                strategy_params=strategy_params,
                record_snapshots=False,
            )
            try:
                summary = eng.run_to_end()
            finally:
                eng.close()

    elapsed_s = round(time.perf_counter() - t0, 4)
    rec = {
        "progress_schema_version": PROGRESS_SCHEMA_VERSION,
        "engine_version": ENGINE_VERSION,
        "market_mode": summary["market_mode"],
        "scenario_version": summary["scenario_version"],
        "env_name": job.env_name,
        "start_time_s": summary["start_time_s"],
        "trade_end_s": summary["trade_end_s"],
        "consumption_end_s": summary["consumption_end_s"],
        "run_key": job.run_key,
        "experiment": job.experiment,
        "shock_name": job.shock_name,
        "master_seed": job.master_seed,
        "preset": job.preset,
        "arm_id": job.arm_id,
        "bg_buyer": job.bg_buyer,
        "bg_seller": job.bg_seller,
        "target_buyer_id": job.target_buyer_id,
        "target_buyer_strategy": job.target_buyer_strategy,
        "target_seller_id": job.target_seller_id,
        "target_seller_strategy": job.target_seller_strategy,
        "strategy_map": summary["strategy_map"],
        "input_digest": summary["input_digest"],
        "result_digest": summary["result_digest"],
        "welfare_fen": summary["welfare_fen"],
        "completed_task_value_fen": summary["completed_task_value_fen"],
        "friction_fen": summary["friction_fen"],
        "welfare_identity_ok": summary["welfare_identity_ok"],
        "conservation_ok": summary["conservation_ok"],
        "early_entry_violation_count": summary["early_entry_violation_count"],
        "terminal_drain": summary["terminal_drain"],
        "by_side": summary["by_side"],
        "market_metrics": summary["market_metrics"],
        "by_contract": summary["by_contract"],
        "consumption_window_split": summary["consumption_window_split"],
        "delivery_rates_4way": summary["delivery_rates_4way"],
        "retry_lot_outcomes": summary["retry_lot_outcomes"],
        "agents": summary["agents"],
        "lots": summary["lots"],
        "trades": summary["trades"],
        "trades_count": len(summary["trades"]),
        "markdown_events": summary["markdown_events"],
        "intraday_15m_bins": summary.get("intraday_15m_bins", []) if job.market_mode == "DYNAMIC" else [],
        "shock_window_activity": summary.get("shock_window_activity", {}) if job.market_mode == "DYNAMIC" else {},
        "opportunity_events": summary.get("opportunity_events", []) if job.market_mode == "DYNAMIC" else [],
        "order_intervals": summary.get("order_intervals", {}) if job.market_mode == "DYNAMIC" else {},
        "intervention_audit": summary.get("intervention_audit"),
        "timeline": summary["timeline"] if job.keep_artifacts else [],
        "elapsed_s": elapsed_s,
        "has_saved_artifacts": bool(job.keep_artifacts and job.artifact_dir),
    }
    rec["record_integrity_digest"] = _compute_record_integrity_digest(rec)
    return rec


def _worker_entry(args: tuple[RunJob, dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
    job, scenarios_cfg, strategy_params = args
    return execute_single_job(job, scenarios_cfg, strategy_params)


def paired_bootstrap_summary(
    pairs: list[dict[str, Any]],
    *,
    metric_key: str = "diff_fen",
    n_resamples: int = 2000,
    bootstrap_seed: int = 20261231,
    rate_label: str = "相对跑输率 (ΔU<0)",
    unified_v04_rule: bool = False,
) -> dict[str, Any]:
    """Fixed-seed paired bootstrap resampling over independent `seed` units (NEVER orders/agents!).

    Supports two exact deterministic rules:
      - legacy_v032_rule (unified_v04_rule=False): n_resamples=2000, substream(bootstrap_seed, ...), floor(0.025*(B-1)) / floor(0.975*(B-1)).
      - v04_unified_rule (unified_v04_rule=True):  sorted ascending by master_seed, random.Random(20261231), n_resamples=10000, 0-based [249]/[9749].
    """
    n = len(pairs)
    if n == 0:
        return {
            "n_seeds": 0,
            "mean": None,
            "median": None,
            "win_count": 0,
            "tie_count": 0,
            "loss_count": 0,
            "win_rate": None,
            "tie_rate": None,
            "underperform_rate": None,
            "loss_prob": None,
            "rate_label": rate_label,
            "p10": None,
            "worst_sample": None,
            "best_sample": None,
            "ci95_low": None,
            "ci95_high": None,
            "ci_crosses_zero": None,
            "n_resamples": n_resamples,
            "bootstrap_rule": "v04_unified_rule" if unified_v04_rule else "legacy_v032_rule",
            "small_sample_warning": True,
            "evidence_note": "无有效样本",
        }

    ordered_pairs = sorted(pairs, key=lambda r: int(r["master_seed"])) if unified_v04_rule else list(pairs)
    vals = [int(p[metric_key]) for p in ordered_pairs]
    sorted_vals = sorted(vals)
    mean_v = sum(vals) / n
    mid = n // 2
    med_v = float(sorted_vals[mid]) if n % 2 == 1 else (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0
    p10_idx = max(0, min(n - 1, int(math.floor(0.10 * (n - 1)))))
    p10_v = sorted_vals[p10_idx]

    wins = sum(1 for v in vals if v > 0)
    ties = sum(1 for v in vals if v == 0)
    losses = sum(1 for v in vals if v < 0)

    worst_row = min(ordered_pairs, key=lambda r: (int(r[metric_key]), int(r["master_seed"])))
    best_row = max(ordered_pairs, key=lambda r: (int(r[metric_key]), -int(r["master_seed"])))

    eff_resamples = 10000 if unified_v04_rule else int(n_resamples)
    rng = random.Random(20261231) if unified_v04_rule else substream(bootstrap_seed, "paired_bootstrap", metric_key, n)
    boot_means: list[float] = []
    for _ in range(eff_resamples):
        s = 0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        boot_means.append(s / n)
    boot_means.sort()
    if unified_v04_rule and eff_resamples == 10000:
        lo_idx, hi_idx = 249, 9749
        lo99_idx, hi99_idx = 49, 9949
        ci99_lo: float | None = round(boot_means[lo99_idx], 2)
        ci99_hi: float | None = round(boot_means[hi99_idx], 2)
    else:
        lo_idx = int(0.025 * (eff_resamples - 1))
        hi_idx = int(0.975 * (eff_resamples - 1))
        ci99_lo = None
        ci99_hi = None
    ci_lo = round(boot_means[lo_idx], 2)
    ci_hi = round(boot_means[hi_idx], 2)
    crosses_zero = (ci_lo <= 0.0 <= ci_hi)
    small_sample = n < 10

    if small_sample:
        note = f"样本量 n={n} 较少，仅展示逐 seed 差值与描述性结果，不作统计显著性推断（模拟数据）。"
    elif crosses_zero:
        note = f"95% 配对自助法置信区间 [{ci_lo}, {ci_hi}] 分跨零，当前模拟证据不足以确认单边稳定优势（模拟数据）。"
    elif ci_lo > 0:
        note = f"95% 配对自助法置信区间 [{ci_lo}, {ci_hi}] 分严格大于零（模拟数据，不得外推为真实收益保证）。"
    else:
        note = f"95% 配对自助法置信区间 [{ci_lo}, {ci_hi}] 分严格小于零（模拟数据，不得外推为真实收益保证）。"

    underperform = round(losses / n, 4)
    out_summary: dict[str, Any] = {
        "n_seeds": n,
        "mean": round(mean_v, 2),
        "median": round(med_v, 2),
        "win_count": wins,
        "tie_count": ties,
        "loss_count": losses,
        "win_rate": round(wins / n, 4),
        "tie_rate": round(ties / n, 4),
        "underperform_rate": underperform,
        "loss_prob": underperform,  # legacy alias: explicitly means relative underperform rate (ΔU < 0)
        "rate_label": rate_label,
        "p10": p10_v,
        "worst_sample": {
            "master_seed": worst_row["master_seed"],
            "agent_id": worst_row.get("agent_id"),
            "diff_fen": int(worst_row[metric_key]),
            "a_utility_fen": worst_row.get("a_utility_fen"),
            "b_utility_fen": worst_row.get("b_utility_fen"),
        },
        "best_sample": {
            "master_seed": best_row["master_seed"],
            "agent_id": best_row.get("agent_id"),
            "diff_fen": int(best_row[metric_key]),
            "a_utility_fen": best_row.get("a_utility_fen"),
            "b_utility_fen": best_row.get("b_utility_fen"),
        },
        "ci95_low": ci_lo,
        "ci95_high": ci_hi,
        "ci_crosses_zero": crosses_zero,
        "n_resamples": eff_resamples,
        "ci_indices_0_based": [lo_idx, hi_idx],
        "bootstrap_rule": "v04_unified_rule" if unified_v04_rule else "legacy_v032_rule",
        "small_sample_warning": small_sample,
        "evidence_note": note,
    }
    if ci99_lo is not None and ci99_hi is not None:
        out_summary["ci99_low"] = ci99_lo
        out_summary["ci99_high"] = ci99_hi
        out_summary["ci99_crosses_zero"] = (ci99_lo <= 0.0 <= ci99_hi)
        out_summary["ci99_indices_0_based"] = [49, 9949]
    return out_summary


def paired_bootstrap_5shock_mean(
    per_seed_rows: list[dict[str, Any]],
    *,
    n_shocks: int = 5,
    n_resamples: int = 10000,
) -> dict[str, Any]:
    """Confirmatory v0.4.1 primary test: 5-shock equal-weight mean d_s = sum_h diff_{s,h} / 5, resampled by seed."""
    ordered = sorted(per_seed_rows, key=lambda r: int(r["master_seed"]))
    n = len(ordered)
    if n == 0:
        return {"available": False, "n_seeds": 0}
    # Keep exact integer sums S_s = sum_h diff_{s,h}; divide by n_shocks only at output (zero intermediate rounding!)
    sums_int = [int(r["sum_diff_fen"]) for r in ordered]
    sorted_d = sorted(s / float(n_shocks) for s in sums_int)
    mean_v = sum(sums_int) / float(n_shocks * n)
    mid = n // 2
    med_v = sorted_d[mid] if n % 2 == 1 else (sorted_d[mid - 1] + sorted_d[mid]) / 2.0
    p10_idx = max(0, min(n - 1, int(math.floor(0.10 * (n - 1)))))
    p10_v = round(sorted_d[p10_idx], 2)

    wins = sum(1 for s in sums_int if s > 0)
    ties = sum(1 for s in sums_int if s == 0)
    losses = sum(1 for s in sums_int if s < 0)

    rng = random.Random(20261231)
    boot_means: list[float] = []
    denom = float(n_shocks * n)
    for _ in range(n_resamples):
        acc = 0
        for _ in range(n):
            acc += sums_int[rng.randrange(n)]
        boot_means.append(acc / denom)
    boot_means.sort()
    lo_idx, hi_idx = (249, 9749) if n_resamples == 10000 else (int(0.025 * (n_resamples - 1)), int(0.975 * (n_resamples - 1)))
    lo99_idx, hi99_idx = (49, 9949) if n_resamples == 10000 else (int(0.005 * (n_resamples - 1)), int(0.995 * (n_resamples - 1)))
    ci_lo = round(boot_means[lo_idx], 2)
    ci_hi = round(boot_means[hi_idx], 2)
    ci99_lo = round(boot_means[lo99_idx], 2)
    ci99_hi = round(boot_means[hi99_idx], 2)
    worst_r = min(ordered, key=lambda r: (int(r["sum_diff_fen"]), int(r["master_seed"])))
    best_r = max(ordered, key=lambda r: (int(r["sum_diff_fen"]), -int(r["master_seed"])))
    return {
        "available": True,
        "n_seeds": n,
        "n_shocks": n_shocks,
        "resampling_unit": "seed_cluster_5shocks",
        "equal_weight_disclaimer": "五情景等权为课程预设权重，不代表真实市场发生概率。",
        "mean": round(mean_v, 2),
        "median": round(med_v, 2),
        "p10": p10_v,
        "win_count": wins,
        "tie_count": ties,
        "loss_count": losses,
        "win_rate": round(wins / n, 4),
        "tie_rate": round(ties / n, 4),
        "underperform_rate": round(losses / n, 4),
        "ci95_low": ci_lo,
        "ci95_high": ci_hi,
        "ci_crosses_zero": (ci_lo <= 0.0 <= ci_hi),
        "ci99_low": ci99_lo,
        "ci99_high": ci99_hi,
        "ci99_crosses_zero": (ci99_lo <= 0.0 <= ci99_hi),
        "n_resamples": n_resamples,
        "ci_indices_0_based": [lo_idx, hi_idx],
        "ci99_indices_0_based": [lo99_idx, hi99_idx],
        "worst_sample": {
            "master_seed": int(worst_r["master_seed"]),
            "agent_id": worst_r.get("agent_id"),
            "mean_diff_fen": round(int(worst_r["sum_diff_fen"]) / float(n_shocks), 2),
            "sum_diff_fen": int(worst_r["sum_diff_fen"]),
        },
        "best_sample": {
            "master_seed": int(best_r["master_seed"]),
            "agent_id": best_r.get("agent_id"),
            "mean_diff_fen": round(int(best_r["sum_diff_fen"]) / float(n_shocks), 2),
            "sum_diff_fen": int(best_r["sum_diff_fen"]),
        },
        "per_seed": ordered,
    }


def independent_group_diff_bootstrap(
    group_a_rows: list[dict[str, Any]],
    group_b_rows: list[dict[str, Any]],
    *,
    metric_key: str = "diff_fen",
    n_resamples: int = 10000,
) -> dict[str, Any]:
    """Direct two-group difference bootstrap (mean(A) - mean(B)), resampling independently by world inside each group."""
    a_sorted = sorted(group_a_rows, key=lambda r: int(r["master_seed"]))
    b_sorted = sorted(group_b_rows, key=lambda r: int(r["master_seed"]))
    vals_a = [int(r[metric_key]) for r in a_sorted]
    vals_b = [int(r[metric_key]) for r in b_sorted]
    na, nb = len(vals_a), len(vals_b)
    if na == 0 or nb == 0:
        return {"available": False, "n_a": na, "n_b": nb}
    mean_a = sum(vals_a) / na
    mean_b = sum(vals_b) / nb
    obs_diff = mean_a - mean_b
    rng = random.Random(20261231)
    boot_diffs: list[float] = []
    for _ in range(n_resamples):
        sa = sum(vals_a[rng.randrange(na)] for _ in range(na)) / na
        sb = sum(vals_b[rng.randrange(nb)] for _ in range(nb)) / nb
        boot_diffs.append(sa - sb)
    boot_diffs.sort()
    lo_idx, hi_idx = (249, 9749) if n_resamples == 10000 else (int(0.025 * (n_resamples - 1)), int(0.975 * (n_resamples - 1)))
    ci_lo = round(boot_diffs[lo_idx], 2)
    ci_hi = round(boot_diffs[hi_idx], 2)
    return {
        "available": True,
        "n_a": na,
        "n_b": nb,
        "mean_a_fen": round(mean_a, 2),
        "mean_b_fen": round(mean_b, 2),
        "group_diff_fen": round(obs_diff, 2),
        "ci95_low": ci_lo,
        "ci95_high": ci_hi,
        "ci_crosses_zero": (ci_lo <= 0.0 <= ci_hi),
        "n_resamples": n_resamples,
        "ci_indices_0_based": [lo_idx, hi_idx],
    }


def _agent_row(run_res: dict[str, Any], agent_id: str) -> dict[str, Any]:
    for a in run_res["agents"]:
        if a["agent_id"] == agent_id:
            return a
    raise KeyError(f"Agent {agent_id} not found in run {run_res['run_key']}")


def build_experiment_jobs(
    *,
    mode: str,
    preset: str,
    shocks: list[str],
    seeds: list[int],
    experiments: list[str],
    include_ablations: bool,
    out_dir: Path,
    scenarios_cfg: dict[str, Any],
    market_mode: str = "LEGACY",
) -> tuple[list[RunJob], dict[tuple[str, int], tuple[str, str]]]:
    """Plan deduplicated RunJobs sharing reference B2+S2 worlds across single-agent and market-wide arms."""
    jobs_by_key: dict[str, RunJob] = {}
    targets_by_shock_seed: dict[tuple[str, int], tuple[str, str]] = {}
    mm = str(market_mode or "LEGACY").strip().upper()

    sample_seed = seeds[0] if seeds else None
    sample_shock = shocks[0] if shocks else None

    # Group D: 36 jobs per seed across 8 exogenous environments (unambiguous env__shock__s<seed>__<arm> keys!)
    if "group_d_36job" in experiments or "group_e_9job" in experiments:
        env_specs = GROUP_E_ENV_SPECS if "group_e_9job" in experiments else GROUP_D_ENV_SPECS
        is_e = "group_e_9job" in experiments
        for seed in seeds:
            tb, ts = select_target_agents(preset, seed, scenarios_cfg, market_mode=mm)
            for env_name, env_shock, arm_specs in env_specs:
                targets_by_shock_seed[(env_shock, seed)] = (tb, ts)
                is_rep_d = (
                    seed == sample_seed
                    and env_name in ("D0_BASE", "D3_ULTRASHORT", "D4_DELAY_SELLER_RETURN")
                )
                for arm_id, exp_kind, bg_b, bg_s, tb_st, ts_st in arm_specs:
                    rkey = f"{env_name}__{env_shock}__s{seed}__{arm_id}"
                    if rkey in jobs_by_key:
                        continue
                    keep_a = bool(
                        is_rep_d
                        and (
                            arm_id in ("SS_S4", "MW_B4_1H_S4", "MW_B4_S3", "SB_B4_S4")
                            if is_e
                            else arm_id in ("REF_B2_S2", "SB_B4", "MW_B4_S4")
                        )
                    )
                    jobs_by_key[rkey] = RunJob(
                        run_key=rkey,
                        experiment=exp_kind,
                        shock_name=env_shock,
                        master_seed=seed,
                        preset=preset,
                        arm_id=arm_id,
                        bg_buyer=bg_b,
                        bg_seller=bg_s,
                        target_buyer_id=(tb if tb_st else None),
                        target_buyer_strategy=tb_st,
                        target_seller_id=(ts if ts_st else None),
                        target_seller_strategy=ts_st,
                        keep_artifacts=keep_a,
                        artifact_dir=(str(out_dir / "samples" / rkey) if keep_a else None),
                        market_mode=mm,
                        env_name=env_name,
                    )
        return list(jobs_by_key.values()), targets_by_shock_seed

    for shock in shocks:
        for seed in seeds:
            tb, ts = select_target_agents(preset, seed, scenarios_cfg, market_mode=mm)
            targets_by_shock_seed[(shock, seed)] = (tb, ts)

            def add_job(
                arm_id: str,
                experiment: str,
                bg_b: str,
                bg_s: str,
                tb_id: str | None = None,
                tb_st: str | None = None,
                ts_id: str | None = None,
                ts_st: str | None = None,
                rep_sample: bool = False,
                env_name: str = "",
            ) -> None:
                rkey = f"{env_name}__{shock}__s{seed}__{arm_id}" if env_name else f"{shock}__s{seed}__{arm_id}"
                if rkey in jobs_by_key:
                    return
                art_dir = str(out_dir / "samples" / rkey) if rep_sample else None
                jobs_by_key[rkey] = RunJob(
                    run_key=rkey,
                    experiment=experiment,
                    shock_name=shock,
                    master_seed=seed,
                    preset=preset,
                    arm_id=arm_id,
                    bg_buyer=bg_b,
                    bg_seller=bg_s,
                    target_buyer_id=tb_id,
                    target_buyer_strategy=tb_st,
                    target_seller_id=ts_id,
                    target_seller_strategy=ts_st,
                    keep_artifacts=rep_sample,
                    artifact_dir=art_dir,
                    market_mode=mm,
                    env_name=env_name,
                )

            is_rep = (seed == sample_seed and shock == sample_shock)

            # Group B: 5 supplemental ablation arms (reuses Group A dynamic_val for R/B4/STATIC/B4_2H/M)
            if "group_b_5arm" in experiments:
                for bcode in GROUP_B_SINGLE_BUYER_CODES:
                    add_job(f"SB_{bcode}", "single_buyer", "B2", "S2", tb_id=tb, tb_st=bcode, rep_sample=(is_rep and bcode in ("B4_PRIOR_ONLY", "B4_HOLD_RATE")))
                add_job("MW_B4_2H_S4", "market_wide", "B4_2H", "S4", rep_sample=is_rep)
                continue

            # Group C: 10 arms across 5 shocks on brand-new OOS 4001..4120
            if "group_c_10arm" in experiments:
                for arm_id, exp_kind, bg_b, bg_s, tb_st, ts_st in GROUP_C_ARMS:
                    add_job(
                        arm_id,
                        exp_kind,
                        bg_b,
                        bg_s,
                        tb_id=(tb if tb_st else None),
                        tb_st=tb_st,
                        ts_id=(ts if ts_st else None),
                        ts_st=ts_st,
                        rep_sample=(is_rep and arm_id in ("REF_B2_S2", "SB_B4", "MW_B4_S4")),
                    )
                continue

            # Standalone B1_4H 30-run batch (strictly 1 arm per seed!)
            if "b1_4h_only" in experiments:
                add_job("SB_B1_4H", "single_buyer", "B2", "S2", tb_id=tb, tb_st="B1_4H", rep_sample=is_rep)
                continue

            # LEGACY 4-arm 2001..2120 batch (REF_B2_S2, SB_B1, SB_B1_4H, SB_B3)
            if "legacy_4arm" in experiments:
                add_job("REF_B2_S2", "reference", "B2", "S2", rep_sample=is_rep)
                add_job("SB_B1", "single_buyer", "B2", "S2", tb_id=tb, tb_st="B1", rep_sample=is_rep)
                add_job("SB_B1_4H", "single_buyer", "B2", "S2", tb_id=tb, tb_st="B1_4H", rep_sample=is_rep)
                add_job("SB_B3", "single_buyer", "B2", "S2", tb_id=tb, tb_st="B3", rep_sample=is_rep)
                continue

            # DYNAMIC 17-arm complete matrix (7 market-wide incl. shared R + 6 single-buyer + 4 single-seller)
            if "dynamic_17" in experiments:
                add_job("REF_B2_S2", "reference", "B2", "S2", rep_sample=is_rep)
                for mw_arm, mb, ms in DYNAMIC_MARKET_WIDE_ARMS:
                    if mw_arm == "MW_B2_S2":
                        continue  # Shared with REF_B2_S2!
                    add_job(mw_arm, "market_wide", mb, ms, rep_sample=(is_rep and mw_arm in ("MW_B0_S0", "MW_B4_S4")))
                for bcode in DYNAMIC_SINGLE_BUYER_CODES:
                    add_job(f"SB_{bcode}", "single_buyer", "B2", "S2", tb_id=tb, tb_st=bcode, rep_sample=(is_rep and bcode in ("B4", "B4_STATIC")))
                for scode in DYNAMIC_SINGLE_SELLER_CODES:
                    add_job(f"SS_{scode}", "single_seller", "B2", "S2", ts_id=ts, ts_st=scode, rep_sample=(is_rep and scode in ("S4", "S4_NOBOOK")))
                continue

            # Reference world B2+S2 (shared across LEGACY single_buyer, single_seller, market_wide, primary)
            add_job("REF_B2_S2", "reference", "B2", "S2", rep_sample=is_rep)

            if "primary" in experiments:
                add_job("SB_B0", "single_buyer", "B2", "S2", tb_id=tb, tb_st="B0")
                add_job("SB_B1", "single_buyer", "B2", "S2", tb_id=tb, tb_st="B1", rep_sample=is_rep)

            if "single_buyer" in experiments:
                for bcode in ("B0", "B1", "B3"):
                    add_job(f"SB_{bcode}", "single_buyer", "B2", "S2", tb_id=tb, tb_st=bcode, rep_sample=(is_rep and bcode in ("B1", "B3")))
                if include_ablations:
                    add_job("SB_B3_L0", "single_buyer", "B2", "S2", tb_id=tb, tb_st="B3_L0")

            if "single_seller" in experiments:
                for scode in ("S0", "S1", "S3"):
                    add_job(f"SS_{scode}", "single_seller", "B2", "S2", ts_id=ts, ts_st=scode, rep_sample=(is_rep and scode in ("S0", "S3")))
                if include_ablations:
                    add_job("SS_S2_D60", "single_seller", "B2", "S2", ts_id=ts, ts_st="S2_D60")

            if "market_wide" in experiments:
                for mw_arm, mb, ms in MARKET_WIDE_ARMS:
                    if mw_arm == "MW_B2_S2":
                        continue  # Shared with REF_B2_S2!
                    add_job(mw_arm, "market_wide", mb, ms, rep_sample=(is_rep and mw_arm in ("MW_B0_S0", "MW_B3_S3")))

    return list(jobs_by_key.values()), targets_by_shock_seed


def validate_batch_resume_readonly(
    *,
    mode: str,
    out_dir: str | Path,
    preset: str = "standard",
    shocks: list[str] | None = None,
    seeds: list[int] | None = None,
    experiments: list[str] | None = None,
    include_ablations: bool = False,
    bootstrap_resamples: int | None = None,
    scenarios_cfg: dict[str, Any] | None = None,
    strategy_params: dict[str, Any] | None = None,
    market_mode: str | None = None,
    require_completed: bool = False,
) -> dict[str, Any]:
    """Strictly read-only preflight validation of a batch checkpoint BEFORE writing a single byte to disk."""
    if market_mode is None:
        eff_market_mode = "DYNAMIC" if (mode.startswith("dynamic") or mode.startswith("group_")) else "LEGACY"
    else:
        eff_market_mode = str(market_mode).strip().upper()

    sc_cfg = scenarios_cfg or load_scenarios_config(eff_market_mode)
    sp_cfg = strategy_params or load_strategy_params(eff_market_mode)
    use_v04_bootstrap = eff_market_mode == "DYNAMIC" or mode in ("legacy_base_2001_2120",)
    eff_bootstrap = int(bootstrap_resamples) if bootstrap_resamples is not None else (10000 if use_v04_bootstrap else 2000)

    if shocks is None:
        if mode in ("primary", "legacy_b1_4h", "legacy_base_2001_2120", "dynamic_val", "group_b_ablation", "group_e_supplement"):
            shocks = ["BASE"]
        elif mode in ("group_d_shift", "quick", "dynamic_quick"):
            shocks = ["BASE", "SELLER_RETURN"]
        else:
            shocks = list(ALL_SHOCKS)
    if seeds is None:
        if mode in ("quick", "dynamic_quick"):
            seeds = list(sp_cfg.get("dev_seeds", [7, 11, 23]))
        elif mode == "legacy_base_2001_2120":
            seeds = list(range(2001, 2121))
        elif mode in ("dynamic_val", "group_b_ablation"):
            s0 = int(sp_cfg.get("validation_seeds_start", 3001))
            cnt = int(sp_cfg.get("validation_seeds_count", 120))
            seeds = list(range(s0, s0 + cnt))
        elif mode == "group_c_oos":
            seeds = list(range(4001, 4121))
        elif mode in ("group_d_shift", "group_e_supplement"):
            seeds = list(range(5001, 5065))
        else:
            s0 = int(sp_cfg.get("eval_seeds_start", 1001))
            cnt = int(sp_cfg.get("eval_seeds_count", 30))
            seeds = list(range(s0, s0 + cnt))
    if experiments is None:
        if mode == "primary":
            experiments = ["primary"]
        elif mode == "legacy_b1_4h":
            experiments = ["b1_4h_only"]
        elif mode == "legacy_base_2001_2120":
            experiments = ["legacy_4arm"]
        elif mode == "group_b_ablation":
            experiments = ["group_b_5arm"]
        elif mode == "group_c_oos":
            experiments = ["group_c_10arm"]
        elif mode == "group_d_shift":
            experiments = ["group_d_36job"]
        elif mode == "group_e_supplement":
            experiments = ["group_e_9job"]
        elif mode in ("dynamic_quick", "dynamic_full", "dynamic_val") or eff_market_mode == "DYNAMIC":
            experiments = ["dynamic_17"]
        else:
            experiments = ["single_buyer", "single_seller", "market_wide"]

    out_path = Path(out_dir)
    progress_file = out_path / "progress.json"
    if not progress_file.exists():
        raise ValueError(f"指定了 --resume 但未找到可信断点文件 {progress_file}，拒绝将目录当作全新批次执行")
    try:
        saved = _strict_json_loads(progress_file.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"断点检查点 {progress_file} 损坏、含重复键或非有限值，拒绝续跑（原目录已完整保留）：{exc}") from exc
    if not isinstance(saved, dict):
        raise ValueError(f"{progress_file} 根节点必须为 JSON 对象（原目录已完整保留）")

    code_fingerprint = compute_code_fingerprint()
    economic_config_payload = {
        "engine_version": ENGINE_VERSION,
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "progress_schema_version": PROGRESS_SCHEMA_VERSION,
        "market_mode": eff_market_mode,
        "mode": mode,
        "preset": preset,
        "shocks": list(shocks),
        "seeds": list(seeds),
        "experiments": list(experiments),
        "include_ablations": bool(include_ablations),
        "bootstrap_resamples": eff_bootstrap,
        "bootstrap_rule": "v04_unified_rule" if use_v04_bootstrap else "legacy_v032_rule",
        "scenario_version": sc_cfg.get("config_version", "sim-scenarios-v1.0"),
        "strategy_params_version": sp_cfg.get("params_version", "strategy-params-v1.0-frozen"),
        "scenarios_config": sc_cfg,
        "strategy_params": sp_cfg,
    }
    config_digest = canonical_sha256(economic_config_payload)
    jobs, _ = build_experiment_jobs(
        mode=mode,
        preset=preset,
        shocks=shocks,
        seeds=seeds,
        experiments=experiments,
        include_ablations=include_ablations,
        out_dir=out_path,
        scenarios_cfg=sc_cfg,
        market_mode=eff_market_mode,
    )
    planned_keys = sorted(j.run_key for j in jobs)
    jobs_by_key = {j.run_key: j for j in jobs}

    mismatches: list[str] = []
    if saved.get("progress_schema_version") != PROGRESS_SCHEMA_VERSION:
        mismatches.append(
            f"progress_schema_version: expected={PROGRESS_SCHEMA_VERSION!r}, actual={saved.get('progress_schema_version')!r} "
            "(旧版本断点禁止跨版本静默续跑)"
        )
    if saved.get("engine_version") != ENGINE_VERSION:
        mismatches.append(f"engine_version: expected={ENGINE_VERSION!r}, actual={saved.get('engine_version')!r}")
    if saved.get("code_fingerprint") != code_fingerprint:
        mismatches.append(f"code_fingerprint: expected={code_fingerprint}, actual={saved.get('code_fingerprint')}")
    if saved.get("config_digest") != config_digest:
        mismatches.append(f"config_digest: expected={config_digest}, actual={saved.get('config_digest')}")
    if saved.get("planned_run_keys") != planned_keys:
        mismatches.append(f"planned_run_keys: expected_len={len(planned_keys)}, actual_len={len(saved.get('planned_run_keys') or [])}")
    if saved.get("total_jobs") != len(planned_keys):
        mismatches.append(f"total_jobs: expected={len(planned_keys)}, actual={saved.get('total_jobs')!r}")
    if mismatches:
        raise ValueError(f"断点校验失败 [{progress_file}]（原目录已完整保留）：{'; '.join(mismatches)}")

    raw_completed = saved.get("completed_runs")
    raw_failed = saved.get("failed_runs", {})
    if not isinstance(raw_completed, dict) or not isinstance(raw_failed, dict):
        raise ValueError(f"{progress_file} 缺少有效的 completed_runs / failed_runs 字典")
    if saved.get("completed_count") != len(raw_completed) or saved.get("failed_count") != len(raw_failed):
        raise ValueError(f"{progress_file} 计数与记录条数冲突（原目录已完整保留）")
    overlap_cf = sorted(set(raw_completed.keys()) & set(raw_failed.keys()))
    if overlap_cf:
        raise ValueError(f"{progress_file} completed_runs 与 failed_runs 键重叠: {overlap_cf[:5]}")
    planned_set_check = set(planned_keys)
    if set(raw_completed.keys()) - planned_set_check or set(raw_failed.keys()) - planned_set_check:
        raise ValueError(f"{progress_file} 存在未知运行键（原目录已完整保留）")

    for rk, rec in raw_completed.items():
        job_obj = jobs_by_key[rk]
        bp_exp = _get_cached_world(
            preset=job_obj.preset,
            shock_name=job_obj.shock_name,
            master_seed=int(job_obj.master_seed),
            scenarios_cfg=sc_cfg,
            market_mode=eff_market_mode,
            env_name=job_obj.env_name,
            target_buyer_id=job_obj.target_buyer_id,
        )
        _validate_resumed_run_record(rk, rec, job_obj, bp_exp)

    if require_completed:
        if len(raw_completed) != len(planned_keys) or len(raw_failed) != 0:
            raise ValueError(
                f"批次 {out_path.name} 标记为已完成，但断点记录残缺: completed={len(raw_completed)}/{len(planned_keys)}, failed={len(raw_failed)}"
            )
        mf_path = out_path / "manifest.json"
        if not mf_path.exists():
            raise ValueError(f"批次 {out_path.name} 缺少 manifest.json，不可视作已完成")
        mf = _strict_json_loads(mf_path.read_text(encoding="utf-8"))
        if (
            mf.get("code_fingerprint") != code_fingerprint
            or mf.get("config_digest") != config_digest
            or mf.get("completed_jobs") != len(planned_keys)
            or mf.get("validation_ok") is not True
        ):
            raise ValueError(f"批次 {out_path.name} 的 manifest.json 与冻结计划或校验状态不符")
        for req_f in mf.get("files", []):
            if not (out_path / req_f).exists():
                raise ValueError(f"批次 {out_path.name} 缺少声明文件 {req_f}")

    return {
        "total_jobs": len(planned_keys),
        "completed_count": len(raw_completed),
        "failed_count": len(raw_failed),
        "config_digest": config_digest,
        "code_fingerprint": code_fingerprint,
        "planned_run_keys": planned_keys,
    }


def run_backtest_batch(
    *,
    batch_id: str,
    mode: str,
    out_dir: str | Path,
    preset: str = "standard",
    shocks: list[str] | None = None,
    seeds: list[int] | None = None,
    experiments: list[str] | None = None,
    include_ablations: bool = False,
    max_workers: int = 4,
    resume: bool = False,
    bootstrap_resamples: int | None = None,
    scenarios_cfg: dict[str, Any] | None = None,
    strategy_params: dict[str, Any] | None = None,
    market_mode: str | None = None,
    allow_overwrite: bool = True,
) -> dict[str, Any]:
    """Run a code-fingerprinted, atomically checkpointed paired backtest batch with strict integrity guards."""
    from tokenx.c2c.sim.report import render_backtest_markdown

    t_start = time.perf_counter()
    if market_mode is None:
        eff_market_mode = "DYNAMIC" if (mode.startswith("dynamic") or mode.startswith("group_")) else "LEGACY"
    else:
        eff_market_mode = str(market_mode).strip().upper()

    scenarios_cfg = scenarios_cfg or load_scenarios_config(eff_market_mode)
    strategy_params = strategy_params or load_strategy_params(eff_market_mode)
    use_v04_bootstrap = eff_market_mode == "DYNAMIC" or mode in ("legacy_base_2001_2120",)
    eff_bootstrap = int(bootstrap_resamples) if bootstrap_resamples is not None else (10000 if use_v04_bootstrap else 2000)

    if shocks is None:
        if mode in ("primary", "legacy_b1_4h", "legacy_base_2001_2120", "dynamic_val", "group_b_ablation", "group_e_supplement"):
            shocks = ["BASE"]
        elif mode == "group_d_shift":
            shocks = ["BASE", "SELLER_RETURN"]
        elif mode in ("quick", "dynamic_quick"):
            shocks = ["BASE", "SELLER_RETURN"]
        else:
            shocks = list(ALL_SHOCKS)
    if seeds is None:
        if mode in ("quick", "dynamic_quick"):
            seeds = list(strategy_params.get("dev_seeds", [7, 11, 23]))
        elif mode == "legacy_base_2001_2120":
            seeds = list(range(2001, 2121))
        elif mode in ("dynamic_val", "group_b_ablation"):
            s0 = int(strategy_params.get("validation_seeds_start", 3001))
            cnt = int(strategy_params.get("validation_seeds_count", 120))
            seeds = list(range(s0, s0 + cnt))
        elif mode == "group_c_oos":
            seeds = list(range(4001, 4121))
        elif mode in ("group_d_shift", "group_e_supplement"):
            seeds = list(range(5001, 5065))
        else:
            s0 = int(strategy_params.get("eval_seeds_start", 1001))
            cnt = int(strategy_params.get("eval_seeds_count", 30))
            seeds = list(range(s0, s0 + cnt))
    if experiments is None:
        if mode == "primary":
            experiments = ["primary"]
        elif mode == "legacy_b1_4h":
            experiments = ["b1_4h_only"]
        elif mode == "legacy_base_2001_2120":
            experiments = ["legacy_4arm"]
        elif mode == "group_b_ablation":
            experiments = ["group_b_5arm"]
        elif mode == "group_c_oos":
            experiments = ["group_c_10arm"]
        elif mode == "group_d_shift":
            experiments = ["group_d_36job"]
        elif mode == "group_e_supplement":
            experiments = ["group_e_9job"]
        elif mode in ("dynamic_quick", "dynamic_full", "dynamic_val") or eff_market_mode == "DYNAMIC":
            experiments = ["dynamic_17"]
        else:
            experiments = ["single_buyer", "single_seller", "market_wide"]

    # Reject duplicate seeds, duplicate shocks, or duplicate experiments (prevents false sample expansion!)
    if len(seeds) == 0:
        raise ValueError("seeds 不能为空")
    if len(set(seeds)) != len(seeds):
        raise ValueError(f"检测到重复种子（禁止虚假扩张样本）：{seeds}")
    if len(set(shocks)) != len(shocks):
        raise ValueError(f"检测到重复冲击场景：{shocks}")
    if len(set(experiments)) != len(experiments):
        raise ValueError(f"检测到重复实验组合：{experiments}")
    for sh in shocks:
        if sh not in scenarios_cfg["shocks"]:
            raise ValueError(f"未知冲击场景: {sh}")
    if preset not in scenarios_cfg["presets"]:
        raise ValueError(f"未知市场规模预设: {preset}")

    out_path = Path(out_dir)

    code_fingerprint = compute_code_fingerprint()
    git_info = get_git_status_info()

    # Pure economic config snapshot (excludes batch_id, output path, wall-clock, worker count!)
    economic_config_payload = {
        "engine_version": ENGINE_VERSION,
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "progress_schema_version": PROGRESS_SCHEMA_VERSION,
        "market_mode": eff_market_mode,
        "mode": mode,
        "preset": preset,
        "shocks": list(shocks),
        "seeds": list(seeds),
        "experiments": list(experiments),
        "include_ablations": bool(include_ablations),
        "bootstrap_resamples": eff_bootstrap,
        "bootstrap_rule": "v04_unified_rule" if use_v04_bootstrap else "legacy_v032_rule",
        "scenario_version": scenarios_cfg.get("config_version", "sim-scenarios-v1.0"),
        "strategy_params_version": strategy_params.get("params_version", "strategy-params-v1.0-frozen"),
        "scenarios_config": scenarios_cfg,
        "strategy_params": strategy_params,
    }
    config_digest = canonical_sha256(economic_config_payload)
    config_snapshot = {"batch_id": batch_id, **economic_config_payload}

    jobs, targets_by_shock_seed = build_experiment_jobs(
        mode=mode,
        preset=preset,
        shocks=shocks,
        seeds=seeds,
        experiments=experiments,
        include_ablations=include_ablations,
        out_dir=out_path,
        scenarios_cfg=scenarios_cfg,
        market_mode=eff_market_mode,
    )
    planned_keys = sorted(j.run_key for j in jobs)

    progress_file = out_path / "progress.json"
    results_by_key: dict[str, dict[str, Any]] = {}
    failed_runs: dict[str, str] = {}
    jobs_by_key = {j.run_key: j for j in jobs}

    # STRICT READ-ONLY --resume GUARD: validate EVERYTHING BEFORE creating/writing ANY file on disk!
    if not resume and not allow_overwrite and out_path.exists():
        existing_items = [p.name for p in out_path.iterdir() if not p.name.startswith(".")]
        if existing_items:
            raise ValueError(
                f"目标批次目录 {out_path} 非空（含 {existing_items[:5]}），正常新跑禁止覆盖已有产物；如需续跑请显式使用 --resume"
            )
    if resume:
        if not progress_file.exists():
            raise ValueError(
                f"指定了 --resume 但未找到可信断点文件 {progress_file}，拒绝将目录当作全新批次执行"
            )
        try:
            saved = _strict_json_loads(progress_file.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"断点检查点 {progress_file} 损坏、含重复键或非有限值，拒绝续跑（原目录已完整保留）：{exc}") from exc

        if not isinstance(saved, dict):
            raise ValueError(f"{progress_file} 根节点必须为 JSON 对象（原目录已完整保留）")

        mismatches: list[str] = []
        if saved.get("progress_schema_version") != PROGRESS_SCHEMA_VERSION:
            mismatches.append(
                f"progress_schema_version: expected={PROGRESS_SCHEMA_VERSION!r}, actual={saved.get('progress_schema_version')!r} "
                "(旧版本断点缺少 v0.4.1 动态完整性字段，拒绝直接续跑)"
            )
        if saved.get("engine_version") != ENGINE_VERSION:
            mismatches.append(f"engine_version: expected={ENGINE_VERSION!r}, actual={saved.get('engine_version')!r}")
        if saved.get("code_fingerprint") != code_fingerprint:
            mismatches.append(f"code_fingerprint: expected={code_fingerprint}, actual={saved.get('code_fingerprint')}")
        if saved.get("config_digest") != config_digest:
            mismatches.append(f"config_digest: expected={config_digest}, actual={saved.get('config_digest')}")
        if saved.get("planned_run_keys") != planned_keys:
            mismatches.append(f"planned_run_keys: expected_len={len(planned_keys)}, actual_len={len(saved.get('planned_run_keys') or [])}")
        if saved.get("total_jobs") != len(planned_keys):
            mismatches.append(f"total_jobs: expected={len(planned_keys)}, actual={saved.get('total_jobs')!r}")
        if mismatches:
            raise ValueError(
                f"断点校验失败 [{progress_file}]，禁止混用不同版本/代码/配置的新旧结果（原目录已完整保留）：{'; '.join(mismatches)}"
            )

        raw_completed = saved.get("completed_runs")
        if not isinstance(raw_completed, dict):
            raise ValueError(f"{progress_file} 缺少有效的 completed_runs 字典")
        raw_failed = saved.get("failed_runs", {})
        if not isinstance(raw_failed, dict):
            raise ValueError(f"{progress_file} 的 failed_runs 必须为字典")
        if saved.get("completed_count") != len(raw_completed):
            raise ValueError(
                f"{progress_file} 字段 completed_count 与实际记录冲突: expected={len(raw_completed)}, actual={saved.get('completed_count')!r}"
            )
        if saved.get("failed_count") != len(raw_failed):
            raise ValueError(
                f"{progress_file} 字段 failed_count 与实际记录冲突: expected={len(raw_failed)}, actual={saved.get('failed_count')!r}"
            )
        overlap_cf = sorted(set(raw_completed.keys()) & set(raw_failed.keys()))
        if overlap_cf:
            raise ValueError(f"{progress_file} 存在同时出现在 completed_runs 与 failed_runs 的运行键: {overlap_cf[:5]}")

        planned_set_check = set(planned_keys)
        unknown_completed = sorted(set(raw_completed.keys()) - planned_set_check)
        if unknown_completed:
            raise ValueError(f"{progress_file} 存在未知或跨世界错位运行键（原目录已完整保留）：{unknown_completed[:5]}")
        unknown_failed = sorted(set(raw_failed.keys()) - planned_set_check)
        if unknown_failed:
            raise ValueError(f"{progress_file}.failed_runs 存在未知运行键（原目录已完整保留）：{unknown_failed[:5]}")

        # Deeply validate EVERY saved completed run against independently generated world blueprint & economic/dynamic identities!
        for rk, rec in raw_completed.items():
            job_obj = jobs_by_key[rk]
            bp_exp = _get_cached_world(
                preset=job_obj.preset,
                shock_name=job_obj.shock_name,
                master_seed=int(job_obj.master_seed),
                scenarios_cfg=scenarios_cfg,
                market_mode=eff_market_mode,
                env_name=job_obj.env_name,
                target_buyer_id=job_obj.target_buyer_id,
            )
            _validate_resumed_run_record(rk, rec, job_obj, bp_exp)

        results_by_key = dict(raw_completed)
        failed_runs = dict(raw_failed)

    out_path.mkdir(parents=True, exist_ok=True)
    pending_jobs = [j for j in jobs if j.run_key not in results_by_key]

    def _save_progress() -> None:
        atomic_write_text(
            progress_file,
            json.dumps(
                {
                    "batch_id": batch_id,
                    "progress_schema_version": PROGRESS_SCHEMA_VERSION,
                    "engine_version": ENGINE_VERSION,
                    "code_fingerprint": code_fingerprint,
                    "config_digest": config_digest,
                    "planned_run_keys": planned_keys,
                    "total_jobs": len(jobs),
                    "completed_count": len(results_by_key),
                    "failed_count": len(failed_runs),
                    "completed_runs": results_by_key,
                    "failed_runs": failed_runs,
                },
                ensure_ascii=False,
            ),
        )

    workers = max(1, min(int(max_workers), len(pending_jobs) or 1))
    save_every = max(25, len(pending_jobs) // 25) if len(pending_jobs) > 250 else 25
    if pending_jobs:
        if workers == 1:
            for idx, job in enumerate(pending_jobs, 1):
                try:
                    results_by_key[job.run_key] = execute_single_job(job, scenarios_cfg, strategy_params)
                    failed_runs.pop(job.run_key, None)
                except Exception as exc:
                    failed_runs[job.run_key] = f"{type(exc).__name__}: {exc}"
                if idx % save_every == 0 or idx == len(pending_jobs):
                    _save_progress()
        else:
            with ProcessPoolExecutor(max_workers=workers) as ex:
                fut_map = {
                    ex.submit(_worker_entry, (job, scenarios_cfg, strategy_params)): job
                    for job in pending_jobs
                }
                done_cnt = 0
                for fut in as_completed(fut_map):
                    job = fut_map[fut]
                    try:
                        results_by_key[job.run_key] = fut.result()
                        failed_runs.pop(job.run_key, None)
                    except Exception as exc:
                        failed_runs[job.run_key] = f"{type(exc).__name__}: {exc}"
                    done_cnt += 1
                    if done_cnt % save_every == 0 or done_cnt == len(pending_jobs):
                        _save_progress()
    else:
        _save_progress()

    # Strict key-set, failure, early-entry, and conservation verification
    planned_set = set(planned_keys)
    completed_set = set(results_by_key.keys())
    missing_keys = sorted(planned_set - completed_set)
    extra_keys = sorted(completed_set - planned_set)
    early_entry_total = sum(int(r.get("early_entry_violation_count", 0)) for r in results_by_key.values())
    conservation_failures = sorted(k for k, r in results_by_key.items() if not r.get("conservation_ok"))
    welfare_failures = sorted(k for k, r in results_by_key.items() if not r.get("welfare_identity_ok"))

    validation_errors: list[str] = []
    if failed_runs:
        validation_errors.append(f"存在 {len(failed_runs)} 轮失败仿真")
    if missing_keys:
        validation_errors.append(f"存在 {len(missing_keys)} 个计划缺项")
    if extra_keys:
        validation_errors.append(f"存在 {len(extra_keys)} 个多余运行键")
    if early_entry_total > 0:
        validation_errors.append(f"检测到 {early_entry_total} 次早于入场时间的交易违规")
    if conservation_failures:
        validation_errors.append(f"守恒核验失败: {conservation_failures[:5]}")
    if welfare_failures:
        validation_errors.append(f"福利恒等式失败: {welfare_failures[:5]}")
    validation_ok = len(validation_errors) == 0

    summary = _aggregate_batch_results(
        batch_id=batch_id,
        mode=mode,
        market_mode=eff_market_mode,
        preset=preset,
        shocks=shocks,
        seeds=seeds,
        experiments=experiments,
        include_ablations=include_ablations,
        targets_by_shock_seed=targets_by_shock_seed,
        results_by_key=results_by_key,
        failed_runs=failed_runs,
        missing_keys=missing_keys,
        early_entry_violation_total=early_entry_total,
        validation_ok=validation_ok,
        validation_errors=validation_errors,
        bootstrap_resamples=eff_bootstrap,
        unified_v04_bootstrap=use_v04_bootstrap,
        config_digest=config_digest,
        code_fingerprint=code_fingerprint,
        git_info=git_info,
        elapsed_total_s=round(time.perf_counter() - t_start, 3),
        scenarios_cfg=scenarios_cfg,
        strategy_params=strategy_params,
    )

    # Atomic writes for all batch artifacts (ZERO partial files, ZERO machine paths!)
    atomic_write_text(out_path / "config_snapshot.json", json.dumps(config_snapshot, ensure_ascii=False, indent=2))
    atomic_write_text(out_path / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2))

    _write_runs_csv(out_path / "runs.csv", jobs, results_by_key)
    _write_agents_csv(out_path / "agents.csv", jobs, results_by_key)
    _write_lots_csv(out_path / "lots.csv", jobs, results_by_key)
    _write_trades_csv(out_path / "trades.csv", jobs, results_by_key)
    _write_markdown_events_csv(out_path / "markdown_events.csv", jobs, results_by_key)
    _write_paired_diffs_csv(out_path / "paired_diffs.csv", summary["paired_rows"])

    manifest_files = [
        "manifest.json",
        "config_snapshot.json",
        "progress.json",
        "runs.csv",
        "agents.csv",
        "lots.csv",
        "trades.csv",
        "markdown_events.csv",
        "paired_diffs.csv",
        "summary.json",
        "report.md",
    ]
    if eff_market_mode == "DYNAMIC":
        _write_intraday_15m_csv(out_path / "intraday_15m.csv", jobs, results_by_key)
        _write_shock_windows_csv(out_path / "shock_windows.csv", jobs, results_by_key)
        manifest_files.extend(["intraday_15m.csv", "shock_windows.csv"])

    report_md = render_backtest_markdown(summary)
    atomic_write_text(out_path / "report.md", report_md)

    manifest = {
        "synthetic_data": True,
        "engine_version": ENGINE_VERSION,
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "progress_schema_version": PROGRESS_SCHEMA_VERSION,
        "market_mode": eff_market_mode,
        "batch_id": batch_id,
        "mode": mode,
        "code_version": git_info["git_head"],
        "git_dirty": git_info["git_dirty"],
        "code_fingerprint": code_fingerprint,
        "scenario_version": scenarios_cfg.get("config_version", "sim-scenarios-v1.0"),
        "strategy_params_version": strategy_params.get("params_version", "strategy-params-v1.0-frozen"),
        "config_digest": config_digest,
        "preset": preset,
        "shocks": list(shocks),
        "seeds": list(seeds),
        "experiments": list(experiments),
        "include_ablations": bool(include_ablations),
        "bootstrap_rule": "v04_unified_rule" if use_v04_bootstrap else "legacy_v032_rule",
        "bootstrap_resamples": eff_bootstrap,
        "total_jobs": len(jobs),
        "completed_jobs": len(results_by_key),
        "failed_jobs": len(failed_runs),
        "missing_jobs": len(missing_keys),
        "early_entry_violation_total": early_entry_total,
        "validation_ok": validation_ok,
        "validation_errors": validation_errors,
        "elapsed_total_s": summary["elapsed_total_s"],
        "files": manifest_files,
        "sample_runs": sorted(j.run_key for j in jobs if j.keep_artifacts and j.run_key in results_by_key),
    }
    atomic_write_text(out_path / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return summary


def _term_label(hours: float) -> str:
    """Format duration from hours without truncating half-hour terms (e.g. 1.5 -> '1.5h')."""
    sec = int(round(float(hours) * 3600.0))
    return format_term_label_s(sec)


def _term_label_from_trade(trade: dict[str, Any], market_mode: str) -> str:
    if market_mode == "DYNAMIC" and "entry_term_s" in trade:
        return format_term_label_s(int(trade["entry_term_s"]))
    if "initial_term_s" in trade:
        return format_term_label_s(int(trade["initial_term_s"]))
    term_key = "entry_term_hours" if market_mode == "DYNAMIC" else "initial_term_hours"
    return _term_label(trade.get(term_key, trade["initial_term_hours"]))


def _aggregate_batch_results(
    *,
    batch_id: str,
    mode: str,
    market_mode: str = "LEGACY",
    preset: str,
    shocks: list[str],
    seeds: list[int],
    experiments: list[str],
    include_ablations: bool,
    targets_by_shock_seed: dict[tuple[str, int], tuple[str, str]],
    results_by_key: dict[str, dict[str, Any]],
    failed_runs: dict[str, str],
    missing_keys: list[str],
    early_entry_violation_total: int,
    validation_ok: bool,
    validation_errors: list[str],
    bootstrap_resamples: int,
    unified_v04_bootstrap: bool = False,
    config_digest: str,
    code_fingerprint: str,
    git_info: dict[str, Any],
    elapsed_total_s: float,
    scenarios_cfg: dict[str, Any],
    strategy_params: dict[str, Any],
) -> dict[str, Any]:
    paired_rows: list[dict[str, Any]] = []
    single_buyer_summary: dict[str, dict[str, Any]] = {}
    single_seller_summary: dict[str, dict[str, Any]] = {}
    market_wide_summary: dict[str, dict[str, Any]] = {}
    comparisons_by_shock: dict[str, dict[str, Any]] = {}
    externalities_by_shock: dict[str, dict[str, Any]] = {}
    markdown_diagnostics_by_shock: dict[str, dict[str, Any]] = {}
    primary_decomp_rows: list[dict[str, Any]] = []
    primary_b4_decomp_rows: list[dict[str, Any]] = []

    is_dynamic_17 = "dynamic_17" in experiments
    is_legacy_4arm = "legacy_4arm" in experiments
    is_b1_4h_only = "b1_4h_only" in experiments
    is_group_b = "group_b_5arm" in experiments
    is_group_c = "group_c_10arm" in experiments
    is_group_d = "group_d_36job" in experiments
    is_group_e = "group_e_9job" in experiments

    def get_run(shock: str, seed: int, arm_id: str, env_name: str = "") -> dict[str, Any] | None:
        if env_name:
            return results_by_key.get(f"{env_name}__{shock}__s{seed}__{arm_id}")
        return results_by_key.get(f"{shock}__s{seed}__{arm_id}")

    def _compute_externality_row(
        ra: dict[str, Any],
        rb: dict[str, Any],
        *,
        target_id: str,
        target_side: str,
        seed: int,
    ) -> dict[str, Any]:
        aa = _agent_row(ra, target_id)
        ab = _agent_row(rb, target_id)
        du_target = int(aa["net_utility_fen"]) - int(ab["net_utility_fen"])
        opp_side = "SELLER" if target_side == "BUYER" else "BUYER"
        du_same_side_total = int(ra["by_side"][target_side]["utility_sum_fen"]) - int(rb["by_side"][target_side]["utility_sum_fen"])
        du_other_same = du_same_side_total - du_target
        du_opp = int(ra["by_side"][opp_side]["utility_sum_fen"]) - int(rb["by_side"][opp_side]["utility_sum_fen"])
        dw = int(ra["welfare_fen"]) - int(rb["welfare_fen"])
        if du_target + du_other_same + du_opp != dw:
            raise AssertionError(
                f"Externality identity violated on seed={seed} target={target_id}: "
                f"{du_target} + {du_other_same} + {du_opp} != {dw}"
            )
        return {
            "master_seed": seed,
            "agent_id": target_id,
            "du_target_fen": du_target,
            "du_other_same_side_fen": du_other_same,
            "du_opposite_side_fen": du_opp,
            "dw_fen": dw,
        }

    for shock in shocks:
        comp_map: dict[str, list[dict[str, Any]]] = {}
        ext_map: dict[str, list[dict[str, Any]]] = {}

        def add_pair(
            comp_id: str,
            experiment: str,
            seed: int,
            agent_id: str | None,
            strat_a: str,
            strat_b: str,
            val_a: int,
            val_b: int,
            extra: dict[str, Any] | None = None,
        ) -> None:
            row = {
                "shock_name": shock,
                "experiment": experiment,
                "comparison": comp_id,
                "master_seed": seed,
                "agent_id": agent_id or "MARKET",
                "strategy_a": strat_a,
                "strategy_b": strat_b,
                "a_utility_fen": int(val_a),
                "b_utility_fen": int(val_b),
                "diff_fen": int(val_a) - int(val_b),
            }
            if extra:
                row.update(extra)
            paired_rows.append(row)
            comp_map.setdefault(comp_id, []).append(row)

        # ---- Exp 1a: Single-Buyer Replacement ----
        if (
            "primary" in experiments
            or "single_buyer" in experiments
            or is_dynamic_17
            or is_legacy_4arm
            or is_b1_4h_only
            or is_group_b
            or is_group_c
        ):
            if is_b1_4h_only:
                b_arms = [("B1_4H", "SB_B1_4H")]
            elif is_legacy_4arm:
                b_arms = [("B1", "SB_B1"), ("B1_4H", "SB_B1_4H"), ("B2", "REF_B2_S2"), ("B3", "SB_B3")]
            elif is_group_b:
                b_arms = [(bc, f"SB_{bc}") for bc in GROUP_B_SINGLE_BUYER_CODES]
            elif is_group_c:
                b_arms = [("B2", "REF_B2_S2"), ("B4", "SB_B4"), ("B4_STATIC", "SB_B4_STATIC"), ("B4_HOLD_RATE", "SB_B4_HOLD_RATE")]
            elif is_dynamic_17:
                b_arms = [
                    ("B1_4H", "SB_B1_4H"),
                    ("B2", "REF_B2_S2"),
                    ("B3", "SB_B3"),
                    ("B3_SHORT", "SB_B3_SHORT"),
                    ("B4", "SB_B4"),
                    ("B4_STATIC", "SB_B4_STATIC"),
                    ("B4_2H", "SB_B4_2H"),
                ]
            else:
                b_arms = [("B0", "SB_B0"), ("B1", "SB_B1"), ("B2", "REF_B2_S2")]
                if "single_buyer" in experiments:
                    b_arms.append(("B3", "SB_B3"))
                    if include_ablations:
                        b_arms.append(("B3_L0", "SB_B3_L0"))

            sb_stats: dict[str, dict[str, Any]] = {}
            for bcode, arm_id in b_arms:
                rows_a: list[tuple[int, dict[str, Any], list[dict[str, Any]]]] = []
                for seed in seeds:
                    r = get_run(shock, seed, arm_id)
                    if r is None:
                        continue
                    tb, _ = targets_by_shock_seed[(shock, seed)]
                    ag = _agent_row(r, tb)
                    my_settled_buys = [
                        t for t in r.get("trades", []) if t["buyer_user_id"] == tb and t["status"] == "SETTLED"
                    ]
                    rows_a.append((seed, ag, my_settled_buys))
                if rows_a:
                    n_s = len(rows_a)
                    all_settled_trades = [t for _, _, trs in rows_a for t in trs]
                    settled_agents = [a for _, a, _ in rows_a if a["settled_buys"] > 0]
                    neg_all = sum(1 for _, a, _ in rows_a if a["net_utility_fen"] < 0)
                    neg_settled = sum(1 for a in settled_agents if a["net_utility_fen"] < 0)
                    tot_purch_units = sum(int(a["purchased_units"]) for _, a, _ in rows_a)
                    tot_purch_exp = sum(int(a.get("purchased_expired_units", a["expired_units"])) for _, a, _ in rows_a)
                    term_counts = Counter(_term_label_from_trade(t, market_mode) for t in all_settled_trades)
                    short_cnt = int(term_counts.get("3h", 0))
                    r_vals = [int(t["effective_remaining_s"]) for t in all_settled_trades]

                    sb_stats[bcode] = {
                        "n_seeds": n_s,
                        "mean_net_utility_fen": round(sum(a["net_utility_fen"] for _, a, _ in rows_a) / n_s, 2),
                        "mean_cash_delta_fen": round(sum(a["cash_delta_fen"] for _, a, _ in rows_a) / n_s, 2),
                        "mean_completed_task_value_fen": round(sum(a["completed_task_value_fen"] for _, a, _ in rows_a) / n_s, 2),
                        "mean_friction_fen": round(sum(a["friction_fen"] for _, a, _ in rows_a) / n_s, 2),
                        "mean_tasks_completed": round(sum(a["tasks_completed"] for _, a, _ in rows_a) / n_s, 2),
                        "mean_tasks_total": round(sum(a["tasks_total"] for _, a, _ in rows_a) / n_s, 2),
                        "mean_expired_units": round(sum(a["expired_units"] for _, a, _ in rows_a) / n_s, 2),
                        "purchased_expiry_rate": _safe_ratio(tot_purch_exp, tot_purch_units, "无实际买入量"),
                        "mean_time_weighted_frozen_fen": round(sum(a["time_weighted_frozen_fen"] for _, a, _ in rows_a) / n_s, 2),
                        "settled_buy_agent_count": len(settled_agents),
                        "settled_buy_rate": round(len(settled_agents) / n_s, 4),
                        "settled_buy_trade_count": len(all_settled_trades),
                        "initial_term_counts": {k: int(term_counts.get(k, 0)) for k in ("3h", "5h", "9h")},
                        "exact_term_counts": dict(sorted(term_counts.items())),
                        "short_package_buy_rate": _safe_ratio(short_cnt, len(all_settled_trades), "无成功买入成交"),
                        "mean_effective_r_s": round(sum(r_vals) / len(r_vals), 1) if r_vals else None,
                        "abs_negative_utility_rate": _safe_ratio(neg_all, n_s, "无有效样本"),
                        "settled_negative_utility_rate": _safe_ratio(neg_settled, len(settled_agents), "无成功成交样本"),
                    }
            single_buyer_summary[shock] = sb_stats

            for seed in seeds:
                tb, _ = targets_by_shock_seed[(shock, seed)]
                r_b0 = get_run(shock, seed, "SB_B0")
                r_b1 = get_run(shock, seed, "SB_B1")
                r_b14 = get_run(shock, seed, "SB_B1_4H")
                r_b2 = get_run(shock, seed, "REF_B2_S2")
                r_b3 = get_run(shock, seed, "SB_B3")
                r_b3l0 = get_run(shock, seed, "SB_B3_L0")
                r_b3s = get_run(shock, seed, "SB_B3_SHORT")
                r_b4 = get_run(shock, seed, "SB_B4")
                r_b4st = get_run(shock, seed, "SB_B4_STATIC")
                r_b4hr = get_run(shock, seed, "SB_B4_HOLD_RATE")
                r_b42h = get_run(shock, seed, "SB_B4_2H")

                if r_b2 and r_b1:
                    a2, a1 = _agent_row(r_b2, tb), _agent_row(r_b1, tb)
                    cash_saving = int(a2["cash_delta_fen"]) - int(a1["cash_delta_fen"])
                    fric_saving = -(int(a2["friction_fen"]) - int(a1["friction_fen"]))
                    task_val_delta = int(a2["completed_task_value_fen"]) - int(a1["completed_task_value_fen"])
                    diff_u = int(a2["net_utility_fen"]) - int(a1["net_utility_fen"])
                    if cash_saving + fric_saving + task_val_delta != diff_u:
                        raise AssertionError(f"Primary B2-B1 decomposition mismatch on {shock} seed={seed}")
                    ext_map.setdefault("SB_B2_minus_B1", []).append(_compute_externality_row(r_b2, r_b1, target_id=tb, target_side="BUYER", seed=seed))
                    add_pair(
                        "SB_B2_minus_B1",
                        "single_buyer",
                        seed,
                        tb,
                        "B2",
                        "B1",
                        a2["net_utility_fen"],
                        a1["net_utility_fen"],
                        {
                            "target_role": a2["role"],
                            "a_tasks": a2["tasks_completed"],
                            "b_tasks": a1["tasks_completed"],
                            "extra_tasks": int(a2["tasks_completed"]) - int(a1["tasks_completed"]),
                            "a_cash_delta_fen": a2["cash_delta_fen"],
                            "b_cash_delta_fen": a1["cash_delta_fen"],
                            "cash_payment_saving_fen": cash_saving,
                            "friction_saving_fen": fric_saving,
                            "task_value_delta_fen": task_val_delta,
                            "a_expired_units": a2["expired_units"],
                            "b_expired_units": a1["expired_units"],
                            "a_settled": a2["settled_buys"],
                            "b_settled": a1["settled_buys"],
                        },
                    )
                    if shock == "BASE":
                        t2s = [t for t in r_b2.get("trades", []) if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
                        t1s = [t for t in r_b1.get("trades", []) if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
                        primary_decomp_rows.append(
                            {
                                "master_seed": seed,
                                "agent_id": tb,
                                "role": a2["role"],
                                "b2_utility_fen": int(a2["net_utility_fen"]),
                                "b1_utility_fen": int(a1["net_utility_fen"]),
                                "diff_fen": diff_u,
                                "cash_payment_saving_fen": cash_saving,
                                "friction_saving_fen": fric_saving,
                                "task_value_delta_fen": task_val_delta,
                                "extra_tasks": int(a2["tasks_completed"]) - int(a1["tasks_completed"]),
                                "b2_settled_buys": len(t2s),
                                "b1_settled_buys": len(t1s),
                                "b2_terms_h": [t["initial_term_hours"] for t in t2s],
                                "b1_terms_h": [t["initial_term_hours"] for t in t1s],
                            }
                        )

                # v0.4 DYNAMIC primary comparison B4 - B2 (plus full decomposition & externalities!)
                if r_b4 and r_b2:
                    a4, a2 = _agent_row(r_b4, tb), _agent_row(r_b2, tb)
                    cash_saving = int(a4["cash_delta_fen"]) - int(a2["cash_delta_fen"])
                    fric_saving = -(int(a4["friction_fen"]) - int(a2["friction_fen"]))
                    task_val_delta = int(a4["completed_task_value_fen"]) - int(a2["completed_task_value_fen"])
                    diff_u = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
                    if cash_saving + fric_saving + task_val_delta != diff_u:
                        raise AssertionError(f"Primary B4-B2 decomposition mismatch on {shock} seed={seed}")
                    ext_map.setdefault("SB_B4_minus_B2", []).append(_compute_externality_row(r_b4, r_b2, target_id=tb, target_side="BUYER", seed=seed))
                    add_pair(
                        "SB_B4_minus_B2",
                        "single_buyer",
                        seed,
                        tb,
                        "B4",
                        "B2",
                        a4["net_utility_fen"],
                        a2["net_utility_fen"],
                        {
                            "target_role": a4["role"],
                            "a_tasks": a4["tasks_completed"],
                            "b_tasks": a2["tasks_completed"],
                            "extra_tasks": int(a4["tasks_completed"]) - int(a2["tasks_completed"]),
                            "a_cash_delta_fen": a4["cash_delta_fen"],
                            "b_cash_delta_fen": a2["cash_delta_fen"],
                            "cash_payment_saving_fen": cash_saving,
                            "friction_saving_fen": fric_saving,
                            "task_value_delta_fen": task_val_delta,
                            "a_expired_units": a4["expired_units"],
                            "b_expired_units": a2["expired_units"],
                            "a_settled": a4["settled_buys"],
                            "b_settled": a2["settled_buys"],
                        },
                    )
                    if shock == "BASE":
                        t4s = [t for t in r_b4.get("trades", []) if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
                        t2s = [t for t in r_b2.get("trades", []) if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
                        primary_b4_decomp_rows.append(
                            {
                                "master_seed": seed,
                                "agent_id": tb,
                                "role": a4["role"],
                                "a_utility_fen": int(a4["net_utility_fen"]),
                                "b_utility_fen": int(a2["net_utility_fen"]),
                                "diff_fen": diff_u,
                                "cash_payment_saving_fen": cash_saving,
                                "friction_saving_fen": fric_saving,
                                "task_value_delta_fen": task_val_delta,
                                "extra_tasks": int(a4["tasks_completed"]) - int(a2["tasks_completed"]),
                                "a_settled_buys": len(t4s),
                                "b_settled_buys": len(t2s),
                                "a_terms_h": [t.get("entry_term_hours", t["initial_term_hours"]) for t in t4s],
                                "b_terms_h": [t.get("entry_term_hours", t["initial_term_hours"]) for t in t2s],
                            }
                        )

                # Secondary single-buyer pairs + exact externality check
                for cid, ra, sa, rb, sb in (
                    ("SB_B2_minus_B0", r_b2, "B2", r_b0, "B0"),
                    ("SB_B1_minus_B0", r_b1, "B1", r_b0, "B0"),
                    ("SB_B2_minus_B1_4H", r_b2, "B2", r_b14, "B1_4H"),
                    ("SB_B3_minus_B2", r_b3, "B3", r_b2, "B2"),
                    ("SB_B3_minus_B1", r_b3, "B3", r_b1, "B1"),
                    ("SB_B3_minus_B3_L0", r_b3, "B3", r_b3l0, "B3_L0"),
                    ("SB_B3_SHORT_minus_B2", r_b3s, "B3_SHORT", r_b2, "B2"),
                    ("SB_B4_minus_B1_4H", r_b4, "B4", r_b14, "B1_4H"),
                    ("SB_B4_minus_B3", r_b4, "B4", r_b3, "B3"),
                    ("SB_B4_minus_B3_SHORT", r_b4, "B4", r_b3s, "B3_SHORT"),
                    ("SB_B4_minus_B4_STATIC", r_b4, "B4", r_b4st, "B4_STATIC"),
                    ("SB_B4_minus_B4_HOLD_RATE", r_b4, "B4", r_b4hr, "B4_HOLD_RATE"),
                    ("SB_B4_HOLD_RATE_minus_B4_STATIC", r_b4hr, "B4_HOLD_RATE", r_b4st, "B4_STATIC"),
                    ("SB_B4_minus_B4_2H", r_b4, "B4", r_b42h, "B4_2H"),
                ):
                    if ra and rb:
                        aa, ab = _agent_row(ra, tb), _agent_row(rb, tb)
                        ext_map.setdefault(cid, []).append(_compute_externality_row(ra, rb, target_id=tb, target_side="BUYER", seed=seed))
                        add_pair(
                            cid,
                            "single_buyer",
                            seed,
                            tb,
                            sa,
                            sb,
                            aa["net_utility_fen"],
                            ab["net_utility_fen"],
                            {
                                "target_role": aa["role"],
                                "a_tasks": aa["tasks_completed"],
                                "b_tasks": ab["tasks_completed"],
                                "extra_tasks": int(aa["tasks_completed"]) - int(ab["tasks_completed"]),
                                "cash_payment_saving_fen": int(aa["cash_delta_fen"]) - int(ab["cash_delta_fen"]),
                                "friction_saving_fen": -(int(aa["friction_fen"]) - int(ab["friction_fen"])),
                                "task_value_delta_fen": int(aa["completed_task_value_fen"]) - int(ab["completed_task_value_fen"]),
                                "a_settled": aa["settled_buys"],
                                "b_settled": ab["settled_buys"],
                            },
                        )

        # ---- Exp 1b: Single-Seller Replacement ----
        if "single_seller" in experiments or is_dynamic_17 or is_group_c:
            if is_group_c:
                s_arms = [("S2", "REF_B2_S2"), ("S3", "SS_S3"), ("S4", "SS_S4")]
            elif is_dynamic_17:
                s_arms = [
                    ("S2", "REF_B2_S2"),
                    ("S2_D60", "SS_S2_D60"),
                    ("S3", "SS_S3"),
                    ("S4", "SS_S4"),
                    ("S4_NOBOOK", "SS_S4_NOBOOK"),
                ]
            else:
                s_arms = [("S0", "SS_S0"), ("S1", "SS_S1"), ("S2", "REF_B2_S2"), ("S3", "SS_S3")]
                if include_ablations:
                    s_arms.append(("S2_D60", "SS_S2_D60"))
            ss_stats: dict[str, dict[str, Any]] = {}
            md_diag: dict[str, Any] = {}
            for scode, arm_id in s_arms:
                rows_a_s: list[tuple[int, dict[str, Any], list[dict[str, Any]]]] = []
                for seed in seeds:
                    r = get_run(shock, seed, arm_id)
                    if r is None:
                        continue
                    _, ts = targets_by_shock_seed[(shock, seed)]
                    ag = _agent_row(r, ts)
                    my_md = [m for m in r.get("markdown_events", []) if m.get("seller_user_id") == ts]
                    rows_a_s.append((seed, ag, my_md))
                if rows_a_s:
                    n_s = len(rows_a_s)
                    settled_s = [a for _, a, _ in rows_a_s if a["settled_sells"] > 0]
                    neg_all = sum(1 for _, a, _ in rows_a_s if a["net_utility_fen"] < 0)
                    neg_settled = sum(1 for a in settled_s if a["net_utility_fen"] < 0)
                    ss_stats[scode] = {
                        "n_seeds": n_s,
                        "mean_net_utility_fen": round(sum(a["net_utility_fen"] for _, a, _ in rows_a_s) / n_s, 2),
                        "mean_cash_delta_fen": round(sum(a["cash_delta_fen"] for _, a, _ in rows_a_s) / n_s, 2),
                        "mean_completed_task_value_fen": round(sum(a["completed_task_value_fen"] for _, a, _ in rows_a_s) / n_s, 2),
                        "mean_tasks_completed": round(sum(a["tasks_completed"] for _, a, _ in rows_a_s) / n_s, 2),
                        "mean_expired_units": round(sum(a["expired_units"] for _, a, _ in rows_a_s) / n_s, 2),
                        "settled_sell_rate": round(len(settled_s) / n_s, 4),
                        "abs_negative_utility_rate": _safe_ratio(neg_all, n_s, "无有效样本"),
                        "settled_negative_utility_rate": _safe_ratio(neg_settled, len(settled_s), "无成功卖出样本"),
                    }
                    if scode in ("S2", "S2_D60", "S4", "S4_NOBOOK"):
                        all_md = [m for _, _, mds in rows_a_s for m in mds]
                        md_diag[scode] = {
                            "target_markdown_triggered_count": len(all_md),
                            "matched_immediately_count": sum(1 for m in all_md if m.get("matched_immediately")),
                            "initial_ask_distribution_fen": dict(sorted(Counter(m.get("original_ask_price_fen") for m in all_md).items())),
                            "new_price_distribution_fen": dict(sorted(Counter(m.get("new_price_fen") for m in all_md).items())),
                            "best_bid_at_listing_distribution_fen": dict(sorted(Counter(m.get("best_bid_at_listing_fen") for m in all_md).items(), key=lambda kv: (-1 if kv[0] is None else kv[0]))),
                            "best_bid_at_trigger_distribution_fen": dict(sorted(Counter(m.get("best_bid_at_trigger_fen") for m in all_md).items(), key=lambda kv: (-1 if kv[0] is None else kv[0]))),
                            "unmatched_reasons": dict(Counter(m.get("unmatched_reason") for m in all_md if not m.get("matched_immediately"))),
                        }
            single_seller_summary[shock] = ss_stats
            markdown_diagnostics_by_shock[shock] = md_diag

            for seed in seeds:
                _, ts = targets_by_shock_seed[(shock, seed)]
                r_s0 = get_run(shock, seed, "SS_S0")
                r_s1 = get_run(shock, seed, "SS_S1")
                r_s2 = get_run(shock, seed, "REF_B2_S2")
                r_s3 = get_run(shock, seed, "SS_S3")
                r_s2d60 = get_run(shock, seed, "SS_S2_D60")
                r_s4 = get_run(shock, seed, "SS_S4")
                r_s4nb = get_run(shock, seed, "SS_S4_NOBOOK")
                for cid, ra, sa, rb, sb in (
                    ("SS_S2_minus_S1", r_s2, "S2", r_s1, "S1"),
                    ("SS_S2_minus_S0", r_s2, "S2", r_s0, "S0"),
                    ("SS_S1_minus_S0", r_s1, "S1", r_s0, "S0"),
                    ("SS_S3_minus_S2", r_s3, "S3", r_s2, "S2"),
                    ("SS_S3_minus_S0", r_s3, "S3", r_s0, "S0"),
                    ("SS_S2_D60_minus_S2", r_s2d60, "S2_D60", r_s2, "S2"),
                    ("SS_S4_minus_S2", r_s4, "S4", r_s2, "S2"),
                    ("SS_S4_minus_S2_D60", r_s4, "S4", r_s2d60, "S2_D60"),
                    ("SS_S4_minus_S3", r_s4, "S4", r_s3, "S3"),
                    ("SS_S4_minus_S4_NOBOOK", r_s4, "S4", r_s4nb, "S4_NOBOOK"),
                ):
                    if ra and rb:
                        aa, ab = _agent_row(ra, ts), _agent_row(rb, ts)
                        ext_map.setdefault(cid, []).append(_compute_externality_row(ra, rb, target_id=ts, target_side="SELLER", seed=seed))
                        add_pair(
                            cid,
                            "single_seller",
                            seed,
                            ts,
                            sa,
                            sb,
                            aa["net_utility_fen"],
                            ab["net_utility_fen"],
                            {"a_cash_delta_fen": aa["cash_delta_fen"], "b_cash_delta_fen": ab["cash_delta_fen"], "a_tasks": aa["tasks_completed"], "b_tasks": ab["tasks_completed"]},
                        )

        # ---- Exp 2: Market-Wide Replacement (Strict per-run integer buyer+seller==W aggregation!) ----
        if "market_wide" in experiments or is_dynamic_17 or is_group_b or is_group_c:
            if is_group_b:
                mw_arms_list: tuple[tuple[str, str, str], ...] = (("MW_B4_2H_S4", "B4_2H", "S4"),)
            elif is_group_c:
                mw_arms_list = (
                    ("MW_B0_S0", "B0", "S0"),
                    ("MW_B2_S2", "B2", "S2"),
                    ("MW_B4_S2", "B4", "S2"),
                    ("MW_B2_S4", "B2", "S4"),
                    ("MW_B4_S4", "B4", "S4"),
                )
            elif is_dynamic_17:
                mw_arms_list = DYNAMIC_MARKET_WIDE_ARMS
            else:
                mw_arms_list = MARKET_WIDE_ARMS
            mw_stats: dict[str, dict[str, Any]] = {}
            no_trade_by_seed = {seed: get_run(shock, seed, "MW_B0_S0") for seed in seeds}

            for mw_arm, mb, ms in mw_arms_list:
                lookup_arm = "REF_B2_S2" if mw_arm == "MW_B2_S2" else mw_arm
                runs = [(seed, get_run(shock, seed, lookup_arm)) for seed in seeds]
                runs = [(seed, r) for seed, r in runs if r is not None]
                if not runs:
                    continue
                n = len(runs)

                buyer_sum_all = 0
                seller_sum_all = 0
                buyer_person_runs = 0
                seller_person_runs = 0
                buyer_neg_runs = 0
                seller_neg_runs = 0
                buyer_settled_person_runs = 0
                buyer_settled_neg_runs = 0
                seller_settled_person_runs = 0
                seller_settled_neg_runs = 0
                buyer_worse_nt = 0
                seller_worse_nt = 0
                seller_worse_nt_diff_sum = 0

                w_term_counts: Counter[str] = Counter()
                w_delivered_total = 0
                w_purch_exp_total = 0
                f_delivered_total = 0
                f_purch_exp_total = 0
                uniq_locked_lots_tot = 0
                uniq_settled_lots_tot = 0
                uniq_locked_buyers_tot = 0
                uniq_settled_buyers_tot = 0
                retry_agg: Counter[str] = Counter()

                for seed, r in runs:
                    b_sum_r = int(r["by_side"]["BUYER"]["utility_sum_fen"])
                    s_sum_r = int(r["by_side"]["SELLER"]["utility_sum_fen"])
                    if b_sum_r + s_sum_r != int(r["welfare_fen"]):
                        raise AssertionError(f"Market-wide two-sided sum mismatch on {r['run_key']}")
                    buyer_sum_all += b_sum_r
                    seller_sum_all += s_sum_r
                    buyer_person_runs += int(r["by_side"]["BUYER"]["agent_count"])
                    seller_person_runs += int(r["by_side"]["SELLER"]["agent_count"])
                    buyer_neg_runs += int(r["by_side"]["BUYER"]["negative_utility_count"])
                    seller_neg_runs += int(r["by_side"]["SELLER"]["negative_utility_count"])
                    buyer_settled_person_runs += int(r["by_side"]["BUYER"]["settled_agent_count"])
                    buyer_settled_neg_runs += int(r["by_side"]["BUYER"]["settled_negative_utility_count"])
                    seller_settled_person_runs += int(r["by_side"]["SELLER"]["settled_agent_count"])
                    seller_settled_neg_runs += int(r["by_side"]["SELLER"]["settled_negative_utility_count"])

                    r_nt = no_trade_by_seed.get(seed)
                    if r_nt is not None:
                        nt_u = {a["agent_id"]: int(a["net_utility_fen"]) for a in r_nt["agents"]}
                        for a in r["agents"]:
                            du_nt = int(a["net_utility_fen"]) - nt_u.get(a["agent_id"], 0)
                            if du_nt < 0:
                                if a["side"] == "BUYER":
                                    buyer_worse_nt += 1
                                else:
                                    seller_worse_nt += 1
                                    seller_worse_nt_diff_sum += du_nt

                    d4 = r.get("delivery_rates_4way") or {}
                    uniq_locked_lots_tot += int(d4.get("unique_locked_lots_count", 0))
                    uniq_settled_lots_tot += int(d4.get("unique_settled_lots_count", 0))
                    uniq_locked_buyers_tot += int(d4.get("unique_locked_buyers_count", 0))
                    uniq_settled_buyers_tot += int(d4.get("unique_settled_buyers_count", 0))
                    ro = r.get("retry_lot_outcomes") or {}
                    for rk_f in (
                        "lots_with_first_failure",
                        "lots_retried_count",
                        "retried_succeeded_count",
                        "original_buyer_succeeded",
                        "replaced_buyer_succeeded",
                        "replaced_orig_buyer_got_other_lot",
                        "never_delivered",
                        "retried_but_never_delivered",
                        "never_retried_never_delivered",
                        "all_unfulfilled_orig_buyer_got_other_lot",
                    ):
                        retry_agg[rk_f] += int(ro.get(rk_f, 0))

                    w_delivered_total += int(r["by_contract"]["WEEKLY"]["delivered_units"])
                    w_purch_exp_total += int(r["by_contract"]["WEEKLY"].get("purchased_expired_units", 0))
                    f_delivered_total += int(r["by_contract"]["FIXED"]["delivered_units"])
                    f_purch_exp_total += int(r["by_contract"]["FIXED"].get("purchased_expired_units", 0))
                    for t in r.get("trades", []):
                        if t["status"] == "SETTLED" and t["contract_type"] == "WEEKLY":
                            w_term_counts[_term_label_from_trade(t, market_mode)] += 1

                w_util_vals = [r["by_contract"]["WEEKLY"]["purchased_utilization"]["value"] for _, r in runs if r["by_contract"]["WEEKLY"]["purchased_utilization"]["value"] is not None]
                f_util_vals = [r["by_contract"]["FIXED"]["purchased_utilization"]["value"] for _, r in runs if r["by_contract"]["FIXED"]["purchased_utilization"]["value"] is not None]
                dsr_vals = [r["market_metrics"]["delivery_success_rate"]["value"] for _, r in runs if r["market_metrics"]["delivery_success_rate"]["value"] is not None]
                tot_settled_mw = sum(int(r["market_metrics"]["settled_count"]) for _, r in runs)
                tot_locked_mw = sum(int(r["market_metrics"]["locked_count"]) for _, r in runs)
                lock_offsets = [int(r["market_metrics"]["latest_lock_offset_s"]) for _, r in runs if r["market_metrics"].get("latest_lock_offset_s") is not None]

                mw_stats[f"{mb}+{ms}"] = {
                    "n_seeds": n,
                    "mean_welfare_fen": round(sum(r["welfare_fen"] for _, r in runs) / n, 2),
                    "mean_completed_task_value_fen": round(sum(r["completed_task_value_fen"] for _, r in runs) / n, 2),
                    "mean_friction_fen": round(sum(r["friction_fen"] for _, r in runs) / n, 2),
                    "mean_weekly_welfare_fen": round(sum(r["by_contract"]["WEEKLY"]["welfare_fen"] for _, r in runs) / n, 2),
                    "mean_fixed_welfare_fen": round(sum(r["by_contract"]["FIXED"]["welfare_fen"] for _, r in runs) / n, 2),
                    "mean_buyer_total_utility_fen": round(buyer_sum_all / n, 2),
                    "mean_seller_total_utility_fen": round(seller_sum_all / n, 2),
                    "mean_buyer_utility_fen": round(buyer_sum_all / max(1, buyer_person_runs), 2),
                    "mean_seller_utility_fen": round(seller_sum_all / max(1, seller_person_runs), 2),
                    "buyer_total_person_runs": buyer_person_runs,
                    "seller_total_person_runs": seller_person_runs,
                    "buyer_negative_count": buyer_neg_runs,
                    "buyer_negative_utility_rate": _safe_ratio(buyer_neg_runs, buyer_person_runs, "无买方样本"),
                    "buyer_settled_negative_utility_rate": _safe_ratio(buyer_settled_neg_runs, buyer_settled_person_runs, "无成交买方样本"),
                    "seller_negative_count": seller_neg_runs,
                    "seller_negative_utility_rate": _safe_ratio(seller_neg_runs, seller_person_runs, "无卖方样本"),
                    "buyer_worse_than_no_trade_count": buyer_worse_nt,
                    "buyer_worse_than_no_trade_rate": _safe_ratio(buyer_worse_nt, buyer_person_runs, "无买方样本"),
                    "seller_worse_than_no_trade_count": seller_worse_nt,
                    "seller_worse_than_no_trade_rate": _safe_ratio(seller_worse_nt, seller_person_runs, "无卖方样本"),
                    "seller_worse_than_no_trade_mean_diff_fen": (
                        round(seller_worse_nt_diff_sum / seller_worse_nt, 2) if seller_worse_nt > 0 else None
                    ),
                    "mean_tasks_completed": round(sum(r["market_metrics"]["tasks_completed"] for _, r in runs) / n, 2),
                    "mean_tasks_total": round(sum(r["market_metrics"]["tasks_total"] for _, r in runs) / n, 2),
                    "mean_in_trading_tasks_completed": round(sum(int(r["market_metrics"].get("in_trading_tasks_completed", 0)) for _, r in runs) / n, 2),
                    "mean_post_close_tasks_completed": round(sum(int(r["market_metrics"].get("post_close_tasks_completed", 0)) for _, r in runs) / n, 2),
                    "total_settled_count": tot_settled_mw,
                    "total_locked_count": tot_locked_mw,
                    "mean_settled_count": round(tot_settled_mw / n, 2),
                    "mean_locked_count": round(tot_locked_mw / n, 2),
                    "mean_delivery_success_rate": round(sum(dsr_vals) / len(dsr_vals), 4) if dsr_vals else None,
                    "pooled_delivery_success_rate": _safe_ratio(tot_settled_mw, tot_locked_mw, "无锁定交割单"),
                    "delivery_rates_4way_pooled": {
                        "by_attempt": _safe_ratio(tot_settled_mw, tot_locked_mw, "无锁定交割尝试"),
                        "by_world_equal_weight": {
                            "value": round(sum(dsr_vals) / len(dsr_vals), 6) if dsr_vals else None,
                            "numerator": round(sum(dsr_vals), 6),
                            "denominator": len(dsr_vals),
                            "null_reason": None if dsr_vals else "无存在锁定成交的世界",
                        },
                        "by_unique_lot": _safe_ratio(uniq_settled_lots_tot, uniq_locked_lots_tot, "无曾锁定批次"),
                        "by_unique_buyer": _safe_ratio(uniq_settled_buyers_tot, uniq_locked_buyers_tot, "无曾锁单买家"),
                    },
                    "retry_lot_outcomes_pooled": dict(retry_agg),
                    "max_latest_lock_offset_s": max(lock_offsets) if lock_offsets else None,
                    "mean_weekly_expired_bp": round(sum(r["by_contract"]["WEEKLY"]["expired_units"] for _, r in runs) / n, 2),
                    "mean_weekly_expiry_rate": round(sum(r["by_contract"]["WEEKLY"]["overall_expiry_rate"]["value"] or 0.0 for _, r in runs) / n, 4),
                    "weekly_purchased_expiry_rate": _safe_ratio(w_purch_exp_total, w_delivered_total, "无已交割WEEKLY批次"),
                    "mean_weekly_purchased_utilization": round(sum(w_util_vals) / len(w_util_vals), 4) if w_util_vals else None,
                    "weekly_initial_term_counts": {k: int(w_term_counts.get(k, 0)) for k in ("3h", "5h", "9h")},
                    "mean_fixed_expired_pts": round(sum(r["by_contract"]["FIXED"]["expired_units"] for _, r in runs) / n, 2),
                    "mean_fixed_expiry_rate": round(sum(r["by_contract"]["FIXED"]["overall_expiry_rate"]["value"] or 0.0 for _, r in runs) / n, 4),
                    "fixed_purchased_expiry_rate": _safe_ratio(f_purch_exp_total, f_delivered_total, "无已交割FIXED批次"),
                    "mean_fixed_purchased_utilization": round(sum(f_util_vals) / len(f_util_vals), 4) if f_util_vals else None,
                    "zero_trade_runs": sum(1 for _, r in runs if r["market_metrics"]["settled_count"] == 0),
                }
            if "B0+S0" in mw_stats:
                base_w = mw_stats["B0+S0"]["mean_welfare_fen"]
                base_tasks = mw_stats["B0+S0"]["mean_tasks_completed"]
                base_w_exp = mw_stats["B0+S0"]["mean_weekly_expired_bp"]
                for k, v in mw_stats.items():
                    v["delta_welfare_vs_no_trade_fen"] = round(v["mean_welfare_fen"] - base_w, 2)
                    v["delta_tasks_vs_no_trade"] = round(v["mean_tasks_completed"] - base_tasks, 2)
                    v["delta_weekly_expired_bp_vs_no_trade"] = round(v["mean_weekly_expired_bp"] - base_w_exp, 2)
            market_wide_summary[shock] = mw_stats

            for seed in seeds:
                r00 = get_run(shock, seed, "MW_B0_S0")
                r11 = get_run(shock, seed, "MW_B1_S1")
                r21 = get_run(shock, seed, "MW_B2_S1")
                r22 = get_run(shock, seed, "REF_B2_S2")
                r32 = get_run(shock, seed, "MW_B3_S2")
                r33 = get_run(shock, seed, "MW_B3_S3")
                r42 = get_run(shock, seed, "MW_B4_S2")
                r24 = get_run(shock, seed, "MW_B2_S4")
                r44 = get_run(shock, seed, "MW_B4_S4")
                for cid, ra, sa, rb, sb in (
                    ("MW_B2S2_minus_B0S0", r22, "B2+S2", r00, "B0+S0"),
                    ("MW_B3S3_minus_B0S0", r33, "B3+S3", r00, "B0+S0"),
                    ("MW_B2S1_minus_B1S1", r21, "B2+S1", r11, "B1+S1"),
                    ("MW_B2S2_minus_B2S1", r22, "B2+S2", r21, "B2+S1"),
                    ("MW_B3S2_minus_B2S2", r32, "B3+S2", r22, "B2+S2"),
                    ("MW_B3S3_minus_B3S2", r33, "B3+S3", r32, "B3+S2"),
                    ("MW_B4S4_minus_B0S0", r44, "B4+S4", r00, "B0+S0"),
                    ("MW_B4S4_minus_B1S1", r44, "B4+S4", r11, "B1+S1"),
                    ("MW_B4S4_minus_B2S2", r44, "B4+S4", r22, "B2+S2"),
                    ("MW_B4S4_minus_B3S3", r44, "B4+S4", r33, "B3+S3"),
                    ("MW_B4S2_minus_B2S2", r42, "B4+S2", r22, "B2+S2"),
                    ("MW_B2S4_minus_B2S2", r24, "B2+S4", r22, "B2+S2"),
                ):
                    if ra and rb:
                        add_pair(cid, "market_wide", seed, "MARKET", sa, sb, ra["welfare_fen"], rb["welfare_fen"])
                # Two-sided interaction term: W44 - W42 - W24 + W22 = (W44 - W42) - (W24 - W22)
                if r44 and r42 and r24 and r22:
                    inter_a = int(r44["welfare_fen"]) - int(r42["welfare_fen"])
                    inter_b = int(r24["welfare_fen"]) - int(r22["welfare_fen"])
                    add_pair("MW_B4S4_interaction", "market_wide", seed, "MARKET", "W44-W42", "W24-W22", inter_a, inter_b)

        comparisons_by_shock[shock] = {
            cid: paired_bootstrap_summary(
                rows,
                n_resamples=bootstrap_resamples,
                bootstrap_seed=derive_seed(20261231, shock, cid),
                rate_label=("总福利低于对照比例" if cid.startswith("MW_") else "相对跑输率 (ΔU<0)"),
                unified_v04_rule=unified_v04_bootstrap,
            )
            for cid, rows in comp_map.items()
        }
        externalities_by_shock[shock] = {
            cid: {
                "n_seeds": len(erows),
                "identity_verified": True,
                "du_target": paired_bootstrap_summary(erows, metric_key="du_target_fen", n_resamples=bootstrap_resamples, bootstrap_seed=derive_seed(20261231, "ext_t", shock, cid), unified_v04_rule=unified_v04_bootstrap),
                "du_other_same_side": paired_bootstrap_summary(erows, metric_key="du_other_same_side_fen", n_resamples=bootstrap_resamples, bootstrap_seed=derive_seed(20261231, "ext_s", shock, cid), unified_v04_rule=unified_v04_bootstrap),
                "du_opposite_side": paired_bootstrap_summary(erows, metric_key="du_opposite_side_fen", n_resamples=bootstrap_resamples, bootstrap_seed=derive_seed(20261231, "ext_o", shock, cid), unified_v04_rule=unified_v04_bootstrap),
                "dw_total": paired_bootstrap_summary(erows, metric_key="dw_fen", n_resamples=bootstrap_resamples, bootstrap_seed=derive_seed(20261231, "ext_w", shock, cid), unified_v04_rule=unified_v04_bootstrap),
            }
            for cid, erows in ext_map.items()
        }

    primary_decomposition = _summarize_primary_decomposition(primary_decomp_rows, bootstrap_resamples, unified_v04_bootstrap=unified_v04_bootstrap)
    primary_b4_decomposition = _summarize_primary_decomposition(primary_b4_decomp_rows, bootstrap_resamples, unified_v04_bootstrap=unified_v04_bootstrap)

    shock_vs_base_did = _build_shock_vs_base_did(
        shocks,
        paired_rows,
        bootstrap_resamples,
        unified_v04_bootstrap=unified_v04_bootstrap,
        results_by_key=results_by_key,
        seeds=seeds,
    )

    primary_test = comparisons_by_shock.get("BASE", {}).get("SB_B2_minus_B1")
    primary_test_b4 = comparisons_by_shock.get("BASE", {}).get("SB_B4_minus_B2")
    primary_pairs = [
        r for r in paired_rows if r["shock_name"] == "BASE" and r["comparison"] == ("SB_B4_minus_B2" if market_mode == "DYNAMIC" else "SB_B2_minus_B1")
    ]
    worst_case_detail = None
    if primary_pairs:
        worst_p = min(primary_pairs, key=lambda r: (r["diff_fen"], r["master_seed"]))
        worst_case_detail = {
            "scope": ("BASE 主检验 SB_B4_minus_B2" if market_mode == "DYNAMIC" else "BASE 主检验 SB_B2_minus_B1"),
            **worst_p,
            "is_negative": worst_p["diff_fen"] < 0,
        }

    stress_diagnosis = _build_stress_diagnosis(shocks, comparisons_by_shock, market_wide_summary)

    # New v0.4.1 confirmatory primary test (Group C): 5-shock equal-weight per-seed d_s = sum_h [U_target(B4,s,h) - U_target(R,s,h)] / 5
    primary_test_v041_5shock: dict[str, Any] | None = None
    if is_group_c and len(shocks) == 5 and set(shocks) == set(ALL_SHOCKS):
        per_seed_5shock: list[dict[str, Any]] = []
        for sd in sorted(seeds):
            tb, _ = targets_by_shock_seed[("BASE", sd)]
            by_h: dict[str, int] = {}
            ok_all_h = True
            role_lbl = ""
            for sh in ALL_SHOCKS:
                r4 = get_run(sh, sd, "SB_B4")
                r2 = get_run(sh, sd, "REF_B2_S2")
                if r4 is None or r2 is None:
                    ok_all_h = False
                    break
                a4 = _agent_row(r4, tb)
                a2 = _agent_row(r2, tb)
                role_lbl = str(a4["role"])
                by_h[sh] = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
            if ok_all_h:
                sum_d = sum(by_h.values())
                per_seed_5shock.append(
                    {
                        "master_seed": sd,
                        "agent_id": tb,
                        "role": role_lbl,
                        "sum_diff_fen": sum_d,
                        "mean_diff_fen": round(sum_d / 5.0, 2),
                        "by_shock_diff_fen": by_h,
                    }
                )
        primary_test_v041_5shock = paired_bootstrap_5shock_mean(
            per_seed_5shock,
            n_shocks=5,
            n_resamples=bootstrap_resamples,
        )
        per_shock_bonf: dict[str, Any] = {}
        all_five_bonf_pos = True
        for sh in ALL_SHOCKS:
            c_sh = comparisons_by_shock.get(sh, {}).get("SB_B4_minus_B2")
            if c_sh:
                c99_lo = c_sh.get("ci99_low")
                c99_hi = c_sh.get("ci99_high")
                pos99 = (c99_lo is not None and c99_lo > 0.0)
                if not pos99:
                    all_five_bonf_pos = False
                per_shock_bonf[sh] = {
                    "mean": c_sh["mean"],
                    "ci95_low": c_sh["ci95_low"],
                    "ci95_high": c_sh["ci95_high"],
                    "ci99_low": c99_lo,
                    "ci99_high": c99_hi,
                    "bonferroni_99_strictly_positive": pos99,
                    "win_count": c_sh["win_count"],
                    "tie_count": c_sh["tie_count"],
                    "loss_count": c_sh["loss_count"],
                }
            else:
                all_five_bonf_pos = False
        primary_test_v041_5shock["per_shock_bonferroni_99"] = per_shock_bonf
        primary_test_v041_5shock["all_five_shocks_bonferroni_99_positive"] = all_five_bonf_pos

    # Group D summary across all 8 environments (D0..D4)
    group_d_summary: dict[str, Any] | None = None
    if is_group_d:
        env_arm_stats: dict[str, dict[str, Any]] = {}
        d_comp_map: dict[str, list[dict[str, Any]]] = {}

        def _add_d_pair(comp_id: str, sd: int, aid: str, sa: str, sb: str, va: int, vb: int) -> None:
            row = {
                "shock_name": "GROUP_D",
                "experiment": "group_d_shift",
                "comparison": comp_id,
                "master_seed": sd,
                "agent_id": aid,
                "strategy_a": sa,
                "strategy_b": sb,
                "a_utility_fen": int(va),
                "b_utility_fen": int(vb),
                "diff_fen": int(va) - int(vb),
            }
            paired_rows.append(row)
            d_comp_map.setdefault(comp_id, []).append(row)

        for env_name, env_shock, arm_specs in GROUP_D_ENV_SPECS:
            e_map: dict[str, Any] = {}
            for arm_id, _, _, _, _, _ in arm_specs:
                runs_e = [get_run(env_shock, sd, arm_id, env_name=env_name) for sd in sorted(seeds)]
                runs_e = [r for r in runs_e if r is not None]
                if not runs_e:
                    continue
                n_e = len(runs_e)
                e_map[arm_id] = {
                    "n_seeds": n_e,
                    "mean_welfare_fen": round(sum(int(r["welfare_fen"]) for r in runs_e) / n_e, 2),
                    "mean_buyer_total_utility_fen": round(sum(int(r["by_side"]["BUYER"]["utility_sum_fen"]) for r in runs_e) / n_e, 2),
                    "mean_seller_total_utility_fen": round(sum(int(r["by_side"]["SELLER"]["utility_sum_fen"]) for r in runs_e) / n_e, 2),
                    "mean_settled_count": round(sum(int(r["market_metrics"]["settled_count"]) for r in runs_e) / n_e, 2),
                    "mean_tasks_completed": round(sum(int(r["market_metrics"]["tasks_completed"]) for r in runs_e) / n_e, 2),
                }
            env_arm_stats[env_name] = e_map

        for sd in sorted(seeds):
            tb, ts = select_target_agents(preset, sd, scenarios_cfg, market_mode=market_mode)
            # D1 wrong prior comparisons vs D0 & R
            d0_r = get_run("BASE", sd, "REF_B2_S2", env_name="D0_BASE")
            d0_b4 = get_run("BASE", sd, "SB_B4", env_name="D0_BASE")
            d0_hr = get_run("BASE", sd, "SB_B4_HOLD_RATE", env_name="D0_BASE")
            d0_us = get_run("BASE", sd, "SB_B4_UNIFORM_START", env_name="D0_BASE")
            d1_b4 = get_run("BASE", sd, "SB_B4", env_name="D1_WRONG_PRIOR")
            d1_hr = get_run("BASE", sd, "SB_B4_HOLD_RATE", env_name="D1_WRONG_PRIOR")
            if d1_b4 and d1_hr:
                _add_d_pair("D1_B4_minus_HOLD_RATE", sd, tb, "D1:B4", "D1:B4_HOLD_RATE", _agent_row(d1_b4, tb)["net_utility_fen"], _agent_row(d1_hr, tb)["net_utility_fen"])
            if d1_b4 and d0_b4:
                _add_d_pair("D1_B4_minus_D0_B4", sd, tb, "D1:B4", "D0:B4", _agent_row(d1_b4, tb)["net_utility_fen"], _agent_row(d0_b4, tb)["net_utility_fen"])
            if d1_hr and d0_hr:
                _add_d_pair("D1_HOLD_RATE_minus_D0_HOLD_RATE", sd, tb, "D1:B4_HOLD_RATE", "D0:B4_HOLD_RATE", _agent_row(d1_hr, tb)["net_utility_fen"], _agent_row(d0_hr, tb)["net_utility_fen"])
            if d1_b4 and d0_r:
                _add_d_pair("D1_B4_minus_D0_R", sd, tb, "D1:B4", "D0:B2", _agent_row(d1_b4, tb)["net_utility_fen"], _agent_row(d0_r, tb)["net_utility_fen"])
            if d1_hr and d0_r:
                _add_d_pair("D1_HOLD_RATE_minus_D0_R", sd, tb, "D1:B4_HOLD_RATE", "D0:B2", _agent_row(d1_hr, tb)["net_utility_fen"], _agent_row(d0_r, tb)["net_utility_fen"])
            if d1_b4 and d0_us:
                _add_d_pair("D1_B4_minus_D0_UNIFORM_START", sd, tb, "D1:B4", "D0:B4_UNIFORM_START", _agent_row(d1_b4, tb)["net_utility_fen"], _agent_row(d0_us, tb)["net_utility_fen"])
            if d1_b4 and d0_b4 and d1_hr and d0_hr:
                loss_b4 = int(_agent_row(d1_b4, tb)["net_utility_fen"]) - int(_agent_row(d0_b4, tb)["net_utility_fen"])
                loss_hr = int(_agent_row(d1_hr, tb)["net_utility_fen"]) - int(_agent_row(d0_hr, tb)["net_utility_fen"])
                _add_d_pair("D1_DiD_online_mitigation", sd, tb, "D1-D0:B4", "D1-D0:HOLD_RATE", loss_b4, loss_hr)

            # D2 supply/demand half vs D0
            d0_m = get_run("BASE", sd, "MW_B4_S4", env_name="D0_BASE")
            d0_n = get_run("BASE", sd, "MW_B0_S0", env_name="D0_BASE")
            for env_d2, tag_d2 in (("D2_SUPPLY_HALF", "D2S"), ("D2_DEMAND_HALF", "D2D")):
                r_m = get_run("BASE", sd, "MW_B4_S4", env_name=env_d2)
                r_r = get_run("BASE", sd, "REF_B2_S2", env_name=env_d2)
                r_n = get_run("BASE", sd, "MW_B0_S0", env_name=env_d2)
                if r_m and r_r:
                    _add_d_pair(f"{tag_d2}_M_minus_R", sd, "MARKET", f"{tag_d2}:M", f"{tag_d2}:R", r_m["welfare_fen"], r_r["welfare_fen"])
                if r_m and r_n:
                    _add_d_pair(f"{tag_d2}_M_minus_N", sd, "MARKET", f"{tag_d2}:M", f"{tag_d2}:N", r_m["welfare_fen"], r_n["welfare_fen"])
                if r_r and r_n:
                    _add_d_pair(f"{tag_d2}_R_minus_N", sd, "MARKET", f"{tag_d2}:R", f"{tag_d2}:N", r_r["welfare_fen"], r_n["welfare_fen"])

            # D3 ultrashort grid gain comparisons vs D0
            d0_2h = get_run("BASE", sd, "SB_B4_2H", env_name="D0_BASE")
            d0_g2 = get_run("BASE", sd, "MW_B4_2H_S4", env_name="D0_BASE")
            d3_b4 = get_run("BASE", sd, "SB_B4", env_name="D3_ULTRASHORT")
            d3_2h = get_run("BASE", sd, "SB_B4_2H", env_name="D3_ULTRASHORT")
            d3_m = get_run("BASE", sd, "MW_B4_S4", env_name="D3_ULTRASHORT")
            d3_g2 = get_run("BASE", sd, "MW_B4_2H_S4", env_name="D3_ULTRASHORT")
            d3_r = get_run("BASE", sd, "REF_B2_S2", env_name="D3_ULTRASHORT")
            if d0_b4 and d0_2h:
                _add_d_pair("D0_SB_B4_minus_B4_2H", sd, tb, "D0:B4", "D0:B4_2H", _agent_row(d0_b4, tb)["net_utility_fen"], _agent_row(d0_2h, tb)["net_utility_fen"])
            if d3_b4 and d3_2h:
                _add_d_pair("D3_SB_B4_minus_B4_2H", sd, tb, "D3:B4", "D3:B4_2H", _agent_row(d3_b4, tb)["net_utility_fen"], _agent_row(d3_2h, tb)["net_utility_fen"])
            if d3_b4 and d3_2h and d0_b4 and d0_2h:
                g_d3 = int(_agent_row(d3_b4, tb)["net_utility_fen"]) - int(_agent_row(d3_2h, tb)["net_utility_fen"])
                g_d0 = int(_agent_row(d0_b4, tb)["net_utility_fen"]) - int(_agent_row(d0_2h, tb)["net_utility_fen"])
                _add_d_pair("D3_vs_D0_SB_grid_DiD", sd, tb, "D3:B4-B4_2H", "D0:B4-B4_2H", g_d3, g_d0)
            if d0_m and d0_g2:
                _add_d_pair("D0_M_minus_G2", sd, "MARKET", "D0:M", "D0:G2", d0_m["welfare_fen"], d0_g2["welfare_fen"])
            if d3_m and d3_g2:
                _add_d_pair("D3_M_minus_G2", sd, "MARKET", "D3:M", "D3:G2", d3_m["welfare_fen"], d3_g2["welfare_fen"])
            if d3_m and d3_g2 and d0_m and d0_g2:
                _add_d_pair("D3_vs_D0_MW_grid_DiD", sd, "MARKET", "D3:M-G2", "D0:M-G2", int(d3_m["welfare_fen"]) - int(d3_g2["welfare_fen"]), int(d0_m["welfare_fen"]) - int(d0_g2["welfare_fen"]))
            if d3_m and d3_r:
                _add_d_pair("D3_M_minus_R", sd, "MARKET", "D3:M", "D3:R", d3_m["welfare_fen"], d3_r["welfare_fen"])

            # D4 delayed buyer 2x2 comparisons
            sr_r = get_run("SELLER_RETURN", sd, "REF_B2_S2", env_name="D4_SELLER_RETURN")
            sr_s4 = get_run("SELLER_RETURN", sd, "SS_S4", env_name="D4_SELLER_RETURN")
            sr_m = get_run("SELLER_RETURN", sd, "MW_B4_S4", env_name="D4_SELLER_RETURN")
            db_r = get_run("BASE", sd, "REF_B2_S2", env_name="D4_DELAY_BASE")
            db_s4 = get_run("BASE", sd, "SS_S4", env_name="D4_DELAY_BASE")
            db_m = get_run("BASE", sd, "MW_B4_S4", env_name="D4_DELAY_BASE")
            ds_r = get_run("SELLER_RETURN", sd, "REF_B2_S2", env_name="D4_DELAY_SELLER_RETURN")
            ds_s4 = get_run("SELLER_RETURN", sd, "SS_S4", env_name="D4_DELAY_SELLER_RETURN")
            ds_m = get_run("SELLER_RETURN", sd, "MW_B4_S4", env_name="D4_DELAY_SELLER_RETURN")
            if sr_s4 and sr_r:
                _add_d_pair("D4_SR_S4_minus_S2", sd, ts, "SR:S4", "SR:S2", _agent_row(sr_s4, ts)["net_utility_fen"], _agent_row(sr_r, ts)["net_utility_fen"])
            if ds_s4 and ds_r:
                _add_d_pair("D4_DELAY_SR_S4_minus_S2", sd, ts, "DELAY_SR:S4", "DELAY_SR:S2", _agent_row(ds_s4, ts)["net_utility_fen"], _agent_row(ds_r, ts)["net_utility_fen"])
            if ds_s4 and ds_r and sr_s4 and sr_r:
                diff_del = int(_agent_row(ds_s4, ts)["net_utility_fen"]) - int(_agent_row(ds_r, ts)["net_utility_fen"])
                diff_nod = int(_agent_row(sr_s4, ts)["net_utility_fen"]) - int(_agent_row(sr_r, ts)["net_utility_fen"])
                _add_d_pair("D4_DELAY_vs_NODELAY_SR_S4_minus_S2_DiD", sd, ts, "DELAY_SR:S4-S2", "SR:S4-S2", diff_del, diff_nod)
            if db_s4 and db_r:
                _add_d_pair("D4_DELAY_BASE_S4_minus_S2", sd, ts, "DELAY_BASE:S4", "DELAY_BASE:S2", _agent_row(db_s4, ts)["net_utility_fen"], _agent_row(db_r, ts)["net_utility_fen"])
            if ds_m and ds_r:
                _add_d_pair("D4_DELAY_SR_M_minus_R", sd, "MARKET", "DELAY_SR:M", "DELAY_SR:R", ds_m["welfare_fen"], ds_r["welfare_fen"])
            if sr_m and sr_r:
                _add_d_pair("D4_SR_M_minus_R", sd, "MARKET", "SR:M", "SR:R", sr_m["welfare_fen"], sr_r["welfare_fen"])
            if db_m and db_r:
                _add_d_pair("D4_DELAY_BASE_M_minus_R", sd, "MARKET", "DELAY_BASE:M", "DELAY_BASE:R", db_m["welfare_fen"], db_r["welfare_fen"])

        group_d_summary = {
            "env_arm_stats": env_arm_stats,
            "comparisons": {
                cid: paired_bootstrap_summary(
                    rows,
                    n_resamples=bootstrap_resamples,
                    bootstrap_seed=derive_seed(20261231, "GROUP_D", cid),
                    rate_label=("总福利低于对照比例" if rows and rows[0]["agent_id"] == "MARKET" else "相对跑输率 (ΔU<0)"),
                    unified_v04_rule=unified_v04_bootstrap,
                )
                for cid, rows in d_comp_map.items()
            },
        }

    # Group E summary (9 supplemental arms across D0_BASE & D3_ULTRASHORT, exploratory on seen Group D seeds)
    group_e_summary: dict[str, Any] | None = None
    if is_group_e:
        e_env_arm_stats: dict[str, dict[str, Any]] = {}
        e_comp_map: dict[str, list[dict[str, Any]]] = {}

        def _add_e_pair(comp_id: str, sd: int, aid: str, sa: str, sb: str, va: int, vb: int) -> None:
            row = {
                "shock_name": "GROUP_E",
                "experiment": "group_e_supplement",
                "comparison": comp_id,
                "master_seed": sd,
                "agent_id": aid,
                "strategy_a": sa,
                "strategy_b": sb,
                "a_utility_fen": int(va),
                "b_utility_fen": int(vb),
                "diff_fen": int(va) - int(vb),
            }
            paired_rows.append(row)
            e_comp_map.setdefault(comp_id, []).append(row)

        for env_name, env_shock, arm_specs in GROUP_E_ENV_SPECS:
            em: dict[str, Any] = {}
            for arm_id, _, _, _, _, _ in arm_specs:
                runs_e = [get_run(env_shock, sd, arm_id, env_name=env_name) for sd in sorted(seeds)]
                runs_e = [r for r in runs_e if r is not None]
                if not runs_e:
                    continue
                n_e = len(runs_e)
                settled_5400 = sum(
                    1 for r in runs_e for t in r.get("trades", []) if t.get("status") == "SETTLED" and int(t.get("entry_term_s", 0)) == 5400
                )
                settled_3600 = sum(
                    1 for r in runs_e for t in r.get("trades", []) if t.get("status") == "SETTLED" and int(t.get("entry_term_s", 0)) == 3600
                )
                em[arm_id] = {
                    "n_seeds": n_e,
                    "sum_welfare_fen": sum(int(r["welfare_fen"]) for r in runs_e),
                    "mean_welfare_fen": round(sum(int(r["welfare_fen"]) for r in runs_e) / n_e, 2),
                    "sum_buyer_utility_fen": sum(int(r["by_side"]["BUYER"]["utility_sum_fen"]) for r in runs_e),
                    "mean_buyer_total_utility_fen": round(sum(int(r["by_side"]["BUYER"]["utility_sum_fen"]) for r in runs_e) / n_e, 2),
                    "mean_seller_total_utility_fen": round(sum(int(r["by_side"]["SELLER"]["utility_sum_fen"]) for r in runs_e) / n_e, 2),
                    "sum_settled_count": sum(int(r["market_metrics"]["settled_count"]) for r in runs_e),
                    "mean_settled_count": round(sum(int(r["market_metrics"]["settled_count"]) for r in runs_e) / n_e, 2),
                    "settled_entry_3600_count": settled_3600,
                    "settled_entry_5400_count": settled_5400,
                    "mean_tasks_completed": round(sum(int(r["market_metrics"]["tasks_completed"]) for r in runs_e) / n_e, 2),
                }
            e_env_arm_stats[env_name] = em

        for sd in sorted(seeds):
            tb, ts = select_target_agents(preset, sd, scenarios_cfg, market_mode=market_mode)
            r_s2_b4 = get_run("BASE", sd, "MW_B4_S2", env_name="D3_ULTRASHORT")
            r_s2_2h = get_run("BASE", sd, "MW_B4_2H_S2", env_name="D3_ULTRASHORT")
            r_s3_b4 = get_run("BASE", sd, "MW_B4_S3", env_name="D3_ULTRASHORT")
            r_s3_2h = get_run("BASE", sd, "MW_B4_2H_S3", env_name="D3_ULTRASHORT")
            r_sb_b4 = get_run("BASE", sd, "SB_B4_S4", env_name="D3_ULTRASHORT")
            r_sb_2h = get_run("BASE", sd, "SB_B4_2H_S4", env_name="D3_ULTRASHORT")
            if r_s2_b4 and r_s2_2h:
                _add_e_pair("D3_S2_MW_B4_minus_B4_2H_W", sd, "MARKET", "D3:B4+S2", "D3:B4_2H+S2", r_s2_b4["welfare_fen"], r_s2_2h["welfare_fen"])
            if r_s3_b4 and r_s3_2h:
                _add_e_pair("D3_S3_MW_B4_minus_B4_2H_W", sd, "MARKET", "D3:B4+S3", "D3:B4_2H+S3", r_s3_b4["welfare_fen"], r_s3_2h["welfare_fen"])
            if r_sb_b4 and r_sb_2h:
                _add_e_pair("D3_SB_B4_S4_minus_B4_2H_S4_U", sd, tb, "D3:SB_B4(S4)", "D3:SB_B4_2H(S4)", _agent_row(r_sb_b4, tb)["net_utility_fen"], _agent_row(r_sb_2h, tb)["net_utility_fen"])
                _add_e_pair("D3_SB_B4_S4_minus_B4_2H_S4_W", sd, "MARKET", "D3:SB_B4(S4)", "D3:SB_B4_2H(S4)", r_sb_b4["welfare_fen"], r_sb_2h["welfare_fen"])

        group_e_summary = {
            "sample_nature": "exploratory_supplement_on_seen_group_d_seeds",
            "nominal_ci_note": "E 组为已看过 D 组种子上的探索性补充实验，区间为名义区间，跨批联合对比见 analyze_v042_research.py。",
            "env_arm_stats": e_env_arm_stats,
            "within_batch_comparisons": {
                cid: paired_bootstrap_summary(
                    rows,
                    n_resamples=bootstrap_resamples,
                    bootstrap_seed=derive_seed(20261231, "GROUP_E", cid),
                    rate_label=("总福利低于对照比例" if rows and rows[0]["agent_id"] == "MARKET" else "相对跑输率 (ΔU<0)"),
                    unified_v04_rule=unified_v04_bootstrap,
                )
                for cid, rows in e_comp_map.items()
            },
        }

    return {
        "synthetic_data": True,
        "engine_version": ENGINE_VERSION,
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "progress_schema_version": PROGRESS_SCHEMA_VERSION,
        "market_mode": market_mode,
        "code_version": git_info["git_head"],
        "git_dirty": git_info["git_dirty"],
        "code_fingerprint": code_fingerprint,
        "batch_id": batch_id,
        "mode": mode,
        "is_quick_mode": (mode in ("quick", "dynamic_quick")),
        "preset": preset,
        "scenario_version": scenarios_cfg.get("config_version", "sim-scenarios-v1.0"),
        "strategy_params_version": strategy_params.get("params_version", "strategy-params-v1.0-frozen"),
        "bootstrap_rule": "v04_unified_rule" if unified_v04_bootstrap else "legacy_v032_rule",
        "bootstrap_resamples": bootstrap_resamples,
        "config_digest": config_digest,
        "shocks": list(shocks),
        "seeds": list(seeds),
        "n_seeds": len(seeds),
        "experiments": list(experiments),
        "include_ablations": bool(include_ablations),
        "completed_runs": len(results_by_key),
        "failed_runs": failed_runs,
        "missing_keys": missing_keys,
        "early_entry_violation_total": early_entry_violation_total,
        "validation_ok": validation_ok,
        "validation_errors": validation_errors,
        "elapsed_total_s": elapsed_total_s,
        "primary_test_b2_vs_b1_base": primary_test,
        "primary_test_b4_vs_b2_base": primary_test_b4,
        "primary_test_v041_5shock_b4_vs_b2": primary_test_v041_5shock,
        "primary_pairs": primary_pairs,
        "primary_decomposition": primary_b4_decomposition if market_mode == "DYNAMIC" else primary_decomposition,
        "primary_decomposition_b2_vs_b1": primary_decomposition,
        "primary_decomposition_b4_vs_b2": primary_b4_decomposition,
        "worst_case_detail": worst_case_detail,
        "single_buyer_by_shock": single_buyer_summary,
        "single_seller_by_shock": single_seller_summary,
        "market_wide_by_shock": market_wide_summary,
        "paired_comparisons_by_shock": comparisons_by_shock,
        "externalities_by_shock": externalities_by_shock,
        "markdown_diagnostics_by_shock": markdown_diagnostics_by_shock,
        "shock_vs_base_did": shock_vs_base_did,
        "group_d_summary": group_d_summary,
        "group_e_summary": group_e_summary,
        "stress_diagnosis": stress_diagnosis,
        "paired_rows": paired_rows,
    }


def _summarize_primary_decomposition(
    rows: list[dict[str, Any]],
    bootstrap_resamples: int,
    *,
    unified_v04_bootstrap: bool = False,
) -> dict[str, Any]:
    if not rows:
        return {"available": False}
    n = len(rows)
    mean_diff = round(sum(r["diff_fen"] for r in rows) / n, 2)
    mean_cash = round(sum(r["cash_payment_saving_fen"] for r in rows) / n, 2)
    mean_fric = round(sum(r["friction_saving_fen"] for r in rows) / n, 2)
    mean_tval = round(sum(r["task_value_delta_fen"] for r in rows) / n, 2)
    mean_extra_tasks = round(sum(r["extra_tasks"] for r in rows) / n, 2)

    subgroups: dict[str, Any] = {}
    sub_rows_by_role: dict[str, list[dict[str, Any]]] = {}
    for role in ("WEEKLY_REGULAR_BUYER", "WEEKLY_RUSH_BUYER"):
        sub = [r for r in rows if r["role"] == role]
        sub_rows_by_role[role] = sub
        if sub:
            k = len(sub)
            bs = paired_bootstrap_summary(
                sub,
                metric_key="diff_fen",
                n_resamples=bootstrap_resamples,
                bootstrap_seed=derive_seed(20261231, "subgroup", role),
                unified_v04_rule=unified_v04_bootstrap,
            )
            subgroups[role] = {
                "exploratory": True,
                "n_seeds": k,
                "mean_diff_fen": bs["mean"],
                "median_diff_fen": bs["median"],
                "ci95_low": bs["ci95_low"],
                "ci95_high": bs["ci95_high"],
                "ci_crosses_zero": bs["ci_crosses_zero"],
                "win_tie_loss": [bs["win_count"], bs["tie_count"], bs["loss_count"]],
                "mean_cash_payment_saving_fen": round(sum(r["cash_payment_saving_fen"] for r in sub) / k, 2),
                "mean_friction_saving_fen": round(sum(r["friction_saving_fen"] for r in sub) / k, 2),
                "mean_task_value_delta_fen": round(sum(r["task_value_delta_fen"] for r in sub) / k, 2),
                "mean_extra_tasks": round(sum(r["extra_tasks"] for r in sub) / k, 2),
            }

    rush_vs_regular_diff = independent_group_diff_bootstrap(
        sub_rows_by_role.get("WEEKLY_RUSH_BUYER", []),
        sub_rows_by_role.get("WEEKLY_REGULAR_BUYER", []),
        metric_key="diff_fen",
        n_resamples=10000 if unified_v04_bootstrap else bootstrap_resamples,
    )

    return {
        "available": True,
        "n_seeds": n,
        "mean_diff_fen": mean_diff,
        "mean_cash_payment_saving_fen": mean_cash,
        "mean_friction_saving_fen": mean_fric,
        "mean_task_value_delta_fen": mean_tval,
        "mean_extra_tasks": mean_extra_tasks,
        "subgroups_exploratory": subgroups,
        "rush_minus_regular_direct_test": rush_vs_regular_diff,
        "per_seed": rows,
    }


def _build_shock_vs_base_did(
    shocks: list[str],
    paired_rows: list[dict[str, Any]],
    bootstrap_resamples: int,
    *,
    unified_v04_bootstrap: bool = False,
    results_by_key: dict[str, dict[str, Any]] | None = None,
    seeds: list[int] | None = None,
) -> dict[str, dict[str, Any]]:
    if "BASE" not in shocks or len(shocks) <= 1:
        return {}
    by_key: dict[tuple[str, str, int], dict[str, Any]] = {
        (r["shock_name"], r["comparison"], int(r["master_seed"])): r for r in paired_rows
    }
    target_comps = (
        "SB_B2_minus_B1",
        "SB_B3_minus_B2",
        "SB_B4_minus_B2",
        "SB_B4_minus_B1_4H",
        "SB_B4_minus_B4_STATIC",
        "SB_B4_minus_B4_HOLD_RATE",
        "SS_S2_minus_S1",
        "SS_S3_minus_S2",
        "SS_S2_minus_S0",
        "SS_S4_minus_S2",
        "SS_S4_minus_S3",
        "MW_B2S2_minus_B0S0",
        "MW_B4S4_minus_B0S0",
        "MW_B4S4_minus_B2S2",
    )
    out: dict[str, dict[str, Any]] = {}
    for sh in shocks:
        if sh == "BASE":
            continue
        sh_map: dict[str, Any] = {}
        for cid in target_comps:
            did_pairs: list[dict[str, Any]] = []
            seeds_base = sorted(
                seed for (s, c, seed) in by_key.keys() if s == "BASE" and c == cid and (sh, cid, seed) in by_key
            )
            for seed in seeds_base:
                rb = by_key[("BASE", cid, seed)]
                rs = by_key[(sh, cid, seed)]
                did_pairs.append(
                    {
                        "master_seed": seed,
                        "agent_id": rs.get("agent_id"),
                        "a_utility_fen": int(rs["diff_fen"]),
                        "b_utility_fen": int(rb["diff_fen"]),
                        "diff_fen": int(rs["diff_fen"]) - int(rb["diff_fen"]),
                    }
                )
            if did_pairs:
                sh_map[cid] = paired_bootstrap_summary(
                    did_pairs,
                    metric_key="diff_fen",
                    n_resamples=bootstrap_resamples,
                    bootstrap_seed=derive_seed(20261231, "did", sh, cid),
                    rate_label="冲击下差值低于BASE比例",
                    unified_v04_rule=unified_v04_bootstrap,
                )
        # Explicit W (absolute welfare) vs G = W - W0 (trading gain over self-use) DiD for REF_B2_S2 and MW_B4_S4!
        if results_by_key and seeds:
            for arm_label, arm_id in (("REF_B2_S2", "REF_B2_S2"), ("MW_B4_S4", "MW_B4_S4")):
                dw_pairs = []
                dw0_pairs = []
                dg_pairs = []
                for seed in sorted(seeds):
                    r_sh = results_by_key.get(f"{sh}__s{seed}__{arm_id}")
                    r_ba = results_by_key.get(f"BASE__s{seed}__{arm_id}")
                    r0_sh = results_by_key.get(f"{sh}__s{seed}__MW_B0_S0")
                    r0_ba = results_by_key.get(f"BASE__s{seed}__MW_B0_S0")
                    if r_sh and r_ba:
                        dw_pairs.append({"master_seed": seed, "agent_id": "MARKET", "a_utility_fen": int(r_sh["welfare_fen"]), "b_utility_fen": int(r_ba["welfare_fen"]), "diff_fen": int(r_sh["welfare_fen"]) - int(r_ba["welfare_fen"])})
                    if r0_sh and r0_ba:
                        dw0_pairs.append({"master_seed": seed, "agent_id": "MARKET", "a_utility_fen": int(r0_sh["welfare_fen"]), "b_utility_fen": int(r0_ba["welfare_fen"]), "diff_fen": int(r0_sh["welfare_fen"]) - int(r0_ba["welfare_fen"])})
                    if r_sh and r_ba and r0_sh and r0_ba:
                        g_sh = int(r_sh["welfare_fen"]) - int(r0_sh["welfare_fen"])
                        g_ba = int(r_ba["welfare_fen"]) - int(r0_ba["welfare_fen"])
                        dg_pairs.append({"master_seed": seed, "agent_id": "MARKET", "a_utility_fen": g_sh, "b_utility_fen": g_ba, "diff_fen": g_sh - g_ba})
                if dw_pairs:
                    sh_map[f"ABS_DELTA_W__{arm_label}"] = paired_bootstrap_summary(dw_pairs, metric_key="diff_fen", n_resamples=bootstrap_resamples, bootstrap_seed=derive_seed(20261231, "dw", sh, arm_label), rate_label="冲击下绝对W低于BASE比例", unified_v04_rule=unified_v04_bootstrap)
                if dw0_pairs and arm_label == "REF_B2_S2":
                    sh_map["ABS_DELTA_W0__NO_TRADE"] = paired_bootstrap_summary(dw0_pairs, metric_key="diff_fen", n_resamples=bootstrap_resamples, bootstrap_seed=derive_seed(20261231, "dw0", sh), rate_label="冲击下自持W0低于BASE比例", unified_v04_rule=unified_v04_bootstrap)
                if dg_pairs:
                    sh_map[f"GAIN_DELTA_G__{arm_label}"] = paired_bootstrap_summary(dg_pairs, metric_key="diff_fen", n_resamples=bootstrap_resamples, bootstrap_seed=derive_seed(20261231, "dg", sh, arm_label), rate_label="冲击下交易增益G低于BASE比例", unified_v04_rule=unified_v04_bootstrap)
        out[sh] = sh_map
    return out


def _build_stress_diagnosis(
    shocks: list[str],
    comparisons_by_shock: dict[str, dict[str, Any]],
    market_wide_summary: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if "BASE" not in shocks or len(shocks) <= 1:
        return {"available": False, "note": "仅运行单一场景，无跨冲击对比。"}
    base_mw = market_wide_summary.get("BASE", {}).get("B2+S2")
    base_b2_b1 = comparisons_by_shock.get("BASE", {}).get("SB_B2_minus_B1", {})
    rows = []
    for sh in shocks:
        if sh == "BASE":
            continue
        mw = market_wide_summary.get(sh, {}).get("B2+S2")
        c_b2b1 = comparisons_by_shock.get(sh, {}).get("SB_B2_minus_B1", {})
        c_s2s1 = comparisons_by_shock.get(sh, {}).get("SS_S2_minus_S1", {})
        c_b3b2 = comparisons_by_shock.get(sh, {}).get("SB_B3_minus_B2", {})
        dsr_delta = None
        util_delta = None
        if base_mw and mw:
            if base_mw.get("mean_delivery_success_rate") is not None and mw.get("mean_delivery_success_rate") is not None:
                dsr_delta = round(mw["mean_delivery_success_rate"] - base_mw["mean_delivery_success_rate"], 4)
            if base_mw.get("mean_weekly_purchased_utilization") is not None and mw.get("mean_weekly_purchased_utilization") is not None:
                util_delta = round(mw["mean_weekly_purchased_utilization"] - base_mw["mean_weekly_purchased_utilization"], 4)
        rows.append(
            {
                "shock_name": sh,
                "b2_minus_b1_mean_fen": c_b2b1.get("mean"),
                "b2_minus_b1_shift_vs_base_fen": (
                    round(c_b2b1["mean"] - base_b2_b1["mean"], 2)
                    if c_b2b1.get("mean") is not None and base_b2_b1.get("mean") is not None
                    else None
                ),
                "s2_minus_s1_mean_fen": c_s2s1.get("mean"),
                "b3_minus_b2_mean_fen": c_b3b2.get("mean"),
                "b2s2_delivery_success_rate": mw.get("mean_delivery_success_rate") if mw else None,
                "delivery_success_shift_vs_base": dsr_delta,
                "b2s2_weekly_utilization": mw.get("mean_weekly_purchased_utilization") if mw else None,
                "weekly_utilization_shift_vs_base": util_delta,
            }
        )
    return {"available": True, "shocks_vs_base": rows}


def _atomic_write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    w.writeheader()
    for row in rows:
        w.writerow(row)
    atomic_write_text(path, buf.getvalue())


def _write_runs_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "experiment", "shock_name", "master_seed", "preset", "arm_id",
        "bg_buyer", "bg_seller", "target_buyer_id", "target_buyer_strategy",
        "target_seller_id", "target_seller_strategy",
        "welfare_fen", "completed_task_value_fen", "friction_fen",
        "buyer_utility_sum_fen", "seller_utility_sum_fen",
        "buyer_negative_count", "seller_negative_count",
        "weekly_welfare_fen", "fixed_welfare_fen",
        "settled_count", "locked_count", "settled_volume_fen", "delivery_success_rate",
        "markdown_triggered_count", "latest_lock_offset_s",
        "tasks_completed", "tasks_total",
        "weekly_initial_native_bp", "weekly_seller_self_bp", "weekly_buyer_task_bp",
        "weekly_shortage_loss_bp", "weekly_expired_bp", "weekly_purchased_expired_bp",
        "weekly_delivered_bp", "weekly_expiry_rate", "weekly_purchased_utilization",
        "fixed_initial_native_pts", "fixed_seller_self_pts", "fixed_buyer_task_pts",
        "fixed_shortage_loss_pts", "fixed_expired_pts", "fixed_purchased_expired_pts",
        "fixed_delivered_pts", "fixed_expiry_rate", "fixed_purchased_utilization",
        "open_sell_orders_end", "open_buy_orders_end", "pending_settlements_end", "total_frozen_fen_end",
        "early_entry_violation_count",
        "conservation_ok", "welfare_identity_ok", "input_digest", "result_digest", "elapsed_s",
        "market_mode", "in_trading_tasks_completed", "post_close_tasks_completed",
        "in_trading_task_value_fen", "post_close_task_value_fen",
        "unique_locked_lots_count", "unique_settled_lots_count",
        "unique_locked_buyers_count", "unique_settled_buyers_count",
        "env_name",
    ]
    out_rows = []
    for job in jobs:
        r = results_by_key.get(job.run_key)
        if not r:
            continue
        mm = r["market_metrics"]
        bw = r["by_contract"]["WEEKLY"]
        bf = r["by_contract"]["FIXED"]
        bs = r["by_side"]
        td = r["terminal_drain"]
        d4 = r.get("delivery_rates_4way") or {}
        out_rows.append(
            {
                "run_key": r["run_key"],
                "experiment": r["experiment"],
                "shock_name": r["shock_name"],
                "master_seed": r["master_seed"],
                "preset": r["preset"],
                "arm_id": r["arm_id"],
                "bg_buyer": r["bg_buyer"],
                "bg_seller": r["bg_seller"],
                "target_buyer_id": r["target_buyer_id"] or "",
                "target_buyer_strategy": r["target_buyer_strategy"] or "",
                "target_seller_id": r["target_seller_id"] or "",
                "target_seller_strategy": r["target_seller_strategy"] or "",
                "welfare_fen": r["welfare_fen"],
                "completed_task_value_fen": r["completed_task_value_fen"],
                "friction_fen": r["friction_fen"],
                "buyer_utility_sum_fen": bs["BUYER"]["utility_sum_fen"],
                "seller_utility_sum_fen": bs["SELLER"]["utility_sum_fen"],
                "buyer_negative_count": bs["BUYER"]["negative_utility_count"],
                "seller_negative_count": bs["SELLER"]["negative_utility_count"],
                "weekly_welfare_fen": bw["welfare_fen"],
                "fixed_welfare_fen": bf["welfare_fen"],
                "settled_count": mm["settled_count"],
                "locked_count": mm["locked_count"],
                "settled_volume_fen": mm["settled_volume_fen"],
                "delivery_success_rate": mm["delivery_success_rate"]["value"],
                "markdown_triggered_count": mm["markdown_triggered_count"],
                "latest_lock_offset_s": mm.get("latest_lock_offset_s"),
                "tasks_completed": mm["tasks_completed"],
                "tasks_total": mm["tasks_total"],
                "weekly_initial_native_bp": bw["initial_native_units"],
                "weekly_seller_self_bp": bw["seller_self_consumed_units"],
                "weekly_buyer_task_bp": bw["buyer_task_consumed_units"],
                "weekly_shortage_loss_bp": bw["shortage_external_loss_units"],
                "weekly_expired_bp": bw["expired_units"],
                "weekly_purchased_expired_bp": bw.get("purchased_expired_units", 0),
                "weekly_delivered_bp": bw["delivered_units"],
                "weekly_expiry_rate": bw["overall_expiry_rate"]["value"],
                "weekly_purchased_utilization": bw["purchased_utilization"]["value"],
                "fixed_initial_native_pts": bf["initial_native_units"],
                "fixed_seller_self_pts": bf["seller_self_consumed_units"],
                "fixed_buyer_task_pts": bf["buyer_task_consumed_units"],
                "fixed_shortage_loss_pts": bf["shortage_external_loss_units"],
                "fixed_expired_pts": bf["expired_units"],
                "fixed_purchased_expired_pts": bf.get("purchased_expired_units", 0),
                "fixed_delivered_pts": bf["delivered_units"],
                "fixed_expiry_rate": bf["overall_expiry_rate"]["value"],
                "fixed_purchased_utilization": bf["purchased_utilization"]["value"],
                "open_sell_orders_end": td["open_sell_orders_end"],
                "open_buy_orders_end": td["open_buy_orders_end"],
                "pending_settlements_end": td["pending_settlements_end"],
                "total_frozen_fen_end": td["total_frozen_fen_end"],
                "early_entry_violation_count": r["early_entry_violation_count"],
                "conservation_ok": r["conservation_ok"],
                "welfare_identity_ok": r["welfare_identity_ok"],
                "input_digest": r["input_digest"],
                "result_digest": r["result_digest"],
                "elapsed_s": r["elapsed_s"],
                "market_mode": r.get("market_mode", "LEGACY"),
                "in_trading_tasks_completed": mm.get("in_trading_tasks_completed", mm["tasks_completed"]),
                "post_close_tasks_completed": mm.get("post_close_tasks_completed", 0),
                "in_trading_task_value_fen": mm.get("in_trading_task_value_fen", r["completed_task_value_fen"]),
                "post_close_task_value_fen": mm.get("post_close_task_value_fen", 0),
                "unique_locked_lots_count": d4.get("unique_locked_lots_count", 0),
                "unique_settled_lots_count": d4.get("unique_settled_lots_count", 0),
                "unique_locked_buyers_count": d4.get("unique_locked_buyers_count", 0),
                "unique_settled_buyers_count": d4.get("unique_settled_buyers_count", 0),
                "env_name": r.get("env_name", ""),
            }
        )
    _atomic_write_csv(path, fields, out_rows)


def _write_agents_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "experiment", "shock_name", "master_seed", "arm_id",
        "agent_id", "side", "role", "contract_type", "strategy",
        "initial_cash_fen", "final_available_fen", "final_frozen_fen", "cash_delta_fen",
        "completed_task_value_fen", "friction_fen", "net_utility_fen",
        "tasks_completed", "tasks_total", "task_consumed_units",
        "purchased_units", "purchased_consumed_units", "purchased_expired_units", "expired_units",
        "settled_buys", "settled_sells", "time_weighted_frozen_fen",
        "entry_time_s", "entry_wave", "first_decision_s", "first_trade_action_s", "early_action_violations",
        "in_trading_tasks_completed", "post_close_tasks_completed",
        "in_trading_task_value_fen", "post_close_task_value_fen",
    ]
    out_rows = []
    for job in jobs:
        r = results_by_key.get(job.run_key)
        if not r:
            continue
        for a in r["agents"]:
            out_rows.append(
                {
                    "run_key": r["run_key"],
                    "experiment": r["experiment"],
                    "shock_name": r["shock_name"],
                    "master_seed": r["master_seed"],
                    "arm_id": r["arm_id"],
                    **a,
                }
            )
    _atomic_write_csv(path, fields, out_rows)


def _write_lots_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "shock_name", "master_seed", "arm_id",
        "lot_id", "plan_id", "contract_type", "seller_user_id",
        "initial_units", "market_start_s", "available_at_s", "quota_expires_at_s",
        "initial_term_s", "initial_term_hours", "entry_term_s", "entry_term_hours",
        "seller_self_consumed_units", "seller_self_tasks_completed", "seller_self_task_value_fen",
        "settled_trade_id", "settled_settlement_id", "buyer_user_id", "settled_at_s", "post_settlement_usable_s", "actual_paid_fen",
        "buyer_task_consumed_units", "buyer_tasks_completed", "buyer_task_value_fen",
        "shortage_external_loss_units", "expired_units", "expired_owner", "conservation_ok",
    ]
    out_rows = []
    for job in jobs:
        r = results_by_key.get(job.run_key)
        if not r:
            continue
        for l in r.get("lots", []):
            out_rows.append(
                {
                    "run_key": r["run_key"],
                    "shock_name": r["shock_name"],
                    "master_seed": r["master_seed"],
                    "arm_id": r["arm_id"],
                    **l,
                }
            )
    _atomic_write_csv(path, fields, out_rows)


def _write_trades_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "shock_name", "master_seed", "arm_id",
        "trade_id", "settlement_id", "sell_order_id", "buy_order_id", "lot_id",
        "plan_id", "contract_type", "seller_user_id", "buyer_user_id", "lot_final_buyer_user_id",
        "quantity_units", "price_fen", "actual_paid_fen", "actual_delivered_units",
        "seller_original_ask_fen", "markdown_triggered",
        "buyer_friction_fen", "matched_tier_index",
        "market_start_s", "available_at_s", "quota_expires_at_s",
        "initial_term_s", "initial_term_hours", "entry_term_s", "entry_term_hours",
        "lock_remaining_s", "effective_remaining_s", "guaranteed_remaining_s", "post_settlement_usable_s",
        "match_mode", "locked_at_s", "delivery_deadline_at_s",
        "executed_at_s", "status", "failure_code",
        "buyer_task_consumed_units", "buyer_tasks_completed", "buyer_task_value_fen",
        "buyer_expired_units", "expired_units",
    ]
    out_rows = []
    for job in jobs:
        r = results_by_key.get(job.run_key)
        if not r:
            continue
        for t in r.get("trades", []):
            out_rows.append(
                {
                    "run_key": r["run_key"],
                    "shock_name": r["shock_name"],
                    "master_seed": r["master_seed"],
                    "arm_id": r["arm_id"],
                    **t,
                }
            )
    _atomic_write_csv(path, fields, out_rows)


def _write_intraday_15m_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "shock_name", "master_seed", "arm_id",
        "bin_index", "bin_start_offset_s", "bin_end_offset_s",
        "new_entries", "new_buyers", "new_sellers",
        "active_buyers", "active_sellers", "sellable_lots",
        "open_bids", "open_asks", "best_compatible_spread_fen", "uncrossed_compatible_spread_min_fen",
        "opp_crossed_locked", "opp_price_not_crossing", "opp_term_incompatible",
        "opp_one_sided_only", "opp_contract_mismatch", "opp_cancel_or_reprice",
        "cancels_reprices", "locks", "settled", "delivery_failed", "failed_by_reason_json",
        "cumulative_entered_buyers", "cumulative_entered_sellers",
        "acting_buyers_in_bin", "acting_sellers_in_bin",
        "eligible_buyers_in_bin", "eligible_sellers_in_bin",
        "resting_order_buyers_in_bin", "resting_order_sellers_in_bin",
        "spread_samples_count", "spread_zero_count", "uncrossed_spread_samples_count",
    ]
    out_rows = []
    for job in jobs:
        r = results_by_key.get(job.run_key)
        if not r:
            continue
        for b in r.get("intraday_15m_bins", []):
            cats = b.get("opportunities_by_category") or {}
            out_rows.append(
                {
                    "run_key": r["run_key"],
                    "shock_name": r["shock_name"],
                    "master_seed": r["master_seed"],
                    "arm_id": r["arm_id"],
                    "bin_index": b["bin_index"],
                    "bin_start_offset_s": b["bin_start_offset_s"],
                    "bin_end_offset_s": b["bin_end_offset_s"],
                    "new_entries": b["new_entries"],
                    "new_buyers": b["new_buyers"],
                    "new_sellers": b["new_sellers"],
                    "active_buyers": b["active_buyers"],
                    "active_sellers": b["active_sellers"],
                    "sellable_lots": b["sellable_lots"],
                    "open_bids": b["open_bids"],
                    "open_asks": b["open_asks"],
                    "best_compatible_spread_fen": b["best_compatible_spread_fen"],
                    "uncrossed_compatible_spread_min_fen": b["uncrossed_compatible_spread_min_fen"],
                    "opp_crossed_locked": cats.get("CROSSED_LOCKED", 0),
                    "opp_price_not_crossing": cats.get("PRICE_NOT_CROSSING", 0),
                    "opp_term_incompatible": cats.get("TERM_INCOMPATIBLE", 0),
                    "opp_one_sided_only": cats.get("ONE_SIDED_ONLY", 0),
                    "opp_contract_mismatch": cats.get("CONTRACT_MISMATCH", 0),
                    "opp_cancel_or_reprice": cats.get("CANCEL_OR_REPRICE", 0),
                    "cancels_reprices": b["cancels_reprices"],
                    "locks": b["locks"],
                    "settled": b["settled"],
                    "delivery_failed": b["delivery_failed"],
                    "failed_by_reason_json": json.dumps(b.get("failed_by_reason", {}), ensure_ascii=False, sort_keys=True),
                    "cumulative_entered_buyers": b.get("cumulative_entered_buyers", b["active_buyers"]),
                    "cumulative_entered_sellers": b.get("cumulative_entered_sellers", b["active_sellers"]),
                    "acting_buyers_in_bin": b.get("acting_buyers_in_bin", 0),
                    "acting_sellers_in_bin": b.get("acting_sellers_in_bin", 0),
                    "eligible_buyers_in_bin": b.get("eligible_buyers_in_bin", 0),
                    "eligible_sellers_in_bin": b.get("eligible_sellers_in_bin", 0),
                    "resting_order_buyers_in_bin": b.get("resting_order_buyers_in_bin", 0),
                    "resting_order_sellers_in_bin": b.get("resting_order_sellers_in_bin", 0),
                    "spread_samples_count": b.get("spread_samples_count", 0),
                    "spread_zero_count": b.get("spread_zero_count", 0),
                    "uncrossed_spread_samples_count": b.get("uncrossed_spread_samples_count", 0),
                }
            )
    _atomic_write_csv(path, fields, out_rows)


def _write_shock_windows_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "shock_name", "master_seed", "arm_id",
        "scope", "phase", "present_agents", "locks", "settled", "delivery_failed",
        "order_actions_json", "opportunities_json", "repricing_testable", "repricing_note",
        "true_repricing_testable", "affected_exposure_json",
    ]
    out_rows = []
    for job in jobs:
        r = results_by_key.get(job.run_key)
        if not r:
            continue
        swa = r.get("shock_window_activity") or {}
        exp_raw = swa.get("affected_agent_exposure") or {}
        exp_compact = {k: v for k, v in exp_raw.items() if k != "per_agent"}
        for scope in ("market_wide", "affected_agents"):
            pmap = swa.get(scope) or {}
            for ph, pinfo in pmap.items():
                out_rows.append(
                    {
                        "run_key": r["run_key"],
                        "shock_name": r["shock_name"],
                        "master_seed": r["master_seed"],
                        "arm_id": r["arm_id"],
                        "scope": scope,
                        "phase": ph,
                        "present_agents": pinfo.get("present_agents"),
                        "locks": pinfo.get("locks", 0),
                        "settled": pinfo.get("settled", 0),
                        "delivery_failed": pinfo.get("delivery_failed", 0),
                        "order_actions_json": json.dumps(pinfo.get("order_actions", {}), ensure_ascii=False, sort_keys=True),
                        "opportunities_json": json.dumps(pinfo.get("opportunities_by_category", {}), ensure_ascii=False, sort_keys=True),
                        "repricing_testable": swa.get("repricing_testable", False),
                        "repricing_note": swa.get("repricing_note") or "",
                        "true_repricing_testable": swa.get("true_repricing_testable", False),
                        "affected_exposure_json": json.dumps(exp_compact, ensure_ascii=False, sort_keys=True) if scope == "affected_agents" else "{}",
                    }
                )
    _atomic_write_csv(path, fields, out_rows)


def _write_markdown_events_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "shock_name", "master_seed", "arm_id",
        "order_id", "lot_id", "seller_user_id", "contract_type",
        "triggered_at_s", "quota_expires_at_s",
        "original_ask_price_fen", "previous_price_fen", "new_price_fen",
        "best_bid_at_listing_fen", "best_bid_at_trigger_fen",
        "effective_remaining_at_trigger_s", "matched_immediately",
        "matched_price_fen", "unmatched_reason", "final_order_status",
    ]
    out_rows = []
    for job in jobs:
        r = results_by_key.get(job.run_key)
        if not r:
            continue
        for m in r.get("markdown_events", []):
            out_rows.append(
                {
                    "run_key": r["run_key"],
                    "shock_name": r["shock_name"],
                    "master_seed": r["master_seed"],
                    "arm_id": r["arm_id"],
                    **m,
                }
            )
    _atomic_write_csv(path, fields, out_rows)


def _write_paired_diffs_csv(path: Path, paired_rows: list[dict[str, Any]]) -> None:
    fields = [
        "shock_name", "experiment", "comparison", "master_seed", "agent_id",
        "strategy_a", "strategy_b", "a_utility_fen", "b_utility_fen", "diff_fen",
        "cash_payment_saving_fen", "friction_saving_fen", "task_value_delta_fen", "extra_tasks",
    ]
    _atomic_write_csv(path, fields, paired_rows)
