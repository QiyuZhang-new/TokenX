#!/usr/bin/env python3
"""Comprehensive Section 5 research analysis & automatic reproducible case selection for TokenX v0.4.0.

Reads ONLY frozen CSV/JSON artifacts from the 8-batch v0.4.0 suite directory (read-only!) and replays
automatically selected cases via SimulationEngine for full decision/orderbook timelines.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from tokenx.c2c.clock import format_beijing_display
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _safe_ratio(num: int | float, den: int | float, zero_reason: str = "分母为零") -> dict[str, Any]:
    if den == 0:
        return {"value": None, "numerator": num, "denominator": den, "null_reason": zero_reason}
    return {"value": round(float(num) / float(den), 6), "numerator": num, "denominator": den, "null_reason": None}


def _boot10k(vals: list[int], *, lo_idx: int = 249, hi_idx: int = 9749) -> dict[str, Any]:
    """Unified v0.4 10,000-resample paired bootstrap: random.Random(20261231), 0-based [249]/[9749]."""
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "p10": None, "ci95_low": None, "ci95_high": None, "ci_crosses_zero": None, "wins": 0, "ties": 0, "losses": 0, "underperform_rate": None}
    rng = random.Random(20261231)
    means = []
    for _ in range(10000):
        s = 0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    sv = sorted(vals)
    mid = n // 2
    med = float(sv[mid]) if n % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0
    p10_idx = max(0, min(n - 1, int(math.floor(0.10 * (n - 1)))))
    lo = round(means[lo_idx], 2)
    hi = round(means[hi_idx], 2)
    wins = sum(1 for v in vals if v > 0)
    ties = sum(1 for v in vals if v == 0)
    losses = sum(1 for v in vals if v < 0)
    return {
        "n": n,
        "mean": round(sum(vals) / n, 2),
        "median": round(med, 2),
        "p10": sv[p10_idx],
        "ci95_low": lo,
        "ci95_high": hi,
        "ci_crosses_zero": (lo <= 0.0 <= hi),
        "wins": wins,
        "ties": ties,
        "losses": losses,
        "underperform_rate": round(losses / n, 4),
    }


def _group_diff_boot10k(vals_a: list[int], vals_b: list[int]) -> dict[str, Any]:
    na, nb = len(vals_a), len(vals_b)
    if na == 0 or nb == 0:
        return {"available": False, "n_a": na, "n_b": nb}
    rng = random.Random(20261231)
    diffs = []
    for _ in range(10000):
        ma = sum(vals_a[rng.randrange(na)] for _ in range(na)) / na
        mb = sum(vals_b[rng.randrange(nb)] for _ in range(nb)) / nb
        diffs.append(ma - mb)
    diffs.sort()
    lo, hi = round(diffs[249], 2), round(diffs[9749], 2)
    return {
        "available": True,
        "n_a": na,
        "n_b": nb,
        "mean_a": round(sum(vals_a) / na, 2),
        "mean_b": round(sum(vals_b) / nb, 2),
        "diff": round(sum(vals_a) / na - sum(vals_b) / nb, 2),
        "ci95_low": lo,
        "ci95_high": hi,
        "ci_crosses_zero": (lo <= 0.0 <= hi),
    }


def _r_bucket(rem_s: int) -> str:
    if rem_s < 7200:
        return "<2h"
    if rem_s < 14400:
        return "2h-4h"
    if rem_s < 28800:
        return "4h-8h"
    return ">=8h"


def _compute_4way_dsr_and_retry(
    runs: list[dict[str, str]],
    trades: list[dict[str, str]],
    *,
    shock: str,
    arm: str,
) -> dict[str, Any]:
    arm_runs = [r for r in runs if r["shock_name"] == shock and r["arm_id"] == arm]
    rk_set = {r["run_key"] for r in arm_runs}
    arm_trades = [t for t in trades if t["run_key"] in rk_set]
    by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in arm_trades:
        by_rk[t["run_key"]].append(t)

    tot_locked = 0
    tot_settled = 0
    world_dsrs: list[float] = []
    uniq_locked_lots = 0
    uniq_settled_lots = 0
    uniq_locked_buyers = 0
    uniq_settled_buyers = 0

    lots_first_fail = 0
    lots_retried = 0
    retried_succ = 0
    orig_succ = 0
    repl_succ = 0
    repl_orig_other = 0
    never_deliv = 0
    never_deliv_orig_other = 0
    fail_codes: Counter[str] = Counter()

    for r in sorted(arm_runs, key=lambda x: int(x["master_seed"])):
        rk = r["run_key"]
        trs = sorted(by_rk.get(rk, []), key=lambda x: (int(x["locked_at_s"]), x["settlement_id"]))
        lck = len(trs)
        stl = sum(1 for x in trs if x["status"] == "SETTLED")
        tot_locked += lck
        tot_settled += stl
        if lck > 0:
            world_dsrs.append(stl / lck)
        locked_lots = {x["lot_id"] for x in trs}
        settled_by_lot = {x["lot_id"]: x for x in trs if x["status"] == "SETTLED"}
        locked_buyers = {x["buyer_user_id"] for x in trs}
        settled_buyers = {x["buyer_user_id"] for x in trs if x["status"] == "SETTLED"}
        settled_lots_by_buyer: dict[str, set[str]] = defaultdict(set)
        for lid, tx in settled_by_lot.items():
            settled_lots_by_buyer[tx["buyer_user_id"]].add(lid)

        uniq_locked_lots += len(locked_lots)
        uniq_settled_lots += len(settled_by_lot)
        uniq_locked_buyers += len(locked_buyers)
        uniq_settled_buyers += len(settled_buyers)

        att_by_lot: dict[str, list[dict[str, str]]] = defaultdict(list)
        for tx in trs:
            if tx["status"] != "SETTLED":
                fail_codes[tx["failure_code"]] += 1
            att_by_lot[tx["lot_id"]].append(tx)
        for lid, al in att_by_lot.items():
            if al[0]["status"] == "SETTLED":
                continue
            lots_first_fail += 1
            orig_b = al[0]["buyer_user_id"]
            if len(al) >= 2:
                lots_retried += 1
            win = settled_by_lot.get(lid)
            other_got = bool(settled_lots_by_buyer.get(orig_b, set()) - {lid})
            if win is not None:
                retried_succ += 1
                if win["buyer_user_id"] == orig_b:
                    orig_succ += 1
                else:
                    repl_succ += 1
                    if other_got:
                        repl_orig_other += 1
            else:
                never_deliv += 1
                if other_got:
                    never_deliv_orig_other += 1

    return {
        "n_worlds": len(arm_runs),
        "by_attempt": _safe_ratio(tot_settled, tot_locked, "无锁定尝试"),
        "by_world_equal_weight": {
            "value": round(sum(world_dsrs) / len(world_dsrs), 6) if world_dsrs else None,
            "numerator": round(sum(world_dsrs), 6),
            "denominator": len(world_dsrs),
            "null_reason": None if world_dsrs else "无含锁定成交的世界",
        },
        "by_unique_lot": _safe_ratio(uniq_settled_lots, uniq_locked_lots, "无曾锁定批次"),
        "by_unique_buyer": _safe_ratio(uniq_settled_buyers, uniq_locked_buyers, "无曾锁单买家"),
        "failure_codes": dict(fail_codes),
        "retry_outcomes": {
            "lots_with_first_failure": lots_first_fail,
            "lots_retried": lots_retried,
            "retried_succeeded": retried_succ,
            "original_buyer_succeeded": orig_succ,
            "replaced_buyer_succeeded": repl_succ,
            "replaced_orig_buyer_got_other_lot": repl_orig_other,
            "never_delivered": never_deliv,
            "never_delivered_orig_buyer_got_other_lot": never_deliv_orig_other,
            "all_unfulfilled_orig_buyer_got_other_lot": repl_orig_other + never_deliv_orig_other,
        },
    }


def _compute_path_changes(
    trades: list[dict[str, str]],
    *,
    shock_a: str,
    shock_b: str,
    arm: str,
    seeds: list[int],
) -> dict[str, Any]:
    """Compare final settled set, lock sequence, and lock+exec-time sequence across two shocks for identical seeds."""
    by_sh_sd: dict[tuple[str, int], list[dict[str, str]]] = defaultdict(list)
    for t in trades:
        if t["arm_id"] == arm and t["shock_name"] in (shock_a, shock_b):
            by_sh_sd[(t["shock_name"], int(t["master_seed"]))].append(t)

    final_set_diff = 0
    lock_seq_diff = 0
    exec_seq_diff = 0
    for sd in seeds:
        ta = sorted(by_sh_sd.get((shock_a, sd), []), key=lambda x: (int(x["locked_at_s"]), x["settlement_id"]))
        tb = sorted(by_sh_sd.get((shock_b, sd), []), key=lambda x: (int(x["locked_at_s"]), x["settlement_id"]))
        fset_a = sorted((x["lot_id"], x["buyer_user_id"], int(x["actual_paid_fen"])) for x in ta if x["status"] == "SETTLED")
        fset_b = sorted((x["lot_id"], x["buyer_user_id"], int(x["actual_paid_fen"])) for x in tb if x["status"] == "SETTLED")
        lseq_a = [(x["lot_id"], x["buyer_user_id"], int(x["price_fen"]), x["status"]) for x in ta]
        lseq_b = [(x["lot_id"], x["buyer_user_id"], int(x["price_fen"]), x["status"]) for x in tb]
        eseq_a = [(x["lot_id"], x["buyer_user_id"], int(x["locked_at_s"]), x["executed_at_s"], x["status"]) for x in ta]
        eseq_b = [(x["lot_id"], x["buyer_user_id"], int(x["locked_at_s"]), x["executed_at_s"], x["status"]) for x in tb]
        if fset_a != fset_b:
            final_set_diff += 1
        if lseq_a != lseq_b:
            lock_seq_diff += 1
        if eseq_a != eseq_b:
            exec_seq_diff += 1
    return {
        "n_seeds": len(seeds),
        "final_settled_set_changed": final_set_diff,
        "lock_sequence_changed": lock_seq_diff,
        "lock_and_exec_time_changed": exec_seq_diff,
    }


def _analyze_legacy_compat(suite_root: Path) -> dict[str, Any]:
    """Analyze LEGACY 2,772-run regression batches and verify exact alignment against Section 4.1 anchors."""
    f_dir = suite_root / "legacy_full"
    b14_dir = suite_root / "legacy_b1_4h"
    l120_dir = suite_root / "legacy_base_2001_2120"

    f_sum = json.loads((f_dir / "summary.json").read_text(encoding="utf-8"))
    f_runs = _read_csv(f_dir / "runs.csv")
    f_agents = _read_csv(f_dir / "agents.csv")
    f_lots = _read_csv(f_dir / "lots.csv")
    f_trades = _read_csv(f_dir / "trades.csv")
    f_mds = _read_csv(f_dir / "markdown_events.csv")

    b14_agents = _read_csv(b14_dir / "agents.csv")
    b14_runs = _read_csv(b14_dir / "runs.csv")
    b14_agent_map = {(a["run_key"], a["agent_id"]): a for a in b14_agents}
    f_agent_map = {(a["run_key"], a["agent_id"]): a for a in f_agents}

    # 1001..1030 B2 - B1_4H
    b2_minus_b14_diffs: list[int] = []
    for r in sorted(b14_runs, key=lambda x: int(x["master_seed"])):
        sd = int(r["master_seed"])
        tb = r["target_buyer_id"]
        u1 = int(b14_agent_map[(r["run_key"], tb)]["net_utility_fen"])
        u2 = int(f_agent_map[(f"BASE__s{sd}__REF_B2_S2", tb)]["net_utility_fen"])
        b2_minus_b14_diffs.append(u2 - u1)

    # Full 2100 totals & non-settled zero check
    non_settled = [t for t in f_trades if t["status"] != "SETTLED"]
    non_settled_nonzero = sum(
        1 for t in non_settled
        if any(int(t[k]) != 0 for k in ("actual_paid_fen", "actual_delivered_units", "buyer_friction_fen", "buyer_task_consumed_units", "buyer_task_value_fen", "buyer_expired_units"))
    )

    # BASE ΔW when switching target buyer B2 - B1
    f_run_map = {r["run_key"]: r for r in f_runs}
    dw_b2_b1_base = [int(f_run_map[f"BASE__s{sd}__REF_B2_S2"]["welfare_fen"]) - int(f_run_map[f"BASE__s{sd}__SB_B1"]["welfare_fen"]) for sd in range(1001, 1031)]
    # SELLER_RETURN absolute ΔW vs trading gain ΔG
    sr_dw = [int(f_run_map[f"SELLER_RETURN__s{sd}__REF_B2_S2"]["welfare_fen"]) - int(f_run_map[f"BASE__s{sd}__REF_B2_S2"]["welfare_fen"]) for sd in range(1001, 1031)]
    sr_dg = [
        (int(f_run_map[f"SELLER_RETURN__s{sd}__REF_B2_S2"]["welfare_fen"]) - int(f_run_map[f"SELLER_RETURN__s{sd}__MW_B0_S0"]["welfare_fen"]))
        - (int(f_run_map[f"BASE__s{sd}__REF_B2_S2"]["welfare_fen"]) - int(f_run_map[f"BASE__s{sd}__MW_B0_S0"]["welfare_fen"]))
        for sd in range(1001, 1031)
    ]

    # SLOW_DELIVERY 4-way DSR + retry + path changes
    slow_4way = _compute_4way_dsr_and_retry(f_runs, f_trades, shock="SLOW_DELIVERY", arm="REF_B2_S2")
    slow_paths = _compute_path_changes(f_trades, shock_a="SLOW_DELIVERY", shock_b="BASE", arm="REF_B2_S2", seeds=list(range(1001, 1031)))

    # 2001..2120 (480 runs)
    l120_sum = json.loads((l120_dir / "summary.json").read_text(encoding="utf-8"))
    l120_runs = _read_csv(l120_dir / "runs.csv")
    l120_agents = _read_csv(l120_dir / "agents.csv")
    l120_trades = _read_csv(l120_dir / "trades.csv")
    l120_amap = {(a["run_key"], a["agent_id"]): a for a in l120_agents}
    l120_tbyrk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in l120_trades:
        l120_tbyrk[t["run_key"]].append(t)

    reg_b2_b14: list[int] = []
    rush_b2_b14: list[int] = []
    b14_only_pkgs = {"total": 0, "by_term": Counter(), "reg_total": 0, "reg_loss": 0, "rush_total": 0, "rush_profit": 0}
    for sd in range(2001, 2121):
        r_ref = next(r for r in l120_runs if int(r["master_seed"]) == sd and r["arm_id"] == "SB_B1_4H")
        tb = r_ref["target_buyer_id"]
        a2 = l120_amap[(f"BASE__s{sd}__REF_B2_S2", tb)]
        a14 = l120_amap[(f"BASE__s{sd}__SB_B1_4H", tb)]
        diff = int(a2["net_utility_fen"]) - int(a14["net_utility_fen"])
        if a2["role"] == "WEEKLY_REGULAR_BUYER":
            reg_b2_b14.append(diff)
        else:
            rush_b2_b14.append(diff)
        # Packages bought ONLY under B1_4H (and not bought under B2)
        t2_cnt = int(a2["settled_buys"])
        t14_list = [t for t in l120_tbyrk[f"BASE__s{sd}__SB_B1_4H"] if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
        if t2_cnt == 0 and len(t14_list) > 0:
            for tx in t14_list:
                b14_only_pkgs["total"] += 1
                b14_only_pkgs["by_term"][f"{int(round(float(tx['initial_term_hours'])))}h"] += 1
                pkg_net = int(tx["buyer_task_value_fen"]) - int(tx["actual_paid_fen"]) - int(tx["buyer_friction_fen"])
                if a14["role"] == "WEEKLY_REGULAR_BUYER":
                    b14_only_pkgs["reg_total"] += 1
                    if pkg_net < 0:
                        b14_only_pkgs["reg_loss"] += 1
                else:
                    b14_only_pkgs["rush_total"] += 1
                    if pkg_net > 0:
                        b14_only_pkgs["rush_profit"] += 1

    b14_only_pkgs["by_term"] = dict(b14_only_pkgs["by_term"])
    return {
        "legacy_full_2100": {
            "lots_count": len(f_lots),
            "locks_count": len(f_trades),
            "settled_count": sum(1 for t in f_trades if t["status"] == "SETTLED"),
            "markdowns_count": len(f_mds),
            "non_settled_nonzero_violations": non_settled_nonzero,
            "base_b2_minus_b1": f_sum["primary_test_b2_vs_b1_base"],
            "base_b2_minus_b1_4h_10k_v04": _boot10k(b2_minus_b14_diffs, lo_idx=249, hi_idx=9749),
            "base_b2_minus_b1_4h_10k_v032": _boot10k(b2_minus_b14_diffs, lo_idx=250, hi_idx=9750),
            "base_single_buyer_b2_minus_b1_delta_w": _boot10k(dw_b2_b1_base),
            "seller_return_ref_delta_w": _boot10k(sr_dw),
            "seller_return_ref_delta_g": _boot10k(sr_dg),
            "slow_delivery_4way_and_retry": slow_4way,
            "slow_delivery_path_changes": slow_paths,
        },
        "legacy_base_2001_2120": {
            "completed_runs": l120_sum["completed_runs"],
            "SB_B2_minus_B1": l120_sum["paired_comparisons_by_shock"]["BASE"]["SB_B2_minus_B1"],
            "SB_B2_minus_B1_4H": l120_sum["paired_comparisons_by_shock"]["BASE"]["SB_B2_minus_B1_4H"],
            "SB_B3_minus_B2": l120_sum["paired_comparisons_by_shock"]["BASE"]["SB_B3_minus_B2"],
            "b2_minus_b1_4h_regular": _boot10k(reg_b2_b14),
            "b2_minus_b1_4h_rush": _boot10k(rush_b2_b14),
            "b2_minus_b1_4h_rush_minus_reg": _group_diff_boot10k(rush_b2_b14, reg_b2_b14),
            "b1_4h_only_bought_packages": b14_only_pkgs,
        },
    }


def _conditional_post_trade_split(
    *,
    seeds: list[int],
    shock: str,
    arm_a: str,
    arm_b: str,
    runs_map: dict[str, dict[str, str]],
    agent_map: dict[tuple[str, str], dict[str, str]],
    trades_by_rk: dict[str, list[dict[str, str]]],
) -> dict[str, Any]:
    """Section 5.2: Post-trade 4-way mechanism split (both/only_A/only_B/neither) + explicit person vs package unit check."""
    groups: dict[str, list[dict[str, Any]]] = {
        "both_bought": [],
        "only_A_bought": [],
        "only_B_bought": [],
        "neither_bought": [],
    }
    multi_buy_a = 0
    multi_buy_b = 0
    pkg_level_a: list[dict[str, Any]] = []
    pkg_level_b: list[dict[str, Any]] = []

    for sd in sorted(seeds):
        rk_a = f"{shock}__s{sd}__{arm_a}"
        rk_b = f"{shock}__s{sd}__{arm_b}"
        tb = runs_map[rk_a]["target_buyer_id"] or runs_map[rk_b]["target_buyer_id"]
        ag_a = agent_map[(rk_a, tb)]
        ag_b = agent_map[(rk_b, tb)]
        ba = int(ag_a["settled_buys"])
        bb = int(ag_b["settled_buys"])
        if ba > 1:
            multi_buy_a += 1
        if bb > 1:
            multi_buy_b += 1
        du = int(ag_a["net_utility_fen"]) - int(ag_b["net_utility_fen"])
        rec = {
            "master_seed": sd,
            "agent_id": tb,
            "role": ag_a["role"],
            "a_u": int(ag_a["net_utility_fen"]),
            "b_u": int(ag_b["net_utility_fen"]),
            "diff": du,
            "a_buys": ba,
            "b_buys": bb,
            "a_tasks": int(ag_a["tasks_completed"]),
            "b_tasks": int(ag_b["tasks_completed"]),
        }
        if ba > 0 and bb > 0:
            groups["both_bought"].append(rec)
        elif ba > 0 and bb == 0:
            groups["only_A_bought"].append(rec)
        elif ba == 0 and bb > 0:
            groups["only_B_bought"].append(rec)
        else:
            groups["neither_bought"].append(rec)

        for tx in trades_by_rk.get(rk_a, []):
            if tx["buyer_user_id"] == tb and tx["status"] == "SETTLED":
                pkg_level_a.append({
                    "role": ag_a["role"],
                    "term_h": int(round(float(tx.get("entry_term_hours") or tx["initial_term_hours"]))),
                    "pkg_net_fen": int(tx["buyer_task_value_fen"]) - int(tx["actual_paid_fen"]) - int(tx["buyer_friction_fen"]),
                    "paid_fen": int(tx["actual_paid_fen"]),
                    "task_val_fen": int(tx["buyer_task_value_fen"]),
                    "expired_units": int(tx["buyer_expired_units"]),
                })
        for tx in trades_by_rk.get(rk_b, []):
            if tx["buyer_user_id"] == tb and tx["status"] == "SETTLED":
                pkg_level_b.append({
                    "role": ag_b["role"],
                    "term_h": int(round(float(tx.get("entry_term_hours") or tx["initial_term_hours"]))),
                    "pkg_net_fen": int(tx["buyer_task_value_fen"]) - int(tx["actual_paid_fen"]) - int(tx["buyer_friction_fen"]),
                    "paid_fen": int(tx["actual_paid_fen"]),
                    "task_val_fen": int(tx["buyer_task_value_fen"]),
                    "expired_units": int(tx["buyer_expired_units"]),
                })

    n = len(seeds)
    out_groups: dict[str, Any] = {}
    weighted_sum = 0.0
    for gk, rows in groups.items():
        k = len(rows)
        cond_mean = round(sum(r["diff"] for r in rows) / k, 2) if k > 0 else None
        contrib = round(sum(r["diff"] for r in rows) / n, 2) if n > 0 else 0.0
        weighted_sum += contrib
        reg_k = sum(1 for r in rows if r["role"] == "WEEKLY_REGULAR_BUYER")
        rush_k = k - reg_k
        out_groups[gk] = {
            "count": k,
            "regular_count": reg_k,
            "rush_count": rush_k,
            "share": round(k / n, 4) if n > 0 else None,
            "conditional_mean_diff_fen": cond_mean,
            "weighted_contribution_fen": contrib,
            "mean_extra_tasks": round(sum(r["a_tasks"] - r["b_tasks"] for r in rows) / k, 2) if k > 0 else None,
        }

    def _summarize_pkgs(pkgs: list[dict[str, Any]]) -> dict[str, Any]:
        by_role_term: dict[str, dict[str, Any]] = {}
        for role in ("WEEKLY_REGULAR_BUYER", "WEEKLY_RUSH_BUYER"):
            for th in (3, 5, 9):
                sub = [p for p in pkgs if p["role"] == role and p["term_h"] == th]
                if sub:
                    by_role_term[f"{role}_{th}h"] = {
                        "package_count": len(sub),
                        "mean_pkg_net_fen": round(sum(p["pkg_net_fen"] for p in sub) / len(sub), 2),
                        "loss_pkg_count": sum(1 for p in sub if p["pkg_net_fen"] < 0),
                        "profit_pkg_count": sum(1 for p in sub if p["pkg_net_fen"] > 0),
                        "mean_paid_fen": round(sum(p["paid_fen"] for p in sub) / len(sub), 2),
                        "mean_task_val_fen": round(sum(p["task_val_fen"] for p in sub) / len(sub), 2),
                    }
        return {"total_packages": len(pkgs), "by_role_term": by_role_term}

    return {
        "note": "成交后分组仅作机制解释，非因果子群；多笔采购时严格区分「人」单位（整场 U_i）与「包」单位（单包净值 = 任务价值 − 实付 − 100分摩擦）。",
        "unit_person": {
            "n_worlds": n,
            "arm_a_multi_buy_worlds": multi_buy_a,
            "arm_b_multi_buy_worlds": multi_buy_b,
            "groups": out_groups,
            "weighted_sum_check_fen": round(weighted_sum, 2),
        },
        "unit_package": {
            "arm_a": _summarize_pkgs(pkg_level_a),
            "arm_b": _summarize_pkgs(pkg_level_b),
        },
    }


def _same_lot_paired_analysis(
    *,
    seeds: list[int],
    shock: str,
    arm_a: str,
    arm_b: str,
    lots_by_rk: dict[str, list[dict[str, str]]],
    trades_by_rk: dict[str, list[dict[str, str]]],
) -> dict[str, Any]:
    """Section 5.4: Pair exact same (seed, lot_id) between arm_a and arm_b across 3h/5h/9h & lock R buckets, separate WEEKLY/FIXED."""
    out_by_contract: dict[str, Any] = {}
    for ctype in ("WEEKLY", "FIXED"):
        by_term: dict[str, dict[str, Any]] = {}
        for th in (3, 5, 9):
            key = f"{th}h"
            n_lots = 0
            both_set = 0
            same_buyer = 0
            only_a_set = 0
            only_b_set = 0
            neither_set = 0
            price_diffs: list[int] = []
            tv_diffs: list[int] = []
            self_use_a = 0
            self_use_b = 0
            exp_a = 0
            exp_b = 0
            for sd in seeds:
                la_map = {l["lot_id"]: l for l in lots_by_rk.get(f"{shock}__s{sd}__{arm_a}", []) if l["contract_type"] == ctype}
                lb_map = {l["lot_id"]: l for l in lots_by_rk.get(f"{shock}__s{sd}__{arm_b}", []) if l["contract_type"] == ctype}
                for lid, la in la_map.items():
                    et = int(round(float(la.get("entry_term_hours") or la["initial_term_hours"])))
                    if et != th:
                        continue
                    lb = lb_map[lid]
                    n_lots += 1
                    sa = bool(la["settled_trade_id"])
                    sb = bool(lb["settled_trade_id"])
                    self_use_a += int(la["seller_self_consumed_units"])
                    self_use_b += int(lb["seller_self_consumed_units"])
                    exp_a += int(la["expired_units"])
                    exp_b += int(lb["expired_units"])
                    if sa and sb:
                        both_set += 1
                        if la["buyer_user_id"] == lb["buyer_user_id"]:
                            same_buyer += 1
                        price_diffs.append(int(la["actual_paid_fen"]) - int(lb["actual_paid_fen"]))
                        tv_diffs.append(int(la["buyer_task_value_fen"]) - int(lb["buyer_task_value_fen"]))
                    elif sa:
                        only_a_set += 1
                    elif sb:
                        only_b_set += 1
                    else:
                        neither_set += 1
            by_term[key] = {
                "lot_count": n_lots,
                "both_settled": both_set,
                "same_buyer_when_both_settled": same_buyer,
                "only_a_settled": only_a_set,
                "only_b_settled": only_b_set,
                "neither_settled": neither_set,
                "mean_price_diff_when_both_fen": round(sum(price_diffs) / len(price_diffs), 2) if price_diffs else None,
                "mean_buyer_tv_diff_when_both_fen": round(sum(tv_diffs) / len(tv_diffs), 2) if tv_diffs else None,
                "mean_seller_self_use_a_units": round(self_use_a / n_lots, 2) if n_lots else None,
                "mean_seller_self_use_b_units": round(self_use_b / n_lots, 2) if n_lots else None,
                "mean_expired_a_units": round(exp_a / n_lots, 2) if n_lots else None,
                "mean_expired_b_units": round(exp_b / n_lots, 2) if n_lots else None,
            }

        # Lock-time real remaining duration R_lock buckets on settled trades
        lock_buckets_a: dict[str, list[dict[str, str]]] = defaultdict(list)
        lock_buckets_b: dict[str, list[dict[str, str]]] = defaultdict(list)
        for sd in seeds:
            for tx in trades_by_rk.get(f"{shock}__s{sd}__{arm_a}", []):
                if tx["status"] == "SETTLED" and tx["contract_type"] == ctype:
                    lr = int(tx.get("lock_remaining_s") or tx["effective_remaining_s"])
                    lock_buckets_a[_r_bucket(lr)].append(tx)
            for tx in trades_by_rk.get(f"{shock}__s{sd}__{arm_b}", []):
                if tx["status"] == "SETTLED" and tx["contract_type"] == ctype:
                    lr = int(tx.get("lock_remaining_s") or tx["effective_remaining_s"])
                    lock_buckets_b[_r_bucket(lr)].append(tx)

        by_lock_r: dict[str, Any] = {}
        for bk in ("<2h", "2h-4h", "4h-8h", ">=8h"):
            aa = lock_buckets_a.get(bk, [])
            bb = lock_buckets_b.get(bk, [])
            by_lock_r[bk] = {
                "a_settled_count": len(aa),
                "a_mean_price_fen": round(sum(int(x["actual_paid_fen"]) for x in aa) / len(aa), 2) if aa else None,
                "a_mean_buyer_tv_fen": round(sum(int(x["buyer_task_value_fen"]) for x in aa) / len(aa), 2) if aa else None,
                "b_settled_count": len(bb),
                "b_mean_price_fen": round(sum(int(x["actual_paid_fen"]) for x in bb) / len(bb), 2) if bb else None,
                "b_mean_buyer_tv_fen": round(sum(int(x["buyer_task_value_fen"]) for x in bb) / len(bb), 2) if bb else None,
            }

        out_by_contract[ctype] = {
            "unit": "bp" if ctype == "WEEKLY" else "点",
            "by_entry_term": by_term,
            "by_lock_remaining_bucket": by_lock_r,
        }
    return out_by_contract


def _seller_funnel(
    *,
    seeds: list[int],
    shock: str,
    arm: str,
    runs_map: dict[str, dict[str, str]],
    agent_map: dict[tuple[str, str], dict[str, str]],
    trades_by_rk: dict[str, list[dict[str, str]]],
    md_by_rk: dict[str, list[dict[str, str]]],
) -> dict[str, Any]:
    """Compute target seller funnel: worlds, markdowns, locked attempts, first-attempt settled, failed relists, final settled."""
    n = len(seeds)
    md_triggered = 0
    md_matched_imm = 0
    total_locks = 0
    first_attempt_settled = 0
    failed_attempts = 0
    retried_and_settled = 0
    final_settled = 0
    self_use_tasks = 0
    total_u = 0
    for sd in seeds:
        rk = f"{shock}__s{sd}__{arm}"
        ts = runs_map[rk]["target_seller_id"]
        if not ts:
            # REF_B2_S2 shares target seller rotation from SS_S4
            ts = runs_map[f"{shock}__s{sd}__SS_S4"]["target_seller_id"]
        ag = agent_map[(rk, ts)]
        total_u += int(ag["net_utility_fen"])
        self_use_tasks += int(ag["tasks_completed"])
        my_mds = [m for m in md_by_rk.get(rk, []) if m["seller_user_id"] == ts]
        md_triggered += len(my_mds)
        md_matched_imm += sum(1 for m in my_mds if m["matched_immediately"] == "True")
        my_trs = sorted(
            [t for t in trades_by_rk.get(rk, []) if t["seller_user_id"] == ts],
            key=lambda x: (int(x["locked_at_s"]), x["settlement_id"]),
        )
        total_locks += len(my_trs)
        if my_trs:
            if my_trs[0]["status"] == "SETTLED":
                first_attempt_settled += 1
                final_settled += 1
            else:
                failed_attempts += sum(1 for x in my_trs if x["status"] != "SETTLED")
                if any(x["status"] == "SETTLED" for x in my_trs):
                    retried_and_settled += 1
                    final_settled += 1
    return {
        "n_worlds": n,
        "mean_utility_fen": round(total_u / n, 2) if n else None,
        "mean_self_use_tasks": round(self_use_tasks / n, 2) if n else None,
        "markdown_triggered": md_triggered,
        "markdown_matched_immediately": md_matched_imm,
        "total_lock_attempts": total_locks,
        "first_attempt_settled": first_attempt_settled,
        "failed_attempts": failed_attempts,
        "retried_and_settled": retried_and_settled,
        "final_settled": final_settled,
        "final_sell_rate": round(final_settled / n, 4) if n else None,
    }


def _replay_case(
    *,
    market_mode: str,
    shock: str,
    seed: int,
    bg_buyer: str,
    bg_seller: str,
    target_agent: str | None = None,
    target_strategy: str | None = None,
) -> dict[str, Any]:
    cfg = load_scenarios_config(market_mode)
    params = load_strategy_params(market_mode)
    bp = generate_world_blueprint(preset="standard", shock_name=shock, master_seed=seed, config=cfg, market_mode=market_mode)
    strats = {a.agent_id: build_strategy(bg_buyer if a.side == "BUYER" else bg_seller) for a in bp.agents}
    if target_agent and target_strategy:
        strats[target_agent] = build_strategy(target_strategy)
    with tempfile.TemporaryDirectory(prefix="tx_case_rep_") as td:
        eng = SimulationEngine(db_path=Path(td) / "c.db", blueprint=bp, strategies=strats, strategy_params=params, record_snapshots=False)
        try:
            summ = eng.run_to_end()
            decs = [d for d in eng.decision_records if target_agent is None or d["agent_id"] == target_agent]
            non_noop_decs = [d for d in decs if d["action"] != "NOOP"]
            agent_summary = next((a for a in summ["agents"] if a["agent_id"] == target_agent), None) if target_agent else None
            rel_trades = [
                t for t in summ["trades"]
                if target_agent is None or t["buyer_user_id"] == target_agent or t["seller_user_id"] == target_agent
            ]
            rel_lots = [
                l for l in summ["lots"]
                if target_agent is None or l["seller_user_id"] == target_agent or l["buyer_user_id"] == target_agent
            ]
            return {
                "market_mode": market_mode,
                "shock_name": shock,
                "master_seed": seed,
                "input_digest": bp.input_digest,
                "result_digest": summ["result_digest"],
                "welfare_fen": summ["welfare_fen"],
                "agent": agent_summary,
                "trades": rel_trades,
                "lots": rel_lots,
                "key_decisions": non_noop_decs[:12],
                "all_decisions_count": len(decs),
            }
        finally:
            eng.close()


def _select_and_replay_cases(val_dir: Path, full_dir: Path) -> dict[str, Any]:
    """Section 5.5: Automatically select >=4 reproducible cases from real runs and replay full timelines."""
    v_runs = {r["run_key"]: r for r in _read_csv(val_dir / "runs.csv")}
    v_agents = {(a["run_key"], a["agent_id"]): a for a in _read_csv(val_dir / "agents.csv")}
    v_trades_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in _read_csv(val_dir / "trades.csv"):
        v_trades_by_rk[t["run_key"]].append(t)

    # Case 1: B4 Rush Buyer profiting on a 3h short package (did not buy under B2, bought 3h under B4, max positive ΔU)
    cand_c1 = []
    # Case 2: B4 worst negative ΔU vs B2 (missed opportunity or overpayment)
    cand_c2 = []
    for sd in range(3001, 3121):
        rk4 = f"BASE__s{sd}__SB_B4"
        rk2 = f"BASE__s{sd}__REF_B2_S2"
        tb = v_runs[rk4]["target_buyer_id"]
        a4, a2 = v_agents[(rk4, tb)], v_agents[(rk2, tb)]
        du = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
        t4s = [t for t in v_trades_by_rk[rk4] if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
        has_3h = any(int(round(float(t.get("entry_term_hours") or t["initial_term_hours"]))) == 3 for t in t4s)
        if a4["role"] == "WEEKLY_RUSH_BUYER" and has_3h and du > 0:
            cand_c1.append((du, sd, tb))
        if du < 0:
            cand_c2.append((du, sd, tb))

    cases: dict[str, Any] = {}
    if cand_c1:
        cand_c1.sort(key=lambda x: (-x[0], x[1]))
        du, sd, tb = cand_c1[0]
        cases["case1_b4_rush_short_pkg_win"] = {
            "found": True,
            "selection_rule": "dynamic_val_3001_3120 BASE 中赶工买家买入 3h 短包且 B4−B2 净效用差最大的样本",
            "master_seed": sd,
            "target_agent": tb,
            "diff_fen": du,
            "b4_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=tb, target_strategy="B4"),
            "b2_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=tb, target_strategy="B2"),
        }
    else:
        cases["case1_b4_rush_short_pkg_win"] = {"found": False, "note": "验证集未出现赶工买家买 3h 短包且 ΔU>0 的案例"}

    if cand_c2:
        cand_c2.sort(key=lambda x: (x[0], x[1]))
        du, sd, tb = cand_c2[0]
        cases["case2_b4_miss_or_overpay_loss"] = {
            "found": True,
            "selection_rule": "dynamic_val_3001_3120 BASE 中 B4−B2 净效用差最负（错失机会或过付）的样本",
            "master_seed": sd,
            "target_agent": tb,
            "diff_fen": du,
            "b4_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=tb, target_strategy="B4"),
            "b2_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=tb, target_strategy="B2"),
        }
    else:
        cases["case2_b4_miss_or_overpay_loss"] = {"found": False, "note": "验证集未出现 B4−B2 < 0 案例"}

    # Case 3: S4 cancelling to keep self-use (SELLER_RETURN) OR actively taking resting bid (BASE)
    f_runs = {r["run_key"]: r for r in _read_csv(full_dir / "runs.csv")}
    f_agents = {(a["run_key"], a["agent_id"]): a for a in _read_csv(full_dir / "agents.csv")}
    f_trades_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in _read_csv(full_dir / "trades.csv"):
        f_trades_by_rk[t["run_key"]].append(t)

    cand_c3_sr = []
    cand_c3_take = []
    for sd in range(1001, 1031):
        rk_sr4 = f"SELLER_RETURN__s{sd}__SS_S4"
        rk_sr2 = f"SELLER_RETURN__s{sd}__REF_B2_S2"
        ts = f_runs[rk_sr4]["target_seller_id"]
        a4, a2 = f_agents[(rk_sr4, ts)], f_agents[(rk_sr2, ts)]
        du = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
        if int(a4["tasks_completed"]) > int(a2["tasks_completed"]) and du > 0:
            cand_c3_sr.append((du, sd, ts))
        rk_b4 = f"BASE__s{sd}__SS_S4"
        rk_b2 = f"BASE__s{sd}__REF_B2_S2"
        a4b, a2b = f_agents[(rk_b4, ts)], f_agents[(rk_b2, ts)]
        dub = int(a4b["net_utility_fen"]) - int(a2b["net_utility_fen"])
        if int(a4b["settled_sells"]) == 1 and int(a2b["settled_sells"]) == 0 and dub > 0:
            cand_c3_take.append((dub, sd, ts))

    if cand_c3_sr:
        cand_c3_sr.sort(key=lambda x: (-x[0], x[1]))
        du, sd, ts = cand_c3_sr[0]
        cases["case3_s4_cancel_keep_or_take"] = {
            "found": True,
            "sub_type": "S4_CANCEL_OR_HOLD_SELF_USE",
            "selection_rule": "dynamic_full SELLER_RETURN 中 S4 保留/撤单自用且 S4−S2 净效用差最大的样本",
            "master_seed": sd,
            "target_agent": ts,
            "diff_fen": du,
            "s4_replay": _replay_case(market_mode="DYNAMIC", shock="SELLER_RETURN", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=ts, target_strategy="S4"),
            "s2_replay": _replay_case(market_mode="DYNAMIC", shock="SELLER_RETURN", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=ts, target_strategy="S2"),
        }
    elif cand_c3_take:
        cand_c3_take.sort(key=lambda x: (-x[0], x[1]))
        du, sd, ts = cand_c3_take[0]
        cases["case3_s4_cancel_keep_or_take"] = {
            "found": True,
            "sub_type": "S4_ACTIVE_TAKE_BID",
            "selection_rule": "dynamic_full BASE 中 S4 主动触价成交而 S2 滞销且 S4−S2 净效用差最大的样本",
            "master_seed": sd,
            "target_agent": ts,
            "diff_fen": du,
            "s4_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=ts, target_strategy="S4"),
            "s2_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=ts, target_strategy="S2"),
        }
    else:
        cases["case3_s4_cancel_keep_or_take"] = {"found": False, "note": "未检出符合条件的 S4 案例"}

    # Also add Case 3b (S4 active take vs S3 wait difference in val if available!)
    cand_c3b = []
    for sd in range(3001, 3121):
        rk_s4 = f"BASE__s{sd}__SS_S4"
        rk_s3 = f"BASE__s{sd}__SS_S3"
        ts = v_runs[rk_s4]["target_seller_id"]
        du = int(v_agents[(rk_s4, ts)]["net_utility_fen"]) - int(v_agents[(rk_s3, ts)]["net_utility_fen"])
        if du != 0:
            cand_c3b.append((abs(du), du, sd, ts))
    if cand_c3b:
        cand_c3b.sort(key=lambda x: (-x[0], x[2]))
        _, du, sd, ts = cand_c3b[0]
        cases["case3b_s4_vs_s3_difference"] = {
            "found": True,
            "selection_rule": "dynamic_val_3001_3120 BASE 中 |S4−S3| 最大的卖方决策差异样本",
            "master_seed": sd,
            "target_agent": ts,
            "diff_fen": du,
            "s4_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=ts, target_strategy="S4"),
            "s3_replay": _replay_case(market_mode="DYNAMIC", shock="BASE", seed=sd, bg_buyer="B2", bg_seller="S2", target_agent=ts, target_strategy="S3"),
        }

    # Case 4: SLOW_DELIVERY retry resulting in buyer replacement (different buyer on retry!)
    cand_c4 = []
    for sd in range(1001, 1031):
        rk = f"SLOW_DELIVERY__s{sd}__REF_B2_S2"
        by_lot: dict[str, list[dict[str, str]]] = defaultdict(list)
        for tx in f_trades_by_rk[rk]:
            by_lot[tx["lot_id"]].append(tx)
        for lid, al in by_lot.items():
            al.sort(key=lambda x: (int(x["locked_at_s"]), x["settlement_id"]))
            if len(al) >= 2 and al[0]["status"] != "SETTLED":
                win = next((x for x in al if x["status"] == "SETTLED"), None)
                if win is not None and win["buyer_user_id"] != al[0]["buyer_user_id"]:
                    cand_c4.append((sd, lid, al[0]["buyer_user_id"], win["buyer_user_id"], al[0]["failure_code"]))
    if cand_c4:
        sd, lid, orig_b, new_b, fcode = cand_c4[0]
        rep = _replay_case(market_mode="DYNAMIC", shock="SLOW_DELIVERY", seed=sd, bg_buyer="B2", bg_seller="S2")
        lot_trades = [t for t in rep["trades"] if t["lot_id"] == lid]
        lot_row = next(l for l in rep["lots"] if l["lot_id"] == lid)
        cases["case4_slow_delivery_retry_replaced_buyer"] = {
            "found": True,
            "selection_rule": "dynamic_full SLOW_DELIVERY 参考市场 REF_B2_S2 中首个交割失败后重试并换人成功的批次",
            "master_seed": sd,
            "lot_id": lid,
            "first_failure_code": fcode,
            "original_buyer_id": orig_b,
            "replacement_buyer_id": new_b,
            "input_digest": rep["input_digest"],
            "lot_conservation": lot_row,
            "lot_attempts": lot_trades,
        }
    else:
        cases["case4_slow_delivery_retry_replaced_buyer"] = {"found": False, "note": "DYNAMIC SLOW_DELIVERY 中未出现换人重试成功批次"}

    return cases


def main() -> int:
    parser = argparse.ArgumentParser(description="Deep Section 5 research analysis for TokenX v0.4.0 8-batch suite")
    parser.add_argument("--suite-root", required=True, help="Root directory containing all 8 verified v0.4.0 batches")
    parser.add_argument("--out-dir", required=True, help="Output directory for research JSON/CSV summaries")
    args = parser.parse_args()

    suite_root = Path(args.suite_root)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. LEGACY 2,772-run analysis
    legacy_report = _analyze_legacy_compat(suite_root)

    # 2. DYNAMIC Validation Set (3001..3120, n=120, 2,040 runs)
    val_dir = suite_root / "dynamic_val_3001_3120"
    val_sum = json.loads((val_dir / "summary.json").read_text(encoding="utf-8"))
    val_runs = _read_csv(val_dir / "runs.csv")
    val_agents = _read_csv(val_dir / "agents.csv")
    val_lots = _read_csv(val_dir / "lots.csv")
    val_trades = _read_csv(val_dir / "trades.csv")
    val_mds = _read_csv(val_dir / "markdown_events.csv")
    val_intra = _read_csv(val_dir / "intraday_15m.csv")

    val_runs_map = {r["run_key"]: r for r in val_runs}
    val_agent_map = {(a["run_key"], a["agent_id"]): a for a in val_agents}
    val_lots_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for l in val_lots:
        val_lots_by_rk[l["run_key"]].append(l)
    val_trades_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in val_trades:
        val_trades_by_rk[t["run_key"]].append(t)
    val_md_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for m in val_mds:
        val_md_by_rk[m["run_key"]].append(m)

    val_seeds = list(range(3001, 3121))
    # Role heterogeneity + direct group-difference test across ALL buyer comparisons on val!
    val_role_het: dict[str, Any] = {}
    for cid, arm_a, arm_b in (
        ("SB_B4_minus_B2", "SB_B4", "REF_B2_S2"),
        ("SB_B4_minus_B1_4H", "SB_B4", "SB_B1_4H"),
        ("SB_B4_minus_B3", "SB_B4", "SB_B3"),
        ("SB_B4_minus_B3_SHORT", "SB_B4", "SB_B3_SHORT"),
        ("SB_B4_minus_B4_STATIC", "SB_B4", "SB_B4_STATIC"),
        ("SB_B4_minus_B4_2H", "SB_B4", "SB_B4_2H"),
        ("SB_B2_minus_B1_4H", "REF_B2_S2", "SB_B1_4H"),
    ):
        reg_diffs, rush_diffs = [], []
        for sd in val_seeds:
            tb = val_runs_map[f"BASE__s{sd}__SB_B4"]["target_buyer_id"]
            aa = val_agent_map[(f"BASE__s{sd}__{arm_a}", tb)]
            ab = val_agent_map[(f"BASE__s{sd}__{arm_b}", tb)]
            du = int(aa["net_utility_fen"]) - int(ab["net_utility_fen"])
            if aa["role"] == "WEEKLY_REGULAR_BUYER":
                reg_diffs.append(du)
            else:
                rush_diffs.append(du)
        val_role_het[cid] = {
            "REGULAR": _boot10k(reg_diffs),
            "RUSH": _boot10k(rush_diffs),
            "RUSH_minus_REGULAR_direct": _group_diff_boot10k(rush_diffs, reg_diffs),
        }

    # Conditional post-trade splits (B4 vs B2, B4 vs B1_4H, B4 vs B4_STATIC)
    val_cond_splits = {
        "SB_B4_vs_B2": _conditional_post_trade_split(seeds=val_seeds, shock="BASE", arm_a="SB_B4", arm_b="REF_B2_S2", runs_map=val_runs_map, agent_map=val_agent_map, trades_by_rk=val_trades_by_rk),
        "SB_B4_vs_B1_4H": _conditional_post_trade_split(seeds=val_seeds, shock="BASE", arm_a="SB_B4", arm_b="SB_B1_4H", runs_map=val_runs_map, agent_map=val_agent_map, trades_by_rk=val_trades_by_rk),
        "SB_B4_vs_B4_STATIC": _conditional_post_trade_split(seeds=val_seeds, shock="BASE", arm_a="SB_B4", arm_b="SB_B4_STATIC", runs_map=val_runs_map, agent_map=val_agent_map, trades_by_rk=val_trades_by_rk),
    }

    # Seller funnels on validation set
    val_seller_funnels = {
        code: _seller_funnel(seeds=val_seeds, shock="BASE", arm=arm, runs_map=val_runs_map, agent_map=val_agent_map, trades_by_rk=val_trades_by_rk, md_by_rk=val_md_by_rk)
        for code, arm in (("S2", "REF_B2_S2"), ("S2_D60", "SS_S2_D60"), ("S3", "SS_S3"), ("S4", "SS_S4"), ("S4_NOBOOK", "SS_S4_NOBOOK"))
    }

    # Same-world same-lot paired analysis on validation set
    val_same_lot = {
        "MW_B4_S4_vs_REF_B2_S2": _same_lot_paired_analysis(seeds=val_seeds, shock="BASE", arm_a="MW_B4_S4", arm_b="REF_B2_S2", lots_by_rk=val_lots_by_rk, trades_by_rk=val_trades_by_rk),
        "MW_B4_S2_vs_REF_B2_S2": _same_lot_paired_analysis(seeds=val_seeds, shock="BASE", arm_a="MW_B4_S2", arm_b="REF_B2_S2", lots_by_rk=val_lots_by_rk, trades_by_rk=val_trades_by_rk),
        "MW_B2_S4_vs_REF_B2_S2": _same_lot_paired_analysis(seeds=val_seeds, shock="BASE", arm_a="MW_B2_S4", arm_b="REF_B2_S2", lots_by_rk=val_lots_by_rk, trades_by_rk=val_trades_by_rk),
    }

    # Two-sided buyer/seller decomposition of W44 - W42 - W24 + W22
    inter_b, inter_s, inter_w = [], [], []
    for sd in val_seeds:
        r44 = val_runs_map[f"BASE__s{sd}__MW_B4_S4"]
        r42 = val_runs_map[f"BASE__s{sd}__MW_B4_S2"]
        r24 = val_runs_map[f"BASE__s{sd}__MW_B2_S4"]
        r22 = val_runs_map[f"BASE__s{sd}__REF_B2_S2"]
        inter_b.append(int(r44["buyer_utility_sum_fen"]) - int(r42["buyer_utility_sum_fen"]) - int(r24["buyer_utility_sum_fen"]) + int(r22["buyer_utility_sum_fen"]))
        inter_s.append(int(r44["seller_utility_sum_fen"]) - int(r42["seller_utility_sum_fen"]) - int(r24["seller_utility_sum_fen"]) + int(r22["seller_utility_sum_fen"]))
        inter_w.append(int(r44["welfare_fen"]) - int(r42["welfare_fen"]) - int(r24["welfare_fen"]) + int(r22["welfare_fen"]))

    # Intraday 15m summary on val REF_B2_S2 & MW_B4_S4 (averaged over 120 seeds across 36 bins)
    intraday_summary: dict[str, list[dict[str, Any]]] = {}
    for arm in ("REF_B2_S2", "MW_B4_S4"):
        by_bin: dict[int, list[dict[str, str]]] = defaultdict(list)
        for row in val_intra:
            if row["arm_id"] == arm:
                by_bin[int(row["bin_index"])].append(row)
        arr = []
        for bi in range(36):
            br = by_bin.get(bi, [])
            m = len(br) or 1
            spreads = [int(x["best_compatible_spread_fen"]) for x in br if x["best_compatible_spread_fen"] not in ("", "None")]
            arr.append({
                "bin_index": bi,
                "offset_min": f"{bi * 15}-{(bi + 1) * 15}m",
                "mean_new_entries": round(sum(int(x["new_entries"]) for x in br) / m, 2),
                "mean_active_buyers": round(sum(int(x["active_buyers"]) for x in br) / m, 2),
                "mean_active_sellers": round(sum(int(x["active_sellers"]) for x in br) / m, 2),
                "mean_sellable_lots": round(sum(int(x["sellable_lots"]) for x in br) / m, 2),
                "mean_locks": round(sum(int(x["locks"]) for x in br) / m, 3),
                "mean_settled": round(sum(int(x["settled"]) for x in br) / m, 3),
                "mean_opp_crossed": round(sum(int(x["opp_crossed_locked"]) for x in br) / m, 3),
                "mean_opp_price_not_crossing": round(sum(int(x["opp_price_not_crossing"]) for x in br) / m, 3),
                "mean_opp_term_incompat": round(sum(int(x["opp_term_incompatible"]) for x in br) / m, 3),
                "mean_opp_one_sided": round(sum(int(x["opp_one_sided_only"]) for x in br) / m, 3),
                "mean_cancels_reprices": round(sum(int(x["cancels_reprices"]) for x in br) / m, 3),
                "mean_best_spread_fen": round(sum(spreads) / len(spreads), 1) if spreads else None,
            })
        intraday_summary[arm] = arr

    # 3. DYNAMIC 5-Shock Matrix (1001..1030, n=30 x 5 shocks x 17 arms = 2,550 runs)
    dfull_dir = suite_root / "dynamic_full_1001_1030"
    dfull_sum = json.loads((dfull_dir / "summary.json").read_text(encoding="utf-8"))
    dfull_runs = _read_csv(dfull_dir / "runs.csv")
    dfull_trades = _read_csv(dfull_dir / "trades.csv")
    dfull_sw = _read_csv(dfull_dir / "shock_windows.csv")

    dyn_slow_4way = _compute_4way_dsr_and_retry(dfull_runs, dfull_trades, shock="SLOW_DELIVERY", arm="REF_B2_S2")
    dyn_slow_4way_b4s4 = _compute_4way_dsr_and_retry(dfull_runs, dfull_trades, shock="SLOW_DELIVERY", arm="MW_B4_S4")
    dyn_slow_paths = _compute_path_changes(dfull_trades, shock_a="SLOW_DELIVERY", shock_b="BASE", arm="REF_B2_S2", seeds=list(range(1001, 1031)))

    # Aggregate shock_windows.csv across 30 seeds per shock & arm (REF_B2_S2 and MW_B4_S4)
    shock_win_agg: dict[str, dict[str, Any]] = {}
    for sh in ("DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"):
        shock_win_agg[sh] = {}
        for arm in ("REF_B2_S2", "MW_B4_S4"):
            sub_sw = [x for x in dfull_sw if x["shock_name"] == sh and x["arm_id"] == arm]
            by_sc_ph: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
            for row in sub_sw:
                by_sc_ph[(row["scope"], row["phase"])].append(row)
            arm_out: dict[str, Any] = {}
            for (sc, ph), rows in sorted(by_sc_ph.items()):
                tot_opps: Counter[str] = Counter()
                tot_acts: Counter[str] = Counter()
                for rr in rows:
                    for k, v in json.loads(rr["opportunities_json"]).items():
                        tot_opps[k] += int(v)
                    for k, v in json.loads(rr["order_actions_json"]).items():
                        tot_acts[k] += int(v)
                arm_out[f"{sc}__{ph}"] = {
                    "n_worlds": len(rows),
                    "total_locks": sum(int(x["locks"]) for x in rows),
                    "total_settled": sum(int(x["settled"]) for x in rows),
                    "total_failed": sum(int(x["delivery_failed"]) for x in rows),
                    "repricing_testable_worlds": sum(1 for x in rows if x["repricing_testable"] == "True"),
                    "order_actions": dict(tot_acts),
                    "opportunities": dict(tot_opps),
                }
            shock_win_agg[sh][arm] = arm_out

    # 4. Automatic selection & full replay of >=4 concrete reproducible cases
    cases = _select_and_replay_cases(val_dir, dfull_dir)

    full_research = {
        "engine_version": "0.4.0",
        "code_fingerprint": val_sum["code_fingerprint"],
        "suite_root": str(suite_root),
        "legacy_compat": legacy_report,
        "dynamic_validation_3001_3120": {
            "n_seeds": 120,
            "completed_runs": val_sum["completed_runs"],
            "primary_test_b4_vs_b2_base": val_sum["primary_test_b4_vs_b2_base"],
            "primary_decomposition_b4_vs_b2": {
                k: v for k, v in val_sum["primary_decomposition_b4_vs_b2"].items() if k != "per_seed"
            },
            "single_buyer": val_sum["single_buyer_by_shock"]["BASE"],
            "single_seller": val_sum["single_seller_by_shock"]["BASE"],
            "market_wide": val_sum["market_wide_by_shock"]["BASE"],
            "paired_comparisons": val_sum["paired_comparisons_by_shock"]["BASE"],
            "externalities": val_sum["externalities_by_shock"]["BASE"],
            "two_sided_interaction_decomposition": {
                "welfare_W44_W42_W24_W22": _boot10k(inter_w),
                "buyer_sum_interaction": _boot10k(inter_b),
                "seller_sum_interaction": _boot10k(inter_s),
            },
            "role_heterogeneity": val_role_het,
            "conditional_post_trade_splits": val_cond_splits,
            "seller_funnels": val_seller_funnels,
            "same_lot_paired": val_same_lot,
            "intraday_15m_summary": intraday_summary,
        },
        "dynamic_full_5shocks_1001_1030": {
            "n_seeds": 30,
            "completed_runs": dfull_sum["completed_runs"],
            "single_buyer_by_shock": dfull_sum["single_buyer_by_shock"],
            "single_seller_by_shock": dfull_sum["single_seller_by_shock"],
            "market_wide_by_shock": dfull_sum["market_wide_by_shock"],
            "paired_comparisons_by_shock": dfull_sum["paired_comparisons_by_shock"],
            "externalities_by_shock": dfull_sum["externalities_by_shock"],
            "shock_vs_base_did": dfull_sum["shock_vs_base_did"],
            "slow_delivery_4way_ref": dyn_slow_4way,
            "slow_delivery_4way_b4s4": dyn_slow_4way_b4s4,
            "slow_delivery_path_changes": dyn_slow_paths,
            "shock_window_activity_summary": shock_win_agg,
        },
        "reproducible_cases": cases,
    }

    (out_dir / "v04_research_summary.json").write_text(json.dumps(full_research, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "reproducible_cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")

    # Export clean CSV for intraday 15m comparison
    with (out_dir / "val_intraday_15m_summary.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=[
                "arm_id", "bin_index", "offset_min", "mean_new_entries", "mean_active_buyers", "mean_active_sellers",
                "mean_sellable_lots", "mean_locks", "mean_settled", "mean_opp_crossed",
                "mean_opp_price_not_crossing", "mean_opp_term_incompat", "mean_opp_one_sided",
                "mean_cancels_reprices", "mean_best_spread_fen",
            ],
        )
        w.writeheader()
        for arm_id, rows in intraday_summary.items():
            for rr in rows:
                w.writerow({"arm_id": arm_id, **rr})

    print(f"[analyze_v04_research] DONE -> {out_dir}")
    pt = val_sum["primary_test_b4_vs_b2_base"]
    print(f"  PRIMARY (DYNAMIC val n=120) B4-B2: mean={pt['mean']:+.2f} median={pt['median']:+.2f} P10={pt['p10']} 95%CI=[{pt['ci95_low']}, {pt['ci95_high']}] W/T/L={pt['win_count']}/{pt['tie_count']}/{pt['loss_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
