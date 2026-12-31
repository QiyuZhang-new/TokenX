#!/usr/bin/env python3
"""Reproducible Section 五 research diagnostics, 30-run 4h robustness check, and v0.3.1-vs-v0.3.2 diff."""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from tokenx.c2c.clock import format_beijing_display
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import paired_bootstrap_summary, select_target_agents
from tokenx.c2c.sim.rng import ENGINE_VERSION, atomic_write_text, compute_code_fingerprint, derive_seed
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    atomic_write_text(path, buf.getvalue())


def _supp_bootstrap_10k(vals: list[int | float]) -> dict[str, Any]:
    """Supplementary 10,000-resample paired bootstrap: random.Random(20261231), sorted indices 250 and 9750."""
    n = len(vals)
    if n == 0:
        return {
            "n_seeds": 0,
            "mean": None,
            "median": None,
            "ci95_low": None,
            "ci95_high": None,
            "ci_crosses_zero": None,
            "method": "random.Random(20261231), 10000 resamples, sorted[250] & sorted[9750]",
        }
    sv = sorted(vals)
    mid = n // 2
    med = float(sv[mid]) if n % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0
    rng = random.Random(20261231)
    means: list[float] = []
    for _ in range(10000):
        s = 0.0
        for _ in range(n):
            s += vals[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    lo = round(means[250], 2)
    hi = round(means[9750], 2)
    return {
        "n_seeds": n,
        "mean": round(sum(vals) / n, 2),
        "median": round(med, 2),
        "ci95_low": lo,
        "ci95_high": hi,
        "ci_crosses_zero": (lo <= 0.0 <= hi),
        "wins": sum(1 for v in vals if v > 0),
        "ties": sum(1 for v in vals if v == 0),
        "losses": sum(1 for v in vals if v < 0),
        "method": "random.Random(20261231), 10000 resamples, sorted[250] & sorted[9750]",
    }


def _run_one_b1_4h(args: tuple[int, dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
    seed, cfg, params = args
    bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=seed, config=cfg)
    tb, _ = select_target_agents("standard", seed, cfg)
    strategies: dict[str, Any] = {}
    for a in bp.agents:
        if a.agent_id == tb:
            # 4h anchor (14400s), keeping min 2h (7200s); original strategy_params_v1.json untouched!
            strategies[a.agent_id] = build_strategy("B1", overrides={"grid_seconds": [7200, 14400]})
        else:
            strategies[a.agent_id] = build_strategy("B2" if a.side == "BUYER" else "S2")

    with tempfile.TemporaryDirectory(prefix="tx_rob4h_") as td:
        eng = SimulationEngine(
            db_path=Path(td) / "sim.db",
            blueprint=bp,
            strategies=strategies,
            strategy_params=params,
            record_snapshots=False,
        )
        try:
            summ = eng.run_to_end()
        finally:
            eng.close()

    ag = next(a for a in summ["agents"] if a["agent_id"] == tb)
    trs = [t for t in summ["trades"] if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
    return {
        "master_seed": seed,
        "agent_id": tb,
        "input_digest": summ["input_digest"],
        "result_digest": summ["result_digest"],
        "welfare_fen": summ["welfare_fen"],
        "conservation_ok": summ["conservation_ok"],
        "welfare_identity_ok": summ["welfare_identity_ok"],
        "early_entry_violation_count": summ["early_entry_violation_count"],
        "b1_4h_agent": ag,
        "b1_4h_settled_trades": trs,
    }


def _term_bucket(hours_str: str | float) -> str:
    h = int(round(float(hours_str)))
    return f"{h}h"


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate v0.3.2 Section 五 research diagnostics & 4h robustness check")
    parser.add_argument("--primary", required=True, help="Path to verified v0.3.2 primary batch")
    parser.add_argument("--full", required=True, help="Path to verified v0.3.2 full batch")
    parser.add_argument("--robustness-out", required=True, help="Dedicated output dir for isolated 30-run 4h robustness check")
    parser.add_argument("--out-dir", required=True, help="Output dir for research diagnostics JSON/CSVs")
    parser.add_argument("--v031-full", default="", help="Optional read-only path to v0.3.1 full batch for diff analysis")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    p_dir = Path(args.primary)
    f_dir = Path(args.full)
    rob_dir = Path(args.robustness_out)
    out_dir = Path(args.out_dir)
    rob_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    f_manifest = json.loads((f_dir / "manifest.json").read_text(encoding="utf-8"))
    f_summary = json.loads((f_dir / "summary.json").read_text(encoding="utf-8"))
    p_summary = json.loads((p_dir / "summary.json").read_text(encoding="utf-8"))

    f_runs = _read_csv(f_dir / "runs.csv")
    f_agents = _read_csv(f_dir / "agents.csv")
    f_lots = _read_csv(f_dir / "lots.csv")
    f_trades = _read_csv(f_dir / "trades.csv")
    f_mds = _read_csv(f_dir / "markdown_events.csv")

    runs_by_key = {r["run_key"]: r for r in f_runs}
    agents_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    agent_map: dict[tuple[str, str], dict[str, str]] = {}
    for a in f_agents:
        agents_by_run[a["run_key"]].append(a)
        agent_map[(a["run_key"], a["agent_id"])] = a

    trades_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in f_trades:
        trades_by_run[t["run_key"]].append(t)

    lots_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    for l in f_lots:
        lots_by_run[l["run_key"]].append(l)

    mds_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    for m in f_mds:
        mds_by_run[m["run_key"]].append(m)

    seeds = list(range(1001, 1031))
    cfg = load_scenarios_config()
    params = load_strategy_params()

    # =========================================================================
    # 1. Primary 30-seed detail + exact decomposition + post-hoc 4-group split
    # =========================================================================
    primary_rows: list[dict[str, Any]] = []
    for sd in seeds:
        tb, _ = select_target_agents("standard", sd, cfg)
        rk2 = f"BASE__s{sd}__REF_B2_S2"
        rk1 = f"BASE__s{sd}__SB_B1"
        a2 = agent_map[(rk2, tb)]
        a1 = agent_map[(rk1, tb)]
        t2s = [t for t in trades_by_run[rk2] if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]
        t1s = [t for t in trades_by_run[rk1] if t["buyer_user_id"] == tb and t["status"] == "SETTLED"]

        u2, u1 = int(a2["net_utility_fen"]), int(a1["net_utility_fen"])
        diff = u2 - u1
        cash_sav = int(a2["cash_delta_fen"]) - int(a1["cash_delta_fen"])
        fric_sav = -(int(a2["friction_fen"]) - int(a1["friction_fen"]))
        tv_delta = int(a2["completed_task_value_fen"]) - int(a1["completed_task_value_fen"])
        assert cash_sav + fric_sav + tv_delta == diff

        b2_bought = len(t2s) > 0
        b1_bought = len(t1s) > 0
        if b2_bought and b1_bought:
            grp = "both_bought"
        elif b1_bought and not b2_bought:
            grp = "only_b1_bought"
        elif b2_bought and not b1_bought:
            grp = "only_b2_bought"
        else:
            grp = "neither_bought"

        b2_paid = sum(int(t["actual_paid_fen"]) for t in t2s)
        b1_paid = sum(int(t["actual_paid_fen"]) for t in t1s)
        primary_rows.append(
            {
                "master_seed": sd,
                "agent_id": tb,
                "role": a2["role"],
                "subgroup": grp,
                "b2_utility_fen": u2,
                "b1_utility_fen": u1,
                "diff_fen": diff,
                "cash_payment_saving_fen": cash_sav,
                "friction_saving_fen": fric_sav,
                "task_value_delta_fen": tv_delta,
                "extra_tasks": int(a2["tasks_completed"]) - int(a1["tasks_completed"]),
                "b2_settled": len(t2s),
                "b1_settled": len(t1s),
                "b2_paid_fen": b2_paid,
                "b1_paid_fen": b1_paid,
                "b2_term_h": t2s[0]["initial_term_hours"] if t2s else "",
                "b1_term_h": t1s[0]["initial_term_hours"] if t1s else "",
                "b2_eff_r_s": int(t2s[0]["effective_remaining_s"]) if t2s else "",
                "b1_eff_r_s": int(t1s[0]["effective_remaining_s"]) if t1s else "",
                "b2_task_value_fen": int(a2["completed_task_value_fen"]),
                "b1_task_value_fen": int(a1["completed_task_value_fen"]),
                "b2_expired_bp": int(a2["expired_units"]),
                "b1_expired_bp": int(a1["expired_units"]),
            }
        )

    _write_csv(out_dir / "primary_30_pairs_detail.csv", list(primary_rows[0].keys()), primary_rows)

    cond_rows: list[dict[str, Any]] = []
    cond_summary: dict[str, Any] = {}
    for grp in ("both_bought", "only_b1_bought", "only_b2_bought", "neither_bought"):
        sub = [r for r in primary_rows if r["subgroup"] == grp]
        k = len(sub)
        if k == 0:
            rec = {
                "subgroup": grp,
                "n": 0,
                "mean_diff_fen": None,
                "wins": 0,
                "ties": 0,
                "losses": 0,
                "weighted_contribution_fen": 0.0,
                "mean_b2_minus_b1_paid_fen": None,
                "mean_cash_saving_fen": None,
                "mean_task_value_delta_fen": None,
                "mean_extra_tasks": None,
            }
        else:
            diffs = [r["diff_fen"] for r in sub]
            rec = {
                "subgroup": grp,
                "n": k,
                "mean_diff_fen": round(sum(diffs) / k, 2),
                "wins": sum(1 for d in diffs if d > 0),
                "ties": sum(1 for d in diffs if d == 0),
                "losses": sum(1 for d in diffs if d < 0),
                "weighted_contribution_fen": round(sum(diffs) / 30.0, 2),
                "mean_b2_minus_b1_paid_fen": round(sum(r["b2_paid_fen"] - r["b1_paid_fen"] for r in sub) / k, 2),
                "mean_cash_saving_fen": round(sum(r["cash_payment_saving_fen"] for r in sub) / k, 2),
                "mean_task_value_delta_fen": round(sum(r["task_value_delta_fen"] for r in sub) / k, 2),
                "mean_extra_tasks": round(sum(r["extra_tasks"] for r in sub) / k, 2),
                "b1_losses_avoided": sum(1 for r in sub if r["b1_utility_fen"] < 0) if grp == "only_b1_bought" else None,
                "b1_profits_missed": sum(1 for r in sub if r["b1_utility_fen"] > 0) if grp == "only_b1_bought" else None,
            }
        cond_rows.append(rec)
        cond_summary[grp] = rec
    _write_csv(out_dir / "primary_conditional_subgroups.csv", list(cond_rows[0].keys()), cond_rows)

    primary_10k = _supp_bootstrap_10k([r["diff_fen"] for r in primary_rows])

    # =========================================================================
    # 2. Single-buyer switch externality (REF_B2_S2 vs SB_B1, BASE 1001..1030)
    # =========================================================================
    ext_rows: list[dict[str, Any]] = []
    for sd in seeds:
        tb, _ = select_target_agents("standard", sd, cfg)
        rk2 = f"BASE__s{sd}__REF_B2_S2"
        rk1 = f"BASE__s{sd}__SB_B1"
        r2, r1 = runs_by_key[rk2], runs_by_key[rk1]
        al2 = {a["agent_id"]: a for a in agents_by_run[rk2]}
        al1 = {a["agent_id"]: a for a in agents_by_run[rk1]}

        du_target = int(al2[tb]["net_utility_fen"]) - int(al1[tb]["net_utility_fen"])
        du_other_buyers = sum(
            int(al2[aid]["net_utility_fen"]) - int(al1[aid]["net_utility_fen"])
            for aid, a in al2.items()
            if a["side"] == "BUYER" and aid != tb
        )
        du_sellers = sum(
            int(al2[aid]["net_utility_fen"]) - int(al1[aid]["net_utility_fen"])
            for aid, a in al2.items()
            if a["side"] == "SELLER"
        )
        dw = int(r2["welfare_fen"]) - int(r1["welfare_fen"])
        assert du_target + du_other_buyers + du_sellers == dw, f"Externality identity failed on seed={sd}"
        dtasks = int(r2["tasks_completed"]) - int(r1["tasks_completed"])
        ext_rows.append(
            {
                "master_seed": sd,
                "target_buyer": tb,
                "target_buyer_delta_u_fen": du_target,
                "other_11_buyers_delta_u_fen": du_other_buyers,
                "all_12_sellers_delta_u_fen": du_sellers,
                "delta_w_fen": dw,
                "delta_tasks": dtasks,
            }
        )
    _write_csv(out_dir / "single_buyer_externality_30.csv", list(ext_rows[0].keys()), ext_rows)
    ext_summary = {
        "n_seeds": len(ext_rows),
        "target_buyer_delta_u": _supp_bootstrap_10k([r["target_buyer_delta_u_fen"] for r in ext_rows]),
        "other_11_buyers_delta_u": _supp_bootstrap_10k([r["other_11_buyers_delta_u_fen"] for r in ext_rows]),
        "all_12_sellers_delta_u": _supp_bootstrap_10k([r["all_12_sellers_delta_u_fen"] for r in ext_rows]),
        "delta_w": _supp_bootstrap_10k([r["delta_w_fen"] for r in ext_rows]),
        "delta_tasks": _supp_bootstrap_10k([r["delta_tasks"] for r in ext_rows]),
    }

    # =========================================================================
    # 3. Isolated 30-run 4h-anchor robustness check (NOT mixed into 14 arms!)
    # =========================================================================
    t_rob = time.perf_counter()
    rob_results: dict[int, dict[str, Any]] = {}
    with ProcessPoolExecutor(max_workers=max(1, min(args.workers, 12))) as ex:
        futs = [ex.submit(_run_one_b1_4h, (sd, cfg, params)) for sd in seeds]
        for fut in as_completed(futs):
            res = fut.result()
            rob_results[res["master_seed"]] = res
    rob_elapsed = round(time.perf_counter() - t_rob, 3)

    rob_rows: list[dict[str, Any]] = []
    rob_pairs_for_2k: list[dict[str, Any]] = []
    for sd in seeds:
        rr = rob_results[sd]
        tb = rr["agent_id"]
        rk2 = f"BASE__s{sd}__REF_B2_S2"
        r2 = runs_by_key[rk2]
        assert rr["input_digest"] == r2["input_digest"], f"4h robustness world mismatch on seed={sd}"
        assert rr["conservation_ok"] and rr["welfare_identity_ok"] and rr["early_entry_violation_count"] == 0
        a2 = agent_map[(rk2, tb)]
        a1_4h = rr["b1_4h_agent"]
        u2 = int(a2["net_utility_fen"])
        u1_4h = int(a1_4h["net_utility_fen"])
        diff_4h = u2 - u1_4h
        cash_sav = int(a2["cash_delta_fen"]) - int(a1_4h["cash_delta_fen"])
        fric_sav = -(int(a2["friction_fen"]) - int(a1_4h["friction_fen"]))
        tv_delta = int(a2["completed_task_value_fen"]) - int(a1_4h["completed_task_value_fen"])
        assert cash_sav + fric_sav + tv_delta == diff_4h
        rob_rows.append(
            {
                "master_seed": sd,
                "agent_id": tb,
                "role": a2["role"],
                "b2_utility_fen": u2,
                "b1_4h_utility_fen": u1_4h,
                "diff_fen": diff_4h,
                "cash_payment_saving_fen": cash_sav,
                "friction_saving_fen": fric_sav,
                "task_value_delta_fen": tv_delta,
                "extra_tasks": int(a2["tasks_completed"]) - int(a1_4h["tasks_completed"]),
                "b1_4h_settled_buys": int(a1_4h["settled_buys"]),
                "b1_4h_term_h": rr["b1_4h_settled_trades"][0]["initial_term_hours"] if rr["b1_4h_settled_trades"] else "",
                "b1_4h_expired_bp": int(a1_4h["expired_units"]),
                "input_digest": rr["input_digest"],
                "result_digest": rr["result_digest"],
            }
        )
        rob_pairs_for_2k.append(
            {
                "master_seed": sd,
                "agent_id": tb,
                "a_utility_fen": u2,
                "b_utility_fen": u1_4h,
                "diff_fen": diff_4h,
            }
        )

    rob_bs_2k = paired_bootstrap_summary(
        rob_pairs_for_2k,
        n_resamples=2000,
        bootstrap_seed=derive_seed(20261231, "BASE", "SB_B2_minus_B1_4H"),
    )
    rob_bs_10k = _supp_bootstrap_10k([r["diff_fen"] for r in rob_rows])
    rob_manifest = {
        "purpose": "Isolated 30-run robustness check: target buyer B1 with 4h anchor (grid_seconds=[7200,14400]) vs official v0.3.2 REF_B2_S2",
        "excluded_from_official_2262_and_14_arms": True,
        "engine_version": ENGINE_VERSION,
        "code_fingerprint": compute_code_fingerprint(),
        "preset": "standard",
        "shock": "BASE",
        "seeds": seeds,
        "target_buyer_override": {"strategy": "B1", "overrides": {"grid_seconds": [7200, 14400]}},
        "background_strategies": {"buyer": "B2", "seller": "S2"},
        "runs_completed": len(rob_rows),
        "elapsed_s": rob_elapsed,
        "bootstrap_2000": rob_bs_2k,
        "bootstrap_10000": rob_bs_10k,
        "mean_b1_4h_utility_fen": round(sum(r["b1_4h_utility_fen"] for r in rob_rows) / 30.0, 2),
        "mean_b2_utility_fen": round(sum(r["b2_utility_fen"] for r in rob_rows) / 30.0, 2),
        "mean_cash_saving_fen": round(sum(r["cash_payment_saving_fen"] for r in rob_rows) / 30.0, 2),
        "mean_friction_saving_fen": round(sum(r["friction_saving_fen"] for r in rob_rows) / 30.0, 2),
        "mean_task_value_delta_fen": round(sum(r["task_value_delta_fen"] for r in rob_rows) / 30.0, 2),
    }
    _write_csv(rob_dir / "robustness_b1_4h_30.csv", list(rob_rows[0].keys()), rob_rows)
    atomic_write_text(rob_dir / "summary.json", json.dumps(rob_manifest, ensure_ascii=False, indent=2))
    _write_csv(out_dir / "robustness_b1_4h_30.csv", list(rob_rows[0].keys()), rob_rows)

    # =========================================================================
    # 4. Market-wide 3h/5h/9h settled package analysis & lot-set comparison
    #    Computed for ALL (WEEKLY+FIXED), WEEKLY-only (bp), and FIXED-only (点)
    # =========================================================================
    mw_arm_map = [
        ("B1+S1", "MW_B1_S1"),
        ("B2+S1", "MW_B2_S1"),
        ("B2+S2", "REF_B2_S2"),
        ("B3+S2", "MW_B3_S2"),
        ("B3+S3", "MW_B3_S3"),
    ]
    pkg_rows: list[dict[str, Any]] = []
    settled_lot_sets_all: dict[tuple[str, str], set[tuple[str, int, str]]] = defaultdict(set)
    settled_lot_sets_weekly: dict[tuple[str, str], set[tuple[str, int, str]]] = defaultdict(set)
    settled_lot_sets_fixed: dict[tuple[str, str], set[tuple[str, int, str]]] = defaultdict(set)
    mw_short_summary: dict[str, Any] = {}

    for combo, arm in mw_arm_map:
        by_scope_term: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
        for sd in seeds:
            rk = f"BASE__s{sd}__{arm}"
            for t in trades_by_run[rk]:
                if t["status"] == "SETTLED":
                    tbk = _term_bucket(t["initial_term_hours"])
                    ctype = t["contract_type"]
                    by_scope_term[("ALL", tbk)].append(t)
                    by_scope_term[(ctype, tbk)].append(t)
                    settled_lot_sets_all[(combo, tbk)].add(("BASE", sd, t["lot_id"]))
                    if ctype == "WEEKLY":
                        settled_lot_sets_weekly[(combo, tbk)].add(("BASE", sd, t["lot_id"]))
                    elif ctype == "FIXED":
                        settled_lot_sets_fixed[(combo, tbk)].add(("BASE", sd, t["lot_id"]))

        for scope in ("ALL", "WEEKLY", "FIXED"):
            for tbk in ("3h", "5h", "9h"):
                arr = by_scope_term.get((scope, tbk), [])
                cnt = len(arr)
                if cnt == 0:
                    rec = {
                        "shock": "BASE",
                        "combo": combo,
                        "contract_scope": scope,
                        "initial_term": tbk,
                        "settled_packages": 0,
                        "mean_paid_fen": None,
                        "mean_task_value_fen": None,
                        "mean_friction_fen": None,
                        "mean_buyer_pkg_utility_fen": None,
                        "neg_pkg_count": 0,
                        "neg_pkg_rate": None,
                        "mean_expired_units": None,
                    }
                else:
                    paids = [int(t["actual_paid_fen"]) for t in arr]
                    tvs = [int(t["buyer_task_value_fen"]) for t in arr]
                    frics = [int(t["buyer_friction_fen"]) for t in arr]
                    pkg_us = [tv - p - fr for tv, p, fr in zip(tvs, paids, frics)]
                    exps = [int(t["buyer_expired_units"]) for t in arr]
                    neg_c = sum(1 for u in pkg_us if u < 0)
                    rec = {
                        "shock": "BASE",
                        "combo": combo,
                        "contract_scope": scope,
                        "initial_term": tbk,
                        "settled_packages": cnt,
                        "mean_paid_fen": round(sum(paids) / cnt, 2),
                        "mean_task_value_fen": round(sum(tvs) / cnt, 2),
                        "mean_friction_fen": round(sum(frics) / cnt, 2),
                        "mean_buyer_pkg_utility_fen": round(sum(pkg_us) / cnt, 2),
                        "neg_pkg_count": neg_c,
                        "neg_pkg_rate": round(neg_c / cnt, 4),
                        "mean_expired_units": round(sum(exps) / cnt, 2) if scope != "ALL" else None,
                    }
                pkg_rows.append(rec)
                mw_short_summary.setdefault(scope, {}).setdefault(combo, {})[tbk] = rec

    _write_csv(out_dir / "market_wide_short_packages.csv", list(pkg_rows[0].keys()), pkg_rows)

    # Compare settled lot sets (shock, seed, lot_id) between combos!
    lot_set_comparisons = {
        "ALL": {
            "B1+S1_vs_B2+S2_5h_exact_equal": settled_lot_sets_all[("B1+S1", "5h")] == settled_lot_sets_all[("B2+S2", "5h")],
            "B1+S1_vs_B2+S2_9h_exact_equal": settled_lot_sets_all[("B1+S1", "9h")] == settled_lot_sets_all[("B2+S2", "9h")],
            "B1+S1_vs_B2+S2_5h_counts": [len(settled_lot_sets_all[("B1+S1", "5h")]), len(settled_lot_sets_all[("B2+S2", "5h")])],
            "B1+S1_vs_B2+S2_9h_counts": [len(settled_lot_sets_all[("B1+S1", "9h")]), len(settled_lot_sets_all[("B2+S2", "9h")])],
            "B1+S1_vs_B2+S2_3h_counts": [len(settled_lot_sets_all[("B1+S1", "3h")]), len(settled_lot_sets_all[("B2+S2", "3h")])],
            "B3+S3_3h_count": len(settled_lot_sets_all[("B3+S3", "3h")]),
            "B3+S3_3h_overlap_with_B1+S1": len(settled_lot_sets_all[("B3+S3", "3h")] & settled_lot_sets_all[("B1+S1", "3h")]),
            "B3+S2_3h_count": len(settled_lot_sets_all[("B3+S2", "3h")]),
        },
        "WEEKLY": {
            "B1+S1_vs_B2+S2_5h_exact_equal": settled_lot_sets_weekly[("B1+S1", "5h")] == settled_lot_sets_weekly[("B2+S2", "5h")],
            "B1+S1_vs_B2+S2_9h_exact_equal": settled_lot_sets_weekly[("B1+S1", "9h")] == settled_lot_sets_weekly[("B2+S2", "9h")],
            "B1+S1_vs_B2+S2_3h_counts": [len(settled_lot_sets_weekly[("B1+S1", "3h")]), len(settled_lot_sets_weekly[("B2+S2", "3h")])],
            "B3+S3_3h_count": len(settled_lot_sets_weekly[("B3+S3", "3h")]),
            "B3+S3_3h_overlap_with_B1+S1": len(settled_lot_sets_weekly[("B3+S3", "3h")] & settled_lot_sets_weekly[("B1+S1", "3h")]),
            "B3+S2_3h_count": len(settled_lot_sets_weekly[("B3+S2", "3h")]),
        },
        "FIXED": {
            "B1+S1_vs_B2+S2_5h_exact_equal": settled_lot_sets_fixed[("B1+S1", "5h")] == settled_lot_sets_fixed[("B2+S2", "5h")],
            "B1+S1_vs_B2+S2_9h_exact_equal": settled_lot_sets_fixed[("B1+S1", "9h")] == settled_lot_sets_fixed[("B2+S2", "9h")],
            "B1+S1_vs_B2+S2_3h_counts": [len(settled_lot_sets_fixed[("B1+S1", "3h")]), len(settled_lot_sets_fixed[("B2+S2", "3h")])],
            "B3+S3_3h_count": len(settled_lot_sets_fixed[("B3+S3", "3h")]),
            "B3+S3_3h_overlap_with_B1+S1": len(settled_lot_sets_fixed[("B3+S3", "3h")] & settled_lot_sets_fixed[("B1+S1", "3h")]),
            "B3+S2_3h_count": len(settled_lot_sets_fixed[("B3+S2", "3h")]),
        },
    }

    # =========================================================================
    # 5. Markdown S2 vs S2_D60 funnel, 4 concrete cases, 5-shock timing & paths
    # =========================================================================
    md_detail_rows: list[dict[str, Any]] = []
    md_funnel_by_shock: dict[str, Any] = {}
    for sh in ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"):
        md_funnel_by_shock[sh] = {}
        for strat, arm in (("S2", "REF_B2_S2"), ("S2_D60", "SS_S2_D60")):
            trig = crossed = locked = direct_settled = failed_relisted = final_settled = 0
            self_use_losses: list[int] = []
            for sd in seeds:
                _, ts = select_target_agents("standard", sd, cfg)
                rk = f"{sh}__s{sd}__{arm}"
                my_mds = [m for m in mds_by_run[rk] if m["seller_user_id"] == ts]
                my_trs = [t for t in trades_by_run[rk] if t["seller_user_id"] == ts]
                ag_s = agent_map[(rk, ts)]
                ag_s0 = agent_map[(f"{sh}__s{sd}__SS_S0", ts)]
                for m in my_mds:
                    trig += 1
                    new_p = int(m["new_price_fen"])
                    trig_bid = int(m["best_bid_at_trigger_fen"]) if m["best_bid_at_trigger_fen"] else 0
                    did_cross = trig_bid >= new_p and trig_bid > 0
                    if did_cross:
                        crossed += 1
                    imm = m["matched_immediately"] == "True"
                    if imm:
                        locked += 1
                    md_tr = next((t for t in my_trs if t["sell_order_id"] == m["order_id"]), None)
                    direct_ok = bool(md_tr and md_tr["status"] == "SETTLED")
                    if direct_ok:
                        direct_settled += 1
                    later_settled = any(t["status"] == "SETTLED" and t["sell_order_id"] != m["order_id"] for t in my_trs)
                    if (not direct_ok) and later_settled:
                        failed_relisted += 1
                    if int(ag_s["settled_sells"]) > 0:
                        final_settled += 1
                    loss_vs_s0 = int(ag_s0["completed_task_value_fen"]) - int(ag_s["completed_task_value_fen"])
                    self_use_losses.append(loss_vs_s0)
                    md_detail_rows.append(
                        {
                            "shock": sh,
                            "strategy": strat,
                            "master_seed": sd,
                            "seller_user_id": ts,
                            "order_id": m["order_id"],
                            "original_ask_fen": int(m["original_ask_price_fen"]),
                            "new_price_fen": new_p,
                            "best_bid_at_listing_fen": m["best_bid_at_listing_fen"],
                            "best_bid_at_trigger_fen": trig_bid,
                            "crossed": did_cross,
                            "matched_immediately": imm,
                            "md_trade_id": md_tr["trade_id"] if md_tr else "",
                            "md_trade_status": md_tr["status"] if md_tr else "UNMATCHED",
                            "md_failure_code": md_tr["failure_code"] if md_tr else "",
                            "relisted_and_settled": later_settled,
                            "final_settled": int(ag_s["settled_sells"]) > 0,
                            "seller_self_use_loss_vs_s0_fen": loss_vs_s0,
                        }
                    )
            md_funnel_by_shock[sh][strat] = {
                "triggered": trig,
                "crossed": crossed,
                "locked_immediately": locked,
                "direct_settled": direct_settled,
                "failed_then_relisted_settled": failed_relisted,
                "final_settled": final_settled,
                "total_seller_self_use_loss_vs_s0_fen": sum(self_use_losses),
                "mean_seller_self_use_loss_vs_s0_fen": round(sum(self_use_losses) / len(self_use_losses), 2) if self_use_losses else 0.0,
            }
    _write_csv(out_dir / "markdown_outcomes_detail.csv", list(md_detail_rows[0].keys()), md_detail_rows)

    # 5-shock lock counts, failure breakdown, BOTH DSRs, latest lock offset, pre/post shock window counts & path divergence vs BASE!
    stress_rows: list[dict[str, Any]] = []
    # Build BASE reference B2+S2 settled path per seed for path-divergence comparison
    base_b2s2_paths: dict[int, set[tuple[str, str, int]]] = {}
    for sd in seeds:
        rk = f"BASE__s{sd}__REF_B2_S2"
        base_b2s2_paths[sd] = {
            (t["lot_id"], t["buyer_user_id"], int(t["actual_paid_fen"]))
            for t in trades_by_run[rk]
            if t["status"] == "SETTLED"
        }

    # Global full-matrix lock breakdown (all 2,100 runs)
    all_status_counts = Counter(t["status"] for t in f_trades)
    all_failure_counts = Counter(t["failure_code"] for t in f_trades if t["status"] != "SETTLED")

    for sh in ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"):
        tot_locked = tot_settled = 0
        dsr_per_run: list[float] = []
        fail_c: Counter[str] = Counter()
        max_lock_offset = 0
        pre_shock_locks = post_shock_locks = 0
        path_changed_seeds = 0
        for sd in seeds:
            rk = f"{sh}__s{sd}__REF_B2_S2"
            r = runs_by_key[rk]
            trs = trades_by_run[rk]
            tot_locked += len(trs)
            sc = sum(1 for t in trs if t["status"] == "SETTLED")
            tot_settled += sc
            if len(trs) > 0:
                dsr_per_run.append(sc / len(trs))
            for t in trs:
                if t["status"] != "SETTLED":
                    fail_c[t["failure_code"] or t["status"]] += 1
                off = int(t["locked_at_s"]) - int(t["market_start_s"])
                if off > max_lock_offset:
                    max_lock_offset = off

            # Check shock window start (earliest exogenous shock trigger_at_s for this shock & seed)
            bp = generate_world_blueprint(preset="standard", shock_name=sh, master_seed=sd, config=cfg)
            if bp.shocks:
                win_start = min(s.trigger_at_s for s in bp.shocks)
                for t in trs:
                    if int(t["locked_at_s"]) < win_start:
                        pre_shock_locks += 1
                    else:
                        post_shock_locks += 1
            else:
                pre_shock_locks += len(trs)

            cur_path = {
                (t["lot_id"], t["buyer_user_id"], int(t["actual_paid_fen"]))
                for t in trs
                if t["status"] == "SETTLED"
            }
            if cur_path != base_b2s2_paths[sd]:
                path_changed_seeds += 1

        stress_rows.append(
            {
                "shock": sh,
                "combo": "B2+S2",
                "total_locked": tot_locked,
                "total_settled": tot_settled,
                "pooled_dsr": round(tot_settled / tot_locked, 4) if tot_locked else None,
                "equal_weighted_run_mean_dsr": round(sum(dsr_per_run) / len(dsr_per_run), 4) if dsr_per_run else None,
                "timeouts": fail_c.get("DELIVERY_TIMEOUT", 0),
                "shortages": fail_c.get("QUOTA_SHORTAGE", 0),
                "wrong_cycles": fail_c.get("WRONG_CYCLE", 0),
                "max_latest_lock_offset_s": max_lock_offset,
                "locks_before_shock_window": pre_shock_locks,
                "locks_in_or_after_shock_window": post_shock_locks,
                "seeds_with_changed_trade_path_vs_base": path_changed_seeds,
            }
        )
    _write_csv(out_dir / "stress_timing_and_paths.csv", list(stress_rows[0].keys()), stress_rows)

    # Supplementary 10,000-resample CIs for key comparisons & DiD
    paired_csv = _read_csv(f_dir / "paired_diffs.csv")
    pair_vals: dict[tuple[str, str], list[int]] = defaultdict(list)
    pair_by_seed: dict[tuple[str, str, int], int] = {}
    for pr in paired_csv:
        sh, cid, sd, d = pr["shock_name"], pr["comparison"], int(pr["master_seed"]), int(pr["diff_fen"])
        pair_vals[(sh, cid)].append(d)
        pair_by_seed[(sh, cid, sd)] = d

    key_comp_10k: dict[str, dict[str, Any]] = {}
    for sh in ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"):
        key_comp_10k[sh] = {}
        for cid in ("SB_B2_minus_B1", "SB_B3_minus_B2", "SB_B3_minus_B3_L0", "SS_S3_minus_S2", "SS_S2_D60_minus_S2", "SS_S2_minus_S0", "MW_B2S2_minus_B0S0", "MW_B2S1_minus_B1S1", "MW_B3S3_minus_B3S2"):
            if (sh, cid) in pair_vals:
                key_comp_10k[sh][cid] = _supp_bootstrap_10k(pair_vals[(sh, cid)])

    did_10k: dict[str, dict[str, Any]] = {}
    for sh in ("DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"):
        did_10k[sh] = {}
        for cid in ("SB_B2_minus_B1", "SB_B3_minus_B2", "SS_S3_minus_S2", "SS_S2_minus_S0", "MW_B2S2_minus_B0S0"):
            dvals = [pair_by_seed[(sh, cid, sd)] - pair_by_seed[("BASE", cid, sd)] for sd in seeds]
            did_10k[sh][cid] = _supp_bootstrap_10k(dvals)

    # Extract 4 concrete case traces directly from verified v0.3.2 CSVs!
    def _case_snapshot(shock: str, seed: int, arm_a: str, arm_b: str, aid: str) -> dict[str, Any]:
        out_c: dict[str, Any] = {"shock": shock, "seed": seed, "agent_id": aid}
        for lbl, arm in (("a", arm_a), ("b", arm_b)):
            rk = f"{shock}__s{seed}__{arm}"
            out_c[lbl] = {
                "arm": arm,
                "agent": agent_map[(rk, aid)],
                "trades": [t for t in trades_by_run[rk] if t["buyer_user_id"] == aid or t["seller_user_id"] == aid],
                "markdown_events": [m for m in mds_by_run[rk] if m["seller_user_id"] == aid],
                "lots": [l for l in lots_by_run[rk] if l["seller_user_id"] == aid or l["buyer_user_id"] == aid],
            }
        return out_c

    concrete_4_cases = {
        "base_1005_wb06": _case_snapshot("BASE", 1005, "REF_B2_S2", "SB_B1", "wb_06"),
        "base_1007_ws08": _case_snapshot("BASE", 1007, "SS_S2_D60", "REF_B2_S2", "ws_08"),
        "base_1012_ws05": _case_snapshot("BASE", 1012, "SS_S2_D60", "REF_B2_S2", "ws_05"),
        "seller_return_1007_ws08": _case_snapshot("SELLER_RETURN", 1007, "REF_B2_S2", "SS_S0", "ws_08"),
    }

    # =========================================================================
    # 6. Read-only v0.3.1 vs v0.3.2 field-level diff (if local v0.3.1 exists)
    # =========================================================================
    v031_diff: dict[str, Any] = {"available": False}
    if args.v031_full and Path(args.v031_full).exists():
        old_dir = Path(args.v031_full)
        old_man = json.loads((old_dir / "manifest.json").read_text(encoding="utf-8"))
        old_runs = {r["run_key"]: r for r in _read_csv(old_dir / "runs.csv")}
        old_trades = _read_csv(old_dir / "trades.csv")
        old_mds = _read_csv(old_dir / "markdown_events.csv")

        input_matches = 0
        input_mismatches: list[str] = []
        welfare_diffs: list[dict[str, Any]] = []
        volume_diffs: list[dict[str, Any]] = []
        for rk, nr in runs_by_key.items():
            orr = old_runs.get(rk)
            if orr is None:
                continue
            if nr["input_digest"] == orr["input_digest"]:
                input_matches += 1
            else:
                input_mismatches.append(rk)
            if int(nr["welfare_fen"]) != int(orr["welfare_fen"]):
                welfare_diffs.append({"run_key": rk, "old_w": int(orr["welfare_fen"]), "new_w": int(nr["welfare_fen"])})
            if int(nr["settled_volume_fen"]) != int(orr["settled_volume_fen"]):
                volume_diffs.append(
                    {
                        "run_key": rk,
                        "old_vol": int(orr["settled_volume_fen"]),
                        "new_vol": int(nr["settled_volume_fen"]),
                        "delta_vol": int(nr["settled_volume_fen"]) - int(orr["settled_volume_fen"]),
                        "old_w": int(orr["welfare_fen"]),
                        "new_w": int(nr["welfare_fen"]),
                    }
                )

        old_non_settled_pos = [t for t in old_trades if t["status"] != "SETTLED" and int(t["buyer_task_value_fen"]) > 0]
        new_non_settled_pos = [t for t in f_trades if t["status"] != "SETTLED" and int(t["buyer_task_value_fen"]) > 0]
        old_md_under1 = [m for m in old_mds if int(m["new_price_fen"]) in (979, 1014)]
        new_md_under1 = [m for m in f_mds if int(m["new_price_fen"]) in (979, 1014)]

        v031_diff = {
            "available": True,
            "v031_batch_id": old_man.get("batch_id"),
            "v031_code_fingerprint": old_man.get("code_fingerprint"),
            "v032_batch_id": f_manifest.get("batch_id"),
            "v032_code_fingerprint": f_manifest.get("code_fingerprint"),
            "exogenous_input_digest_matches": input_matches,
            "exogenous_input_digest_mismatches": input_mismatches,
            "welfare_diff_runs_count": len(welfare_diffs),
            "welfare_diff_runs": welfare_diffs[:20],
            "settled_volume_diff_runs_count": len(volume_diffs),
            "settled_volume_diff_runs": volume_diffs,
            "v031_non_settled_positive_tv_count": len(old_non_settled_pos),
            "v031_non_settled_positive_tv_sum_fen": sum(int(t["buyer_task_value_fen"]) for t in old_non_settled_pos),
            "v032_non_settled_positive_tv_count": len(new_non_settled_pos),
            "v032_non_settled_positive_tv_sum_fen": sum(int(t["buyer_task_value_fen"]) for t in new_non_settled_pos),
            "v031_markdown_979_or_1014_events": len(old_md_under1),
            "v032_markdown_979_or_1014_events": len(new_md_under1),
            "v032_total_markdown_events": len(f_mds),
            "v031_total_locks": len(old_trades),
            "v032_total_locks": len(f_trades),
        }

    research_summary = {
        "engine_version": ENGINE_VERSION,
        "full_batch_id": f_manifest["batch_id"],
        "code_fingerprint": f_manifest["code_fingerprint"],
        "primary_test_2000": p_summary["primary_test_b2_vs_b1_base"],
        "primary_test_10000": primary_10k,
        "primary_conditional_subgroups": cond_summary,
        "single_buyer_externality": ext_summary,
        "robustness_b1_4h": rob_manifest,
        "market_wide_packages_base": mw_short_summary,
        "market_wide_lot_set_comparisons_base": lot_set_comparisons,
        "markdown_funnel_by_shock": md_funnel_by_shock,
        "full_matrix_lock_breakdown": {
            "total_locks": len(f_trades),
            "by_status": dict(all_status_counts),
            "non_settled_by_failure_code": dict(all_failure_counts),
        },
        "stress_timing_and_paths": stress_rows,
        "key_comparisons_10000": key_comp_10k,
        "shock_vs_base_did_10000": did_10k,
        "concrete_4_cases": concrete_4_cases,
        "v031_vs_v032_diff": v031_diff,
    }
    atomic_write_text(out_dir / "research_summary.json", json.dumps(research_summary, ensure_ascii=False, indent=2))
    atomic_write_text(out_dir / "v031_vs_v032_diff.json", json.dumps(v031_diff, ensure_ascii=False, indent=2))

    print(
        f"[analyze_v032_research] OK | primary_10k={primary_10k['mean']} [{primary_10k['ci95_low']}, {primary_10k['ci95_high']}] | "
        f"ext_dW={ext_summary['delta_w']['mean']} | rob_4h={rob_bs_2k['mean']} [{rob_bs_2k['ci95_low']}, {rob_bs_2k['ci95_high']}] | "
        f"v031_vol_diffs={v031_diff.get('settled_volume_diff_runs_count')} w_diffs={v031_diff.get('welfare_diff_runs_count')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
