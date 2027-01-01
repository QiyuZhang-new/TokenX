"""Command-line interface for TokenX v0.4.2 simulation, LEGACY/DYNAMIC paired backtesting, replay, and demo server."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import (
    ALL_SHOCKS,
    _strict_json_loads,
    build_experiment_jobs,
    run_backtest_batch,
    validate_batch_resume_readonly,
)
from tokenx.c2c.sim.rng import (
    ENGINE_VERSION,
    SUITE_SCHEMA_VERSION,
    atomic_write_text,
    canonical_sha256,
    compute_analysis_script_checksums,
    compute_code_fingerprint,
)
from tokenx.c2c.sim.scenario import (
    load_experiment_protocol,
    load_experiment_protocol_v041,
    load_experiment_protocol_v042,
    load_scenarios_config,
    load_strategy_params,
)
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
        "group_e_supplement": ("group_e_supplement", "DYNAMIC", ["BASE"], list(range(5001, 5065)), ["group_e_9job"], True),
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


def _parse_and_validate_only(
    only_raw: str | None,
    batch_order: list[tuple[str, str, str, str, list[str], list[int], list[str], bool]],
    *,
    allow_groups: bool = True,
) -> tuple[list[tuple[str, str, str, str, list[str], list[int], list[str], bool]], str | None]:
    """Strictly parse --only without silently filtering invalid, blank, duplicate, or zero-job selections."""
    if only_raw is None:
        return list(batch_order), None
    stripped_whole = only_raw.strip()
    if not stripped_whole:
        raise ValueError("参数 --only 不能为空或纯空白；如需运行全套请省略 --only")

    raw_parts = only_raw.split(",")
    valid_slots = {b[1] for b in batch_order}
    valid_groups = {b[0] for b in batch_order} if allow_groups else set()
    valid_all = valid_slots | valid_groups

    tokens: list[str] = []
    seen_tokens: set[str] = set()
    for part in raw_parts:
        tok = part.strip()
        if not tok:
            raise ValueError(f"参数 --only 包含空白项: {only_raw!r}")
        if tok in seen_tokens:
            raise ValueError(f"参数 --only 包含重复项: {tok!r} (原始输入: {only_raw!r})")
        if tok not in valid_all:
            raise ValueError(
                f"参数 --only 包含未知项 {tok!r}（合法项: {sorted(valid_groups) + [b[1] for b in batch_order]}）"
            )
        seen_tokens.add(tok)
        tokens.append(tok)

    selected_rows: list[tuple[str, str, str, str, list[str], list[int], list[str], bool]] = []
    selected_slot_names: set[str] = set()
    # Reject overlapping group + slot duplicates (e.g. "B,group_b_ablation")
    for tok in tokens:
        matched_here = [b for b in batch_order if (b[1] == tok or (allow_groups and b[0] == tok))]
        for b in matched_here:
            if b[1] in selected_slot_names:
                raise ValueError(f"参数 --only 存在重复覆盖批次 {b[1]!r}（原始输入: {only_raw!r}）")
            selected_slot_names.add(b[1])

    for b in batch_order:
        if b[1] in selected_slot_names:
            selected_rows.append(b)
    if not selected_rows:
        raise ValueError(f"参数 --only 未选中任何批次（零作业禁止以成功退出）：{only_raw!r}")
    return selected_rows, ",".join(tokens)


def _run_suite_orchestrator(
    *,
    tag: str,
    proto: dict[str, Any],
    batch_order: list[tuple[str, str, str, str, list[str], list[int], list[str], bool]],
    args: argparse.Namespace,
    allow_groups: bool = True,
) -> int:
    """Strict preflight-first, atomic-manifest suite runner shared by v0.4 / v0.4.1 / v0.4.2 suites."""
    try:
        if int(args.workers) < 1:
            raise ValueError(f"--workers 必须为正整数，当前={args.workers}")
        # Validate preset against BOTH LEGACY and DYNAMIC configs before creating any directory!
        leg_cfg = load_scenarios_config("LEGACY")
        dyn_cfg = load_scenarios_config("DYNAMIC")
        if args.preset not in leg_cfg["presets"] or args.preset not in dyn_cfg["presets"]:
            raise ValueError(f"非法预设 --preset={args.preset!r}（合法值: {sorted(dyn_cfg['presets'].keys())}）")
        selected_rows, norm_only = _parse_and_validate_only(args.only, batch_order, allow_groups=allow_groups)
    except ValueError as exc:
        print(f"[{tag}] 参数校验失败：{exc}", file=sys.stderr)
        return 2

    out_root = Path(args.out_dir)
    manifest_path = out_root / "suite_manifest.json"
    code_fp = compute_code_fingerprint()
    script_cksums = compute_analysis_script_checksums()
    proto_ver = str(proto["protocol_version"])
    total_protocol_runs = int(proto["total_planned_runs"])

    # Compute immutable FULL-PROTOCOL planned batch metadata (read-only!)
    all_slot_list = [b[1] for b in batch_order]
    selected_slot_list = [b[1] for b in selected_rows]
    planned_batches_info: dict[str, dict[str, Any]] = {}
    for grp, bkey, mode, mmode, shocks, seeds, exps, abl in batch_order:
        sc_cfg = dyn_cfg if mmode == "DYNAMIC" else leg_cfg
        jobs_plan, _ = build_experiment_jobs(
            mode=mode,
            preset=args.preset,
            shocks=shocks,
            seeds=seeds,
            experiments=exps,
            include_ablations=abl,
            out_dir=out_root / bkey,
            scenarios_cfg=sc_cfg,
            market_mode=mmode,
        )
        pkeys = sorted(j.run_key for j in jobs_plan)
        if not pkeys:
            print(f"[{tag}] 批次 {bkey} 计划作业数为 0，拒绝执行", file=sys.stderr)
            return 2
        planned_batches_info[bkey] = {
            "group": grp,
            "slot": bkey,
            "mode": mode,
            "market_mode": mmode,
            "expected_runs": len(pkeys),
            "planned_run_keys_sha256": canonical_sha256(pkeys),
            "cross_ref_batch": proto.get("batches", {}).get(bkey, {}).get("cross_ref_batch"),
        }

    total_selected_planned = sum(int(planned_batches_info[b]["expected_runs"]) for b in selected_slot_list)
    plan_payload = {
        "suite_schema_version": SUITE_SCHEMA_VERSION,
        "engine_version": ENGINE_VERSION,
        "protocol_version": proto_ver,
        "code_fingerprint": code_fp,
        "preset": args.preset,
        "all_slots": all_slot_list,
        "planned_batches": planned_batches_info,
        "total_planned_runs": total_protocol_runs,
    }
    plan_digest = canonical_sha256(plan_payload)

    # =========================================================================
    # STRICT READ-ONLY PREFLIGHT BEFORE CREATING ANY DIRECTORY OR WRITING DISK!
    # =========================================================================
    batch_states: dict[str, dict[str, Any]] = {}
    recorded_batches: dict[str, dict[str, Any]] = {}
    if not args.resume:
        if out_root.exists():
            non_hidden = [p.name for p in out_root.iterdir() if not p.name.startswith(".")]
            if non_hidden:
                print(
                    f"[{tag}] 拒绝新跑覆盖非空目录 {out_root}（现有项: {non_hidden[:6]}）；"
                    "如需续跑合法中断套件请使用 --resume，或指定全新未占用目录",
                    file=sys.stderr,
                )
                return 2
        for bkey in all_slot_list:
            batch_states[bkey] = {
                "status": "PENDING",
                "group": planned_batches_info[bkey]["group"],
                "expected_runs": planned_batches_info[bkey]["expected_runs"],
                "completed_runs": 0,
            }
    else:
        if not out_root.exists() or not out_root.is_dir():
            print(f"[{tag}] 指定了 --resume 但套件根目录不存在：{out_root}", file=sys.stderr)
            return 2
        if not manifest_path.exists():
            print(
                f"[{tag}] 指定了 --resume 但缺少权威套件清单 {manifest_path}，拒绝将空目录或错误目录当作全新运行",
                file=sys.stderr,
            )
            return 2
        try:
            saved_sm = _strict_json_loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[{tag}] 套件清单 {manifest_path} 损坏或含重复键（原目录完整保留）：{exc}", file=sys.stderr)
            return 2
        if not isinstance(saved_sm, dict):
            print(f"[{tag}] 套件清单 {manifest_path} 非法对象", file=sys.stderr)
            return 2

        mismatches: list[str] = []
        if saved_sm.get("suite_schema_version") != SUITE_SCHEMA_VERSION:
            mismatches.append(f"suite_schema_version={saved_sm.get('suite_schema_version')!r} != {SUITE_SCHEMA_VERSION!r}")
        if saved_sm.get("engine_version") != ENGINE_VERSION:
            mismatches.append(f"engine_version={saved_sm.get('engine_version')!r} != {ENGINE_VERSION!r}")
        if saved_sm.get("protocol_version") != proto_ver:
            mismatches.append(f"protocol_version={saved_sm.get('protocol_version')!r} != {proto_ver!r}")
        if saved_sm.get("code_fingerprint") != code_fp:
            mismatches.append("code_fingerprint mismatch")
        if saved_sm.get("plan_digest") != plan_digest:
            mismatches.append(f"plan_digest={saved_sm.get('plan_digest')!r} != {plan_digest!r}")
        if mismatches:
            print(
                f"[{tag}] --resume 套件计划校验失败（原目录完整保留）：{'; '.join(mismatches)}",
                file=sys.stderr,
            )
            return 2

        saved_states = saved_sm.get("batch_states")
        if not isinstance(saved_states, dict) or set(saved_states.keys()) != set(all_slot_list):
            print(f"[{tag}] 套件清单 batch_states 缺失或键集合不匹配", file=sys.stderr)
            return 2
        recorded_batches = dict(saved_sm.get("batches") or {})
        for bkey in all_slot_list:
            batch_states[bkey] = dict(saved_states[bkey])

        # Validate ALL selected batches READ-ONLY before touching ANY batch (guarantees byte-identical preservation on failure!)
        for grp, bkey, mode, mmode, shocks, seeds, exps, abl in selected_rows:
            st_info = saved_states.get(bkey)
            st_val = st_info.get("status") if isinstance(st_info, dict) else None
            if not isinstance(st_info, dict) or st_val not in ("PENDING", "IN_PROGRESS", "COMPLETED", "FAILED"):
                print(f"[{tag}] 批次 {bkey} 状态非法：{st_info!r}", file=sys.stderr)
                return 2
            st_val = str(st_val)
            bdir = out_root / bkey
            if st_val == "COMPLETED":
                try:
                    validate_batch_resume_readonly(
                        mode=mode,
                        market_mode=mmode,
                        out_dir=bdir,
                        preset=args.preset,
                        shocks=shocks,
                        seeds=seeds,
                        experiments=exps,
                        include_ablations=abl,
                        require_completed=True,
                    )
                    # Also verify recorded completion evidence hashes!
                    for h_fld, fname in (
                        ("manifest_sha256", "manifest.json"),
                        ("summary_sha256", "summary.json"),
                        ("runs_csv_sha256", "runs.csv"),
                        ("progress_sha256", "progress.json"),
                    ):
                        exp_h = st_info.get(h_fld)
                        if not exp_h or _sha256_file(bdir / fname) != exp_h:
                            raise ValueError(f"已完成批次 {bkey} 的 {fname} 校验和与 suite_manifest 不一致")
                except Exception as exc:
                    print(f"[{tag}] 已完成批次 {bkey} 只读复核失败（原目录完整保留）：{exc}", file=sys.stderr)
                    return 2
            elif st_val in ("IN_PROGRESS", "FAILED"):
                # Started batch: if manifest was already published before crash, verify completed; else strictly validate progress.json!
                if (bdir / "manifest.json").exists() and (bdir / "summary.json").exists() and (bdir / "progress.json").exists():
                    try:
                        validate_batch_resume_readonly(
                            mode=mode,
                            market_mode=mmode,
                            out_dir=bdir,
                            preset=args.preset,
                            shocks=shocks,
                            seeds=seeds,
                            experiments=exps,
                            include_ablations=abl,
                            require_completed=True,
                        )
                        st_info = dict(st_info)
                        st_info["_reconcile_completed"] = True
                    except Exception as exc:
                        print(f"[{tag}] 中断批次 {bkey} 已发布产物损坏（原目录完整保留）：{exc}", file=sys.stderr)
                        return 2
                else:
                    try:
                        validate_batch_resume_readonly(
                            mode=mode,
                            market_mode=mmode,
                            out_dir=bdir,
                            preset=args.preset,
                            shocks=shocks,
                            seeds=seeds,
                            experiments=exps,
                            include_ablations=abl,
                            require_completed=False,
                        )
                    except Exception as exc:
                        print(f"[{tag}] 中断批次 {bkey} 断点校验失败（原目录完整保留）：{exc}", file=sys.stderr)
                        return 2
            elif st_val == "PENDING":
                # Explicitly registered unstarted batch of a valid interrupted suite: must not contain corrupt partial files
                if bdir.exists() and any(not p.name.startswith(".") for p in bdir.iterdir()):
                    print(
                        f"[{tag}] 注册为 PENDING 的批次 {bkey} 目录非空（含未登记文件），拒绝冒充未开跑批次续跑（原目录完整保留）",
                        file=sys.stderr,
                    )
                    return 2
            batch_states[bkey] = dict(st_info)

    # Preflight passed 100%! Now safely create out_root and write atomic suite manifest helper.
    out_root.mkdir(parents=True, exist_ok=True)

    _CROSS_DEPS: list[tuple[str, str, str]] = [
        ("legacy_b1_4h_vs_legacy_full", "legacy_b1_4h", "legacy_full"),
        ("group_b_vs_dynamic_val", "group_b_ablation", "dynamic_val_3001_3120"),
        ("group_e_vs_group_d", "group_e_supplement", "group_d_shift"),
    ]

    def _compute_cross_batch_deps() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        all_deps: dict[str, dict[str, Any]] = {}
        pending_deps: dict[str, dict[str, Any]] = {}
        for dep_id, src_slot, req_slot in _CROSS_DEPS:
            if src_slot not in batch_states or req_slot not in batch_states:
                continue
            src_done = batch_states[src_slot].get("status") == "COMPLETED"
            req_done = batch_states[req_slot].get("status") == "COMPLETED"
            ent = {
                "source_slot": src_slot,
                "requires_slot": req_slot,
                "source_completed": src_done,
                "requires_completed": req_done,
                "status": "AVAILABLE" if (src_done and req_done) else "PENDING",
            }
            all_deps[dep_id] = ent
            if src_done and not req_done:
                pending_deps[dep_id] = ent
        return all_deps, pending_deps

    def _write_suite_manifest(final_status: str | None = None) -> dict[str, Any]:
        clean_states = {
            k: {sk: sv for sk, sv in v.items() if not sk.startswith("_")}
            for k, v in batch_states.items()
        }
        all_done = all(clean_states[k]["status"] == "COMPLETED" for k in all_slot_list)
        sel_done = all(clean_states[k]["status"] == "COMPLETED" for k in selected_slot_list)
        first_rec = next((k for k in all_slot_list if clean_states[k]["status"] != "COMPLETED"), None)
        grp_totals: dict[str, dict[str, Any]] = {}
        for bk_i in all_slot_list:
            binfo = recorded_batches.get(bk_i)
            if not binfo:
                continue
            g_i = str(binfo.get("group", planned_batches_info[bk_i]["group"]))
            g_ent = grp_totals.setdefault(g_i, {"batches": [], "completed_runs": 0, "elapsed_total_s": 0.0})
            g_ent["batches"].append(bk_i)
            g_ent["completed_runs"] += int(binfo["completed_runs"])
            g_ent["elapsed_total_s"] = round(g_ent["elapsed_total_s"] + float(binfo["elapsed_total_s"]), 3)
        tot_done = sum(int(recorded_batches[k]["completed_runs"]) for k in all_slot_list if k in recorded_batches)
        tot_elapsed = round(sum(float(recorded_batches[k]["elapsed_total_s"]) for k in all_slot_list if k in recorded_batches), 3)
        if final_status is not None:
            s_status = final_status
        elif all_done:
            s_status = "COMPLETED"
        elif sel_done:
            s_status = "PARTIAL_COMPLETED"
        else:
            s_status = "IN_PROGRESS"
        all_deps, pending_deps = _compute_cross_batch_deps()
        payload = {
            "suite_schema_version": SUITE_SCHEMA_VERSION,
            "engine_version": ENGINE_VERSION,
            "protocol_version": proto_ver,
            "code_fingerprint": code_fp,
            "analysis_script_checksums": script_cksums,
            "preset": args.preset,
            "requested_only": norm_only,
            "selected_slots": selected_slot_list,
            "is_partial_suite": not all_done,
            "status": s_status,
            "plan": plan_payload,
            "plan_digest": plan_digest,
            "first_recovery_slot": first_rec,
            "batch_states": clean_states,
            "cross_batch_dependencies": all_deps,
            "pending_cross_batch_dependencies": pending_deps,
            "groups": grp_totals,
            "batches": recorded_batches,
            "total_planned_runs": total_protocol_runs,
            "selected_planned_runs": total_selected_planned,
            "completed_runs": tot_done,
            "total_elapsed_s": tot_elapsed,
        }
        atomic_write_text(manifest_path, json.dumps(payload, ensure_ascii=False, indent=2))
        return payload

    # Reconcile any IN_PROGRESS batch that had already published valid manifest.json before crash
    for grp, bkey, mode, mmode, shocks, seeds, exps, abl in selected_rows:
        if batch_states[bkey].get("_reconcile_completed"):
            bdir = out_root / bkey
            summ_disk = _strict_json_loads((bdir / "summary.json").read_text(encoding="utf-8"))
            recorded_batches[bkey] = {
                "group": grp,
                "dir": bkey,
                "market_mode": mmode,
                "mode": mode,
                "completed_runs": int(summ_disk["completed_runs"]),
                "elapsed_total_s": summ_disk["elapsed_total_s"],
                "validation_ok": bool(summ_disk["validation_ok"]),
                "code_fingerprint": summ_disk["code_fingerprint"],
                "config_digest": summ_disk["config_digest"],
            }
            batch_states[bkey] = {
                "status": "COMPLETED",
                "group": grp,
                "expected_runs": planned_batches_info[bkey]["expected_runs"],
                "completed_runs": int(summ_disk["completed_runs"]),
                "manifest_sha256": _sha256_file(bdir / "manifest.json"),
                "summary_sha256": _sha256_file(bdir / "summary.json"),
                "runs_csv_sha256": _sha256_file(bdir / "runs.csv"),
                "progress_sha256": _sha256_file(bdir / "progress.json"),
                "config_digest": summ_disk["config_digest"],
            }

    suite_index = _write_suite_manifest()

    for grp, bkey, mode, mmode, shocks, seeds, exps, abl in selected_rows:
        bdir = out_root / bkey
        st_cur = batch_states[bkey]["status"]
        if st_cur == "COMPLETED":
            print(
                f"=== [{tag} Group {grp}] Skipping verified COMPLETED {bkey} "
                f"(runs={batch_states[bkey]['completed_runs']}/{planned_batches_info[bkey]['expected_runs']}) ===",
                flush=True,
            )
            continue

        # ONLY started batches (IN_PROGRESS / FAILED) use resume=True; explicitly PENDING batches start fresh!
        do_resume = st_cur in ("IN_PROGRESS", "FAILED")
        batch_states[bkey] = {
            **batch_states[bkey],
            "status": "IN_PROGRESS",
        }
        _write_suite_manifest()

        print(
            f"=== [{tag} Group {grp}] Running {bkey} ({mmode}, mode={mode}, workers={args.workers}, resume={do_resume}) ===",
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
                allow_overwrite=False,
            )
        except Exception as exc:
            batch_states[bkey] = {
                **batch_states[bkey],
                "status": "FAILED",
                "error": f"{type(exc).__name__}: {exc}",
            }
            _write_suite_manifest(final_status="FAILED")
            print(f"[{tag}] 批次 {bkey} 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        rc = _check_batch_exit(bkey, summary, bdir)
        if rc != 0:
            batch_states[bkey] = {
                **batch_states[bkey],
                "status": "FAILED",
                "error": f"validation_errors={summary.get('validation_errors')}",
            }
            _write_suite_manifest(final_status="FAILED")
            return rc

        recorded_batches[bkey] = {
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
        batch_states[bkey] = {
            "status": "COMPLETED",
            "group": grp,
            "expected_runs": planned_batches_info[bkey]["expected_runs"],
            "completed_runs": int(summary["completed_runs"]),
            "manifest_sha256": _sha256_file(bdir / "manifest.json"),
            "summary_sha256": _sha256_file(bdir / "summary.json"),
            "runs_csv_sha256": _sha256_file(bdir / "runs.csv"),
            "progress_sha256": _sha256_file(bdir / "progress.json"),
            "config_digest": summary["config_digest"],
        }
        suite_index = _write_suite_manifest()
        print(
            f"  -> [Group {grp}] {bkey} DONE: runs={summary['completed_runs']} elapsed={summary['elapsed_total_s']}s "
            f"(suite_total={suite_index['completed_runs']}/{total_protocol_runs}"
            f"{' PARTIAL' if suite_index['is_partial_suite'] else ''})",
            flush=True,
        )

    final_tag = "COMPLETED" if all(batch_states[k]["status"] == "COMPLETED" for k in all_slot_list) else "PARTIAL_COMPLETED"
    suite_index = _write_suite_manifest(final_status=final_tag)
    print(
        f"[{tag}] {final_tag}: total_runs={suite_index.get('completed_runs', 0)}/{total_protocol_runs} "
        f"(selected={total_selected_planned}) elapsed={suite_index.get('total_elapsed_s', 0)}s root={out_root}"
    )
    return 0


def _v040_batch_order() -> list[tuple[str, str, str, str, list[str], list[int], list[str], bool]]:
    return [
        ("A", "legacy_quick", "quick", "LEGACY", ["BASE", "SELLER_RETURN"], [7, 11, 23], ["single_buyer", "single_seller", "market_wide"], False),
        ("A", "legacy_primary", "primary", "LEGACY", ["BASE"], list(range(1001, 1031)), ["primary"], False),
        ("A", "legacy_full", "full", "LEGACY", list(ALL_SHOCKS), list(range(1001, 1031)), ["single_buyer", "single_seller", "market_wide"], True),
        ("A", "legacy_b1_4h", "legacy_b1_4h", "LEGACY", ["BASE"], list(range(1001, 1031)), ["b1_4h_only"], False),
        ("A", "legacy_base_2001_2120", "legacy_base_2001_2120", "LEGACY", ["BASE"], list(range(2001, 2121)), ["legacy_4arm"], False),
        ("A", "dynamic_quick", "dynamic_quick", "DYNAMIC", ["BASE", "SELLER_RETURN"], [7, 11, 23], ["dynamic_17"], True),
        ("A", "dynamic_full_1001_1030", "dynamic_full", "DYNAMIC", list(ALL_SHOCKS), list(range(1001, 1031)), ["dynamic_17"], True),
        ("A", "dynamic_val_3001_3120", "dynamic_val", "DYNAMIC", ["BASE"], list(range(3001, 3121)), ["dynamic_17"], True),
    ]


def _v041_batch_order() -> list[tuple[str, str, str, str, list[str], list[int], list[str], bool]]:
    return [
        *_v040_batch_order(),
        ("B", "group_b_ablation", "group_b_ablation", "DYNAMIC", ["BASE"], list(range(3001, 3121)), ["group_b_5arm"], True),
        ("C", "group_c_oos", "group_c_oos", "DYNAMIC", list(ALL_SHOCKS), list(range(4001, 4121)), ["group_c_10arm"], True),
        ("D", "group_d_shift", "group_d_shift", "DYNAMIC", ["BASE", "SELLER_RETURN"], list(range(5001, 5065)), ["group_d_36job"], True),
    ]


def _v042_batch_order() -> list[tuple[str, str, str, str, list[str], list[int], list[str], bool]]:
    return [
        *_v041_batch_order(),
        ("E", "group_e_supplement", "group_e_supplement", "DYNAMIC", ["BASE"], list(range(5001, 5065)), ["group_e_9job"], True),
    ]


def _cmd_backtest_v04_suite(args: argparse.Namespace) -> int:
    """One-click runner executing all 8 v0.4.0 batches (7,464 runs total) with strict preflight."""
    return _run_suite_orchestrator(
        tag="v04-suite",
        proto=load_experiment_protocol(),
        batch_order=_v040_batch_order(),
        args=args,
        allow_groups=False,
    )


def _cmd_backtest_v041_suite(args: argparse.Namespace) -> int:
    """One-click runner executing all 4 v0.4.1 groups (11 batches, 16,368 formal runs total) with strict preflight."""
    return _run_suite_orchestrator(
        tag="v041-suite",
        proto=load_experiment_protocol_v041(),
        batch_order=_v041_batch_order(),
        args=args,
        allow_groups=True,
    )


def _cmd_backtest_v042_suite(args: argparse.Namespace) -> int:
    """One-click runner executing all 5 v0.4.2 groups (12 batches, 16,944 formal runs total) with strict preflight."""
    return _run_suite_orchestrator(
        tag="v042-suite",
        proto=load_experiment_protocol_v042(),
        batch_order=_v042_batch_order(),
        args=args,
        allow_groups=True,
    )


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

    p_st = sub.add_parser("backtest-stage", help="运行 v0.4 / v0.4.1 / v0.4.2 分阶段批次")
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
            "group_e_supplement",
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
    p_su.add_argument("--only", default=None, help="可选逗号分隔批次子集（省略表示全套）")
    p_su.add_argument("--workers", type=int, default=default_workers)
    p_su.add_argument("--resume", action="store_true")
    p_su.set_defaults(func=_cmd_backtest_v04_suite)

    p_su41 = sub.add_parser("backtest-v041-suite", help="一键执行 v0.4.1 A/B/C/D 四组 11 批次 16,368 轮正式回测（支持 --only / --workers / --resume）")
    p_su41.add_argument("--preset", default="standard")
    p_su41.add_argument("--out-dir", required=True)
    p_su41.add_argument("--only", default=None, help="可选逗号分隔组名(A,B,C,D)或批次名子集（省略表示全套）")
    p_su41.add_argument("--workers", type=int, default=default_workers)
    p_su41.add_argument("--resume", action="store_true")
    p_su41.set_defaults(func=_cmd_backtest_v041_suite)

    p_su42 = sub.add_parser("backtest-v042-suite", help="一键执行 v0.4.2 A/B/C/D/E 五组 12 批次 16,944 轮正式回测（支持 --only / --workers / --resume）")
    p_su42.add_argument("--preset", default="standard")
    p_su42.add_argument("--out-dir", required=True)
    p_su42.add_argument("--only", default=None, help="可选逗号分隔组名(A,B,C,D,E)或批次名子集（省略表示全套）")
    p_su42.add_argument("--workers", type=int, default=default_workers)
    p_su42.add_argument("--resume", action="store_true")
    p_su42.set_defaults(func=_cmd_backtest_v042_suite)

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
