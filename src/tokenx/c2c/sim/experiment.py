"""Paired backtest runner, fixed-seed bootstrap inference, code-fingerprinted checkpoint/resume, and full audit export."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.rng import (
    ENGINE_VERSION,
    atomic_write_text,
    canonical_sha256,
    compute_code_fingerprint,
    derive_seed,
    get_git_status_info,
    substream,
)
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint

ALL_SHOCKS = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")
MARKET_WIDE_ARMS: tuple[tuple[str, str, str], ...] = (
    ("MW_B0_S0", "B0", "S0"),
    ("MW_B1_S1", "B1", "S1"),
    ("MW_B2_S1", "B2", "S1"),
    ("MW_B2_S2", "B2", "S2"),
    ("MW_B3_S2", "B3", "S2"),
    ("MW_B3_S3", "B3", "S3"),
)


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


def get_code_version() -> str:
    return str(get_git_status_info()["git_head"])


def select_target_agents(preset: str, master_seed: int, scenarios_cfg: dict[str, Any] | None = None) -> tuple[str, str]:
    """Deterministically assign 1 target WEEKLY buyer & 1 target WEEKLY seller by seed rotation BEFORE running."""
    bp = generate_world_blueprint(preset=preset, shock_name="BASE", master_seed=master_seed, config=scenarios_cfg)
    w_buyers = sorted(a.agent_id for a in bp.agents if a.side == "BUYER" and a.contract_type == "WEEKLY")
    w_sellers = sorted(a.agent_id for a in bp.agents if a.side == "SELLER" and a.contract_type == "WEEKLY")
    if not w_buyers or not w_sellers:
        raise ValueError(f"Preset {preset} must have at least 1 WEEKLY buyer and 1 WEEKLY seller")
    tb = w_buyers[int(master_seed) % len(w_buyers)]
    ts = w_sellers[int(master_seed) % len(w_sellers)]
    return tb, ts


def _strict_json_loads(raw_text: str) -> Any:
    """Parse JSON strictly rejecting duplicate keys in any object."""

    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"JSON 包含重复键: {k!r}")
            out[k] = v
        return out

    return json.loads(raw_text, object_pairs_hook=_no_dups)


def _compute_canonical_economic_digest(rec: dict[str, Any]) -> str:
    """Independently recompute result_digest from a run record's pure economic fields (excludes wall-clock/paths)."""
    payload = {
        "engine_version": rec["engine_version"],
        "synthetic_data": True,
        "scenario_version": rec["scenario_version"],
        "preset": rec["preset"],
        "shock_name": rec["shock_name"],
        "master_seed": int(rec["master_seed"]),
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
        "agents": rec["agents"],
        "lots": rec["lots"],
        "trades": rec["trades"],
    }
    return canonical_sha256(payload)


def _compute_record_integrity_digest(rec: dict[str, Any]) -> str:
    """Compute canonical integrity digest over all reusable economic & audit fields (excludes elapsed_s/has_saved_artifacts)."""
    payload = {
        "engine_version": rec["engine_version"],
        "scenario_version": rec["scenario_version"],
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
        "agents": rec["agents"],
        "lots": rec["lots"],
        "trades": rec["trades"],
        "markdown_events": rec["markdown_events"],
    }
    return canonical_sha256(payload)


