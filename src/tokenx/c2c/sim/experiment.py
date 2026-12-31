"""Paired backtest runner, fixed-seed bootstrap inference, checkpoint/resume, and artifact export."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.rng import canonical_sha256, derive_seed, substream
from tokenx.c2c.sim.scenario import (
    load_scenarios_config,
    load_strategy_params,
)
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
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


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
        if db_path.exists():
            db_path.unlink()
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
            # Save input manifest without private machine paths
            (out_dir / "input_manifest.json").write_text(
                json.dumps(
                    {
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
                encoding="utf-8",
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
    # Strip verbose conservation dict & timeline when not keeping artifacts to keep memory/checkpoint small
    return {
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
        "input_digest": summary["input_digest"],
        "result_digest": summary["result_digest"],
        "welfare_fen": summary["welfare_fen"],
        "completed_task_value_fen": summary["completed_task_value_fen"],
        "friction_fen": summary["friction_fen"],
        "welfare_identity_ok": summary["welfare_identity_ok"],
        "conservation_ok": summary["conservation_ok"],
        "market_metrics": summary["market_metrics"],
        "by_contract": summary["by_contract"],
        "agents": summary["agents"],
        "trades_count": len(summary["trades"]),
        "trades_sample": summary["trades"][:25] if job.keep_artifacts else [],
        "timeline": summary["timeline"] if job.keep_artifacts else [],
        "elapsed_s": elapsed_s,
        "has_saved_artifacts": bool(job.keep_artifacts and job.artifact_dir),
    }


def _worker_entry(args: tuple[RunJob, dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
    job, scenarios_cfg, strategy_params = args
    return execute_single_job(job, scenarios_cfg, strategy_params)


def paired_bootstrap_summary(
    pairs: list[dict[str, Any]],
    *,
    metric_key: str = "diff_fen",
    n_resamples: int = 2000,
    bootstrap_seed: int = 20261231,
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
            "loss_prob": None,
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

    return {
        "n_seeds": n,
        "mean": round(mean_v, 2),
        "median": round(med_v, 2),
        "win_count": wins,
        "tie_count": ties,
        "loss_count": losses,
        "win_rate": round(wins / n, 4),
        "tie_rate": round(ties / n, 4),
        "loss_prob": round(losses / n, 4),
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

            # Reference world B2+S2 (used by single_buyer, single_seller, market_wide, primary)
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
    """Run a checkpointed paired backtest batch and emit all required CSV/JSON/Markdown artifacts."""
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
        elif mode == "quick":
            experiments = ["single_buyer", "single_seller", "market_wide"]
        else:
            experiments = ["single_buyer", "single_seller", "market_wide"]

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    config_snapshot = {
        "batch_id": batch_id,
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
    config_digest = canonical_sha256(config_snapshot)

    progress_file = out_path / "progress.json"
    results_by_key: dict[str, dict[str, Any]] = {}
    failed_runs: dict[str, str] = {}

    if resume and progress_file.exists():
        saved = json.loads(progress_file.read_text(encoding="utf-8"))
        if saved.get("config_digest") != config_digest:
            raise ValueError(
                f"Checkpoint config_digest mismatch on resume: saved={saved.get('config_digest')}, current={config_digest}"
            )
        results_by_key = dict(saved.get("completed_runs", {}))
        failed_runs = dict(saved.get("failed_runs", {}))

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
    pending_jobs = [j for j in jobs if j.run_key not in results_by_key]

    def _save_progress() -> None:
        progress_file.write_text(
            json.dumps(
                {
                    "batch_id": batch_id,
                    "config_digest": config_digest,
                    "total_jobs": len(jobs),
                    "completed_count": len(results_by_key),
                    "failed_count": len(failed_runs),
                    "completed_runs": results_by_key,
                    "failed_runs": failed_runs,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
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

    # Aggregate results, paired comparisons, bootstrap CIs, and worst/negative cases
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
        bootstrap_resamples=bootstrap_resamples,
        config_digest=config_digest,
        elapsed_total_s=round(time.perf_counter() - t_start, 3),
        scenarios_cfg=scenarios_cfg,
        strategy_params=strategy_params,
    )

    # Write all required artifacts cleanly (NO private machine paths!)
    (out_path / "config_snapshot.json").write_text(
        json.dumps(config_snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_path / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    _write_runs_csv(out_path / "runs.csv", jobs, results_by_key)
    _write_agents_csv(out_path / "agents.csv", jobs, results_by_key)
    _write_paired_diffs_csv(out_path / "paired_diffs.csv", summary["paired_rows"])

    report_md = render_backtest_markdown(summary)
    (out_path / "report.md").write_text(report_md, encoding="utf-8")

    manifest = {
        "synthetic_data": True,
        "batch_id": batch_id,
        "mode": mode,
        "code_version": get_code_version(),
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
        "elapsed_total_s": summary["elapsed_total_s"],
        "files": [
            "manifest.json",
            "config_snapshot.json",
            "progress.json",
            "runs.csv",
            "agents.csv",
            "paired_diffs.csv",
            "summary.json",
            "report.md",
        ],
        "sample_runs": sorted(j.run_key for j in jobs if j.keep_artifacts and j.run_key in results_by_key),
    }
    (out_path / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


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
    bootstrap_resamples: int,
    config_digest: str,
    elapsed_total_s: float,
    scenarios_cfg: dict[str, Any],
    strategy_params: dict[str, Any],
) -> dict[str, Any]:
    paired_rows: list[dict[str, Any]] = []
    single_buyer_summary: dict[str, dict[str, Any]] = {}
    single_seller_summary: dict[str, dict[str, Any]] = {}
    market_wide_summary: dict[str, dict[str, Any]] = {}
    comparisons_by_shock: dict[str, dict[str, Any]] = {}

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
                rows_a = []
                for seed in seeds:
                    r = get_run(shock, seed, arm_id)
                    if r is None:
                        continue
                    tb, _ = targets_by_shock_seed[(shock, seed)]
                    rows_a.append((seed, _agent_row(r, tb)))
                if rows_a:
                    sb_stats[bcode] = {
                        "n_seeds": len(rows_a),
                        "mean_net_utility_fen": round(sum(a["net_utility_fen"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_cash_delta_fen": round(sum(a["cash_delta_fen"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_completed_task_value_fen": round(sum(a["completed_task_value_fen"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_tasks_completed": round(sum(a["tasks_completed"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_tasks_total": round(sum(a["tasks_total"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_expired_units": round(sum(a["expired_units"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_time_weighted_frozen_fen": round(sum(a["time_weighted_frozen_fen"] for _, a in rows_a) / len(rows_a), 2),
                        "settled_buy_rate": round(sum(1 for _, a in rows_a if a["settled_buys"] > 0) / len(rows_a), 4),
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
                    add_pair(
                        "SB_B2_minus_B1", "single_buyer", seed, tb, "B2", "B1",
                        a2["net_utility_fen"], a1["net_utility_fen"],
                        {
                            "a_tasks": a2["tasks_completed"], "b_tasks": a1["tasks_completed"],
                            "a_cash_delta_fen": a2["cash_delta_fen"], "b_cash_delta_fen": a1["cash_delta_fen"],
                            "a_expired_units": a2["expired_units"], "b_expired_units": a1["expired_units"],
                            "a_settled": a2["settled_buys"], "b_settled": a1["settled_buys"],
                        },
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
                        "SB_B3_minus_B2", "single_buyer", seed, tb, "B3", "B2",
                        a3["net_utility_fen"], a2["net_utility_fen"],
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
            for scode, arm_id in s_arms:
                rows_a = []
                for seed in seeds:
                    r = get_run(shock, seed, arm_id)
                    if r is None:
                        continue
                    _, ts = targets_by_shock_seed[(shock, seed)]
                    rows_a.append((seed, _agent_row(r, ts)))
                if rows_a:
                    ss_stats[scode] = {
                        "n_seeds": len(rows_a),
                        "mean_net_utility_fen": round(sum(a["net_utility_fen"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_cash_delta_fen": round(sum(a["cash_delta_fen"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_completed_task_value_fen": round(sum(a["completed_task_value_fen"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_tasks_completed": round(sum(a["tasks_completed"] for _, a in rows_a) / len(rows_a), 2),
                        "mean_expired_units": round(sum(a["expired_units"] for _, a in rows_a) / len(rows_a), 2),
                        "settled_sell_rate": round(sum(1 for _, a in rows_a if a["settled_sells"] > 0) / len(rows_a), 4),
                    }
            single_seller_summary[shock] = ss_stats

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
                            cid, "single_seller", seed, ts, sa, sb,
                            aa["net_utility_fen"], ab["net_utility_fen"],
                            {"a_cash_delta_fen": aa["cash_delta_fen"], "b_cash_delta_fen": ab["cash_delta_fen"], "a_tasks": aa["tasks_completed"], "b_tasks": ab["tasks_completed"]},
                        )

        # ---- Exp 2: Market-Wide Replacement ----
        if "market_wide" in experiments:
            mw_stats: dict[str, dict[str, Any]] = {}
            for mw_arm, mb, ms in MARKET_WIDE_ARMS:
                lookup_arm = "REF_B2_S2" if mw_arm == "MW_B2_S2" else mw_arm
                runs = [get_run(shock, seed, lookup_arm) for seed in seeds]
                runs = [r for r in runs if r is not None]
                if not runs:
                    continue
                n = len(runs)
                w_util_vals = [r["by_contract"]["WEEKLY"]["purchased_utilization"]["value"] for r in runs if r["by_contract"]["WEEKLY"]["purchased_utilization"]["value"] is not None]
                f_util_vals = [r["by_contract"]["FIXED"]["purchased_utilization"]["value"] for r in runs if r["by_contract"]["FIXED"]["purchased_utilization"]["value"] is not None]
                dsr_vals = [r["market_metrics"]["delivery_success_rate"]["value"] for r in runs if r["market_metrics"]["delivery_success_rate"]["value"] is not None]
                mw_stats[f"{mb}+{ms}"] = {
                    "n_seeds": n,
                    "mean_welfare_fen": round(sum(r["welfare_fen"] for r in runs) / n, 2),
                    "mean_weekly_welfare_fen": round(sum(r["by_contract"]["WEEKLY"]["welfare_fen"] for r in runs) / n, 2),
                    "mean_fixed_welfare_fen": round(sum(r["by_contract"]["FIXED"]["welfare_fen"] for r in runs) / n, 2),
                    "mean_tasks_completed": round(sum(r["market_metrics"]["tasks_completed"] for r in runs) / n, 2),
                    "mean_tasks_total": round(sum(r["market_metrics"]["tasks_total"] for r in runs) / n, 2),
                    "mean_settled_count": round(sum(r["market_metrics"]["settled_count"] for r in runs) / n, 2),
                    "mean_locked_count": round(sum(r["market_metrics"]["locked_count"] for r in runs) / n, 2),
                    "mean_delivery_success_rate": round(sum(dsr_vals) / len(dsr_vals), 4) if dsr_vals else None,
                    "mean_weekly_expired_bp": round(sum(r["by_contract"]["WEEKLY"]["expired_units"] for r in runs) / n, 2),
                    "mean_weekly_expiry_rate": round(sum(r["by_contract"]["WEEKLY"]["overall_expiry_rate"]["value"] or 0.0 for r in runs) / n, 4),
                    "mean_weekly_purchased_utilization": round(sum(w_util_vals) / len(w_util_vals), 4) if w_util_vals else None,
                    "mean_fixed_expired_pts": round(sum(r["by_contract"]["FIXED"]["expired_units"] for r in runs) / n, 2),
                    "mean_fixed_expiry_rate": round(sum(r["by_contract"]["FIXED"]["overall_expiry_rate"]["value"] or 0.0 for r in runs) / n, 4),
                    "mean_fixed_purchased_utilization": round(sum(f_util_vals) / len(f_util_vals), 4) if f_util_vals else None,
                    "zero_trade_runs": sum(1 for r in runs if r["market_metrics"]["settled_count"] == 0),
                }
            # Attach W - W_no_trade relative to B0+S0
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
            )
            for cid, rows in comp_map.items()
        }

    # Extract prespecified primary test: BASE single-buyer B2 - B1
    primary_test = comparisons_by_shock.get("BASE", {}).get("SB_B2_minus_B1")
    primary_pairs = [
        r for r in paired_rows if r["shock_name"] == "BASE" and r["comparison"] == "SB_B2_minus_B1"
    ]

    # Identify concrete negative/worst case across primary or any buyer/seller comparison
    worst_case_detail = None
    if primary_pairs:
        worst_p = min(primary_pairs, key=lambda r: (r["diff_fen"], r["master_seed"]))
        worst_case_detail = {
            "scope": "BASE 主检验 SB_B2_minus_B1",
            **worst_p,
            "is_negative": worst_p["diff_fen"] < 0,
        }

    # Stress impact diagnosis across shocks (relative to BASE)
    stress_diagnosis = _build_stress_diagnosis(shocks, comparisons_by_shock, market_wide_summary)

    return {
        "synthetic_data": True,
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
        "elapsed_total_s": elapsed_total_s,
        "primary_test_b2_vs_b1_base": primary_test,
        "primary_pairs": primary_pairs,
        "worst_case_detail": worst_case_detail,
        "single_buyer_by_shock": single_buyer_summary,
        "single_seller_by_shock": single_seller_summary,
        "market_wide_by_shock": market_wide_summary,
        "paired_comparisons_by_shock": comparisons_by_shock,
        "stress_diagnosis": stress_diagnosis,
        "paired_rows": paired_rows,
    }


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


def _write_runs_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "experiment", "shock_name", "master_seed", "preset", "arm_id",
        "bg_buyer", "bg_seller", "target_buyer_id", "target_buyer_strategy",
        "target_seller_id", "target_seller_strategy",
        "welfare_fen", "completed_task_value_fen", "friction_fen",
        "weekly_welfare_fen", "fixed_welfare_fen",
        "settled_count", "locked_count", "settled_volume_fen", "delivery_success_rate",
        "tasks_completed", "tasks_total",
        "weekly_expired_bp", "weekly_expiry_rate", "weekly_purchased_utilization",
        "fixed_expired_pts", "fixed_expiry_rate", "fixed_purchased_utilization",
        "conservation_ok", "welfare_identity_ok", "input_digest", "result_digest", "elapsed_s",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for job in jobs:
            r = results_by_key.get(job.run_key)
            if not r:
                continue
            mm = r["market_metrics"]
            bw = r["by_contract"]["WEEKLY"]
            bf = r["by_contract"]["FIXED"]
            w.writerow(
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
                    "weekly_welfare_fen": bw["welfare_fen"],
                    "fixed_welfare_fen": bf["welfare_fen"],
                    "settled_count": mm["settled_count"],
                    "locked_count": mm["locked_count"],
                    "settled_volume_fen": mm["settled_volume_fen"],
                    "delivery_success_rate": mm["delivery_success_rate"]["value"],
                    "tasks_completed": mm["tasks_completed"],
                    "tasks_total": mm["tasks_total"],
                    "weekly_expired_bp": bw["expired_units"],
                    "weekly_expiry_rate": bw["overall_expiry_rate"]["value"],
                    "weekly_purchased_utilization": bw["purchased_utilization"]["value"],
                    "fixed_expired_pts": bf["expired_units"],
                    "fixed_expiry_rate": bf["overall_expiry_rate"]["value"],
                    "fixed_purchased_utilization": bf["purchased_utilization"]["value"],
                    "conservation_ok": r["conservation_ok"],
                    "welfare_identity_ok": r["welfare_identity_ok"],
                    "input_digest": r["input_digest"],
                    "result_digest": r["result_digest"],
                    "elapsed_s": r["elapsed_s"],
                }
            )


def _write_agents_csv(path: Path, jobs: list[RunJob], results_by_key: dict[str, dict[str, Any]]) -> None:
    fields = [
        "run_key", "experiment", "shock_name", "master_seed", "arm_id",
        "agent_id", "side", "role", "contract_type", "strategy",
        "initial_cash_fen", "final_available_fen", "cash_delta_fen",
        "completed_task_value_fen", "friction_fen", "net_utility_fen",
        "tasks_completed", "tasks_total", "task_consumed_units",
        "purchased_units", "purchased_consumed_units", "expired_units",
        "settled_buys", "settled_sells", "time_weighted_frozen_fen",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for job in jobs:
            r = results_by_key.get(job.run_key)
            if not r:
                continue
            for a in r["agents"]:
                w.writerow(
                    {
                        "run_key": r["run_key"],
                        "experiment": r["experiment"],
                        "shock_name": r["shock_name"],
                        "master_seed": r["master_seed"],
                        "arm_id": r["arm_id"],
                        "agent_id": a["agent_id"],
                        "side": a["side"],
                        "role": a["role"],
                        "contract_type": a["contract_type"],
                        "strategy": a["strategy"],
                        "initial_cash_fen": a["initial_cash_fen"],
                        "final_available_fen": a["final_available_fen"],
                        "cash_delta_fen": a["cash_delta_fen"],
                        "completed_task_value_fen": a["completed_task_value_fen"],
                        "friction_fen": a["friction_fen"],
                        "net_utility_fen": a["net_utility_fen"],
                        "tasks_completed": a["tasks_completed"],
                        "tasks_total": a["tasks_total"],
                        "task_consumed_units": a["task_consumed_units"],
                        "purchased_units": a["purchased_units"],
                        "purchased_consumed_units": a["purchased_consumed_units"],
                        "expired_units": a["expired_units"],
                        "settled_buys": a["settled_buys"],
                        "settled_sells": a["settled_sells"],
                        "time_weighted_frozen_fen": a["time_weighted_frozen_fen"],
                    }
                )


def _write_paired_diffs_csv(path: Path, paired_rows: list[dict[str, Any]]) -> None:
    fields = [
        "shock_name", "experiment", "comparison", "master_seed", "agent_id",
        "strategy_a", "strategy_b", "a_utility_fen", "b_utility_fen", "diff_fen",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for row in paired_rows:
            w.writerow(row)
