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
    _compute_record_integrity_digest,
    _strict_json_loads,
    build_experiment_jobs,
    run_backtest_batch,
    select_target_agents,
)
from tokenx.c2c.sim.rng import canonical_sha256, compute_code_fingerprint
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

# Exact arm mapping for ALL LEGACY & DYNAMIC paired comparisons!
COMPARISON_ARM_MAP: dict[str, tuple[str, str, str]] = {
    # comparison_id: (scope, arm_a, arm_b)  where scope in ("BUYER", "SELLER", "MARKET", "INTERACTION")
    "SB_B2_minus_B1": ("BUYER", "REF_B2_S2", "SB_B1"),
    "SB_B2_minus_B0": ("BUYER", "REF_B2_S2", "SB_B0"),
    "SB_B1_minus_B0": ("BUYER", "SB_B1", "SB_B0"),
    "SB_B2_minus_B1_4H": ("BUYER", "REF_B2_S2", "SB_B1_4H"),
    "SB_B3_minus_B2": ("BUYER", "SB_B3", "REF_B2_S2"),
    "SB_B3_minus_B1": ("BUYER", "SB_B3", "SB_B1"),
    "SB_B3_minus_B3_L0": ("BUYER", "SB_B3", "SB_B3_L0"),
    "SB_B3_SHORT_minus_B2": ("BUYER", "SB_B3_SHORT", "REF_B2_S2"),
    "SB_B4_minus_B2": ("BUYER", "SB_B4", "REF_B2_S2"),
    "SB_B4_minus_B1_4H": ("BUYER", "SB_B4", "SB_B1_4H"),
    "SB_B4_minus_B3": ("BUYER", "SB_B4", "SB_B3"),
    "SB_B4_minus_B3_SHORT": ("BUYER", "SB_B4", "SB_B3_SHORT"),
    "SB_B4_minus_B4_STATIC": ("BUYER", "SB_B4", "SB_B4_STATIC"),
    "SB_B4_minus_B4_2H": ("BUYER", "SB_B4", "SB_B4_2H"),
    "SS_S2_minus_S1": ("SELLER", "REF_B2_S2", "SS_S1"),
    "SS_S2_minus_S0": ("SELLER", "REF_B2_S2", "SS_S0"),
    "SS_S1_minus_S0": ("SELLER", "SS_S1", "SS_S0"),
    "SS_S3_minus_S2": ("SELLER", "SS_S3", "REF_B2_S2"),
    "SS_S3_minus_S0": ("SELLER", "SS_S3", "SS_S0"),
    "SS_S2_D60_minus_S2": ("SELLER", "SS_S2_D60", "REF_B2_S2"),
    "SS_S4_minus_S2": ("SELLER", "SS_S4", "REF_B2_S2"),
    "SS_S4_minus_S2_D60": ("SELLER", "SS_S4", "SS_S2_D60"),
    "SS_S4_minus_S3": ("SELLER", "SS_S4", "SS_S3"),
    "SS_S4_minus_S4_NOBOOK": ("SELLER", "SS_S4", "SS_S4_NOBOOK"),
    "MW_B2S2_minus_B0S0": ("MARKET", "REF_B2_S2", "MW_B0_S0"),
    "MW_B3S3_minus_B0S0": ("MARKET", "MW_B3_S3", "MW_B0_S0"),
    "MW_B2S1_minus_B1S1": ("MARKET", "MW_B2_S1", "MW_B1_S1"),
    "MW_B2S2_minus_B2S1": ("MARKET", "REF_B2_S2", "MW_B2_S1"),
    "MW_B3S2_minus_B2S2": ("MARKET", "MW_B3_S2", "REF_B2_S2"),
    "MW_B3S3_minus_B3S2": ("MARKET", "MW_B3_S3", "MW_B3_S2"),
    "MW_B4S4_minus_B0S0": ("MARKET", "MW_B4_S4", "MW_B0_S0"),
    "MW_B4S4_minus_B1S1": ("MARKET", "MW_B4_S4", "MW_B1_S1"),
    "MW_B4S4_minus_B2S2": ("MARKET", "MW_B4_S4", "REF_B2_S2"),
    "MW_B4S4_minus_B3S3": ("MARKET", "MW_B4_S4", "MW_B3_S3"),
    "MW_B4S2_minus_B2S2": ("MARKET", "MW_B4_S2", "REF_B2_S2"),
    "MW_B2S4_minus_B2S2": ("MARKET", "MW_B2_S4", "REF_B2_S2"),
    "MW_B4S4_interaction": ("INTERACTION", "MW_B4_S4", "REF_B2_S2"),
}


def _recompute_digests_compat(prec: dict[str, Any]) -> tuple[str, str]:
    """Recompute (result_digest, record_integrity_digest) supporting both v0.3.2 legacy and v0.4.0 schemas."""
    if str(prec.get("engine_version", "")) >= "0.4.0" and "consumption_window_split" in prec:
        return _compute_canonical_economic_digest(prec), _compute_record_integrity_digest(prec)
    # Legacy v0.3.2 schema
    econ = {
        "engine_version": prec["engine_version"],
        "synthetic_data": True,
        "scenario_version": prec["scenario_version"],
        "preset": prec["preset"],
        "shock_name": prec["shock_name"],
        "master_seed": int(prec["master_seed"]),
        "input_digest": prec["input_digest"],
        "strategy_map": dict(sorted(prec["strategy_map"].items())),
        "welfare_fen": int(prec["welfare_fen"]),
        "completed_task_value_fen": int(prec["completed_task_value_fen"]),
        "friction_fen": int(prec["friction_fen"]),
        "welfare_identity_ok": bool(prec["welfare_identity_ok"]),
        "conservation_ok": bool(prec["conservation_ok"]),
        "early_entry_violation_count": int(prec["early_entry_violation_count"]),
        "terminal_drain": prec["terminal_drain"],
        "by_side": prec["by_side"],
        "by_contract": prec["by_contract"],
        "agents": prec["agents"],
        "lots": prec["lots"],
        "trades": prec["trades"],
    }
    rec_dig_payload = {
        "engine_version": prec["engine_version"],
        "scenario_version": prec["scenario_version"],
        "run_key": prec["run_key"],
        "experiment": prec["experiment"],
        "shock_name": prec["shock_name"],
        "master_seed": int(prec["master_seed"]),
        "preset": prec["preset"],
        "arm_id": prec["arm_id"],
        "bg_buyer": prec["bg_buyer"],
        "bg_seller": prec["bg_seller"],
        "target_buyer_id": prec["target_buyer_id"],
        "target_buyer_strategy": prec["target_buyer_strategy"],
        "target_seller_id": prec["target_seller_id"],
        "target_seller_strategy": prec["target_seller_strategy"],
        "strategy_map": dict(sorted(prec["strategy_map"].items())),
        "input_digest": prec["input_digest"],
        "result_digest": prec["result_digest"],
        "welfare_fen": int(prec["welfare_fen"]),
        "completed_task_value_fen": int(prec["completed_task_value_fen"]),
        "friction_fen": int(prec["friction_fen"]),
        "early_entry_violation_count": int(prec["early_entry_violation_count"]),
        "terminal_drain": prec["terminal_drain"],
        "by_side": prec["by_side"],
        "market_metrics": prec["market_metrics"],
        "by_contract": prec["by_contract"],
        "agents": prec["agents"],
        "lots": prec["lots"],
        "trades": prec["trades"],
        "markdown_events": prec["markdown_events"],
    }
    return canonical_sha256(econ), canonical_sha256(rec_dig_payload)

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