def _expected_strategy_map_for_job(job: RunJob, bp: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for a in bp.agents:
        code = job.bg_buyer if a.side == "BUYER" else job.bg_seller
        if job.target_buyer_id and a.agent_id == job.target_buyer_id and job.target_buyer_strategy:
            code = job.target_buyer_strategy
        if job.target_seller_id and a.agent_id == job.target_seller_id and job.target_seller_strategy:
            code = job.target_seller_strategy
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

    required_fields = (
        "engine_version", "scenario_version", "run_key", "experiment", "shock_name",
        "master_seed", "preset", "arm_id", "bg_buyer", "bg_seller",
        "target_buyer_id", "target_buyer_strategy", "target_seller_id", "target_seller_strategy",
        "strategy_map", "input_digest", "result_digest", "record_integrity_digest",
        "welfare_fen", "completed_task_value_fen", "friction_fen",
        "welfare_identity_ok", "conservation_ok", "early_entry_violation_count",
        "terminal_drain", "by_side", "market_metrics", "by_contract",
        "agents", "lots", "trades", "markdown_events",
    )
    for fld in required_fields:
        if fld not in rec:
            _fail(fld, "<present>", "<missing>")

    # Metadata & job alignment
    for fld, exp_val in (
        ("engine_version", ENGINE_VERSION),
        ("scenario_version", expected_bp.scenario_version),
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
        if rec.get(fld) != exp_val:
            _fail(fld, exp_val, rec.get(fld))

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
    bp = generate_world_blueprint(
        preset=job.preset,
        shock_name=job.shock_name,
        master_seed=job.master_seed,
        config=scenarios_cfg,
    )
    strategies: dict[str, Any] = {}
    for a in bp.agents:
        code = job.bg_buyer if a.side == "BUYER" else job.bg_seller
        if job.target_buyer_id and a.agent_id == job.target_buyer_id and job.target_buyer_strategy:
            code = job.target_buyer_strategy
        if job.target_seller_id and a.agent_id == job.target_seller_id and job.target_seller_strategy:
            code = job.target_seller_strategy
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
                        "run_key": job.run_key,
                        "preset": bp.preset,
                        "shock_name": bp.shock_name,
                        "master_seed": bp.master_seed,
                        "scenario_version": bp.scenario_version,
                        "input_digest": bp.input_digest,
                        "strategy_map": summary["strategy_map"],
                        "agent_count": len(bp.agents),
                        "task_count": len(bp.tasks),
                        "shocks": [
                            {"shock_id": s.shock_id, "shock_name": s.shock_name, "trigger_at_s": s.trigger_at_s, "summary": s.summary}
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
        "engine_version": ENGINE_VERSION,
        "scenario_version": summary["scenario_version"],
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
        "agents": summary["agents"],
        "lots": summary["lots"],
        "trades": summary["trades"],
        "trades_count": len(summary["trades"]),
        "markdown_events": summary["markdown_events"],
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
) -> dict[str, Any]:
    """Fixed-seed paired bootstrap resampling over independent `seed` units (NEVER orders/agents!)."""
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
            "small_sample_warning": True,
            "evidence_note": "无有效样本",
        }

    vals = [int(p[metric_key]) for p in pairs]
    sorted_vals = sorted(vals)
    mean_v = sum(vals) / n
    mid = n // 2
    med_v = float(sorted_vals[mid]) if n % 2 == 1 else (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0
    p10_idx = max(0, min(n - 1, int(0.10 * (n - 1))))
    p10_v = sorted_vals[p10_idx]

    wins = sum(1 for v in vals if v > 0)
    ties = sum(1 for v in vals if v == 0)
    losses = sum(1 for v in vals if v < 0)

    worst_row = min(pairs, key=lambda r: (int(r[metric_key]), int(r["master_seed"])))
    best_row = max(pairs, key=lambda r: (int(r[metric_key]), -int(r["master_seed"])))

    rng = substream(bootstrap_seed, "paired_bootstrap", metric_key, n)
    boot_means: list[float] = []
    for _ in range(n_resamples):
        s = 0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        boot_means.append(s / n)
    boot_means.sort()
    lo_idx = int(0.025 * (n_resamples - 1))
    hi_idx = int(0.975 * (n_resamples - 1))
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
    return {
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
        "n_resamples": n_resamples,
        "small_sample_warning": small_sample,
        "evidence_note": note,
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
) -> tuple[list[RunJob], dict[tuple[str, int], tuple[str, str]]]:
    """Plan deduplicated RunJobs sharing reference B2+S2 worlds across Exp 1 and Exp 2."""
    jobs_by_key: dict[str, RunJob] = {}
    targets_by_shock_seed: dict[tuple[str, int], tuple[str, str]] = {}

    sample_seed = seeds[0] if seeds else None
    sample_shock = shocks[0] if shocks else None

    for shock in shocks:
        for seed in seeds:
            tb, ts = select_target_agents(preset, seed, scenarios_cfg)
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
            ) -> None:
                rkey = f"{shock}__s{seed}__{arm_id}"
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
                )

            is_rep = (seed == sample_seed and shock == sample_shock)

            # Reference world B2+S2 (shared across single_buyer, single_seller, market_wide, primary)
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
    bootstrap_resamples: int = 2000,
    scenarios_cfg: dict[str, Any] | None = None,
    strategy_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run a code-fingerprinted, atomically checkpointed paired backtest batch with strict integrity guards."""
    from tokenx.c2c.sim.report import render_backtest_markdown

    t_start = time.perf_counter()
    scenarios_cfg = scenarios_cfg or load_scenarios_config()
    strategy_params = strategy_params or load_strategy_params()

    if shocks is None:
        shocks = ["BASE"] if mode == "primary" else (["BASE", "SELLER_RETURN"] if mode == "quick" else list(ALL_SHOCKS))
    if seeds is None:
        if mode == "quick":
            seeds = list(strategy_params.get("dev_seeds", [7, 11, 23]))
        else:
            s0 = int(strategy_params.get("eval_seeds_start", 1001))
            cnt = int(strategy_params.get("eval_seeds_count", 30))
            seeds = list(range(s0, s0 + cnt))
    if experiments is None:
        if mode == "primary":
            experiments = ["primary"]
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
    out_path.mkdir(parents=True, exist_ok=True)

    code_fingerprint = compute_code_fingerprint()
    git_info = get_git_status_info()

    # Pure economic config snapshot (excludes batch_id, output path, wall-clock, worker count!)
    economic_config_payload = {
        "engine_version": ENGINE_VERSION,
        "mode": mode,
        "preset": preset,
        "shocks": list(shocks),
        "seeds": list(seeds),
        "experiments": list(experiments),
        "include_ablations": bool(include_ablations),
        "bootstrap_resamples": int(bootstrap_resamples),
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
    )
    planned_keys = sorted(j.run_key for j in jobs)

    progress_file = out_path / "progress.json"
    results_by_key: dict[str, dict[str, Any]] = {}
    failed_runs: dict[str, str] = {}
    jobs_by_key = {j.run_key: j for j in jobs}

    if resume:
        if not progress_file.exists():
            raise ValueError(
                f"指定了 --resume 但未找到可信断点文件 {progress_file}，拒绝将目录当作全新批次执行"
            )
        try:
            saved = _strict_json_loads(progress_file.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"断点检查点 progress.json 损坏或含重复键，拒绝续跑（旧产物已保留）：{exc}") from exc

        if not isinstance(saved, dict):
            raise ValueError("progress.json 根节点必须为 JSON 对象（旧产物已保留）")

        mismatches: list[str] = []
        if saved.get("engine_version") != ENGINE_VERSION:
            mismatches.append(f"engine_version: saved={saved.get('engine_version')} != current={ENGINE_VERSION}")
        if saved.get("code_fingerprint") != code_fingerprint:
            mismatches.append(f"code_fingerprint: saved={str(saved.get('code_fingerprint'))[:12]} != current={code_fingerprint[:12]}")
        if saved.get("config_digest") != config_digest:
            mismatches.append(f"config_digest: saved={str(saved.get('config_digest'))[:12]} != current={config_digest[:12]}")
        if saved.get("planned_run_keys") != planned_keys:
            mismatches.append("planned_run_keys 不一致")
        if mismatches:
            raise ValueError(
                f"断点校验失败，禁止混用不同代码或配置的新旧结果（旧产物已保留，请新建批次目录）：{'; '.join(mismatches)}"
            )

        raw_completed = saved.get("completed_runs")
        if not isinstance(raw_completed, dict):
            raise ValueError("progress.json 缺少有效的 completed_runs 字典")
        raw_failed = saved.get("failed_runs", {})
        if not isinstance(raw_failed, dict):
            raise ValueError("progress.json 的 failed_runs 必须为字典")

        planned_set_check = set(planned_keys)
        unknown_completed = sorted(set(raw_completed.keys()) - planned_set_check)
        if unknown_completed:
            raise ValueError(f"progress.json 存在未知或错位运行键（旧产物已保留）：{unknown_completed[:5]}")
        unknown_failed = sorted(set(raw_failed.keys()) - planned_set_check)
        if unknown_failed:
            raise ValueError(f"progress.json.failed_runs 存在未知运行键（旧产物已保留）：{unknown_failed[:5]}")

        # Deeply validate EVERY saved completed run against independently generated world blueprint & economic identities!
        world_cache: dict[tuple[str, int], Any] = {}
        for rk, rec in raw_completed.items():
            job_obj = jobs_by_key[rk]
            wkey = (job_obj.shock_name, int(job_obj.master_seed))
            if wkey not in world_cache:
                world_cache[wkey] = generate_world_blueprint(
                    preset=job_obj.preset,
                    shock_name=job_obj.shock_name,
                    master_seed=int(job_obj.master_seed),
                    config=scenarios_cfg,
                )
            _validate_resumed_run_record(rk, rec, job_obj, world_cache[wkey])

        results_by_key = dict(raw_completed)
        failed_runs = dict(raw_failed)

    pending_jobs = [j for j in jobs if j.run_key not in results_by_key]

    def _save_progress() -> None:
        atomic_write_text(
            progress_file,
            json.dumps(
                {
                    "batch_id": batch_id,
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
    if pending_jobs:
        if workers == 1:
            for idx, job in enumerate(pending_jobs, 1):
                try:
                    results_by_key[job.run_key] = execute_single_job(job, scenarios_cfg, strategy_params)
                    failed_runs.pop(job.run_key, None)
                except Exception as exc:
                    failed_runs[job.run_key] = f"{type(exc).__name__}: {exc}"
                if idx % 20 == 0 or idx == len(pending_jobs):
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
                    if done_cnt % 25 == 0 or done_cnt == len(pending_jobs):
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
        bootstrap_resamples=bootstrap_resamples,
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

    report_md = render_backtest_markdown(summary)
    atomic_write_text(out_path / "report.md", report_md)

    manifest = {
        "synthetic_data": True,
        "engine_version": ENGINE_VERSION,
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
        "total_jobs": len(jobs),
        "completed_jobs": len(results_by_key),
        "failed_jobs": len(failed_runs),
        "missing_jobs": len(missing_keys),
        "early_entry_violation_total": early_entry_total,
        "validation_ok": validation_ok,
        "validation_errors": validation_errors,
        "elapsed_total_s": summary["elapsed_total_s"],
        "files": [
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
        ],
        "sample_runs": sorted(j.run_key for j in jobs if j.keep_artifacts and j.run_key in results_by_key),
    }
    atomic_write_text(out_path / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return summary


def _term_label(hours: float) -> str:
    h = int(round(hours))
    return f"{h}h"


def _aggregate_batch_results(
    *,
    batch_id: str,
    mode: str,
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
    markdown_diagnostics_by_shock: dict[str, dict[str, Any]] = {}
    primary_decomp_rows: list[dict[str, Any]] = []

    def get_run(shock: str, seed: int, arm_id: str) -> dict[str, Any] | None:
        return results_by_key.get(f"{shock}__s{seed}__{arm_id}")

    for shock in shocks:
        comp_map: dict[str, list[dict[str, Any]]] = {}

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
        if "primary" in experiments or "single_buyer" in experiments:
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
                    term_counts = Counter(_term_label(t["initial_term_hours"]) for t in all_settled_trades)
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
                        # Explicitly separate all-sample mean expiry vs purchased expiry ratio!
                        "mean_expired_units": round(sum(a["expired_units"] for _, a, _ in rows_a) / n_s, 2),
                        "purchased_expiry_rate": _safe_ratio(tot_purch_exp, tot_purch_units, "无实际买入量"),
                        "mean_time_weighted_frozen_fen": round(sum(a["time_weighted_frozen_fen"] for _, a, _ in rows_a) / n_s, 2),
                        "settled_buy_agent_count": len(settled_agents),
                        "settled_buy_rate": round(len(settled_agents) / n_s, 4),
                        "settled_buy_trade_count": len(all_settled_trades),
                        "initial_term_counts": {k: int(term_counts.get(k, 0)) for k in ("3h", "5h", "9h")},
                        "short_package_buy_rate": _safe_ratio(short_cnt, len(all_settled_trades), "无成功买入成交"),
                        "mean_effective_r_s": round(sum(r_vals) / len(r_vals), 1) if r_vals else None,
                        # Explicit 2 denominators for negative utility: all samples vs settled-only!
                        "abs_negative_utility_rate": _safe_ratio(neg_all, n_s, "无有效样本"),
                        "settled_negative_utility_rate": _safe_ratio(neg_settled, len(settled_agents), "无成功成交样本"),
                    }
            single_buyer_summary[shock] = sb_stats

            for seed in seeds:
                tb, _ = targets_by_shock_seed[(shock, seed)]
                r_b0 = get_run(shock, seed, "SB_B0")
                r_b1 = get_run(shock, seed, "SB_B1")
                r_b2 = get_run(shock, seed, "REF_B2_S2")
                r_b3 = get_run(shock, seed, "SB_B3")
                r_b3l0 = get_run(shock, seed, "SB_B3_L0")
                if r_b2 and r_b1:
                    a2, a1 = _agent_row(r_b2, tb), _agent_row(r_b1, tb)
                    cash_saving = int(a2["cash_delta_fen"]) - int(a1["cash_delta_fen"])
                    fric_saving = -(int(a2["friction_fen"]) - int(a1["friction_fen"]))
                    task_val_delta = int(a2["completed_task_value_fen"]) - int(a1["completed_task_value_fen"])
                    diff_u = int(a2["net_utility_fen"]) - int(a1["net_utility_fen"])
                    if cash_saving + fric_saving + task_val_delta != diff_u:
                        raise AssertionError(f"Primary B2-B1 decomposition mismatch on {shock} seed={seed}")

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
                if r_b2 and r_b0:
                    a2, a0 = _agent_row(r_b2, tb), _agent_row(r_b0, tb)
                    add_pair("SB_B2_minus_B0", "single_buyer", seed, tb, "B2", "B0", a2["net_utility_fen"], a0["net_utility_fen"])
                if r_b1 and r_b0:
                    a1, a0 = _agent_row(r_b1, tb), _agent_row(r_b0, tb)
                    add_pair("SB_B1_minus_B0", "single_buyer", seed, tb, "B1", "B0", a1["net_utility_fen"], a0["net_utility_fen"])
                if r_b3 and r_b2:
                    a3, a2 = _agent_row(r_b3, tb), _agent_row(r_b2, tb)
                    add_pair(
                        "SB_B3_minus_B2",
                        "single_buyer",
                        seed,
                        tb,
                        "B3",
                        "B2",
                        a3["net_utility_fen"],
                        a2["net_utility_fen"],
                        {"a_tasks": a3["tasks_completed"], "b_tasks": a2["tasks_completed"], "a_settled": a3["settled_buys"], "b_settled": a2["settled_buys"]},
                    )
                if r_b3 and r_b1:
                    a3, a1 = _agent_row(r_b3, tb), _agent_row(r_b1, tb)
                    add_pair("SB_B3_minus_B1", "single_buyer", seed, tb, "B3", "B1", a3["net_utility_fen"], a1["net_utility_fen"])
                if r_b3 and r_b3l0:
                    a3, al0 = _agent_row(r_b3, tb), _agent_row(r_b3l0, tb)
                    add_pair("SB_B3_minus_B3_L0", "single_buyer", seed, tb, "B3", "B3_L0", a3["net_utility_fen"], al0["net_utility_fen"])

        # ---- Exp 1b: Single-Seller Replacement ----
        if "single_seller" in experiments:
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
                    if scode in ("S2", "S2_D60"):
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
                for cid, ra, sa, rb, sb in (
                    ("SS_S2_minus_S1", r_s2, "S2", r_s1, "S1"),
                    ("SS_S2_minus_S0", r_s2, "S2", r_s0, "S0"),
                    ("SS_S1_minus_S0", r_s1, "S1", r_s0, "S0"),
                    ("SS_S3_minus_S2", r_s3, "S3", r_s2, "S2"),
                    ("SS_S3_minus_S0", r_s3, "S3", r_s0, "S0"),
                    ("SS_S2_D60_minus_S2", r_s2d60, "S2_D60", r_s2, "S2"),
                ):
                    if ra and rb:
                        aa, ab = _agent_row(ra, ts), _agent_row(rb, ts)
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
        if "market_wide" in experiments:
            mw_stats: dict[str, dict[str, Any]] = {}
            no_trade_by_seed = {seed: get_run(shock, seed, "MW_B0_S0") for seed in seeds}

            for mw_arm, mb, ms in MARKET_WIDE_ARMS:
                lookup_arm = "REF_B2_S2" if mw_arm == "MW_B2_S2" else mw_arm
                runs = [(seed, get_run(shock, seed, lookup_arm)) for seed in seeds]
                runs = [(seed, r) for seed, r in runs if r is not None]
                if not runs:
                    continue
                n = len(runs)

                # Sum in exact integers per run first, verify buyer_sum + seller_sum == W!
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

                w_term_counts: Counter[str] = Counter()
                w_delivered_total = 0
                w_purch_exp_total = 0
                f_delivered_total = 0
                f_purch_exp_total = 0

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

                    # Compare exact same agent against no-trade baseline B0+S0 in same seed!
                    r_nt = no_trade_by_seed.get(seed)
                    if r_nt is not None:
                        nt_u = {a["agent_id"]: int(a["net_utility_fen"]) for a in r_nt["agents"]}
                        for a in r["agents"]:
                            if int(a["net_utility_fen"]) < nt_u.get(a["agent_id"], 0):
                                if a["side"] == "BUYER":
                                    buyer_worse_nt += 1
                                else:
                                    seller_worse_nt += 1

                    w_delivered_total += int(r["by_contract"]["WEEKLY"]["delivered_units"])
                    w_purch_exp_total += int(r["by_contract"]["WEEKLY"].get("purchased_expired_units", 0))
                    f_delivered_total += int(r["by_contract"]["FIXED"]["delivered_units"])
                    f_purch_exp_total += int(r["by_contract"]["FIXED"].get("purchased_expired_units", 0))
                    for t in r.get("trades", []):
                        if t["status"] == "SETTLED" and t["contract_type"] == "WEEKLY":
                            w_term_counts[_term_label(t["initial_term_hours"])] += 1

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
                    # Two-sided per-capita & distributional counts strictly from THIS combo's own runs!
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
                    "mean_tasks_completed": round(sum(r["market_metrics"]["tasks_completed"] for _, r in runs) / n, 2),
                    "mean_tasks_total": round(sum(r["market_metrics"]["tasks_total"] for _, r in runs) / n, 2),
                    "total_settled_count": tot_settled_mw,
                    "total_locked_count": tot_locked_mw,
                    "mean_settled_count": round(tot_settled_mw / n, 2),
                    "mean_locked_count": round(tot_locked_mw / n, 2),
                    "mean_delivery_success_rate": round(sum(dsr_vals) / len(dsr_vals), 4) if dsr_vals else None,
                    "pooled_delivery_success_rate": _safe_ratio(tot_settled_mw, tot_locked_mw, "无锁定交割单"),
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
                for cid, ra, sa, rb, sb in (
                    ("MW_B2S2_minus_B0S0", r22, "B2+S2", r00, "B0+S0"),
                    ("MW_B3S3_minus_B0S0", r33, "B3+S3", r00, "B0+S0"),
                    ("MW_B2S1_minus_B1S1", r21, "B2+S1", r11, "B1+S1"),
                    ("MW_B2S2_minus_B2S1", r22, "B2+S2", r21, "B2+S1"),
                    ("MW_B3S2_minus_B2S2", r32, "B3+S2", r22, "B2+S2"),
                    ("MW_B3S3_minus_B3S2", r33, "B3+S3", r32, "B3+S2"),
                ):
                    if ra and rb:
                        add_pair(cid, "market_wide", seed, "MARKET", sa, sb, ra["welfare_fen"], rb["welfare_fen"])

        comparisons_by_shock[shock] = {
            cid: paired_bootstrap_summary(
                rows,
                n_resamples=bootstrap_resamples,
                bootstrap_seed=derive_seed(20261231, shock, cid),
                rate_label=("总福利低于对照比例" if cid.startswith("MW_") else "相对跑输率 (ΔU<0)"),
            )
            for cid, rows in comp_map.items()
        }

    # Primary test decomposition & exploratory Regular vs Rush subgroups
    primary_decomposition = _summarize_primary_decomposition(primary_decomp_rows, bootstrap_resamples)

    # Direct same-seed Shock minus BASE Paired Difference-in-Differences (Section 四.6!)
    shock_vs_base_did = _build_shock_vs_base_did(shocks, paired_rows, bootstrap_resamples)

    primary_test = comparisons_by_shock.get("BASE", {}).get("SB_B2_minus_B1")
    primary_pairs = [
        r for r in paired_rows if r["shock_name"] == "BASE" and r["comparison"] == "SB_B2_minus_B1"
    ]
    worst_case_detail = None
    if primary_pairs:
        worst_p = min(primary_pairs, key=lambda r: (r["diff_fen"], r["master_seed"]))
        worst_case_detail = {
            "scope": "BASE 主检验 SB_B2_minus_B1",
            **worst_p,
            "is_negative": worst_p["diff_fen"] < 0,
        }

    stress_diagnosis = _build_stress_diagnosis(shocks, comparisons_by_shock, market_wide_summary)

    return {
        "synthetic_data": True,
        "engine_version": ENGINE_VERSION,
        "code_version": git_info["git_head"],
        "git_dirty": git_info["git_dirty"],
        "code_fingerprint": code_fingerprint,
        "batch_id": batch_id,
        "mode": mode,
        "is_quick_mode": (mode == "quick"),
        "preset": preset,
        "scenario_version": scenarios_cfg.get("config_version", "sim-scenarios-v1.0"),
        "strategy_params_version": strategy_params.get("params_version", "strategy-params-v1.0-frozen"),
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
        "primary_pairs": primary_pairs,
        "primary_decomposition": primary_decomposition,
        "worst_case_detail": worst_case_detail,
        "single_buyer_by_shock": single_buyer_summary,
        "single_seller_by_shock": single_seller_summary,
        "market_wide_by_shock": market_wide_summary,
        "paired_comparisons_by_shock": comparisons_by_shock,
        "markdown_diagnostics_by_shock": markdown_diagnostics_by_shock,
        "shock_vs_base_did": shock_vs_base_did,
        "stress_diagnosis": stress_diagnosis,
        "paired_rows": paired_rows,
    }


def _summarize_primary_decomposition(rows: list[dict[str, Any]], bootstrap_resamples: int) -> dict[str, Any]:
    if not rows:
        return {"available": False}
    n = len(rows)
    mean_diff = round(sum(r["diff_fen"] for r in rows) / n, 2)
    mean_cash = round(sum(r["cash_payment_saving_fen"] for r in rows) / n, 2)
    mean_fric = round(sum(r["friction_saving_fen"] for r in rows) / n, 2)
    mean_tval = round(sum(r["task_value_delta_fen"] for r in rows) / n, 2)
    mean_extra_tasks = round(sum(r["extra_tasks"] for r in rows) / n, 2)

    subgroups: dict[str, Any] = {}
    for role in ("WEEKLY_REGULAR_BUYER", "WEEKLY_RUSH_BUYER"):
        sub = [r for r in rows if r["role"] == role]
        if sub:
            k = len(sub)
            bs = paired_bootstrap_summary(
                sub,
                metric_key="diff_fen",
                n_resamples=bootstrap_resamples,
                bootstrap_seed=derive_seed(20261231, "subgroup", role),
            )
            subgroups[role] = {
                "exploratory": True,
                "n_seeds": k,
                "mean_diff_fen": bs["mean"],
                "median_diff_fen": bs["median"],
                "ci95_low": bs["ci95_low"],
                "ci95_high": bs["ci95_high"],
                "win_tie_loss": [bs["win_count"], bs["tie_count"], bs["loss_count"]],
                "mean_cash_payment_saving_fen": round(sum(r["cash_payment_saving_fen"] for r in sub) / k, 2),
                "mean_friction_saving_fen": round(sum(r["friction_saving_fen"] for r in sub) / k, 2),
                "mean_task_value_delta_fen": round(sum(r["task_value_delta_fen"] for r in sub) / k, 2),
                "mean_extra_tasks": round(sum(r["extra_tasks"] for r in sub) / k, 2),
            }

    return {
        "available": True,
        "n_seeds": n,
        "mean_diff_fen": mean_diff,
        "mean_cash_payment_saving_fen": mean_cash,
        "mean_friction_saving_fen": mean_fric,
        "mean_task_value_delta_fen": mean_tval,
        "mean_extra_tasks": mean_extra_tasks,
        "subgroups_exploratory": subgroups,
        "per_seed": rows,
    }


def _build_shock_vs_base_did(
    shocks: list[str], paired_rows: list[dict[str, Any]], bootstrap_resamples: int
) -> dict[str, dict[str, Any]]:
    if "BASE" not in shocks or len(shocks) <= 1:
        return {}
    by_key: dict[tuple[str, str, int], dict[str, Any]] = {
        (r["shock_name"], r["comparison"], int(r["master_seed"])): r for r in paired_rows
    }
    target_comps = (
        "SB_B2_minus_B1",
        "SB_B3_minus_B2",
        "SS_S2_minus_S1",
        "SS_S3_minus_S2",
        "SS_S2_minus_S0",
        "MW_B2S2_minus_B0S0",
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
                )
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
        "entry_time_s", "first_decision_s", "first_trade_action_s", "early_action_violations",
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
        "initial_units", "market_start_s", "quota_expires_at_s", "initial_term_s", "initial_term_hours",
        "seller_self_consumed_units", "seller_self_tasks_completed", "seller_self_task_value_fen",
        "settled_trade_id", "settled_settlement_id", "buyer_user_id", "settled_at_s", "actual_paid_fen",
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
        "market_start_s", "quota_expires_at_s", "initial_term_s", "initial_term_hours",
        "effective_remaining_s", "match_mode", "locked_at_s", "delivery_deadline_at_s",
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
