"""Command-line interface for TokenX v0.3.2 simulation, paired backtesting, replay, and demo server."""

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
from tokenx.c2c.sim.rng import ENGINE_VERSION
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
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
    params = load_strategy_params()
    seeds = _parse_seeds(args.seeds) if args.seeds else list(params.get("dev_seeds", [7, 11, 23]))
    shocks = [s.strip() for s in args.shocks.split(",") if s.strip()] if args.shocks else ["BASE", "SELLER_RETURN"]
    out_dir = Path(args.out_dir)
    try:
        summary = run_backtest_batch(
            batch_id=args.batch_id or out_dir.name,
            mode="quick",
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
    params = load_strategy_params()
    seeds = _parse_seeds(args.seeds) if args.seeds else _default_eval_seeds(params)
    out_dir = Path(args.out_dir)
    try:
        summary = run_backtest_batch(
            batch_id=args.batch_id or out_dir.name,
            mode="primary",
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
    params = load_strategy_params()
    seeds = _parse_seeds(args.seeds) if args.seeds else _default_eval_seeds(params)
    shocks = [s.strip() for s in args.shocks.split(",") if s.strip()] if args.shocks else list(ALL_SHOCKS)
    experiments = [e.strip() for e in args.experiments.split(",") if e.strip()]
    out_dir = Path(args.out_dir)
    try:
        summary = run_backtest_batch(
            batch_id=args.batch_id or out_dir.name,
            mode="full",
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


def _cmd_replay(args: argparse.Namespace) -> int:
    scenarios_cfg = load_scenarios_config()
    params = load_strategy_params()
    bp = generate_world_blueprint(
        preset=args.preset,
        shock_name=args.shock,
        master_seed=args.seed,
        config=scenarios_cfg,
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
        f"  打开浏览器后可直接点击顶部「仿真与回测」页签，一键运行 12/24 人市场回放或配对实验。"
    )
    app = create_app(db_path=db_path, sim_runs_dir=args.sim_dir, backtests_dir=args.backtest_dir)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    default_workers = max(1, min(4, os.cpu_count() or 2))
    parser = argparse.ArgumentParser(prog="tokenx-sim", description=f"TokenX v{ENGINE_VERSION} 多主体市场仿真与配对回测 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_q = sub.add_parser("backtest-quick", help="快速开发种子配对回测")
    p_q.add_argument("--preset", default="standard")
    p_q.add_argument("--shocks", default="BASE,SELLER_RETURN")
    p_q.add_argument("--seeds", default="")
    p_q.add_argument("--out-dir", default="data/c2c/backtests/quick_latest")
    p_q.add_argument("--batch-id", default="")
    p_q.add_argument("--workers", type=int, default=default_workers)
    p_q.add_argument("--resume", action="store_true")
    p_q.set_defaults(func=_cmd_backtest_quick)

    p_p = sub.add_parser("backtest", help="BASE 30 评估种子主检验 B2 vs B1")
    p_p.add_argument("--preset", default="standard")
    p_p.add_argument("--seeds", default="")
    p_p.add_argument("--out-dir", default="data/c2c/backtests/primary_base_30")
    p_p.add_argument("--batch-id", default="")
    p_p.add_argument("--workers", type=int, default=default_workers)
    p_p.add_argument("--resume", action="store_true")
    p_p.set_defaults(func=_cmd_backtest_primary)

    p_f = sub.add_parser("backtest-full", help="完整多情景、单主体+全市场+消融配对回测")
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

    p_r = sub.add_parser("replay", help="按种子与策略精确重放单轮仿真")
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
