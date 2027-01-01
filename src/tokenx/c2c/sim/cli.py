"""Command-line interface for TokenX v0.4.0 simulation, LEGACY/DYNAMIC paired backtesting, replay, and demo server."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import ALL_SHOCKS, run_backtest_batch
from tokenx.c2c.sim.rng import ENGINE_VERSION, atomic_write_text, compute_analysis_script_checksums, compute_code_fingerprint
from tokenx.c2c.sim.scenario import (
    load_experiment_protocol,
    load_experiment_protocol_v041,
    load_scenarios_config,
    load_strategy_params,
)
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint


def _parse_seeds(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def _default_eval_seeds(params: dict[str, Any]) -> list[int]:
    s0 = int(params.get("eval_seeds_start", 1001))
    cnt = int(params.get("eval_seeds_count", 30))
    return list(range(s0, s0 + cnt))


def _check_batch_exit(tag: str, summary: dict[str, Any], out_dir: Path) -> int:
    if not summary.get("validation_ok", False):
        print(
            f"[{tag}] 校验未通过（退出码 1）：out={out_dir} errors={summary.get('validation_errors')}",
            file=sys.stderr,
        )
        return 1
    return 0


def _cmd_backtest_quick(args: argparse.Namespace) -> int:
    params = load_strategy_params("LEGACY")
    seeds = _parse_seeds(args.seeds) if args.seeds else list(params.get("dev_seeds", [7, 11, 23]))
    shocks = [s.strip() for s in args.shocks.split(",") if s.strip()] if args.shocks else ["BASE", "SELLER_RETURN"]
    out_dir = Path(args.out_dir)
    try:
        summary = run_backtest_batch(
            batch_id=args.batch_id or out_dir.name,
            mode="quick",
            market_mode="LEGACY",
            out_dir=out_dir,
            preset=args.preset,
            shocks=shocks,
            seeds=seeds,
            experiments=["single_buyer", "single_seller", "market_wide"],
            include_ablations=False,
            max_workers=args.workers,
            resume=args.resume,
        )
    except Exception as exc:
        print(f"[backtest-quick] 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    rc = _check_batch_exit("backtest-quick", summary, out_dir)
    if rc != 0:
        return rc
    print(f"[backtest-quick] v{ENGINE_VERSION} 完成：runs={summary['completed_runs']} elapsed={summary['elapsed_total_s']}s out={out_dir}")
    pt = summary.get("primary_test_b2_vs_b1_base")
    if pt:
        print(f"  BASE B2-B1 (dev n={pt['n_seeds']}): mean={pt['mean']}分 median={pt['median']}分 W/T/L={pt['win_count']}/{pt['tie_count']}/{pt['loss_count']}")
    return 0


def _cmd_backtest_primary(args: argparse.Namespace) -> int:
    params = load_strategy_params("LEGACY")
    seeds = _parse_seeds(args.seeds) if args.seeds else _default_eval_seeds(params)
    out_dir = Path(args.out_dir)
    try:
        summary = run_backtest_batch(
            batch_id=args.batch_id or out_dir.name,
            mode="primary",
            market_mode="LEGACY",
            out_dir=out_dir,
            preset=args.preset,
            shocks=["BASE"],
            seeds=seeds,
            experiments=["primary"],
            include_ablations=False,
            max_workers=args.workers,
            resume=args.resume,
        )
    except Exception as exc:
        print(f"[backtest] 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    rc = _check_batch_exit("backtest", summary, out_dir)
    if rc != 0:
        return rc
    pt = summary.get("primary_test_b2_vs_b1_base") or {}
    print(f"[backtest] v{ENGINE_VERSION} 主检验完成：runs={summary['completed_runs']} elapsed={summary['elapsed_total_s']}s out={out_dir}")
    print(
        f"  BASE 单买方 B2-B1 (n={pt.get('n_seeds')}): mean={pt.get('mean')}分 median={pt.get('median')}分 "
        f"95%CI=[{pt.get('ci95_low')}, {pt.get('ci95_high')}] W/T/L={pt.get('win_count')}/{pt.get('tie_count')}/{pt.get('loss_count')}"
    )
    return 0


def _cmd_backtest_full(args: argparse.Namespace) -> int:
    params = load_strategy_params("LEGACY")
    seeds = _parse_seeds(args.seeds) if args.seeds else _default_eval_seeds(params)
    shocks = [s.strip() for s in args.shocks.split(",") if s.strip()] if args.shocks else list(ALL_SHOCKS)
    experiments = [e.strip() for e in args.experiments.split(",") if e.strip()]
    out_dir = Path(args.out_dir)
    try:
        summary = run_backtest_batch(
            batch_id=args.batch_id or out_dir.name,
            mode="full",
            market_mode="LEGACY",
            out_dir=out_dir,
            preset=args.preset,
            shocks=shocks,
            seeds=seeds,
            experiments=experiments,
            include_ablations=not args.no_ablations,
            max_workers=args.workers,
            resume=args.resume,
        )
    except Exception as exc:
        print(f"[backtest-full] 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    rc = _check_batch_exit("backtest-full", summary, out_dir)
    if rc != 0:
        return rc
    pt = summary.get("primary_test_b2_vs_b1_base") or {}
    print(
        f"[backtest-full] v{ENGINE_VERSION} 完成：runs={summary['completed_runs']} failed={len(summary.get('failed_runs', {}))} "
        f"early_violations={summary.get('early_entry_violation_total', 0)} elapsed={summary['elapsed_total_s']}s out={out_dir}"
    )
    if pt:
        print(
            f"  BASE 主检验 B2-B1 (n={pt.get('n_seeds')}): mean={pt.get('mean')}分 "
            f"95%CI=[{pt.get('ci95_low')}, {pt.get('ci95_high')}] W/T/L={pt.get('win_count')}/{pt.get('tie_count')}/{pt.get('loss_count')}"
        )
    return 0


def _cmd_backtest_stage(args: argparse.Namespace) -> int:
    """Unified runner for v0.4 / v0.4.1 stage batches."""
    stage = args.stage
    mode_map = {
        "legacy_b1_4h": ("legacy_b1_4h", "LEGACY", ["BASE"], list(range(1001, 1031)), ["b1_4h_only"], False),
        "legacy_base_2001_2120": ("legacy_base_2001_2120", "LEGACY", ["BASE"], list(range(2001, 2121)), ["legacy_4arm"], False),
        "dynamic_quick": ("dynamic_quick", "DYNAMIC", ["BASE", "SELLER_RETURN"], [7, 11, 23], ["dynamic_17"], True),
        "dynamic_full": ("dynamic_full", "DYNAMIC", list(ALL_SHOCKS), list(range(1001, 1031)), ["dynamic_17"], True),
        "dynamic_val": ("dynamic_val", "DYNAMIC", ["BASE"], list(range(3001, 3121)), ["dynamic_17"], True),
        "group_b_ablation": ("group_b_ablation", "DYNAMIC", ["BASE"], list(range(3001, 3121)), ["group_b_5arm"], True),
        "group_c_oos": ("group_c_oos", "DYNAMIC", list(ALL_SHOCKS), list(range(4001, 4121)), ["group_c_10arm"], True),
        "group_d_shift": ("group_d_shift", "DYNAMIC", ["BASE", "SELLER_RETURN"], list(range(5001, 5065)), ["group_d_36job"], True),
    }
    mode, mmode, def_shocks, def_seeds, def_exps, def_abl = mode_map[stage]
    shocks = [s.strip() for s in args.shocks.split(",") if s.strip()] if args.shocks else def_shocks
    seeds = _parse_seeds(args.seeds) if args.seeds else def_seeds
    out_dir = Path(args.out_dir)
    try:
        summary = run_backtest_batch(
            batch_id=args.batch_id or out_dir.name,
            mode=mode,
            market_mode=mmode,
            out_dir=out_dir,
            preset=args.preset,
            shocks=shocks,
            seeds=seeds,
            experiments=def_exps,
            include_ablations=def_abl,
            max_workers=args.workers,
            resume=args.resume,
        )
    except Exception as exc:
        print(f"[{stage}] 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    rc = _check_batch_exit(stage, summary, out_dir)
    if rc != 0:
        return rc
    print(
        f"[{stage}] v{ENGINE_VERSION} ({mmode}) 完成：runs={summary['completed_runs']} "
        f"failed={len(summary.get('failed_runs', {}))} early_violations={summary.get('early_entry_violation_total', 0)} "
        f"elapsed={summary['elapsed_total_s']}s out={out_dir}"
    )
    pt4 = summary.get("primary_test_b4_vs_b2_base")
    if pt4:
        print(
            f"  DYNAMIC BASE 主检验 B4-B2 (n={pt4.get('n_seeds')}): mean={pt4.get('mean')}分 "
            f"95%CI=[{pt4.get('ci95_low')}, {pt4.get('ci95_high')}] W/T/L={pt4.get('win_count')}/{pt4.get('tie_count')}/{pt4.get('loss_count')}"
        )
    return 0


def _cmd_backtest_v04_suite(args: argparse.Namespace) -> int:
    """One-click runner executing all 8 formal batches (7,464 runs total) under a versioned root directory."""
    proto = load_experiment_protocol()
    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    batch_order = [
        ("legacy_quick", "quick", "LEGACY", ["BASE", "SELLER_RETURN"], [7, 11, 23], ["single_buyer", "single_seller", "market_wide"], False),
        ("legacy_primary", "primary", "LEGACY", ["BASE"], list(range(1001, 1031)), ["primary"], False),
        ("legacy_full", "full", "LEGACY", list(ALL_SHOCKS), list(range(1001, 1031)), ["single_buyer", "single_seller", "market_wide"], True),
        ("legacy_b1_4h", "legacy_b1_4h", "LEGACY", ["BASE"], list(range(1001, 1031)), ["b1_4h_only"], False),
        ("legacy_base_2001_2120", "legacy_base_2001_2120", "LEGACY", ["BASE"], list(range(2001, 2121)), ["legacy_4arm"], False),
        ("dynamic_quick", "dynamic_quick", "DYNAMIC", ["BASE", "SELLER_RETURN"], [7, 11, 23], ["dynamic_17"], True),
        ("dynamic_full_1001_1030", "dynamic_full", "DYNAMIC", list(ALL_SHOCKS), list(range(1001, 1031)), ["dynamic_17"], True),
        ("dynamic_val_3001_3120", "dynamic_val", "DYNAMIC", ["BASE"], list(range(3001, 3121)), ["dynamic_17"], True),
    ]
    selected = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None
    total_done = 0
    suite_index: dict[str, Any] = {"engine_version": ENGINE_VERSION, "protocol_version": proto["protocol_version"], "batches": {}}
    for bkey, mode, mmode, shocks, seeds, exps, abl in batch_order:
        if selected is not None and bkey not in selected:
            continue
        bdir = out_root / bkey
        print(f"=== [v04-suite] Running {bkey} ({mmode}, mode={mode}, workers={args.workers}, resume={args.resume}) ===", flush=True)
        summary = run_backtest_batch(
            batch_id=f"{out_root.name}-{bkey}",
            mode=mode,
            market_mode=mmode,
            out_dir=bdir,
            preset=args.preset,
            shocks=shocks,
            seeds=seeds,
            experiments=exps,
            include_ablations=abl,
            max_workers=args.workers,
            resume=args.resume and (bdir / "progress.json").exists(),
        )
        rc = _check_batch_exit(bkey, summary, bdir)
        if rc != 0:
            return rc
        total_done += int(summary["completed_runs"])
        suite_index["batches"][bkey] = {
            "dir": bkey,
            "market_mode": mmode,
            "mode": mode,
            "completed_runs": summary["completed_runs"],
            "elapsed_total_s": summary["elapsed_total_s"],
            "validation_ok": summary["validation_ok"],
            "code_fingerprint": summary["code_fingerprint"],
            "config_digest": summary["config_digest"],
        }
        print(
            f"  -> {bkey} DONE: runs={summary['completed_runs']} elapsed={summary['elapsed_total_s']}s",
            flush=True,
        )
    suite_index["total_completed_runs"] = total_done
    (out_root / "suite_manifest.json").write_text(json.dumps(suite_index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[v04-suite] ALL DONE: total_runs={total_done} root={out_root}")
    return 0


def _cmd_backtest_v041_suite(args: argparse.Namespace) -> int:
    """One-click runner executing all 4 v0.4.1 groups (11 batches, 16,368 formal runs total) with grouped progress."""
    proto = load_experiment_protocol_v041()
    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    batch_order = [
        # Group A: v0.4.0 frozen baseline compatibility regression (7,464 runs)
        ("A", "legacy_quick", "quick", "LEGACY", ["BASE", "SELLER_RETURN"], [7, 11, 23], ["single_buyer", "single_seller", "market_wide"], False),
        ("A", "legacy_primary", "primary", "LEGACY", ["BASE"], list(range(1001, 1031)), ["primary"], False),
        ("A", "legacy_full", "full", "LEGACY", list(ALL_SHOCKS), list(range(1001, 1031)), ["single_buyer", "single_seller", "market_wide"], True),
        ("A", "legacy_b1_4h", "legacy_b1_4h", "LEGACY", ["BASE"], list(range(1001, 1031)), ["b1_4h_only"], False),
        ("A", "legacy_base_2001_2120", "legacy_base_2001_2120", "LEGACY", ["BASE"], list(range(2001, 2121)), ["legacy_4arm"], False),
        ("A", "dynamic_quick", "dynamic_quick", "DYNAMIC", ["BASE", "SELLER_RETURN"], [7, 11, 23], ["dynamic_17"], True),
        ("A", "dynamic_full_1001_1030", "dynamic_full", "DYNAMIC", list(ALL_SHOCKS), list(range(1001, 1031)), ["dynamic_17"], True),
        ("A", "dynamic_val_3001_3120", "dynamic_val", "DYNAMIC", ["BASE"], list(range(3001, 3121)), ["dynamic_17"], True),
        # Group B: supplemental ablation reproduction (600 runs)
        ("B", "group_b_ablation", "group_b_ablation", "DYNAMIC", ["BASE"], list(range(3001, 3121)), ["group_b_5arm"], True),
        # Group C: brand-new 5-shock OOS validation (6,000 runs)
        ("C", "group_c_oos", "group_c_oos", "DYNAMIC", list(ALL_SHOCKS), list(range(4001, 4121)), ["group_c_10arm"], True),
        # Group D: independent distribution-shift stress suite (2,304 runs)
        ("D", "group_d_shift", "group_d_shift", "DYNAMIC", ["BASE", "SELLER_RETURN"], list(range(5001, 5065)), ["group_d_36job"], True),
    ]
    selected = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None

    manifest_path = out_root / "suite_manifest.json"
    if args.resume and manifest_path.exists():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            existing_manifest = {}
    else:
        existing_manifest = {}

    suite_index: dict[str, Any] = {
        "engine_version": ENGINE_VERSION,
        "protocol_version": proto["protocol_version"],
        "code_fingerprint": compute_code_fingerprint(),
        "analysis_script_checksums": compute_analysis_script_checksums(),
        "groups": existing_manifest.get("groups", {}),
        "batches": existing_manifest.get("batches", {}),
    }

    for grp, bkey, mode, mmode, shocks, seeds, exps, abl in batch_order:
        if selected is not None and (bkey not in selected and grp not in selected):
            continue
        bdir = out_root / bkey
        do_resume = bool(args.resume and (bdir / "progress.json").exists())
        print(
            f"=== [v041-suite Group {grp}] Running {bkey} ({mmode}, mode={mode}, workers={args.workers}, resume={do_resume}) ===",
            flush=True,
        )
        try:
            summary = run_backtest_batch(
                batch_id=f"{out_root.name}-{bkey}",
                mode=mode,
                market_mode=mmode,
                out_dir=bdir,
                preset=args.preset,
                shocks=shocks,
                seeds=seeds,
                experiments=exps,
                include_ablations=abl,
                max_workers=args.workers,
                resume=do_resume,
            )
        except Exception as exc:
            print(f"[v041-suite] 批次 {bkey} 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        rc = _check_batch_exit(bkey, summary, bdir)
        if rc != 0:
            return rc
        suite_index["batches"][bkey] = {
            "group": grp,
            "dir": bkey,
            "market_mode": mmode,
            "mode": mode,
            "completed_runs": int(summary["completed_runs"]),
            "elapsed_total_s": summary["elapsed_total_s"],
            "validation_ok": bool(summary["validation_ok"]),
            "code_fingerprint": summary["code_fingerprint"],
            "config_digest": summary["config_digest"],
        }
        # Recompute grouped totals cleanly from recorded batches
        grp_totals: dict[str, dict[str, Any]] = {}
        for bk_i, binfo in suite_index["batches"].items():
            g_i = str(binfo.get("group", "A"))
            g_ent = grp_totals.setdefault(g_i, {"batches": [], "completed_runs": 0, "elapsed_total_s": 0.0})
            g_ent["batches"].append(bk_i)
            g_ent["completed_runs"] += int(binfo["completed_runs"])
            g_ent["elapsed_total_s"] = round(g_ent["elapsed_total_s"] + float(binfo["elapsed_total_s"]), 3)
        suite_index["groups"] = grp_totals
        suite_index["total_completed_runs"] = sum(int(b["completed_runs"]) for b in suite_index["batches"].values())
        suite_index["total_elapsed_s"] = round(sum(float(b["elapsed_total_s"]) for b in suite_index["batches"].values()), 3)
        atomic_write_text(manifest_path, json.dumps(suite_index, ensure_ascii=False, indent=2))
        print(
            f"  -> [Group {grp}] {bkey} DONE: runs={summary['completed_runs']} elapsed={summary['elapsed_total_s']}s "
            f"(suite_total={suite_index['total_completed_runs']}/16368)",
            flush=True,
        )

    print(
        f"[v041-suite] DONE: total_runs={suite_index.get('total_completed_runs', 0)}/16368 "
        f"elapsed={suite_index.get('total_elapsed_s', 0)}s root={out_root}"
    )
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    mmode = str(args.market_mode or "LEGACY").strip().upper()
    scenarios_cfg = load_scenarios_config(mmode)
    params = load_strategy_params(mmode)
    bp = generate_world_blueprint(
        preset=args.preset,
        shock_name=args.shock,
        master_seed=args.seed,
        config=scenarios_cfg,
        market_mode=mmode,
    )
    strategies = {
        a.agent_id: build_strategy(args.bg_buyer if a.side == "BUYER" else args.bg_seller)
        for a in bp.agents
    }
    if args.target_agent and args.target_strategy:
        strategies[args.target_agent] = build_strategy(args.target_strategy)

    if args.out_dir:
        out_path = Path(args.out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        db_path = out_path / "sim.db"
        if db_path.exists():
            db_path.unlink()
        eng = SimulationEngine(db_path=db_path, blueprint=bp, strategies=strategies, strategy_params=params)
        try:
            summary = eng.run_to_end()
            eng.export_jsonl_logs(out_path)
            (out_path / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        finally:
            eng.close()
    else:
        with tempfile.TemporaryDirectory(prefix="tokenx_replay_") as td:
            eng = SimulationEngine(db_path=Path(td) / "sim.db", blueprint=bp, strategies=strategies, strategy_params=params)
            try:
                summary = eng.run_to_end()
            finally:
                eng.close()

    out: dict[str, Any] = {
        "engine_version": ENGINE_VERSION,
        "market_mode": bp.market_mode,
        "preset": bp.preset,
        "shock_name": bp.shock_name,
        "master_seed": bp.master_seed,
        "input_digest": summary["input_digest"],
        "result_digest": summary["result_digest"],
        "welfare_fen": summary["welfare_fen"],
        "settled_count": summary["market_metrics"]["settled_count"],
        "tasks_completed": summary["market_metrics"]["tasks_completed"],
        "tasks_total": summary["market_metrics"]["tasks_total"],
        "early_entry_violation_count": summary["early_entry_violation_count"],
        "conservation_ok": summary["conservation_ok"],
        "welfare_identity_ok": summary["welfare_identity_ok"],
    }
    if args.target_agent:
        for a in summary["agents"]:
            if a["agent_id"] == args.target_agent:
                out["target_agent_result"] = a
                break
        out["target_agent_trades"] = [
            t
            for t in summary["trades"]
            if t["buyer_user_id"] == args.target_agent or t["seller_user_id"] == args.target_agent
        ]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if summary["early_entry_violation_count"] == 0 else 1


def _cmd_sim_demo(args: argparse.Namespace) -> int:
    import uvicorn
    from tokenx.c2c.api import create_app

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    print(
        f"TokenX v{ENGINE_VERSION} 模拟交易与多主体仿真终端启动中: http://{args.host}:{args.port}\n"
        f"  - 主交易终端数据库: {db_path}\n"
        f"  - 仿真运行目录:     {args.sim_dir}\n"
        f"  - 回测结果目录:     {args.backtest_dir}\n"
        f"  打开浏览器后可直接点击顶部「仿真与回测」页签，选择 LEGACY / DYNAMIC 与 B4/S4 一键仿真或回测对照。"
    )
    app = create_app(db_path=db_path, sim_runs_dir=args.sim_dir, backtests_dir=args.backtest_dir)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    default_workers = max(1, min(4, os.cpu_count() or 2))
    parser = argparse.ArgumentParser(prog="tokenx-sim", description=f"TokenX v{ENGINE_VERSION} 多主体市场仿真与配对回测 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_q = sub.add_parser("backtest-quick", help="LEGACY 快速开发种子配对回测")
    p_q.add_argument("--preset", default="standard")
    p_q.add_argument("--shocks", default="BASE,SELLER_RETURN")
    p_q.add_argument("--seeds", default="")
    p_q.add_argument("--out-dir", default="data/c2c/backtests/quick_latest")
    p_q.add_argument("--batch-id", default="")
    p_q.add_argument("--workers", type=int, default=default_workers)
    p_q.add_argument("--resume", action="store_true")
    p_q.set_defaults(func=_cmd_backtest_quick)

    p_p = sub.add_parser("backtest", help="LEGACY BASE 30 评估种子主检验 B2 vs B1")
    p_p.add_argument("--preset", default="standard")
    p_p.add_argument("--seeds", default="")
    p_p.add_argument("--out-dir", default="data/c2c/backtests/primary_base_30")
    p_p.add_argument("--batch-id", default="")
    p_p.add_argument("--workers", type=int, default=default_workers)
    p_p.add_argument("--resume", action="store_true")
    p_p.set_defaults(func=_cmd_backtest_primary)

    p_f = sub.add_parser("backtest-full", help="LEGACY 完整多情景、单主体+全市场+消融配对回测")
    p_f.add_argument("--preset", default="standard")
    p_f.add_argument("--shocks", default=",".join(ALL_SHOCKS))
    p_f.add_argument("--seeds", default="")
    p_f.add_argument("--experiments", default="single_buyer,single_seller,market_wide")
    p_f.add_argument("--no-ablations", action="store_true")
    p_f.add_argument("--out-dir", default="data/c2c/backtests/full_matrix")
    p_f.add_argument("--batch-id", default="")
    p_f.add_argument("--workers", type=int, default=default_workers)
    p_f.add_argument("--resume", action="store_true")
    p_f.set_defaults(func=_cmd_backtest_full)

    p_st = sub.add_parser("backtest-stage", help="运行 v0.4 / v0.4.1 分阶段批次")
    p_st.add_argument(
        "--stage",
        required=True,
        choices=[
            "legacy_b1_4h",
            "legacy_base_2001_2120",
            "dynamic_quick",
            "dynamic_full",
            "dynamic_val",
            "group_b_ablation",
            "group_c_oos",
            "group_d_shift",
        ],
    )
    p_st.add_argument("--preset", default="standard")
    p_st.add_argument("--shocks", default="")
    p_st.add_argument("--seeds", default="")
    p_st.add_argument("--out-dir", required=True)
    p_st.add_argument("--batch-id", default="")
    p_st.add_argument("--workers", type=int, default=default_workers)
    p_st.add_argument("--resume", action="store_true")
    p_st.set_defaults(func=_cmd_backtest_stage)

    p_su = sub.add_parser("backtest-v04-suite", help="一键执行 v0.4.0 全部 8 批次 7,464 轮正式回测（支持 --only / --workers / --resume）")
    p_su.add_argument("--preset", default="standard")
    p_su.add_argument("--out-dir", required=True)
    p_su.add_argument("--only", default="", help="可选逗号分隔批次子集")
    p_su.add_argument("--workers", type=int, default=default_workers)
    p_su.add_argument("--resume", action="store_true")
    p_su.set_defaults(func=_cmd_backtest_v04_suite)

    p_su41 = sub.add_parser("backtest-v041-suite", help="一键执行 v0.4.1 A/B/C/D 四组 11 批次 16,368 轮正式回测（支持 --only / --workers / --resume）")
    p_su41.add_argument("--preset", default="standard")
    p_su41.add_argument("--out-dir", required=True)
    p_su41.add_argument("--only", default="", help="可选逗号分隔组名(A,B,C,D)或批次名子集")
    p_su41.add_argument("--workers", type=int, default=default_workers)
    p_su41.add_argument("--resume", action="store_true")
    p_su41.set_defaults(func=_cmd_backtest_v041_suite)

    p_r = sub.add_parser("replay", help="按市场模式、种子与策略精确重放单轮仿真")
    p_r.add_argument("--market-mode", default="LEGACY", choices=["LEGACY", "DYNAMIC"])
    p_r.add_argument("--preset", default="standard")
    p_r.add_argument("--shock", default="BASE")
    p_r.add_argument("--seed", type=int, required=True)
    p_r.add_argument("--bg-buyer", default="B2")
    p_r.add_argument("--bg-seller", default="S2")
    p_r.add_argument("--target-agent", default="")
    p_r.add_argument("--target-strategy", default="")
    p_r.add_argument("--out-dir", default="")
    p_r.set_defaults(func=_cmd_replay)

    p_d = sub.add_parser("sim-demo", help="启动含「仿真与回测」页面的本机交易终端")
    p_d.add_argument("--host", default="127.0.0.1")
    p_d.add_argument("--port", type=int, default=8765)
    p_d.add_argument("--db", default="data/c2c/tokenx_c2c_sim_demo.db")
    p_d.add_argument("--sim-dir", default="data/c2c/sim_runs")
    p_d.add_argument("--backtest-dir", default="data/c2c/backtests")
    p_d.set_defaults(func=_cmd_sim_demo)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