def _expand_protocol_seeds(spec: Any) -> list[int]:
    if isinstance(spec, list):
        return [int(x) for x in spec]
    if isinstance(spec, dict):
        s0 = int(spec["start"])
        s1 = int(spec["end"])
        cnt = int(spec.get("count", s1 - s0 + 1))
        out = list(range(s0, s1 + 1))
        if len(out) != cnt:
            raise ValueError(f"Protocol seed range count mismatch: {s0}..{s1} != {cnt}")
        return out
    raise ValueError(f"Unsupported protocol seeds spec: {spec!r}")


def _independent_bootstrap_v04(vals: list[int], *, n_resamples: int = 10000, ci_lo_idx: int = 249, ci_hi_idx: int = 9749) -> dict[str, Any]:
    """Unified v0.4 10,000-resample paired bootstrap: random.Random(20261231), 0-based [249] & [9749]."""
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "p10": None, "ci95_low": None, "ci95_high": None, "wins": 0, "ties": 0, "losses": 0}
    rng = random.Random(20261231)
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
        "ci95_low": round(boot_means[ci_lo_idx], 2),
        "ci95_high": round(boot_means[ci_hi_idx], 2),
        "wins": sum(1 for v in vals if v > 0),
        "ties": sum(1 for v in vals if v == 0),
        "losses": sum(1 for v in vals if v < 0),
    }


