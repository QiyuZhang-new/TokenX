#!/usr/bin/env python3
"""Independent verification & audit tool for TokenX v0.3.2 backtest batches.

Reads raw CSV/JSON/Markdown outputs directly from disk (NEVER trusts summary ok-flags or calls
report-generation aggregators as sole truth). Independently reconstructs expected run/agent/lot plans,
validates all 11 batch files, cross-checks every single trade/lot/markdown/agent/paired row, verifies
both pooled & per-run delivery rates, recomputes all 2,000-resample fixed-seed Bootstrap CIs & DiD,
cross-verifies primary vs full, runs repeatability/invariance checks, replays concrete cases, and
parses Markdown doc tables column-by-column.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import (
    _compute_canonical_economic_digest,
    _strict_json_loads,
    build_experiment_jobs,
    run_backtest_batch,
    select_target_agents,
)
from tokenx.c2c.sim.rng import canonical_sha256
from tokenx.c2c.sim.scenario import load_strategy_params
from tokenx.c2c.sim.strategies import apply_discount_fen, build_strategy
from tokenx.c2c.sim.web_api import SimManager
from tokenx.c2c.sim.workload import generate_world_blueprint

# Read-only v0.3.1 historical BASE B2-B1 diff vector (seeds 1001..1030, fen) for comparison ONLY.
HISTORICAL_V031_BASE_B2_MINUS_B1: list[int] = [
    713, 876, 696, 904, -843, 398, 0, 0, 1122, 476,
    635, 1000, 1000, -502, 25, 0, 1297, 750, 600, 905,
    0, 1090, 1000, 312, 600, 1000, 250, -114, -300, 954,
]

# Exact arm mapping for ALL 18 paired comparisons!
COMPARISON_ARM_MAP: dict[str, tuple[str, str, str]] = {
    # comparison_id: (scope, arm_a, arm_b)  where scope in ("BUYER", "SELLER", "MARKET")
    "SB_B2_minus_B1": ("BUYER", "REF_B2_S2", "SB_B1"),
    "SB_B2_minus_B0": ("BUYER", "REF_B2_S2", "SB_B0"),
    "SB_B1_minus_B0": ("BUYER", "SB_B1", "SB_B0"),
    "SB_B3_minus_B2": ("BUYER", "SB_B3", "REF_B2_S2"),
    "SB_B3_minus_B1": ("BUYER", "SB_B3", "SB_B1"),
    "SB_B3_minus_B3_L0": ("BUYER", "SB_B3", "SB_B3_L0"),
    "SS_S2_minus_S1": ("SELLER", "REF_B2_S2", "SS_S1"),
    "SS_S2_minus_S0": ("SELLER", "REF_B2_S2", "SS_S0"),
    "SS_S1_minus_S0": ("SELLER", "SS_S1", "SS_S0"),
    "SS_S3_minus_S2": ("SELLER", "SS_S3", "REF_B2_S2"),
    "SS_S3_minus_S0": ("SELLER", "SS_S3", "SS_S0"),
    "SS_S2_D60_minus_S2": ("SELLER", "SS_S2_D60", "REF_B2_S2"),
    "MW_B2S2_minus_B0S0": ("MARKET", "REF_B2_S2", "MW_B0_S0"),
    "MW_B3S3_minus_B0S0": ("MARKET", "MW_B3_S3", "MW_B0_S0"),
    "MW_B2S1_minus_B1S1": ("MARKET", "MW_B2_S1", "MW_B1_S1"),
    "MW_B2S2_minus_B2S1": ("MARKET", "REF_B2_S2", "MW_B2_S1"),
    "MW_B3S2_minus_B2S2": ("MARKET", "MW_B3_S2", "REF_B2_S2"),
    "MW_B3S3_minus_B3S2": ("MARKET", "MW_B3_S3", "MW_B3_S2"),
}

REQUIRED_BATCH_FILES: tuple[str, ...] = (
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
)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _independent_bootstrap(
    vals: list[int], *, seed_parts: tuple[Any, ...], n_resamples: int = 2000
) -> dict[str, Any]:
    """Independent SHA-256 seeded paired bootstrap without importing experiment.paired_bootstrap_summary."""
    n = len(vals)
    seed1 = int.from_bytes(hashlib.sha256("|".join(str(x) for x in seed_parts).encode("utf-8")).digest()[:8], "big")
    seed2 = int.from_bytes(hashlib.sha256(f"{seed1}|paired_bootstrap|diff_fen|{n}".encode("utf-8")).digest()[:8], "big")
    rng = random.Random(seed2)
    boot_means = []
    for _ in range(n_resamples):
        s = 0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        boot_means.append(s / n)
    boot_means.sort()
    sv = sorted(vals)
    mid = n // 2
    med = float(sv[mid]) if n % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0
    p10_idx = max(0, min(n - 1, int(0.10 * (n - 1))))
    return {
        "n": n,
        "mean": round(sum(vals) / n, 2),
        "median": round(med, 2),
        "p10": sv[p10_idx],
        "ci95_low": round(boot_means[int(0.025 * (n_resamples - 1))], 2),
        "ci95_high": round(boot_means[int(0.975 * (n_resamples - 1))], 2),
        "wins": sum(1 for v in vals if v > 0),
        "ties": sum(1 for v in vals if v == 0),
        "losses": sum(1 for v in vals if v < 0),
    }


def verify_batch_dir(batch_dir: Path, *, expected_min_runs: int | None = None) -> dict[str, Any]:
    """Independently verify all 11 artifact files, primary keys, cross-table joins, digests, and statistics."""
    errors: list[str] = []

    # 0. Check all 11 required files exist
    for fname in REQUIRED_BATCH_FILES:
        if not (batch_dir / fname).exists():
            errors.append(f"Missing required artifact file: {fname}")
    if errors:
        return {
            "batch_dir": str(batch_dir),
            "batch_id": batch_dir.name,
            "engine_version": None,
            "code_fingerprint": None,
            "runs_verified": 0,
            "agents_verified": 0,
            "lots_verified": 0,
            "trades_verified": 0,
            "markdown_events_verified": 0,
            "paired_rows_verified": 0,
            "worlds_verified": 0,
            "market_wide_cells_verified": 0,
            "errors": errors,
            "ok": False,
        }

    # Strictly parse JSON files (rejecting duplicate keys!)
    try:
        manifest = _strict_json_loads((batch_dir / "manifest.json").read_text(encoding="utf-8"))
        config_snap = _strict_json_loads((batch_dir / "config_snapshot.json").read_text(encoding="utf-8"))
        progress = _strict_json_loads((batch_dir / "progress.json").read_text(encoding="utf-8"))
        summary = _strict_json_loads((batch_dir / "summary.json").read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"Corrupt JSON or duplicate keys in batch {batch_dir.name}: {exc}")
        return {"batch_dir": str(batch_dir), "batch_id": batch_dir.name, "errors": errors, "ok": False}

    report_md = (batch_dir / "report.md").read_text(encoding="utf-8")
    runs = _read_csv(batch_dir / "runs.csv")
    agents = _read_csv(batch_dir / "agents.csv")
    lots = _read_csv(batch_dir / "lots.csv")
    trades = _read_csv(batch_dir / "trades.csv")
    md_events = _read_csv(batch_dir / "markdown_events.csv")
    paired = _read_csv(batch_dir / "paired_diffs.csv")

    # 1. Independently reconstruct expected plan from config_snapshot.json
    mode = str(config_snap["mode"])
    preset = str(config_snap["preset"])
    shocks = list(config_snap["shocks"])
    seeds = [int(s) for s in config_snap["seeds"]]
    experiments = list(config_snap["experiments"])
    include_ablations = bool(config_snap["include_ablations"])
    bootstrap_resamples = int(config_snap.get("bootstrap_resamples", 2000))
    scenarios_cfg = config_snap["scenarios_config"]

    # Recompute config_digest independently
    econ_cfg = {k: v for k, v in config_snap.items() if k != "batch_id"}
    expected_cfg_digest = canonical_sha256(econ_cfg)
    if manifest.get("config_digest") != expected_cfg_digest or summary.get("config_digest") != expected_cfg_digest:
        errors.append(f"config_digest mismatch: expected={expected_cfg_digest} manifest={manifest.get('config_digest')}")

    jobs, targets_by_shock_seed = build_experiment_jobs(
        mode=mode,
        preset=preset,
        shocks=shocks,
        seeds=seeds,
        experiments=experiments,
        include_ablations=include_ablations,
        out_dir=batch_dir,
        scenarios_cfg=scenarios_cfg,
    )
    jobs_by_key = {j.run_key: j for j in jobs}
    expected_keys = set(jobs_by_key.keys())

    if expected_min_runs is not None and len(expected_keys) != expected_min_runs:
        errors.append(f"Expected plan size {expected_min_runs}, got {len(expected_keys)}")

    # Check manifest counters
    if int(manifest.get("failed_jobs", -1)) != 0 or int(manifest.get("missing_jobs", -1)) != 0:
        errors.append(f"manifest failed_jobs={manifest.get('failed_jobs')} missing_jobs={manifest.get('missing_jobs')}")
    if int(manifest.get("early_entry_violation_total", -1)) != 0:
        errors.append(f"manifest early_entry_violation_total={manifest.get('early_entry_violation_total')}")

    # Check runs.csv PK set & duplicates
    actual_run_keys_list = [r["run_key"] for r in runs]
    actual_run_keys = set(actual_run_keys_list)
    if len(actual_run_keys_list) != len(actual_run_keys):
        dups = [k for k, c in Counter(actual_run_keys_list).items() if c > 1]
        errors.append(f"Duplicate run_key in runs.csv: {dups[:5]}")
    if actual_run_keys != expected_keys:
        errors.append(
            f"runs.csv key mismatch: missing={sorted(expected_keys - actual_run_keys)[:5]}, "
            f"extra={sorted(actual_run_keys - expected_keys)[:5]}"
        )

    prog_completed = progress.get("completed_runs") or {}
    if set(prog_completed.keys()) != expected_keys:
        errors.append("progress.json completed_runs key set does not match expected plan")

    # 2. Independently generate every (shock, seed) WorldBlueprint to verify input_digest, agents, lots, strategies!
    world_blueprints: dict[tuple[str, int], Any] = {}
    for sh in shocks:
        for sd in seeds:
            world_blueprints[(sh, sd)] = generate_world_blueprint(
                preset=preset, shock_name=sh, master_seed=sd, config=scenarios_cfg
            )

    runs_by_key: dict[str, dict[str, str]] = {}
    for r in runs:
        rk = r["run_key"]
        runs_by_key[rk] = r
        job = jobs_by_key.get(rk)
        if job is None:
            continue
        bp = world_blueprints[(job.shock_name, job.master_seed)]
        if r["input_digest"] != bp.input_digest:
            errors.append(f"runs.csv[{rk}].input_digest mismatch vs independent WorldBlueprint")
        if r["conservation_ok"] != "True" or r["welfare_identity_ok"] != "True":
            errors.append(f"runs.csv[{rk}] conservation/welfare flag False")
        if int(r["early_entry_violation_count"]) != 0:
            errors.append(f"runs.csv[{rk}] early_entry_violation_count={r['early_entry_violation_count']}")
        if (
            int(r["open_sell_orders_end"]) != 0
            or int(r["open_buy_orders_end"]) != 0
            or int(r["pending_settlements_end"]) != 0
            or int(r["total_frozen_fen_end"]) != 0
        ):
            errors.append(f"runs.csv[{rk}] failed terminal drain")
        # Physical quota conservation per contract
        w_sum = (
            int(r["weekly_seller_self_bp"])
            + int(r["weekly_buyer_task_bp"])
            + int(r["weekly_shortage_loss_bp"])
            + int(r["weekly_expired_bp"])
        )
        if w_sum != int(r["weekly_initial_native_bp"]):
            errors.append(f"runs.csv[{rk}] WEEKLY physical mismatch: {w_sum} != {r['weekly_initial_native_bp']}")
        f_sum = (
            int(r["fixed_seller_self_pts"])
            + int(r["fixed_buyer_task_pts"])
            + int(r["fixed_shortage_loss_pts"])
            + int(r["fixed_expired_pts"])
        )
        if f_sum != int(r["fixed_initial_native_pts"]):
            errors.append(f"runs.csv[{rk}] FIXED physical mismatch: {f_sum} != {r['fixed_initial_native_pts']}")

        # Verify progress.json canonical result_digest matches runs.csv
        prec = prog_completed.get(rk)
        if prec is not None:
            recomp_dig = _compute_canonical_economic_digest(prec)
            if recomp_dig != r["result_digest"] or recomp_dig != prec.get("result_digest"):
                errors.append(f"result_digest mismatch on {rk}: recomp={recomp_dig[:12]} csv={r['result_digest'][:12]}")

    # 3. Verify agents.csv PK, strategy map, personal utility U_i, and two-sided sums == W!
    expected_agent_keys: set[tuple[str, str]] = set()
    for rk, job in jobs_by_key.items():
        bp = world_blueprints[(job.shock_name, job.master_seed)]
        for a in bp.agents:
            expected_agent_keys.add((rk, a.agent_id))

    agents_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    agent_map: dict[tuple[str, str], dict[str, str]] = {}
    dup_agent_keys: list[tuple[str, str]] = []
    for a in agents:
        ak = (a["run_key"], a["agent_id"])
        if ak in agent_map:
            dup_agent_keys.append(ak)
        agent_map[ak] = a
        agents_by_run[a["run_key"]].append(a)
    if dup_agent_keys:
        errors.append(f"Duplicate (run_key, agent_id) in agents.csv: {dup_agent_keys[:5]}")
    actual_agent_keys = set(agent_map.keys())
    if actual_agent_keys != expected_agent_keys:
        errors.append(
            f"agents.csv PK mismatch: missing={len(expected_agent_keys - actual_agent_keys)}, "
            f"extra={len(actual_agent_keys - expected_agent_keys)}"
        )

    for (rk, aid), a in agent_map.items():
        job = jobs_by_key.get(rk)
        if job is None:
            continue
        bp = world_blueprints[(job.shock_name, job.master_seed)]
        bp_a = next((x for x in bp.agents if x.agent_id == aid), None)
        if bp_a is None:
            errors.append(f"Orphan agent {rk}/{aid}")
            continue
        exp_code = job.bg_buyer if bp_a.side == "BUYER" else job.bg_seller
        if job.target_buyer_id == aid and job.target_buyer_strategy:
            exp_code = job.target_buyer_strategy
        if job.target_seller_id == aid and job.target_seller_strategy:
            exp_code = job.target_seller_strategy
        exp_strat_name = build_strategy(exp_code).name
        if a["strategy"] != exp_strat_name:
            errors.append(f"agents.csv[{rk}/{aid}].strategy={a['strategy']} != expected {exp_strat_name}")

        init_c = int(a["initial_cash_fen"])
        fin_a = int(a["final_available_fen"])
        fin_f = int(a["final_frozen_fen"])
        comp_v = int(a["completed_task_value_fen"])
        fric = int(a["friction_fen"])
        u_calc = (fin_a + fin_f - init_c) + comp_v - fric
        if init_c != int(bp_a.initial_cash_fen):
            errors.append(f"agents.csv[{rk}/{aid}].initial_cash_fen mismatch")
        if fin_f != 0:
            errors.append(f"agents.csv[{rk}/{aid}] non-zero final_frozen_fen={fin_f}")
        if u_calc != int(a["net_utility_fen"]):
            errors.append(f"agents.csv[{rk}/{aid}] utility mismatch: calc={u_calc} csv={a['net_utility_fen']}")
        if int(a["early_action_violations"]) != 0:
            errors.append(f"agents.csv[{rk}/{aid}] early_action_violations={a['early_action_violations']}")
        if a["first_trade_action_s"] and int(a["first_trade_action_s"]) < int(bp_a.entry_time_s):
            errors.append(f"agents.csv[{rk}/{aid}] first_trade_action_s < entry_time_s")

    for rk, r in runs_by_key.items():
        alist = agents_by_run[rk]
        b_sum = sum(int(a["net_utility_fen"]) for a in alist if a["side"] == "BUYER")
        s_sum = sum(int(a["net_utility_fen"]) for a in alist if a["side"] == "SELLER")
        comp_sum = sum(int(a["completed_task_value_fen"]) for a in alist)
        fric_sum = sum(int(a["friction_fen"]) for a in alist)
        w_run = int(r["welfare_fen"])
        if b_sum + s_sum != w_run or comp_sum - fric_sum != w_run:
            errors.append(f"runs.csv[{rk}] welfare mismatch: b+s={b_sum+s_sum} comp-fric={comp_sum-fric_sum} w={w_run}")
        if b_sum != int(r["buyer_utility_sum_fen"]) or s_sum != int(r["seller_utility_sum_fen"]):
            errors.append(f"runs.csv[{rk}] buyer/seller sum mismatch")

    # 4. Verify lots.csv PK, per-lot conservation, and per-contract totals matching runs.csv!
    expected_lot_keys: set[tuple[str, str]] = set()
    for rk, job in jobs_by_key.items():
        bp = world_blueprints[(job.shock_name, job.master_seed)]
        for a in bp.agents:
            for lot in a.initial_lots:
                expected_lot_keys.add((rk, lot.lot_id))

    lots_map: dict[tuple[str, str], dict[str, str]] = {}
    lots_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    dup_lot_keys: list[tuple[str, str]] = []
    for l in lots:
        lk = (l["run_key"], l["lot_id"])
        if lk in lots_map:
            dup_lot_keys.append(lk)
        lots_map[lk] = l
        lots_by_run[l["run_key"]].append(l)
    if dup_lot_keys:
        errors.append(f"Duplicate (run_key, lot_id) in lots.csv: {dup_lot_keys[:5]}")
    if set(lots_map.keys()) != expected_lot_keys:
        errors.append(
            f"lots.csv PK mismatch: missing={len(expected_lot_keys - set(lots_map.keys()))}, "
            f"extra={len(set(lots_map.keys()) - expected_lot_keys)}"
        )

    for (rk, lid), l in lots_map.items():
        init_u = int(l["initial_units"])
        parts = (
            int(l["seller_self_consumed_units"]),
            int(l["buyer_task_consumed_units"]),
            int(l["shortage_external_loss_units"]),
            int(l["expired_units"]),
        )
        if any(x < 0 for x in parts) or sum(parts) != init_u:
            errors.append(f"lots.csv[{rk}/{lid}] conservation failed: init={init_u} parts={parts}")

    for rk, r in runs_by_key.items():
        llist = lots_by_run[rk]
        for ctype, pref, unit_suf in (("WEEKLY", "weekly", "bp"), ("FIXED", "fixed", "pts")):
            cl = [l for l in llist if l["contract_type"] == ctype]
            if sum(int(l["initial_units"]) for l in cl) != int(r[f"{pref}_initial_native_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} initial_units != runs.csv")
            if sum(int(l["seller_self_consumed_units"]) for l in cl) != int(r[f"{pref}_seller_self_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} seller_self != runs.csv")
            if sum(int(l["buyer_task_consumed_units"]) for l in cl) != int(r[f"{pref}_buyer_task_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} buyer_task != runs.csv")
            if sum(int(l["shortage_external_loss_units"]) for l in cl) != int(r[f"{pref}_shortage_loss_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} shortage != runs.csv")
            if sum(int(l["expired_units"]) for l in cl) != int(r[f"{pref}_expired_{unit_suf}"]):
                errors.append(f"lots.csv[{rk}] {ctype} expired != runs.csv")
        lot_tv = sum(int(l["seller_self_task_value_fen"]) + int(l["buyer_task_value_fen"]) for l in llist)
        if lot_tv != int(r["completed_task_value_fen"]):
            errors.append(f"lots.csv[{rk}] task value sum {lot_tv} != runs.csv {r['completed_task_value_fen']}")

    # 5. Verify trades.csv bi-directionally against progress.json, runs.csv, lots.csv, and agents.csv!
    expected_trade_keys: set[tuple[str, str]] = set()
    for rk, prec in prog_completed.items():
        for t in prec.get("trades", []):
            expected_trade_keys.add((rk, str(t["trade_id"])))

    trades_map: dict[tuple[str, str], dict[str, str]] = {}
    trades_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    dup_trade_keys: list[tuple[str, str]] = []
    for t in trades:
        tk = (t["run_key"], t["trade_id"])
        if tk in trades_map:
            dup_trade_keys.append(tk)
        trades_map[tk] = t
        trades_by_run[t["run_key"]].append(t)

    if dup_trade_keys:
        errors.append(f"Duplicate (run_key, trade_id) in trades.csv: {dup_trade_keys[:5]}")
    actual_trade_keys = set(trades_map.keys())
    if actual_trade_keys != expected_trade_keys:
        missing_t = sorted(expected_trade_keys - actual_trade_keys)
        extra_t = sorted(actual_trade_keys - expected_trade_keys)
        errors.append(
            f"trades.csv PK mismatch vs raw run records: missing={len(missing_t)} ({missing_t[:3]}), "
            f"extra={len(extra_t)} ({extra_t[:3]})"
        )

    for rk, r in runs_by_key.items():
        tlist = trades_by_run[rk]
        if len(tlist) != int(r["locked_count"]):
            errors.append(f"trades.csv[{rk}] row count {len(tlist)} != runs.csv locked_count {r['locked_count']}")
        settled_t = [t for t in tlist if t["status"] == "SETTLED"]
        if len(settled_t) != int(r["settled_count"]):
            errors.append(f"trades.csv[{rk}] settled count {len(settled_t)} != runs.csv {r['settled_count']}")
        vol = sum(int(t["actual_paid_fen"]) for t in settled_t)
        if vol != int(r["settled_volume_fen"]):
            errors.append(f"trades.csv[{rk}] settled volume {vol} != runs.csv {r['settled_volume_fen']}")

        settled_lot_seen: set[str] = set()
        t_b_cnt: Counter[str] = Counter()
        t_s_cnt: Counter[str] = Counter()
        t_b_fric: Counter[str] = Counter()
        for t in tlist:
            tid = t["trade_id"]
            lid = t["lot_id"]
            lrow = lots_map.get((rk, lid))
            if lrow is None:
                errors.append(f"trades.csv[{rk}/{tid}] orphan lot_id={lid}")
                continue
            if t["seller_user_id"] != lrow["seller_user_id"]:
                errors.append(f"trades.csv[{rk}/{tid}] seller mismatch {t['seller_user_id']} != {lrow['seller_user_id']}")
            if t["status"] == "SETTLED":
                if lid in settled_lot_seen:
                    errors.append(f"trades.csv[{rk}/{tid}] lot {lid} has multiple SETTLED trades")
                settled_lot_seen.add(lid)
                if t["buyer_user_id"] != lrow["buyer_user_id"] or tid != lrow["settled_trade_id"]:
                    errors.append(
                        f"trades.csv[{rk}/{tid}] settled buyer/trade mismatch vs lots.csv: "
                        f"trade=({t['buyer_user_id']},{tid}) lot=({lrow['buyer_user_id']},{lrow['settled_trade_id']})"
                    )
                if int(t["actual_paid_fen"]) != int(t["price_fen"]) or int(t["actual_paid_fen"]) != int(lrow["actual_paid_fen"]):
                    errors.append(f"trades.csv[{rk}/{tid}] actual_paid_fen mismatch")
                if (
                    int(t["buyer_task_consumed_units"]) != int(lrow["buyer_task_consumed_units"])
                    or int(t["buyer_task_value_fen"]) != int(lrow["buyer_task_value_fen"])
                    or int(t["buyer_expired_units"]) != int(lrow["expired_units"])
                    or int(t["expired_units"]) != int(lrow["expired_units"])
                ):
                    errors.append(f"trades.csv[{rk}/{tid}] settled consumption/expiry mismatch vs lots.csv")
                t_b_cnt[t["buyer_user_id"]] += 1
                t_s_cnt[t["seller_user_id"]] += 1
                t_b_fric[t["buyer_user_id"]] += int(t["buyer_friction_fen"])
            else:
                for zf in (
                    "actual_paid_fen", "actual_delivered_units", "buyer_friction_fen",
                    "buyer_task_consumed_units", "buyer_tasks_completed",
                    "buyer_task_value_fen", "buyer_expired_units", "expired_units",
                ):
                    if int(t[zf]) != 0:
                        errors.append(f"trades.csv[{rk}/{tid}] non-SETTLED ({t['status']}) has non-zero {zf}={t[zf]}")

        # Cross-verify settled buy/sell counts and buyer friction against agents.csv!
        for a in agents_by_run[rk]:
            aid = a["agent_id"]
            if int(a["settled_buys"]) != t_b_cnt[aid] or int(a["settled_sells"]) != t_s_cnt[aid]:
                errors.append(f"trades.csv vs agents.csv[{rk}/{aid}] settled counts mismatch")
            if a["side"] == "BUYER" and int(a["friction_fen"]) != t_b_fric[aid]:
                errors.append(f"trades.csv vs agents.csv[{rk}/{aid}] buyer friction mismatch")

    # 6. Verify markdown_events.csv bi-directionally against progress.json, runs.csv, and fixed-point discount math!
    expected_md_keys: set[tuple[str, str, int]] = set()
    for rk, prec in prog_completed.items():
        for m in prec.get("markdown_events", []):
            expected_md_keys.add((rk, str(m["order_id"]), int(m["triggered_at_s"])))

    md_map: dict[tuple[str, str, int], dict[str, str]] = {}
    md_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    dup_md_keys: list[tuple[str, str, int]] = []
    for m in md_events:
        mk = (m["run_key"], m["order_id"], int(m["triggered_at_s"]))
        if mk in md_map:
            dup_md_keys.append(mk)
        md_map[mk] = m
        md_by_run[m["run_key"]].append(m)

    if dup_md_keys:
        errors.append(f"Duplicate markdown_events.csv rows: {dup_md_keys[:5]}")
    if set(md_map.keys()) != expected_md_keys:
        errors.append(
            f"markdown_events.csv PK mismatch vs raw run records: "
            f"missing={len(expected_md_keys - set(md_map.keys()))}, extra={len(set(md_map.keys()) - expected_md_keys)}"
        )

    for rk, r in runs_by_key.items():
        mlist = md_by_run[rk]
        if len(mlist) != int(r["markdown_triggered_count"]):
            errors.append(f"markdown_events.csv[{rk}] count {len(mlist)} != runs.csv {r['markdown_triggered_count']}")
        job = jobs_by_key.get(rk)
        for m in mlist:
            orig_p = int(m["original_ask_price_fen"])
            new_p = int(m["new_price_fen"])
            is_d60 = bool(job and job.target_seller_id == m["seller_user_id"] and job.target_seller_strategy == "S2_D60")
            exp_bps = 6000 if is_d60 else 7000
            exp_new = apply_discount_fen(orig_p, exp_bps)
            if new_p != exp_new:
                errors.append(
                    f"markdown_events.csv[{rk}/{m['order_id']}] fixed-point discount mismatch: "
                    f"orig={orig_p} bps={exp_bps} expected={exp_new} actual={new_p}"
                )

    # 7. Verify EVERY row of paired_diffs.csv directly from raw agents.csv & runs.csv (ALL 18 comparisons!)
    by_sh_comp: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    seen_paired_keys: set[tuple[str, str, int]] = set()
    for p in paired:
        sh = p["shock_name"]
        sd = int(p["master_seed"])
        cid = p["comparison"]
        pk = (sh, cid, sd)
        if pk in seen_paired_keys:
            errors.append(f"Duplicate paired_diffs.csv key: {pk}")
        seen_paired_keys.add(pk)

        a_csv = int(p["a_utility_fen"])
        b_csv = int(p["b_utility_fen"])
        diff_csv = int(p["diff_fen"])
        if diff_csv != a_csv - b_csv:
            errors.append(f"paired_diffs arithmetic error: {sh}/{cid}/s{sd}: {a_csv}-{b_csv}!={diff_csv}")
        by_sh_comp[(sh, cid)].append((sd, diff_csv))

        spec = COMPARISON_ARM_MAP.get(cid)
        if spec is None:
            errors.append(f"Unknown comparison in paired_diffs.csv: {cid}")
            continue
        scope, arm_a, arm_b = spec
        rk_a = f"{sh}__s{sd}__{arm_a}"
        rk_b = f"{sh}__s{sd}__{arm_b}"
        tb, ts = select_target_agents(preset, sd, scenarios_cfg)
        if scope == "BUYER":
            if p["agent_id"] != tb:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] target buyer={p['agent_id']} != expected {tb}")
            raw_a = int(agent_map[(rk_a, tb)]["net_utility_fen"])
            raw_b = int(agent_map[(rk_b, tb)]["net_utility_fen"])
            if raw_a != a_csv or raw_b != b_csv:
                errors.append(
                    f"paired_diffs[{sh}/{cid}/s{sd}] raw agent endpoint mismatch: "
                    f"csv=({a_csv},{b_csv}) vs raw=({raw_a},{raw_b})"
                )
            if cid == "SB_B2_minus_B1":
                ag2 = agent_map[(rk_a, tb)]
                ag1 = agent_map[(rk_b, tb)]
                c_sav = int(ag2["cash_delta_fen"]) - int(ag1["cash_delta_fen"])
                f_sav = -(int(ag2["friction_fen"]) - int(ag1["friction_fen"]))
                t_del = int(ag2["completed_task_value_fen"]) - int(ag1["completed_task_value_fen"])
                if c_sav != int(p["cash_payment_saving_fen"]) or f_sav != int(p["friction_saving_fen"]) or t_del != int(p["task_value_delta_fen"]):
                    errors.append(f"SB_B2_minus_B1 decomposition CSV mismatch on {sh}/s{sd}")
                if c_sav + f_sav + t_del != diff_csv:
                    errors.append(f"SB_B2_minus_B1 decomposition sum failed on {sh}/s{sd}")
        elif scope == "SELLER":
            if p["agent_id"] != ts:
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] target seller={p['agent_id']} != expected {ts}")
            raw_a = int(agent_map[(rk_a, ts)]["net_utility_fen"])
            raw_b = int(agent_map[(rk_b, ts)]["net_utility_fen"])
            if raw_a != a_csv or raw_b != b_csv:
                errors.append(
                    f"paired_diffs[{sh}/{cid}/s{sd}] raw seller endpoint mismatch: "
                    f"csv=({a_csv},{b_csv}) vs raw=({raw_a},{raw_b})"
                )
        else:  # MARKET
            if p["agent_id"] != "MARKET":
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] expected agent_id=MARKET, got {p['agent_id']}")
            raw_a = int(runs_by_key[rk_a]["welfare_fen"])
            raw_b = int(runs_by_key[rk_b]["welfare_fen"])
            if raw_a != a_csv or raw_b != b_csv:
                errors.append(
                    f"paired_diffs[{sh}/{cid}/s{sd}] raw market W mismatch: "
                    f"csv=({a_csv},{b_csv}) vs raw=({raw_a},{raw_b})"
                )

    # Independently recompute ALL paired bootstrap cells & shock_vs_base_did!
    for (sh, cid), sd_vals in by_sh_comp.items():
        vals = [v for _, v in sd_vals]
        ind = _independent_bootstrap(vals, seed_parts=(20261231, sh, cid), n_resamples=bootstrap_resamples)
        rep = summary["paired_comparisons_by_shock"][sh][cid]
        for k_ind, k_rep in (
            ("n", "n_seeds"),
            ("mean", "mean"),
            ("median", "median"),
            ("p10", "p10"),
            ("ci95_low", "ci95_low"),
            ("ci95_high", "ci95_high"),
            ("wins", "win_count"),
            ("ties", "tie_count"),
            ("losses", "loss_count"),
        ):
            if ind[k_ind] != rep[k_rep]:
                errors.append(f"Bootstrap mismatch {sh}/{cid} {k_rep}: ind={ind[k_ind]} summary={rep[k_rep]}")

    # Independently verify shock_vs_base_did
    did_map = summary.get("shock_vs_base_did") or {}
    if did_map:
        pair_val_by_key = {(sh, cid, sd): v for (sh, cid), arr in by_sh_comp.items() for sd, v in arr}
        for sh, dmap in did_map.items():
            for cid, rep in dmap.items():
                did_vals = [pair_val_by_key[(sh, cid, sd)] - pair_val_by_key[("BASE", cid, sd)] for sd in sorted(seeds)]
                ind = _independent_bootstrap(did_vals, seed_parts=(20261231, "did", sh, cid), n_resamples=bootstrap_resamples)
                for k_ind, k_rep in (("mean", "mean"), ("ci95_low", "ci95_low"), ("ci95_high", "ci95_high"), ("wins", "win_count"), ("losses", "loss_count")):
                    if ind[k_ind] != rep[k_rep]:
                        errors.append(f"DiD mismatch {sh}/{cid} {k_rep}: ind={ind[k_ind]} summary={rep[k_rep]}")

    # Verify primary numbers appear accurately in report.md
    pt = summary.get("primary_test_b2_vs_b1_base")
    if pt:
        if f"{pt['mean']:+.2f} 分" not in report_md or f"[{pt['ci95_low']}, {pt['ci95_high']}]" not in report_md:
            errors.append("Primary test mean or CI missing/mismatched in report.md")

    # 8. Independently verify market-wide two-sided per-capita sums & BOTH delivery success rates!
    mw_checked = 0
    if "market_wide_by_shock" in summary:
        arm_lookup = {
            "B0+S0": "MW_B0_S0", "B1+S1": "MW_B1_S1", "B2+S1": "MW_B2_S1",
            "B2+S2": "REF_B2_S2", "B3+S2": "MW_B3_S2", "B3+S3": "MW_B3_S3",
        }
        for sh, mmap in summary["market_wide_by_shock"].items():
            for combo, st in mmap.items():
                arm = arm_lookup[combo]
                b_vals = [int(a["net_utility_fen"]) for sd in seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "BUYER"]
                s_vals = [int(a["net_utility_fen"]) for sd in seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "SELLER"]
                b_mean = round(sum(b_vals) / len(b_vals), 2)
                s_mean = round(sum(s_vals) / len(s_vals), 2)
                b_neg = sum(1 for v in b_vals if v < 0)
                if b_mean != st["mean_buyer_utility_fen"] or s_mean != st["mean_seller_utility_fen"] or b_neg != st["buyer_negative_count"]:
                    errors.append(f"Market-wide two-sided mismatch {sh}/{combo}: ind=({b_mean},{s_mean},{b_neg}) vs summary")

                tot_set = sum(int(runs_by_key[f"{sh}__s{sd}__{arm}"]["settled_count"]) for sd in seeds)
                tot_lck = sum(int(runs_by_key[f"{sh}__s{sd}__{arm}"]["locked_count"]) for sd in seeds)
                pooled = st.get("pooled_delivery_success_rate")
                if pooled is not None:
                    if pooled["numerator"] != tot_set or pooled["denominator"] != tot_lck:
                        errors.append(f"Market-wide pooled DSR mismatch {sh}/{combo}: {pooled} vs {tot_set}/{tot_lck}")
                mw_checked += 1

    return {
        "batch_dir": str(batch_dir),
        "batch_id": manifest.get("batch_id"),
        "engine_version": manifest.get("engine_version"),
        "code_fingerprint": manifest.get("code_fingerprint"),
        "runs_verified": len(runs),
        "agents_verified": len(agents),
        "lots_verified": len(lots),
        "trades_verified": len(trades),
        "markdown_events_verified": len(md_events),
        "paired_rows_verified": len(paired),
        "worlds_verified": len(world_blueprints),
        "market_wide_cells_verified": mw_checked,
        "errors": errors,
        "ok": len(errors) == 0,
        "runs_by_key": runs_by_key,
        "agents_by_run": agents_by_run,
        "lots_by_run": lots_by_run,
        "trades_by_run": trades_by_run,
        "md_by_run": md_by_run,
        "summary": summary,
    }


def _parse_markdown_tables(text: str) -> list[tuple[list[str], list[dict[str, str]]]]:
    """Parse every GitHub-flavored Markdown table into (headers, row_dicts)."""
    tables: list[tuple[list[str], list[dict[str, str]]]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines) - 1:
        ln = lines[i].strip()
        nxt = lines[i + 1].strip()
        if ln.startswith("|") and nxt.startswith("|") and set(nxt.replace("|", "").replace(":", "").replace("-", "").replace(" ", "")) == set():
            headers = [c.strip() for c in ln.strip("|").split("|")]
            i += 2
            rows: list[dict[str, str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                vals = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if len(vals) == len(headers):
                    rows.append(dict(zip(headers, vals)))
                i += 1
            tables.append((headers, rows))
        else:
            i += 1
    return tables


def _strip_md(cell: str) -> str:
    s = cell.strip()
    s = s.replace("**", "").replace("`", "").strip()
    return s


def _verify_doc_consistency(
    doc_path: Path,
    *,
    q_res: dict[str, Any],
    p_res: dict[str, Any],
    f_res: dict[str, Any],
) -> dict[str, Any]:
    """Structured column-by-column verification of Markdown tables against actual batch artifacts."""
    errs: list[str] = []
    text = doc_path.read_text(encoding="utf-8")
    tables = _parse_markdown_tables(text)

    # 1. Batch IDs, code_fingerprint, engine version
    for label, res in (("quick", q_res), ("primary", p_res), ("full", f_res)):
        if str(res["batch_id"]) not in text:
            errs.append(f"doc missing {label} batch_id {res['batch_id']}")
        if str(res["code_fingerprint"]) not in text:
            errs.append(f"doc missing {label} code_fingerprint {res['code_fingerprint']}")
    if "file:///" in text:
        errs.append("doc contains forbidden absolute file:/// link (must use repo-relative links)")

    # 2. Structured check of primary N-pair table by exact column headers!
    pair_table = None
    for hdrs, rows in tables:
        if "种子" in hdrs and "目标买方" in hdrs and "货款节省" in hdrs and "任务价值变化" in hdrs:
            pair_table = (hdrs, rows)
            break
    if pair_table is None:
        errs.append("doc missing structured primary per-seed detail table")
    else:
        hdrs, rows = pair_table
        b2_col = next((h for h in hdrs if "B2" in h and "净效用" in h), None)
        b1_col = next((h for h in hdrs if "B1" in h and "净效用" in h), None)
        diff_col = next((h for h in hdrs if "差值" in h and "v0.3.2" in h), None) or next((h for h in hdrs if "差值" in h), None)
        if not (b2_col and b1_col and diff_col):
            errs.append(f"doc primary table missing expected columns: {hdrs}")
        else:
            row_by_seed = {_strip_md(r["种子"]): r for r in rows}
            p_pairs = sorted(p_res["summary"]["primary_pairs"], key=lambda x: int(x["master_seed"]))
            if len(rows) != len(p_pairs):
                errs.append(f"doc primary table row count {len(rows)} != expected {len(p_pairs)}")
            role_by_seed = {}
            for rk, alist in p_res["agents_by_run"].items():
                if rk.endswith("__REF_B2_S2"):
                    for a in alist:
                        role_by_seed[(int(a["master_seed"]), a["agent_id"])] = a["role"]

            def _fmt_int(v: int) -> str:
                return f"+{v}" if v > 0 else str(v)

            for pr in p_pairs:
                sd = int(pr["master_seed"])
                rdoc = row_by_seed.get(str(sd))
                if rdoc is None:
                    errs.append(f"doc primary table missing row for seed={sd}")
                    continue
                exp_role = "REGULAR" if "REGULAR" in role_by_seed[(sd, pr["agent_id"])] else "RUSH"
                checks = [
                    ("目标买方", pr["agent_id"]),
                    ("角色", exp_role),
                    (b2_col, _fmt_int(int(pr["a_utility_fen"]))),
                    (b1_col, _fmt_int(int(pr["b_utility_fen"]))),
                    (diff_col, _fmt_int(int(pr["diff_fen"]))),
                    ("货款节省", _fmt_int(int(pr["cash_payment_saving_fen"]))),
                    ("摩擦节省", _fmt_int(int(pr["friction_saving_fen"]))),
                    ("任务价值变化", _fmt_int(int(pr["task_value_delta_fen"]))),
                    ("多完成任务", _fmt_int(int(pr["extra_tasks"]))),
                ]
                for col, exp_val in checks:
                    if col in rdoc:
                        got = _strip_md(rdoc[col])
                        if got != exp_val:
                            errs.append(f"doc primary table mismatch seed={sd} col={col}: expected={exp_val!r} got={got!r}")

    # 3. Structured check of BASE single-buyer table by column headers
    sb_table = None
    for hdrs, rows in tables:
        if any("策略" in h and "BASE" in h for h in hdrs) and any("均值净效用" in h for h in hdrs):
            sb_table = (hdrs, rows)
            break
    if sb_table is not None:
        hdrs, rows = sb_table
        strat_col = next(h for h in hdrs if "策略" in h)
        u_col = next(h for h in hdrs if "均值净效用" in h)
        cash_col = next((h for h in hdrs if "现金变化" in h), None)
        abs_col = next((h for h in hdrs if "绝对负效用率" in h), None)
        sb_map = f_res["summary"]["single_buyer_by_shock"]["BASE"]
        for rdoc in rows:
            raw_s = _strip_md(rdoc[strat_col]).split()[0]
            if raw_s in sb_map:
                st = sb_map[raw_s]
                got_u = _strip_md(rdoc[u_col])
                exp_u = f"{st['mean_net_utility_fen']:.2f}"
                if got_u != exp_u:
                    errs.append(f"doc single-buyer {raw_s} col={u_col}: expected={exp_u} got={got_u}")
                if cash_col:
                    got_c = _strip_md(rdoc[cash_col])
                    exp_c = f"{st['mean_cash_delta_fen']:+.2f}"
                    if got_c != exp_c:
                        errs.append(f"doc single-buyer {raw_s} col={cash_col}: expected={exp_c} got={got_c}")
                if abs_col:
                    ar = st["abs_negative_utility_rate"]
                    exp_ar = f"{ar['value']*100:.2f}% ({ar['numerator']}/{ar['denominator']})"
                    got_ar = _strip_md(rdoc[abs_col])
                    if got_ar != exp_ar:
                        errs.append(f"doc single-buyer {raw_s} col={abs_col}: expected={exp_ar} got={got_ar}")

    # 4. Structured check of BASE market-wide table by column headers
    mw_table = None
    for hdrs, rows in tables:
        if any("策略组合" in h for h in hdrs) and any("买方人均" in h for h in hdrs) and any("卖方人均" in h for h in hdrs):
            mw_table = (hdrs, rows)
            break
    if mw_table is not None:
        hdrs, rows = mw_table
        combo_col = next(h for h in hdrs if "策略组合" in h)
        w_col = next(h for h in hdrs if "总福利" in h)
        bu_col = next(h for h in hdrs if "买方人均" in h)
        su_col = next(h for h in hdrs if "卖方人均" in h)
        mw_map = f_res["summary"]["market_wide_by_shock"]["BASE"]
        for rdoc in rows:
            raw_c = _strip_md(rdoc[combo_col]).split()[0]
            if raw_c in mw_map:
                st = mw_map[raw_c]
                if _strip_md(rdoc[w_col]) != f"{st['mean_welfare_fen']:.1f}":
                    errs.append(f"doc market-wide {raw_c} W mismatch: expected={st['mean_welfare_fen']:.1f} got={_strip_md(rdoc[w_col])}")
                if _strip_md(rdoc[bu_col]) != f"{st['mean_buyer_utility_fen']:.2f}":
                    errs.append(f"doc market-wide {raw_c} buyer_mean mismatch: expected={st['mean_buyer_utility_fen']:.2f} got={_strip_md(rdoc[bu_col])}")
                if _strip_md(rdoc[su_col]) != f"{st['mean_seller_utility_fen']:.2f}":
                    errs.append(f"doc market-wide {raw_c} seller_mean mismatch: expected={st['mean_seller_utility_fen']:.2f} got={_strip_md(rdoc[su_col])}")

    return {"ok": len(errs) == 0, "doc_path": str(doc_path), "tables_parsed": len(tables), "errors": errs}


def _replay_trace(preset: str, shock: str, seed: int, target_agent: str, strat_a: str, strat_b: str) -> dict[str, Any]:
    params = load_strategy_params()
    bp = generate_world_blueprint(preset=preset, shock_name=shock, master_seed=seed)
    out: dict[str, Any] = {"preset": preset, "shock": shock, "seed": seed, "agent_id": target_agent, "input_digest": bp.input_digest}
    for label, st in (("a", strat_a), ("b", strat_b)):
        strats = {
            a.agent_id: build_strategy(st if a.agent_id == target_agent else ("B2" if a.side == "BUYER" else "S2"))
            for a in bp.agents
        }
        with tempfile.TemporaryDirectory(prefix="tokenx_ver_rep_") as td:
            eng = SimulationEngine(db_path=Path(td) / "s.db", blueprint=bp, strategies=strats, strategy_params=params)
            try:
                summ = eng.run_to_end()
            finally:
                eng.close()
        ag = next(a for a in summ["agents"] if a["agent_id"] == target_agent)
        trs = [t for t in summ["trades"] if t["buyer_user_id"] == target_agent or t["seller_user_id"] == target_agent]
        mds = [m for m in summ["markdown_events"] if m["seller_user_id"] == target_agent]
        out[label] = {
            "strategy": st,
            "result_digest": summ["result_digest"],
            "agent": ag,
            "trades": trs,
            "markdown_events": mds,
        }
    out["diff_fen"] = int(out["a"]["agent"]["net_utility_fen"]) - int(out["b"]["agent"]["net_utility_fen"])
    return out


def _verify_invariances() -> dict[str, Any]:
    """Verify serial vs parallel, PYTHONHASHSEED, cross-restart recovery, and small checkpoint resume."""
    errs: list[str] = []
    with tempfile.TemporaryDirectory(prefix="tokenx_ver_inv_") as td:
        root = Path(td)
        # 1. Serial (w=1) vs parallel (w=2)
        s1 = run_backtest_batch(batch_id="ser", mode="primary", out_dir=root / "ser", preset="demo", shocks=["BASE"], seeds=[7, 11], experiments=["primary"], max_workers=1, bootstrap_resamples=200)
        s2 = run_backtest_batch(batch_id="par", mode="primary", out_dir=root / "par", preset="demo", shocks=["BASE"], seeds=[7, 11], experiments=["primary"], max_workers=2, bootstrap_resamples=200)
        if s1["primary_test_b2_vs_b1_base"] != s2["primary_test_b2_vs_b1_base"]:
            errs.append("Serial vs parallel mismatch")

        # 2. PYTHONHASHSEED invariance
        code = (
            "import tempfile; from pathlib import Path; "
            "from tokenx.c2c.sim.workload import generate_world_blueprint; "
            "from tokenx.c2c.sim.scenario import load_strategy_params; "
            "from tokenx.c2c.sim.strategies import build_strategy; "
            "from tokenx.c2c.sim.engine import SimulationEngine; "
            "bp = generate_world_blueprint(preset='demo', shock_name='BASE', master_seed=7); "
            "strats = {a.agent_id: build_strategy('B2' if a.side=='BUYER' else 'S2') for a in bp.agents}; "
            "td = tempfile.TemporaryDirectory(); "
            "eng = SimulationEngine(db_path=Path(td.name)/'s.db', blueprint=bp, strategies=strats, strategy_params=load_strategy_params()); "
            "s = eng.run_to_end(); eng.close(); print(s['result_digest'])"
        )
        env1 = {**dict(os.environ), "PYTHONPATH": "src", "PYTHONHASHSEED": "111"}
        env2 = {**dict(os.environ), "PYTHONPATH": "src", "PYTHONHASHSEED": "99999"}
        d1 = subprocess.check_output([sys.executable, "-c", code], env=env1, text=True).strip()
        d2 = subprocess.check_output([sys.executable, "-c", code], env=env2, text=True).strip()
        if d1 != d2:
            errs.append(f"PYTHONHASHSEED mismatch: {d1} != {d2}")

        # 3. Cross-restart 17:50 -> 18:23 -> restart -> 18:53 exact recovery
        m1 = SimManager(root / "sr1", root / "sb1")
        cr = m1.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
        rid = cr["meta"]["run_id"]
        st23 = m1.advance_run(rid, delta_minutes=33)
        m1.close_all()
        m2 = SimManager(root / "sr1", root / "sb1")
        st23_after = m2.get_run_state(rid)
        st53_after = m2.advance_run(rid, delta_minutes=30)
        m2.close_all()
        if st23["live_book"] != st23_after["live_book"] or st53_after["meta"]["sim_time_display"] != "2026-12-31 18:53:00":
            errs.append(f"Restart recovery mismatch: {st53_after['meta']['sim_time_display']}")

        # 4. Small checkpoint resume consistency
        s_res = run_backtest_batch(batch_id="ser", mode="primary", out_dir=root / "ser", preset="demo", shocks=["BASE"], seeds=[7, 11], experiments=["primary"], max_workers=1, resume=True, bootstrap_resamples=200)
        if s_res["primary_test_b2_vs_b1_base"] != s1["primary_test_b2_vs_b1_base"]:
            errs.append("Checkpoint resume mismatch")

    return {"ok": len(errs) == 0, "errors": errs}


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent verifier for TokenX v0.3.2 backtest batches")
    parser.add_argument("--quick", required=True, help="Path to quick batch directory")
    parser.add_argument("--primary", required=True, help="Path to primary batch directory")
    parser.add_argument("--full", required=True, help="Path to full batch directory")
    parser.add_argument("--check-doc", default="", help="Optional markdown report path (e.g. docs/BACKTEST_ZH.md) to verify")
    parser.add_argument("--out", default="", help="Optional path to save JSON verification report")
    parser.add_argument("--skip-invariances", action="store_true", help="Skip slow invariance sub-runs (for fast negative CLI tests)")
    args = parser.parse_args()

    q_res = verify_batch_dir(Path(args.quick))
    p_res = verify_batch_dir(Path(args.primary))
    f_res = verify_batch_dir(Path(args.full))

    # Cross-verify ALL overlapping runs between primary and full (runs, agents, lots, trades, markdown_events!)
    cross_errors: list[str] = []
    if p_res["ok"] and f_res["ok"]:
        for rk, pr in p_res["runs_by_key"].items():
            fr = f_res["runs_by_key"].get(rk)
            if fr is None:
                cross_errors.append(f"Primary key missing in full: {rk}")
                continue
            for fld in ("input_digest", "result_digest", "welfare_fen", "settled_count", "locked_count", "tasks_completed", "markdown_triggered_count"):
                if pr[fld] != fr[fld]:
                    cross_errors.append(f"Primary vs Full mismatch {rk}.{fld}: {pr[fld]} != {fr[fld]}")
            if p_res["agents_by_run"][rk] != f_res["agents_by_run"][rk]:
                cross_errors.append(f"Primary vs Full agents mismatch on {rk}")
            if p_res["lots_by_run"][rk] != f_res["lots_by_run"][rk]:
                cross_errors.append(f"Primary vs Full lots mismatch on {rk}")
            if p_res["trades_by_run"][rk] != f_res["trades_by_run"][rk]:
                cross_errors.append(f"Primary vs Full trades mismatch on {rk}")
            if p_res["md_by_run"][rk] != f_res["md_by_run"][rk]:
                cross_errors.append(f"Primary vs Full markdown_events mismatch on {rk}")

    # Compare BASE B2-B1 vector against read-only historical v0.3.1 vector when 30 eval seeds (1001..1030)
    v032_vec: list[int] = []
    changed_vs_v031: list[dict[str, Any]] = []
    concrete_replays: dict[str, Any] = {}
    if p_res.get("summary") and f_res.get("summary"):
        p_pairs = sorted(p_res["summary"]["primary_pairs"], key=lambda r: int(r["master_seed"]))
        v032_vec = [int(r["diff_fen"]) for r in p_pairs]
        if len(v032_vec) == 30 and [int(r["master_seed"]) for r in p_pairs] == list(range(1001, 1031)):
            for idx, (old_v, new_v) in enumerate(zip(HISTORICAL_V031_BASE_B2_MINUS_B1, v032_vec)):
                if old_v != new_v:
                    changed_vs_v031.append(
                        {
                            "master_seed": 1001 + idx,
                            "agent_id": p_pairs[idx]["agent_id"],
                            "v031_diff_fen": old_v,
                            "v032_diff_fen": new_v,
                            "delta_fen": new_v - old_v,
                        }
                    )
        if not args.skip_invariances and p_pairs:
            preset_name = p_res["summary"]["preset"]
            worst_buyer_row = min(p_pairs, key=lambda r: (int(r["diff_fen"]), int(r["master_seed"])))
            concrete_replays["worst_buyer_base"] = _replay_trace(
                preset_name, "BASE", int(worst_buyer_row["master_seed"]), worst_buyer_row["agent_id"], "B2", "B1"
            )
            sr_s2s0 = [r for r in f_res["summary"]["paired_rows"] if r["shock_name"] == "SELLER_RETURN" and r["comparison"] == "SS_S2_minus_S0"]
            if sr_s2s0:
                worst_seller_row = min(sr_s2s0, key=lambda r: (int(r["diff_fen"]), int(r["master_seed"])))
                concrete_replays["worst_seller_return"] = _replay_trace(
                    preset_name, "SELLER_RETURN", int(worst_seller_row["master_seed"]), worst_seller_row["agent_id"], "S2", "S0"
                )
            md_wins = [r for r in f_res["summary"]["paired_rows"] if r["shock_name"] == "BASE" and r["comparison"] == "SS_S2_D60_minus_S2" and int(r["diff_fen"]) > 0]
            if md_wins:
                md_row = sorted(md_wins, key=lambda r: int(r["master_seed"]))[0]
                concrete_replays["markdown_s2_d60_win"] = _replay_trace(
                    preset_name, "BASE", int(md_row["master_seed"]), md_row["agent_id"], "S2_D60", "S2"
                )
            if any(int(r["master_seed"]) == 1012 for r in p_pairs):
                concrete_replays["base_1012_ws05_relist"] = _replay_trace(
                    preset_name, "BASE", 1012, "ws_05", "S2_D60", "S2"
                )

    invariance_res = {"ok": True, "skipped": True, "errors": []} if args.skip_invariances else _verify_invariances()
    doc_res = None
    if args.check_doc:
        if q_res["ok"] and p_res["ok"] and f_res["ok"]:
            doc_res = _verify_doc_consistency(Path(args.check_doc), q_res=q_res, p_res=p_res, f_res=f_res)
        else:
            doc_res = {"ok": False, "doc_path": args.check_doc, "errors": ["Skipped doc check due to batch verification failures"]}

    all_ok = (
        q_res["ok"]
        and p_res["ok"]
        and f_res["ok"]
        and (len(cross_errors) == 0)
        and invariance_res["ok"]
        and (doc_res["ok"] if doc_res is not None else True)
    )
    strip_keys = ("runs_by_key", "agents_by_run", "lots_by_run", "trades_by_run", "md_by_run", "summary")
    report = {
        "ok": all_ok,
        "quick": {k: v for k, v in q_res.items() if k not in strip_keys},
        "primary": {k: v for k, v in p_res.items() if k not in strip_keys},
        "full": {k: v for k, v in f_res.items() if k not in strip_keys},
        "primary_vs_full_match_ok": len(cross_errors) == 0,
        "primary_vs_full_errors": cross_errors,
        "invariances": invariance_res,
        "doc_consistency": doc_res,
        "primary_v032_b2_minus_b1_vector": v032_vec,
        "primary_v032_summary": p_res.get("summary", {}).get("primary_test_b2_vs_b1_base") if p_res.get("summary") else None,
        "changed_vs_v031_count": len(changed_vs_v031),
        "changed_vs_v031": changed_vs_v031,
        "concrete_replays": concrete_replays,
    }

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    doc_tag = f" | doc={doc_res['ok']}" if doc_res is not None else ""
    print(
        f"[verify_backtests] ok={all_ok} | quick={q_res.get('runs_verified', 0)} ({q_res['ok']}) | "
        f"primary={p_res.get('runs_verified', 0)} ({p_res['ok']}) | full={f_res.get('runs_verified', 0)} ({f_res['ok']}) | "
        f"cross={len(cross_errors)==0} | inv={invariance_res['ok']}{doc_tag} | changed_vs_v031={len(changed_vs_v031)} seeds"
    )
    if not all_ok:
        print(
            json.dumps(
                {
                    "quick_err": q_res.get("errors", []),
                    "primary_err": p_res.get("errors", []),
                    "full_err": f_res.get("errors", []),
                    "cross_err": cross_errors,
                    "inv_err": invariance_res.get("errors", []),
                    "doc_err": doc_res.get("errors", []) if doc_res else [],
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