def verify_batch_dir(
    batch_dir: Path,
    *,
    expected_min_runs: int | None = None,
    protocol_spec: dict[str, Any] | None = None,
    expected_code_fingerprint: str | None = None,
    world_cache: dict[tuple[str, str, str, str, int], Any] | None = None,
    target_cache: dict[tuple[str, str, str, int], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Independently verify all 11+ artifact files, primary keys, cross-table joins, digests, protocol spec, and statistics."""
    errors: list[str] = []
    w_cache = world_cache if world_cache is not None else {}
    t_cache = target_cache if target_cache is not None else {}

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

    # Verify EVERY file declared in manifest["files"] actually exists on disk!
    for declared_f in manifest.get("files") or []:
        if not (batch_dir / str(declared_f)).exists():
            errors.append(f"Declared manifest file missing on disk: {declared_f}")

    # Verify code_fingerprint consistency across manifest, summary, progress (and optional expected fingerprint!)
    m_fp = manifest.get("code_fingerprint")
    s_fp = summary.get("code_fingerprint")
    p_fp = progress.get("code_fingerprint")
    if not m_fp or m_fp != s_fp or m_fp != p_fp:
        errors.append(f"code_fingerprint mismatch across files: manifest={m_fp} summary={s_fp} progress={p_fp}")
    if expected_code_fingerprint is not None and m_fp != expected_code_fingerprint:
        errors.append(f"code_fingerprint mismatch vs expected: expected={expected_code_fingerprint} actual={m_fp}")

    report_md = (batch_dir / "report.md").read_text(encoding="utf-8")
    runs = _read_csv(batch_dir / "runs.csv")
    agents = _read_csv(batch_dir / "agents.csv")
    lots = _read_csv(batch_dir / "lots.csv")
    trades = _read_csv(batch_dir / "trades.csv")
    md_events = _read_csv(batch_dir / "markdown_events.csv")
    paired = _read_csv(batch_dir / "paired_diffs.csv")

    # 1. Independently reconstruct expected plan from config_snapshot.json AND enforce frozen protocol_spec if provided!
    mode = str(config_snap["mode"])
    preset = str(config_snap["preset"])
    shocks = list(config_snap["shocks"])
    seeds = [int(s) for s in config_snap["seeds"]]
    experiments = list(config_snap["experiments"])
    include_ablations = bool(config_snap["include_ablations"])
    bootstrap_resamples = int(config_snap.get("bootstrap_resamples", 2000))
    scenarios_cfg = config_snap["scenarios_config"]
    market_mode = str(config_snap.get("market_mode", scenarios_cfg.get("market_mode", "LEGACY")))
    scenario_ver = str(config_snap.get("scenario_version", scenarios_cfg.get("config_version", "")))

    if protocol_spec is not None:
        exp_mm = str(protocol_spec.get("market_mode", "LEGACY"))
        if market_mode != exp_mm:
            errors.append(f"Protocol market_mode mismatch: expected={exp_mm} actual={market_mode}")
        if protocol_spec.get("mode") and mode != str(protocol_spec["mode"]):
            errors.append(f"Protocol mode mismatch: expected={protocol_spec['mode']} actual={mode}")
        if protocol_spec.get("preset") and preset != str(protocol_spec["preset"]):
            errors.append(f"Protocol preset mismatch: expected={protocol_spec['preset']} actual={preset}")
        if protocol_spec.get("shocks") and shocks != list(protocol_spec["shocks"]):
            errors.append(f"Protocol shocks mismatch: expected={protocol_spec['shocks']} actual={shocks}")
        if "seeds" in protocol_spec:
            exp_seeds = _expand_protocol_seeds(protocol_spec["seeds"])
            if seeds != exp_seeds:
                errors.append(f"Protocol seeds mismatch: expected n={len(exp_seeds)} ({exp_seeds[:3]}..{exp_seeds[-1:]}) actual n={len(seeds)}")
        if protocol_spec.get("experiments") and experiments != list(protocol_spec["experiments"]):
            errors.append(f"Protocol experiments mismatch: expected={protocol_spec['experiments']} actual={experiments}")
        if "include_ablations" in protocol_spec and include_ablations != bool(protocol_spec["include_ablations"]):
            errors.append(f"Protocol include_ablations mismatch: expected={protocol_spec['include_ablations']} actual={include_ablations}")
        if protocol_spec.get("expected_runs") is not None:
            expected_min_runs = int(protocol_spec["expected_runs"])
        if protocol_spec.get("scenario_version") and scenario_ver != str(protocol_spec["scenario_version"]):
            errors.append(f"Protocol scenario_version mismatch: expected={protocol_spec['scenario_version']} actual={scenario_ver}")
        if protocol_spec.get("strategy_params_version") and config_snap.get("strategy_params_version") != str(protocol_spec["strategy_params_version"]):
            errors.append(
                f"Protocol strategy_params_version mismatch: expected={protocol_spec['strategy_params_version']} "
                f"actual={config_snap.get('strategy_params_version')}"
            )

    # Recompute config_digest independently
    econ_cfg = {k: v for k, v in config_snap.items() if k != "batch_id"}
    expected_cfg_digest = canonical_sha256(econ_cfg)
    if manifest.get("config_digest") != expected_cfg_digest or summary.get("config_digest") != expected_cfg_digest or progress.get("config_digest") != expected_cfg_digest:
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
        market_mode=market_mode,
    )
    jobs_by_key = {j.run_key: j for j in jobs}
    expected_keys = set(jobs_by_key.keys())

    if protocol_spec is not None and protocol_spec.get("arms"):
        actual_arms = sorted({j.arm_id for j in jobs})
        expected_arms = sorted(str(a) for a in protocol_spec["arms"])
        if actual_arms != expected_arms:
            errors.append(f"Protocol arms mismatch: expected={expected_arms} actual={actual_arms}")

    if expected_min_runs is not None and len(expected_keys) != expected_min_runs:
        errors.append(f"Expected plan size {expected_min_runs}, got {len(expected_keys)}")

    # Check manifest & progress counters strictly!
    if int(manifest.get("total_jobs", -1)) != len(expected_keys) or int(manifest.get("completed_jobs", -1)) != len(expected_keys):
        errors.append(f"manifest job counts mismatch: total={manifest.get('total_jobs')} completed={manifest.get('completed_jobs')} expected={len(expected_keys)}")
    if int(manifest.get("failed_jobs", -1)) != 0 or int(manifest.get("missing_jobs", -1)) != 0:
        errors.append(f"manifest failed_jobs={manifest.get('failed_jobs')} missing_jobs={manifest.get('missing_jobs')}")
    if int(manifest.get("early_entry_violation_total", -1)) != 0:
        errors.append(f"manifest early_entry_violation_total={manifest.get('early_entry_violation_total')}")

    prog_completed = progress.get("completed_runs") or {}
    if int(progress.get("completed_count", -1)) != len(prog_completed) or int(progress.get("completed_count", -1)) != len(expected_keys):
        errors.append(
            f"progress.json completed_count mismatch: declared={progress.get('completed_count')} "
            f"actual_len={len(prog_completed)} expected={len(expected_keys)}"
        )
    if int(progress.get("failed_count", -1)) != 0 or len(progress.get("failed_runs") or {}) != 0:
        errors.append(f"progress.json failed_count={progress.get('failed_count')} failed_runs={len(progress.get('failed_runs') or {})}")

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

    if set(prog_completed.keys()) != expected_keys:
        errors.append("progress.json completed_runs key set does not match expected plan")

    # 2. Independently generate & CACHE every (shock, seed) WorldBlueprint to verify input_digest, agents, lots, tasks, strategies!
    world_blueprints: dict[tuple[str, int], Any] = {}
    for sh in shocks:
        for sd in seeds:
            ckey = (market_mode, scenario_ver, preset, sh, sd)
            if ckey not in w_cache:
                w_cache[ckey] = generate_world_blueprint(
                    preset=preset, shock_name=sh, master_seed=sd, config=scenarios_cfg, market_mode=market_mode
                )
            world_blueprints[(sh, sd)] = w_cache[ckey]

    # Cache rotated targets per seed once (NEVER regenerate world per paired_diffs row!)
    for sd in seeds:
        tkey = (market_mode, scenario_ver, preset, sd)
        if tkey not in t_cache:
            t_cache[tkey] = select_target_agents(preset, sd, scenarios_cfg, market_mode=market_mode)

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
        if int(r["tasks_total"]) != len(bp.tasks):
            errors.append(f"runs.csv[{rk}].tasks_total={r['tasks_total']} != blueprint tasks={len(bp.tasks)}")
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

        # Verify progress.json canonical result_digest AND record_integrity_digest!
        prec = prog_completed.get(rk)
        if prec is not None:
            recomp_dig, recomp_rec_dig = _recompute_digests_compat(prec)
            if recomp_dig != r["result_digest"] or recomp_dig != prec.get("result_digest"):
                errors.append(f"result_digest mismatch on {rk}: recomp={recomp_dig[:12]} csv={r['result_digest'][:12]}")
            if prec.get("record_integrity_digest") != recomp_rec_dig:
                errors.append(
                    f"record_integrity_digest mismatch on {rk}: recomp={recomp_rec_dig[:12]} "
                    f"saved={str(prec.get('record_integrity_digest'))[:12]}"
                )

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

    # Precompute expected per-agent task counts per (shock, seed) world
    world_agent_task_counts: dict[tuple[str, int], Counter[str]] = {}
    for wkey, bp in world_blueprints.items():
        cnts: Counter[str] = Counter()
        for tsk in bp.tasks:
            cnts[tsk.agent_id] += 1
        world_agent_task_counts[wkey] = cnts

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

        exp_tasks_tot = int(world_agent_task_counts[(job.shock_name, job.master_seed)][aid])
        if int(a["tasks_total"]) != exp_tasks_tot:
            errors.append(f"agents.csv[{rk}/{aid}].tasks_total={a['tasks_total']} != blueprint {exp_tasks_tot}")
        if int(a["tasks_completed"]) < 0 or int(a["tasks_completed"]) > exp_tasks_tot:
            errors.append(f"agents.csv[{rk}/{aid}].tasks_completed={a['tasks_completed']} out of range [0, {exp_tasks_tot}]")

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
        tasks_comp_sum = sum(int(a["tasks_completed"]) for a in alist)
        tasks_tot_sum = sum(int(a["tasks_total"]) for a in alist)
        w_run = int(r["welfare_fen"])
        if b_sum + s_sum != w_run or comp_sum - fric_sum != w_run:
            errors.append(f"runs.csv[{rk}] welfare mismatch: b+s={b_sum+s_sum} comp-fric={comp_sum-fric_sum} w={w_run}")
        if b_sum != int(r["buyer_utility_sum_fen"]) or s_sum != int(r["seller_utility_sum_fen"]):
            errors.append(f"runs.csv[{rk}] buyer/seller sum mismatch")
        if tasks_comp_sum != int(r["tasks_completed"]):
            errors.append(f"runs.csv[{rk}].tasks_completed={r['tasks_completed']} != sum(agents.tasks_completed)={tasks_comp_sum}")
        if tasks_tot_sum != int(r["tasks_total"]):
            errors.append(f"runs.csv[{rk}].tasks_total={r['tasks_total']} != sum(agents.tasks_total)={tasks_tot_sum}")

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
    raw_trades_map: dict[tuple[str, str], dict[str, Any]] = {}
    for rk, prec in prog_completed.items():
        for t in prec.get("trades", []):
            tk = (rk, str(t["trade_id"]))
            expected_trade_keys.add(tk)
            raw_trades_map[tk] = t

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
            # Cross-check exact timestamps & lock bounds against progress.json raw trade AND agent entry times!
            rt = raw_trades_map.get((rk, tid))
            if rt is not None:
                if int(t["locked_at_s"]) != int(rt["locked_at_s"]):
                    errors.append(f"trades.csv[{rk}/{tid}].locked_at_s={t['locked_at_s']} != progress {rt['locked_at_s']}")
                if int(t["delivery_deadline_at_s"]) != int(rt["delivery_deadline_at_s"]):
                    errors.append(f"trades.csv[{rk}/{tid}].delivery_deadline_at_s mismatch vs progress")
                if int(t["price_fen"]) != int(rt["price_fen"]) or str(t["status"]) != str(rt["status"]):
                    errors.append(f"trades.csv[{rk}/{tid}] price/status mismatch vs progress")
            locked_s = int(t["locked_at_s"])
            dl_s = int(t["delivery_deadline_at_s"])
            b_ag = agent_map.get((rk, t["buyer_user_id"]))
            s_ag = agent_map.get((rk, t["seller_user_id"]))
            if locked_s > dl_s:
                errors.append(f"trades.csv[{rk}/{tid}] locked_at_s={locked_s} > delivery_deadline_at_s={dl_s}")
            if b_ag is not None and locked_s < int(b_ag["entry_time_s"]):
                errors.append(f"trades.csv[{rk}/{tid}] locked_at_s={locked_s} < buyer entry_time_s={b_ag['entry_time_s']}")
            if s_ag is not None and locked_s < int(s_ag["entry_time_s"]):
                errors.append(f"trades.csv[{rk}/{tid}] locked_at_s={locked_s} < seller entry_time_s={s_ag['entry_time_s']}")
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

        # Verify latest_lock_offset_s in runs.csv matches max(locked_at_s - market_start_s) in trades.csv!
        if tlist:
            max_off = max(int(t["locked_at_s"]) - int(t["market_start_s"]) for t in tlist)
            if r.get("latest_lock_offset_s", "") == "" or int(r["latest_lock_offset_s"]) != max_off:
                errors.append(f"runs.csv[{rk}].latest_lock_offset_s={r.get('latest_lock_offset_s')!r} != trades max={max_off}")
        elif r.get("latest_lock_offset_s", "") not in ("", "None"):
            errors.append(f"runs.csv[{rk}].latest_lock_offset_s non-empty when locked_count=0")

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
            seller_row = agent_map.get((rk, m["seller_user_id"]))
            seller_strat = seller_row["strategy"] if seller_row else ""
            is_d60 = bool(job and job.target_seller_id == m["seller_user_id"] and job.target_seller_strategy == "S2_D60")
            exp_bps = 6000 if is_d60 else 7000
            exp_new = apply_discount_fen(orig_p, exp_bps)
            if seller_strat in ("S4_DYNAMIC", "S4_NOBOOK"):
                # S4/S4_NOBOOK enforces hard reserve floor C: md_price = max(C, floor_discount) < orig_p
                if not (exp_new <= new_p < orig_p):
                    errors.append(
                        f"markdown_events.csv[{rk}/{m['order_id']}] S4 floor-clamped discount invalid: "
                        f"orig={orig_p} min_disc={exp_new} actual={new_p}"
                    )
            elif new_p != exp_new:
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
        tb, ts = t_cache[(market_mode, scenario_ver, preset, sd)]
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
            if cid in ("SB_B2_minus_B1", "SB_B4_minus_B2"):
                ag_a = agent_map[(rk_a, tb)]
                ag_b = agent_map[(rk_b, tb)]
                c_sav = int(ag_a["cash_delta_fen"]) - int(ag_b["cash_delta_fen"])
                f_sav = -(int(ag_a["friction_fen"]) - int(ag_b["friction_fen"]))
                t_del = int(ag_a["completed_task_value_fen"]) - int(ag_b["completed_task_value_fen"])
                if c_sav != int(p["cash_payment_saving_fen"]) or f_sav != int(p["friction_saving_fen"]) or t_del != int(p["task_value_delta_fen"]):
                    errors.append(f"{cid} decomposition CSV mismatch on {sh}/s{sd}")
                if c_sav + f_sav + t_del != diff_csv:
                    errors.append(f"{cid} decomposition sum failed on {sh}/s{sd}")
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
        elif scope == "INTERACTION":
            if p["agent_id"] != "MARKET":
                errors.append(f"paired_diffs[{sh}/{cid}/s{sd}] expected agent_id=MARKET, got {p['agent_id']}")
            w44 = int(runs_by_key[f"{sh}__s{sd}__MW_B4_S4"]["welfare_fen"])
            w42 = int(runs_by_key[f"{sh}__s{sd}__MW_B4_S2"]["welfare_fen"])
            w24 = int(runs_by_key[f"{sh}__s{sd}__MW_B2_S4"]["welfare_fen"])
            w22 = int(runs_by_key[f"{sh}__s{sd}__REF_B2_S2"]["welfare_fen"])
            if (w44 - w42) != a_csv or (w24 - w22) != b_csv:
                errors.append(
                    f"paired_diffs[{sh}/{cid}/s{sd}] interaction mismatch: csv=({a_csv},{b_csv}) vs raw=({w44-w42},{w24-w22})"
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

    use_v04_boot = (summary.get("bootstrap_rule") == "v04_unified_rule")
    # Independently recompute ALL paired bootstrap cells & shock_vs_base_did!
    for (sh, cid), sd_vals in by_sh_comp.items():
        if use_v04_boot:
            vals = [v for _, v in sorted(sd_vals, key=lambda x: x[0])]
            ind = _independent_bootstrap_v04(vals, n_resamples=10000, ci_lo_idx=249, ci_hi_idx=9749)
        else:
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
                if cid.startswith("ABS_DELTA_W__"):
                    arm_k = cid.split("__", 1)[1]
                    did_vals = [int(runs_by_key[f"{sh}__s{sd}__{arm_k}"]["welfare_fen"]) - int(runs_by_key[f"BASE__s{sd}__{arm_k}"]["welfare_fen"]) for sd in sorted(seeds)]
                    sparts: tuple[Any, ...] = (20261231, "dw", sh, arm_k)
                elif cid == "ABS_DELTA_W0__NO_TRADE":
                    did_vals = [int(runs_by_key[f"{sh}__s{sd}__MW_B0_S0"]["welfare_fen"]) - int(runs_by_key[f"BASE__s{sd}__MW_B0_S0"]["welfare_fen"]) for sd in sorted(seeds)]
                    sparts = (20261231, "dw0", sh)
                elif cid.startswith("GAIN_DELTA_G__"):
                    arm_k = cid.split("__", 1)[1]
                    did_vals = [
                        (int(runs_by_key[f"{sh}__s{sd}__{arm_k}"]["welfare_fen"]) - int(runs_by_key[f"{sh}__s{sd}__MW_B0_S0"]["welfare_fen"]))
                        - (int(runs_by_key[f"BASE__s{sd}__{arm_k}"]["welfare_fen"]) - int(runs_by_key[f"BASE__s{sd}__MW_B0_S0"]["welfare_fen"]))
                        for sd in sorted(seeds)
                    ]
                    sparts = (20261231, "dg", sh, arm_k)
                else:
                    did_vals = [pair_val_by_key[(sh, cid, sd)] - pair_val_by_key[("BASE", cid, sd)] for sd in sorted(seeds)]
                    sparts = (20261231, "did", sh, cid)
                if use_v04_boot:
                    ind = _independent_bootstrap_v04(did_vals, n_resamples=10000, ci_lo_idx=249, ci_hi_idx=9749)
                else:
                    ind = _independent_bootstrap(did_vals, seed_parts=sparts, n_resamples=bootstrap_resamples)
                for k_ind, k_rep in (("mean", "mean"), ("ci95_low", "ci95_low"), ("ci95_high", "ci95_high"), ("wins", "win_count"), ("losses", "loss_count")):
                    if ind[k_ind] != rep[k_rep]:
                        errors.append(f"DiD mismatch {sh}/{cid} {k_rep}: ind={ind[k_ind]} summary={rep[k_rep]}")

    # Verify primary numbers appear accurately in report.md
    pt = summary.get("primary_test_b4_vs_b2_base") if market_mode == "DYNAMIC" else summary.get("primary_test_b2_vs_b1_base")
    if pt:
        if f"{pt['mean']:+.2f} 分" not in report_md or f"[{pt['ci95_low']}, {pt['ci95_high']}]" not in report_md:
            errors.append("Primary test mean or CI missing/mismatched in report.md")

    # 8. Independently verify market-wide two-sided per-capita sums & BOTH delivery success rates!
    mw_checked = 0
    if "market_wide_by_shock" in summary:
        arm_lookup = {
            "B0+S0": "MW_B0_S0", "B1+S1": "MW_B1_S1", "B2+S1": "MW_B2_S1",
            "B2+S2": "REF_B2_S2", "B3+S2": "MW_B3_S2", "B3+S3": "MW_B3_S3",
            "B4+S2": "MW_B4_S2", "B2+S4": "MW_B2_S4", "B4+S4": "MW_B4_S4",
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


def _verify_b1_4h_artifacts(
    rob_dir: Path,
    *,
    ref_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Independently verify 30-run B1_4H robustness check (supports both v0.3.2 CSV/summary and v0.4 full batch format)."""
    errs: list[str] = []
    if not rob_dir.exists():
        return {"ok": False, "dir": str(rob_dir), "errors": [f"B1_4H directory missing: {rob_dir}"]}

    # Support full 11-file v0.4 batch format OR v0.3.2 robustness_b1_4h_30.csv + summary.json format
    if (rob_dir / "runs.csv").exists() and (rob_dir / "agents.csv").exists():
        bres = verify_batch_dir(rob_dir, expected_min_runs=30)
        if not bres["ok"]:
            return {"ok": False, "dir": str(rob_dir), "errors": bres["errors"]}
        if ref_res is None or not ref_res.get("ok"):
            return {"ok": True, "dir": str(rob_dir), "runs_verified": bres["runs_verified"], "errors": []}
        diffs: list[int] = []
        for sd in range(1001, 1031):
            rk_b1 = f"BASE__s{sd}__SB_B1_4H"
            rk_b2 = f"BASE__s{sd}__REF_B2_S2"
            r1 = bres["runs_by_key"].get(rk_b1)
            r2 = ref_res["runs_by_key"].get(rk_b2)
            if r1 is None or r2 is None:
                errs.append(f"B1_4H missing pair for seed={sd}")
                continue
            if r1["input_digest"] != r2["input_digest"]:
                errs.append(f"B1_4H input_digest mismatch vs REF_B2_S2 on seed={sd}")
            tb = r1["target_buyer_id"]
            a1 = next(a for a in bres["agents_by_run"][rk_b1] if a["agent_id"] == tb)
            a2 = next(a for a in ref_res["agents_by_run"][rk_b2] if a["agent_id"] == tb)
            diffs.append(int(a2["net_utility_fen"]) - int(a1["net_utility_fen"]))
        bs2k = _independent_bootstrap(diffs, seed_parts=(20261231, "BASE", "SB_B2_minus_B1_4H"), n_resamples=2000)
        bs10k_v032 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=250, ci_hi_idx=9750)
        bs10k_v04 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=249, ci_hi_idx=9749)
        return {
            "ok": len(errs) == 0,
            "dir": str(rob_dir),
            "runs_verified": len(diffs),
            "bootstrap_2000": bs2k,
            "bootstrap_10000_v032_idx250_9750": bs10k_v032,
            "bootstrap_10000_v04_idx249_9749": bs10k_v04,
            "errors": errs,
        }

    csv_p = rob_dir / "robustness_b1_4h_30.csv"
    sum_p = rob_dir / "summary.json"
    if not csv_p.exists() or not sum_p.exists():
        return {"ok": False, "dir": str(rob_dir), "errors": ["Missing robustness_b1_4h_30.csv or summary.json"]}
    rows = _read_csv(csv_p)
    summ = _strict_json_loads(sum_p.read_text(encoding="utf-8"))
    if len(rows) != 30:
        errs.append(f"B1_4H row count {len(rows)} != 30")
    diffs = []
    for r in sorted(rows, key=lambda x: int(x["master_seed"])):
        sd = int(r["master_seed"])
        u2, u1, df = int(r["b2_utility_fen"]), int(r["b1_4h_utility_fen"]), int(r["diff_fen"])
        if df != u2 - u1:
            errs.append(f"B1_4H arithmetic mismatch seed={sd}: {u2}-{u1}!={df}")
        if int(r["cash_payment_saving_fen"]) + int(r["friction_saving_fen"]) + int(r["task_value_delta_fen"]) != df:
            errs.append(f"B1_4H decomposition mismatch seed={sd}")
        if ref_res and ref_res.get("ok"):
            rk2 = f"BASE__s{sd}__REF_B2_S2"
            r2 = ref_res["runs_by_key"].get(rk2)
            if r2 and r["input_digest"] != r2["input_digest"]:
                errs.append(f"B1_4H input_digest mismatch seed={sd}")
            a2 = next((a for a in ref_res["agents_by_run"].get(rk2, []) if a["agent_id"] == r["agent_id"]), None)
            if a2 and int(a2["net_utility_fen"]) != u2:
                errs.append(f"B1_4H b2_utility mismatch seed={sd}: csv={u2} ref={a2['net_utility_fen']}")
        diffs.append(df)

    bs2k = _independent_bootstrap(diffs, seed_parts=(20261231, "BASE", "SB_B2_minus_B1_4H"), n_resamples=2000)
    bs10k_v032 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=250, ci_hi_idx=9750)
    bs10k_v04 = _independent_bootstrap_v04(diffs, n_resamples=10000, ci_lo_idx=249, ci_hi_idx=9749)
    rep2k = summ.get("bootstrap_2000") or {}
    if rep2k.get("mean") != bs2k["mean"] or rep2k.get("ci95_low") != bs2k["ci95_low"] or rep2k.get("ci95_high") != bs2k["ci95_high"]:
        errs.append(f"B1_4H summary bootstrap_2000 mismatch: rep={rep2k} ind={bs2k}")
    return {
        "ok": len(errs) == 0,
        "dir": str(rob_dir),
        "runs_verified": len(diffs),
        "bootstrap_2000": bs2k,
        "bootstrap_10000_v032_idx250_9750": bs10k_v032,
        "bootstrap_10000_v04_idx249_9749": bs10k_v04,
        "errors": errs,
    }


def _verify_doc_consistency(
    doc_path: Path,
    *,
    q_res: dict[str, Any],
    p_res: dict[str, Any],
    f_res: dict[str, Any],
    strict_tables: bool = False,
    b1_4h_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Structured column-by-column verification of Markdown tables & key research figures against actual batch artifacts."""
    errs: list[str] = []
    text = doc_path.read_text(encoding="utf-8")
    tables = _parse_markdown_tables(text)

    # 1. Batch IDs, code_fingerprint, engine version, zero file:/// links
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
        errs.append("doc missing required structured primary per-seed detail table")
    else:
        hdrs, rows = pair_table
        b2_col = next((h for h in hdrs if "B2" in h and "净效用" in h), None)
        b1_col = next((h for h in hdrs if "B1" in h and "净效用" in h), None)
        diff_col = (
            next((h for h in hdrs if "差值" in h and ("v0.4" in h or "v0.3.2" in h)), None)
            or next((h for h in hdrs if "差值" in h), None)
        )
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
    if sb_table is None:
        if strict_tables:
            errs.append("doc missing required BASE single-buyer table")
    else:
        hdrs, rows = sb_table
        strat_col = next(h for h in hdrs if "策略" in h)
        u_col = next(h for h in hdrs if "均值净效用" in h)
        cash_col = next((h for h in hdrs if "现金变化" in h), None)
        abs_col = next((h for h in hdrs if "绝对负效用率" in h), None)
        sb_map = f_res["summary"]["single_buyer_by_shock"]["BASE"]
        seen_sb: set[str] = set()
        for rdoc in rows:
            raw_s = _strip_md(rdoc[strat_col]).split()[0]
            if raw_s in sb_map:
                seen_sb.add(raw_s)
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
        if strict_tables and not {"B0", "B1", "B2", "B3"}.issubset(seen_sb):
            errs.append(f"doc single-buyer table missing required strategies: seen={sorted(seen_sb)}")

    # 4. Structured check of BASE market-wide table by column headers
    mw_table = None
    for hdrs, rows in tables:
        if any("策略组合" in h for h in hdrs) and any("买方人均" in h for h in hdrs) and any("卖方人均" in h for h in hdrs):
            mw_table = (hdrs, rows)
            break
    if mw_table is None:
        if strict_tables:
            errs.append("doc missing required BASE market-wide two-sided table")
    else:
        hdrs, rows = mw_table
        combo_col = next(h for h in hdrs if "策略组合" in h)
        w_col = next(h for h in hdrs if "总福利" in h)
        bu_col = next(h for h in hdrs if "买方人均" in h)
        su_col = next(h for h in hdrs if "卖方人均" in h)
        mw_map = f_res["summary"]["market_wide_by_shock"]["BASE"]
        seen_mw: set[str] = set()
        for rdoc in rows:
            raw_c = _strip_md(rdoc[combo_col]).split()[0]
            if raw_c in mw_map:
                seen_mw.add(raw_c)
                st = mw_map[raw_c]
                if _strip_md(rdoc[w_col]) != f"{st['mean_welfare_fen']:.1f}":
                    errs.append(f"doc market-wide {raw_c} W mismatch: expected={st['mean_welfare_fen']:.1f} got={_strip_md(rdoc[w_col])}")
                if _strip_md(rdoc[bu_col]) != f"{st['mean_buyer_utility_fen']:.2f}":
                    errs.append(f"doc market-wide {raw_c} buyer_mean mismatch: expected={st['mean_buyer_utility_fen']:.2f} got={_strip_md(rdoc[bu_col])}")
                if _strip_md(rdoc[su_col]) != f"{st['mean_seller_utility_fen']:.2f}":
                    errs.append(f"doc market-wide {raw_c} seller_mean mismatch: expected={st['mean_seller_utility_fen']:.2f} got={_strip_md(rdoc[su_col])}")
        if strict_tables and not {"B0+S0", "B1+S1", "B2+S2", "B3+S3"}.issubset(seen_mw):
            errs.append(f"doc market-wide table missing required combos: seen={sorted(seen_mw)}")

    # 5. Structured check of stress timing table (latest lock offset!) + primary 10k CI + B1_4H metrics when strict or present
    stress_table = None
    for hdrs, rows in tables:
        if any("最晚锁单" in h for h in hdrs) and any("冲击情景" in h for h in hdrs):
            stress_table = (hdrs, rows)
            break
    if stress_table is None:
        if strict_tables:
            errs.append("doc missing required stress timing & latest-lock table")
    else:
        hdrs, rows = stress_table
        sh_col = next(h for h in hdrs if "冲击情景" in h)
        lk_col = next(h for h in hdrs if "最晚锁单" in h)
        for rdoc in rows:
            sh = _strip_md(rdoc[sh_col]).split()[0]
            if sh in ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"):
                # Recompute actual max latest_lock_offset_s for B2+S2 in this shock
                offs = [
                    int(r["latest_lock_offset_s"])
                    for rk, r in f_res["runs_by_key"].items()
                    if rk.startswith(f"{sh}__") and rk.endswith("__REF_B2_S2") and r.get("latest_lock_offset_s", "") != ""
                ]
                if offs:
                    exp_max = max(offs)
                    got_cell = _strip_md(rdoc[lk_col]).replace(",", "")
                    if f"{exp_max}s" not in got_cell:
                        errs.append(f"doc stress timing {sh} latest_lock_offset mismatch: expected {exp_max}s in {got_cell!r}")

    # Verify primary 10k CI & B1_4H metrics (when 30 eval seeds or b1_4h_res supplied)
    if strict_tables and p_res.get("summary") and len(p_res["summary"].get("primary_pairs", [])) == 30:
        p_diffs = [int(r["diff_fen"]) for r in sorted(p_res["summary"]["primary_pairs"], key=lambda x: int(x["master_seed"]))]
        bs10k_old = _independent_bootstrap_v04(p_diffs, n_resamples=10000, ci_lo_idx=250, ci_hi_idx=9750)
        bs10k_new = _independent_bootstrap_v04(p_diffs, n_resamples=10000, ci_lo_idx=249, ci_hi_idx=9749)
        ci_old_str = f"[+{bs10k_old['ci95_low']:.2f}, +{bs10k_old['ci95_high']:.2f}]"
        ci_new_str = f"[+{bs10k_new['ci95_low']:.2f}, +{bs10k_new['ci95_high']:.2f}]"
        if ci_old_str not in text and ci_new_str not in text:
            errs.append(f"doc missing/mismatched primary 10k CI: expected {ci_old_str} or {ci_new_str}")

    if b1_4h_res is not None and b1_4h_res.get("ok") and b1_4h_res.get("bootstrap_2000"):
        b4 = b1_4h_res["bootstrap_2000"]
        b4_10_old = b1_4h_res["bootstrap_10000_v032_idx250_9750"]
        b4_10_new = b1_4h_res["bootstrap_10000_v04_idx249_9749"]
        exp_mean = f"{b4['mean']:+.2f}"
        exp_wtl_a = f"{b4['wins']} / {b4['ties']} / {b4['losses']}"
        exp_wtl_b = f"{b4['wins']}/{b4['ties']}/{b4['losses']}"
        if exp_mean not in text:
            errs.append(f"doc missing/mismatched B1_4H mean: expected {exp_mean}")
        if exp_wtl_a not in text and exp_wtl_b not in text:
            errs.append(f"doc missing/mismatched B1_4H W/T/L: expected {exp_wtl_a} or {exp_wtl_b}")
        ci4_old = f"[+{b4_10_old['ci95_low']:.2f}, +{b4_10_old['ci95_high']:.2f}]"
        ci4_new = f"[+{b4_10_new['ci95_low']:.2f}, +{b4_10_new['ci95_high']:.2f}]"
        if ci4_old not in text and ci4_new not in text:
            errs.append(f"doc missing/mismatched B1_4H 10k CI: expected {ci4_old} or {ci4_new}")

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


def _run_v04_suite_verification(args: argparse.Namespace) -> int:
    """Strictly verify ALL 8 formal v0.4.0 batches (7,464 runs) against frozen experiment_protocol_v04.json."""
    suite_root = Path(args.v04_suite_root)
    proto_path = Path(args.strict_protocol) if args.strict_protocol else (Path(__file__).resolve().parents[1] / "src" / "tokenx" / "c2c" / "sim" / "configs" / "experiment_protocol_v04.json")
    protocol_cfg = _strict_json_loads(proto_path.read_text(encoding="utf-8"))
    expected_fp = args.allow_historical_fingerprint or compute_code_fingerprint()

    batch_slots = [
        "legacy_quick",
        "legacy_primary",
        "legacy_full",
        "legacy_b1_4h",
        "legacy_base_2001_2120",
        "dynamic_quick",
        "dynamic_full_1001_1030",
        "dynamic_val_3001_3120",
    ]
    protocol_errors: list[str] = []
    seen_paths: dict[Path, str] = {}
    batch_dirs: dict[str, Path] = {}
    for slot in batch_slots:
        bdir = suite_root / slot
        rp = bdir.resolve()
        if rp in seen_paths:
            protocol_errors.append(f"Duplicate batch dir for {slot} and {seen_paths[rp]}: {rp}")
        seen_paths[rp] = slot
        batch_dirs[slot] = bdir

    w_cache: dict[tuple[str, str, str, str, int], Any] = {}
    t_cache: dict[tuple[str, str, str, int], tuple[str, str]] = {}
    results: dict[str, dict[str, Any]] = {}
    seen_bids: dict[str, str] = {}
    fps: set[str] = set()
    total_runs_verified = 0

    for slot in batch_slots:
        spec = dict(protocol_cfg["batches"][slot])
        mm = spec.get("market_mode", "LEGACY")
        if mm == "LEGACY":
            spec["scenario_version"] = protocol_cfg["legacy_scenario_version"]
            spec["strategy_params_version"] = protocol_cfg["legacy_strategy_params_version"]
        else:
            spec["scenario_version"] = protocol_cfg["dynamic_scenario_version"]
            spec["strategy_params_version"] = protocol_cfg["dynamic_strategy_params_version"]
        res = verify_batch_dir(
            batch_dirs[slot],
            protocol_spec=spec,
            expected_code_fingerprint=expected_fp,
            world_cache=w_cache,
            target_cache=t_cache,
        )
        results[slot] = res
        total_runs_verified += int(res.get("runs_verified", 0))
        bid = res.get("batch_id")
        if bid:
            if bid in seen_bids:
                protocol_errors.append(f"Duplicate batch_id across {slot} & {seen_bids[bid]}: {bid}")
            seen_bids[bid] = slot
        if res.get("code_fingerprint"):
            fps.add(str(res["code_fingerprint"]))

    if len(fps) > 1:
        protocol_errors.append(f"Inconsistent code_fingerprint across 8 batches: {sorted(fps)}")
    if total_runs_verified != int(protocol_cfg["total_planned_runs"]):
        protocol_errors.append(f"Total verified runs {total_runs_verified} != planned {protocol_cfg['total_planned_runs']}")

    # Cross-verify LEGACY primary vs full overlaps & B1_4H vs full input_digest + target rotation
    cross_errors: list[str] = []
    p_res = results["legacy_primary"]
    f_res = results["legacy_full"]
    b14_res = results["legacy_b1_4h"]
    if p_res["ok"] and f_res["ok"]:
        for rk, pr in p_res["runs_by_key"].items():
            fr = f_res["runs_by_key"].get(rk)
            if fr is None:
                cross_errors.append(f"legacy_primary key missing in legacy_full: {rk}")
                continue
            for fld in ("input_digest", "result_digest", "welfare_fen", "settled_count", "locked_count", "tasks_completed", "markdown_triggered_count"):
                if pr[fld] != fr[fld]:
                    cross_errors.append(f"legacy_primary vs legacy_full {rk}.{fld}: {pr[fld]} != {fr[fld]}")
            if p_res["agents_by_run"][rk] != f_res["agents_by_run"][rk]:
                cross_errors.append(f"legacy_primary vs legacy_full agents mismatch: {rk}")
    b1_4h_paired_check = _verify_b1_4h_artifacts(batch_dirs["legacy_b1_4h"], ref_res=f_res if f_res["ok"] else None)
    if not b1_4h_paired_check["ok"]:
        cross_errors.extend(b1_4h_paired_check["errors"])

    # Verify DYNAMIC 3001..3120 target rotation: each of 8 WEEKLY buyers appears 15 times, 60 REGULAR & 60 RUSH!
    val_res = results["dynamic_val_3001_3120"]
    val_balance: dict[str, Any] = {}
    if val_res["ok"]:
        buyer_counts: Counter[str] = Counter()
        role_counts: Counter[str] = Counter()
        for sd in range(3001, 3121):
            rk = f"BASE__s{sd}__SB_B4"
            tb = val_res["runs_by_key"][rk]["target_buyer_id"]
            buyer_counts[tb] += 1
            ag = next(a for a in val_res["agents_by_run"][rk] if a["agent_id"] == tb)
            role_counts[ag["role"]] += 1
        val_balance = {"by_buyer": dict(sorted(buyer_counts.items())), "by_role": dict(sorted(role_counts.items()))}
        if len(buyer_counts) != 8 or any(c != 15 for c in buyer_counts.values()):
            protocol_errors.append(f"dynamic_val target buyer rotation unbalanced: {dict(buyer_counts)}")
        if role_counts.get("WEEKLY_REGULAR_BUYER") != 60 or role_counts.get("WEEKLY_RUSH_BUYER") != 60:
            protocol_errors.append(f"dynamic_val role balance failed: {dict(role_counts)}")

    # Optional cross-version diff vs historical v0.3.1 / v0.3.2 full batches (read-only)
    historical_diffs: dict[str, Any] = {}
    for h_label, h_arg in (("v031", args.v031_full), ("v032", args.v032_full)):
        if h_arg:
            h_dir = Path(h_arg)
            if not (h_dir / "runs.csv").exists():
                historical_diffs[h_label] = {"available": False, "error": f"Missing runs.csv: {h_dir}"}
            elif f_res["ok"]:
                h_runs = {r["run_key"]: r for r in _read_csv(h_dir / "runs.csv")}
                w_diffs = 0
                vol_diffs = 0
                in_matches = 0
                compared = 0
                for rk, nr in f_res["runs_by_key"].items():
                    hr = h_runs.get(rk)
                    if hr is None:
                        continue
                    compared += 1
                    if nr["input_digest"] == hr["input_digest"]:
                        in_matches += 1
                    if int(nr["welfare_fen"]) != int(hr["welfare_fen"]):
                        w_diffs += 1
                    if int(nr["settled_volume_fen"]) != int(hr["settled_volume_fen"]):
                        vol_diffs += 1
                historical_diffs[h_label] = {
                    "available": True,
                    "path": str(h_dir),
                    "compared_runs": compared,
                    "input_digest_matches": in_matches,
                    "welfare_diff_runs": w_diffs,
                    "settled_volume_diff_runs": vol_diffs,
                }

    if args.skip_invariances:
        invariance_res: dict[str, Any] = {"status": "SKIPPED", "ok": None, "skipped": True, "errors": []}
        inv_ok = True
    else:
        raw_inv = _verify_invariances()
        invariance_res = {"status": "PASSED" if raw_inv["ok"] else "FAILED", "skipped": False, **raw_inv}
        inv_ok = bool(raw_inv["ok"])

    all_ok = (
        len(protocol_errors) == 0
        and len(cross_errors) == 0
        and all(r["ok"] for r in results.values())
        and inv_ok
    )
    strip_keys = ("runs_by_key", "agents_by_run", "lots_by_run", "trades_by_run", "md_by_run", "summary")
    report = {
        "ok": all_ok,
        "suite_mode": "v0.4.0-8batch",
        "suite_root": str(suite_root),
        "protocol_version": protocol_cfg["protocol_version"],
        "expected_code_fingerprint": expected_fp,
        "total_runs_verified": total_runs_verified,
        "total_planned_runs": int(protocol_cfg["total_planned_runs"]),
        "protocol_errors": protocol_errors,
        "cross_errors": cross_errors,
        "b1_4h_paired_check": b1_4h_paired_check,
        "dynamic_val_rotation_balance": val_balance,
        "historical_diffs": historical_diffs,
        "invariances": invariance_res,
        "batches": {slot: {k: v for k, v in r.items() if k not in strip_keys} for slot, r in results.items()},
    }
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    summary_line = " | ".join(f"{s}={results[s].get('runs_verified', 0)}({results[s]['ok']})" for s in batch_slots)
    print(f"[verify_backtests v0.4 suite] ok={all_ok} | total={total_runs_verified}/7464 | {summary_line} | inv={invariance_res['status']}")
    if not all_ok:
        err_dump = {
            "protocol_errors": protocol_errors,
            "cross_errors": cross_errors,
            "batch_errors": {s: results[s].get("errors", [])[:10] for s in batch_slots if not results[s]["ok"]},
            "inv_errors": invariance_res.get("errors", []),
        }
        print(json.dumps(err_dump, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent strict verifier for TokenX v0.4.0 backtest batches")
    parser.add_argument("--v04-suite-root", default="", help="Path to root directory containing all 8 formal v0.4.0 batches")
    parser.add_argument("--quick", default="", help="Path to quick batch directory")
    parser.add_argument("--primary", default="", help="Path to primary batch directory")
    parser.add_argument("--full", default="", help="Path to full batch directory")
    parser.add_argument("--b1-4h", default="", help="Optional path to B1_4H 30-run robustness directory")
    parser.add_argument("--strict-protocol", default="", help="Path to frozen independent experiment protocol JSON (enables formal acceptance mode)")
    parser.add_argument("--allow-historical-fingerprint", default="", help="Explicitly allow verifying historical read-only batches with this exact fingerprint")
    parser.add_argument("--v031-full", default="", help="Optional read-only path to v0.3.1 full batch for explicit historical diff")
    parser.add_argument("--v032-full", default="", help="Optional read-only path to v0.3.2 full batch for explicit historical diff")
    parser.add_argument("--check-doc", default="", help="Optional markdown report path (e.g. docs/BACKTEST_ZH.md) to verify")
    parser.add_argument("--strict-doc", action="store_true", help="Enforce all required doc tables/metrics (auto-enabled with --strict-protocol)")
    parser.add_argument("--out", default="", help="Optional path to save JSON verification report")
    parser.add_argument("--skip-invariances", action="store_true", help="Skip slow invariance sub-runs (NEVER skips formal protocol checks; reported explicitly as SKIPPED)")
    args = parser.parse_args()

    if args.v04_suite_root:
        return _run_v04_suite_verification(args)
    if not (args.quick and args.primary and args.full):
        parser.error("Must provide either --v04-suite-root OR all three of --quick, --primary, --full")

    q_path = Path(args.quick)
    p_path = Path(args.primary)
    f_path = Path(args.full)

    protocol_errors: list[str] = []
    protocol_cfg: dict[str, Any] | None = None
    expected_fp: str | None = None
    if args.strict_protocol:
        protocol_cfg = _strict_json_loads(Path(args.strict_protocol).read_text(encoding="utf-8"))
        expected_fp = args.allow_historical_fingerprint or compute_code_fingerprint()
        # Anti-masquerading: distinct resolved directories required across formal quick/primary/full!
        resolved_pairs = [("quick", q_path.resolve()), ("primary", p_path.resolve()), ("full", f_path.resolve())]
        if args.b1_4h:
            resolved_pairs.append(("b1_4h", Path(args.b1_4h).resolve()))
        seen_paths: dict[Path, str] = {}
        for lbl, rp in resolved_pairs:
            if rp in seen_paths:
                protocol_errors.append(
                    f"Duplicate/masqueraded batch directory in formal mode: {lbl} and {seen_paths[rp]} both point to {rp}"
                )
            seen_paths[rp] = lbl

    def _slot_spec(slot_name: str) -> dict[str, Any] | None:
        if protocol_cfg is None:
            return None
        spec = dict(protocol_cfg.get("batches", {}).get(slot_name) or {})
        if not spec:
            return None
        mm = spec.get("market_mode", "LEGACY")
        if mm == "LEGACY":
            spec.setdefault("scenario_version", protocol_cfg.get("legacy_scenario_version"))
            spec.setdefault("strategy_params_version", protocol_cfg.get("legacy_strategy_params_version"))
        else:
            spec.setdefault("scenario_version", protocol_cfg.get("dynamic_scenario_version"))
            spec.setdefault("strategy_params_version", protocol_cfg.get("dynamic_strategy_params_version"))
        return spec

    w_cache: dict[tuple[str, str, str, str, int], Any] = {}
    t_cache: dict[tuple[str, str, str, int], tuple[str, str]] = {}

    q_res = verify_batch_dir(
        q_path,
        protocol_spec=_slot_spec("legacy_quick"),
        expected_code_fingerprint=expected_fp,
        world_cache=w_cache,
        target_cache=t_cache,
    )
    p_res = verify_batch_dir(
        p_path,
        protocol_spec=_slot_spec("legacy_primary"),
        expected_code_fingerprint=expected_fp,
        world_cache=w_cache,
        target_cache=t_cache,
    )
    f_res = verify_batch_dir(
        f_path,
        protocol_spec=_slot_spec("legacy_full"),
        expected_code_fingerprint=expected_fp,
        world_cache=w_cache,
        target_cache=t_cache,
    )

    if protocol_cfg is not None:
        bids = [("quick", q_res.get("batch_id")), ("primary", p_res.get("batch_id")), ("full", f_res.get("batch_id"))]
        seen_bids: dict[str, str] = {}
        for lbl, bid in bids:
            if bid and bid in seen_bids:
                protocol_errors.append(f"Duplicate batch_id across formal batches: {lbl} and {seen_bids[bid]} share {bid!r}")
            if bid:
                seen_bids[bid] = lbl
        fps = {res.get("code_fingerprint") for res in (q_res, p_res, f_res) if res.get("code_fingerprint")}
        if len(fps) > 1:
            protocol_errors.append(f"Inconsistent code_fingerprint across formal batches: {sorted(fps)}")

    b1_4h_res: dict[str, Any] | None = None
    if args.b1_4h:
        b1_4h_res = _verify_b1_4h_artifacts(Path(args.b1_4h), ref_res=f_res if f_res["ok"] else None)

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

    # Optional explicit read-only historical cross-version comparison (v0.3.1 / v0.3.2)
    historical_diffs: dict[str, Any] = {}
    for h_label, h_arg in (("v031", args.v031_full), ("v032", args.v032_full)):
        if h_arg:
            h_dir = Path(h_arg)
            if not (h_dir / "runs.csv").exists():
                historical_diffs[h_label] = {"available": False, "error": f"Historical runs.csv missing: {h_dir}"}
            elif f_res["ok"]:
                h_runs = {r["run_key"]: r for r in _read_csv(h_dir / "runs.csv")}
                w_diffs = 0
                vol_diffs = 0
                in_matches = 0
                for rk, nr in f_res["runs_by_key"].items():
                    hr = h_runs.get(rk)
                    if hr is None:
                        continue
                    if nr["input_digest"] == hr["input_digest"]:
                        in_matches += 1
                    if int(nr["welfare_fen"]) != int(hr["welfare_fen"]):
                        w_diffs += 1
                    if int(nr["settled_volume_fen"]) != int(hr["settled_volume_fen"]):
                        vol_diffs += 1
                historical_diffs[h_label] = {
                    "available": True,
                    "path": str(h_dir),
                    "input_digest_matches": in_matches,
                    "welfare_diff_runs": w_diffs,
                    "settled_volume_diff_runs": vol_diffs,
                }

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

    if args.skip_invariances:
        # Honest skip reporting: NEVER mark a skipped invariance check as passed (ok=True)!
        invariance_res: dict[str, Any] = {"status": "SKIPPED", "ok": None, "skipped": True, "errors": []}
        invariance_ok_for_exit = True
    else:
        raw_inv = _verify_invariances()
        invariance_res = {"status": "PASSED" if raw_inv["ok"] else "FAILED", "skipped": False, **raw_inv}
        invariance_ok_for_exit = bool(raw_inv["ok"])

    strict_doc = bool(args.strict_doc or args.strict_protocol)
    doc_res = None
    if args.check_doc:
        if q_res["ok"] and p_res["ok"] and f_res["ok"]:
            doc_res = _verify_doc_consistency(
                Path(args.check_doc),
                q_res=q_res,
                p_res=p_res,
                f_res=f_res,
                strict_tables=strict_doc,
                b1_4h_res=b1_4h_res,
            )
        else:
            doc_res = {"ok": False, "doc_path": args.check_doc, "errors": ["Skipped doc check due to batch verification failures"]}

    all_ok = (
        len(protocol_errors) == 0
        and q_res["ok"]
        and p_res["ok"]
        and f_res["ok"]
        and (b1_4h_res["ok"] if b1_4h_res is not None else True)
        and (len(cross_errors) == 0)
        and invariance_ok_for_exit
        and (doc_res["ok"] if doc_res is not None else True)
    )
    strip_keys = ("runs_by_key", "agents_by_run", "lots_by_run", "trades_by_run", "md_by_run", "summary")
    report = {
        "ok": all_ok,
        "verification_scope": "PARTIAL_SKIPPED_INVARIANCES" if args.skip_invariances else "FULL",
        "strict_protocol": args.strict_protocol or None,
        "protocol_errors": protocol_errors,
        "quick": {k: v for k, v in q_res.items() if k not in strip_keys},
        "primary": {k: v for k, v in p_res.items() if k not in strip_keys},
        "full": {k: v for k, v in f_res.items() if k not in strip_keys},
        "b1_4h": b1_4h_res,
        "primary_vs_full_match_ok": len(cross_errors) == 0,
        "primary_vs_full_errors": cross_errors,
        "historical_diffs": historical_diffs,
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
    inv_tag = invariance_res["status"]
    print(
        f"[verify_backtests] ok={all_ok} | quick={q_res.get('runs_verified', 0)} ({q_res['ok']}) | "
        f"primary={p_res.get('runs_verified', 0)} ({p_res['ok']}) | full={f_res.get('runs_verified', 0)} ({f_res['ok']}) | "
        f"cross={len(cross_errors)==0} | inv={inv_tag}{doc_tag} | changed_vs_v031={len(changed_vs_v031)} seeds"
    )
    if not all_ok:
        print(
            json.dumps(
                {
                    "protocol_err": protocol_errors,
                    "quick_err": q_res.get("errors", []),
                    "primary_err": p_res.get("errors", []),
                    "full_err": f_res.get("errors", []),
                    "b1_4h_err": b1_4h_res.get("errors", []) if b1_4h_res else [],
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
