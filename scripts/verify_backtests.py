#!/usr/bin/env python3
"""Independent verification script for TokenX v0.3.1 backtest artifacts.

Reads actual CSV/JSON/Markdown outputs from disk and independently recomputes all key identities,
paired diffs, two-sided sums, 2,000-resample fixed-seed bootstrap CIs, cross-batch consistency,
repeatability (serial vs parallel, PYTHONHASHSEED, cross-restart, checkpoint resume), and replays
concrete worst buyer, seller-return, and markdown cases. Does NOT call experiment._aggregate_batch_results.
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
from tokenx.c2c.sim.experiment import run_backtest_batch, select_target_agents
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.web_api import SimManager
from tokenx.c2c.sim.workload import generate_world_blueprint

# Read-only v0.3 historical BASE B2-B1 diff vector (seeds 1001..1030, fen) from Section 六 for comparison ONLY.
HISTORICAL_V03_BASE_B2_MINUS_B1: list[int] = [
    713, 876, 696, 904, -843, 460, 0, 0, 0, 476,
    1674, 417, 55, -502, 25, 1174, 1297, 750, 600, 905,
    0, 1090, 0, 312, 600, 1000, 250, -114, -300, 0,
]

FULL_14_ARMS: set[str] = {
    "REF_B2_S2",
    "SB_B0", "SB_B1", "SB_B3", "SB_B3_L0",
    "SS_S0", "SS_S1", "SS_S3", "SS_S2_D60",
    "MW_B0_S0", "MW_B1_S1", "MW_B2_S1", "MW_B3_S2", "MW_B3_S3",
}
QUICK_12_ARMS: set[str] = {
    "REF_B2_S2",
    "SB_B0", "SB_B1", "SB_B3",
    "SS_S0", "SS_S1", "SS_S3",
    "MW_B0_S0", "MW_B1_S1", "MW_B2_S1", "MW_B3_S2", "MW_B3_S3",
}
PRIMARY_3_ARMS: set[str] = {"REF_B2_S2", "SB_B0", "SB_B1"}


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _independent_bootstrap(vals: list[int], *, shock: str, comp: str, n_resamples: int = 2000) -> dict[str, Any]:
    """Independent SHA-256 seeded paired bootstrap implementation matching rng.derive_seed specification."""
    n = len(vals)
    # Derive exact same seed independently via hashlib.sha256 without importing experiment.paired_bootstrap_summary
    seed1 = int.from_bytes(hashlib.sha256(f"20261231|{shock}|{comp}".encode("utf-8")).digest()[:8], "big")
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
    return {
        "n": n,
        "mean": round(sum(vals) / n, 2),
        "median": round(med, 2),
        "ci95_low": round(boot_means[int(0.025 * (n_resamples - 1))], 2),
        "ci95_high": round(boot_means[int(0.975 * (n_resamples - 1))], 2),
        "wins": sum(1 for v in vals if v > 0),
        "ties": sum(1 for v in vals if v == 0),
        "losses": sum(1 for v in vals if v < 0),
    }


def verify_batch_dir(
    batch_dir: Path,
    *,
    expected_shocks: list[str],
    expected_seeds: list[int],
    expected_arms: set[str],
    expected_agents_per_run: int = 24,
) -> dict[str, Any]:
    errors: list[str] = []
    manifest = json.loads((batch_dir / "manifest.json").read_text(encoding="utf-8"))
    summary = json.loads((batch_dir / "summary.json").read_text(encoding="utf-8"))
    report_md = (batch_dir / "report.md").read_text(encoding="utf-8")
    runs = _read_csv(batch_dir / "runs.csv")
    agents = _read_csv(batch_dir / "agents.csv")
    trades = _read_csv(batch_dir / "trades.csv")
    paired = _read_csv(batch_dir / "paired_diffs.csv")

    expected_keys = {f"{sh}__s{sd}__{arm}" for sh in expected_shocks for sd in expected_seeds for arm in expected_arms}
    actual_keys_list = [r["run_key"] for r in runs]
    actual_keys = set(actual_keys_list)

    if len(actual_keys_list) != len(actual_keys):
        errors.append(f"Duplicate run_keys in runs.csv: {len(actual_keys_list)} rows vs {len(actual_keys)} unique")
    if actual_keys != expected_keys:
        errors.append(
            f"Run key set mismatch: missing={len(expected_keys - actual_keys)}, extra={len(actual_keys - expected_keys)}"
        )
    if int(manifest.get("failed_jobs", -1)) != 0:
        errors.append(f"manifest failed_jobs={manifest.get('failed_jobs')}")
    if int(manifest.get("early_entry_violation_total", -1)) != 0:
        errors.append(f"manifest early_entry_violation_total={manifest.get('early_entry_violation_total')}")
    if not manifest.get("validation_ok"):
        errors.append(f"manifest validation_ok=False: {manifest.get('validation_errors')}")

    # 1. Verify identical input_digest across all arms of each (shock, seed)
    digests_by_world: dict[tuple[str, int], set[str]] = defaultdict(set)
    runs_by_key: dict[str, dict[str, str]] = {}
    for r in runs:
        rk = r["run_key"]
        runs_by_key[rk] = r
        digests_by_world[(r["shock_name"], int(r["master_seed"]))].add(r["input_digest"])
        if r["conservation_ok"] != "True" or r["welfare_identity_ok"] != "True":
            errors.append(f"Run {rk} failed conservation/welfare flag")
        if int(r["early_entry_violation_count"]) != 0:
            errors.append(f"Run {rk} has early_entry_violation_count={r['early_entry_violation_count']}")
        if (
            int(r["open_sell_orders_end"]) != 0
            or int(r["open_buy_orders_end"]) != 0
            or int(r["pending_settlements_end"]) != 0
            or int(r["total_frozen_fen_end"]) != 0
        ):
            errors.append(f"Run {rk} failed terminal drain")
        # Physical quota conservation per contract
        w_sum = (
            int(r["weekly_seller_self_bp"])
            + int(r["weekly_buyer_task_bp"])
            + int(r["weekly_shortage_loss_bp"])
            + int(r["weekly_expired_bp"])
        )
        if w_sum != int(r["weekly_initial_native_bp"]):
            errors.append(f"Run {rk} WEEKLY physical quota mismatch: {w_sum} != {r['weekly_initial_native_bp']}")
        f_sum = (
            int(r["fixed_seller_self_pts"])
            + int(r["fixed_buyer_task_pts"])
            + int(r["fixed_shortage_loss_pts"])
            + int(r["fixed_expired_pts"])
        )
        if f_sum != int(r["fixed_initial_native_pts"]):
            errors.append(f"Run {rk} FIXED physical quota mismatch: {f_sum} != {r['fixed_initial_native_pts']}")

    inconsistent_worlds = [k for k, v in digests_by_world.items() if len(v) != 1]
    if inconsistent_worlds:
        errors.append(f"Inconsistent input_digest across arms in {len(inconsistent_worlds)} worlds: {inconsistent_worlds[:5]}")

    # 2. Independently recompute every agent's utility U_i and per-run W & buyer/seller sums from agents.csv
    expected_agent_rows = len(expected_keys) * expected_agents_per_run
    if len(agents) != expected_agent_rows:
        errors.append(f"agents.csv row count {len(agents)} != expected {expected_agent_rows}")

    agents_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    agent_map: dict[tuple[str, str], dict[str, str]] = {}
    for a in agents:
        rk = a["run_key"]
        agents_by_run[rk].append(a)
        agent_map[(rk, a["agent_id"])] = a

        init_c = int(a["initial_cash_fen"])
        fin_a = int(a["final_available_fen"])
        fin_f = int(a["final_frozen_fen"])
        comp_v = int(a["completed_task_value_fen"])
        fric = int(a["friction_fen"])
        u_calc = (fin_a + fin_f - init_c) + comp_v - fric
        if fin_f != 0:
            errors.append(f"Non-zero final frozen cash for {rk}/{a['agent_id']}: {fin_f}")
        if u_calc != int(a["net_utility_fen"]):
            errors.append(f"Agent utility mismatch {rk}/{a['agent_id']}: calc={u_calc} csv={a['net_utility_fen']}")
        if int(a["early_action_violations"]) != 0:
            errors.append(f"Agent early action violation {rk}/{a['agent_id']}")
        if a["first_trade_action_s"] and int(a["first_trade_action_s"]) < int(a["entry_time_s"]):
            errors.append(f"Agent first_trade_action_s < entry_time_s: {rk}/{a['agent_id']}")

    for rk, r in runs_by_key.items():
        alist = agents_by_run[rk]
        b_sum = sum(int(a["net_utility_fen"]) for a in alist if a["side"] == "BUYER")
        s_sum = sum(int(a["net_utility_fen"]) for a in alist if a["side"] == "SELLER")
        comp_sum = sum(int(a["completed_task_value_fen"]) for a in alist)
        fric_sum = sum(int(a["friction_fen"]) for a in alist)
        w_run = int(r["welfare_fen"])
        if b_sum + s_sum != w_run or comp_sum - fric_sum != w_run:
            errors.append(f"Run {rk} welfare sum mismatch: b+s={b_sum+s_sum} comp-fric={comp_sum-fric_sum} w={w_run}")
        if b_sum != int(r["buyer_utility_sum_fen"]) or s_sum != int(r["seller_utility_sum_fen"]):
            errors.append(f"Run {rk} side sum CSV mismatch")

    # 3. Independently verify ALL paired_diffs.csv rows against agents.csv & runs.csv, and check summary.json!
    by_sh_comp: dict[tuple[str, str], list[int]] = defaultdict(list)
    for p in paired:
        sh = p["shock_name"]
        sd = int(p["master_seed"])
        cid = p["comparison"]
        diff_csv = int(p["diff_fen"])
        if diff_csv != int(p["a_utility_fen"]) - int(p["b_utility_fen"]):
            errors.append(f"paired_diffs arithmetic error: {sh}/{cid}/s{sd}")
        by_sh_comp[(sh, cid)].append(diff_csv)

        # Cross-verify exact values from raw agents.csv / runs.csv for key comparisons
        if cid == "SB_B2_minus_B1":
            tb = p["agent_id"]
            a2 = agent_map[(f"{sh}__s{sd}__REF_B2_S2", tb)]
            a1 = agent_map[(f"{sh}__s{sd}__SB_B1", tb)]
            if int(a2["net_utility_fen"]) != int(p["a_utility_fen"]) or int(a1["net_utility_fen"]) != int(p["b_utility_fen"]):
                errors.append(f"SB_B2_minus_B1 raw agent mismatch on {sh}/s{sd}")
            c_sav = int(a2["cash_delta_fen"]) - int(a1["cash_delta_fen"])
            f_sav = -(int(a2["friction_fen"]) - int(a1["friction_fen"]))
            t_del = int(a2["completed_task_value_fen"]) - int(a1["completed_task_value_fen"])
            if c_sav + f_sav + t_del != diff_csv:
                errors.append(f"Decomposition identity failed on {sh}/s{sd}")

    # Verify independent bootstrap matches summary.json for ALL comparisons!
    for (sh, cid), vals in by_sh_comp.items():
        ind = _independent_bootstrap(vals, shock=sh, comp=cid, n_resamples=2000)
        rep = summary["paired_comparisons_by_shock"][sh][cid]
        for k_ind, k_rep in (("n", "n_seeds"), ("mean", "mean"), ("median", "median"), ("ci95_low", "ci95_low"), ("ci95_high", "ci95_high"), ("wins", "win_count"), ("ties", "tie_count"), ("losses", "loss_count")):
            if ind[k_ind] != rep[k_rep]:
                errors.append(f"Bootstrap mismatch {sh}/{cid} {k_rep}: ind={ind[k_ind]} summary={rep[k_rep]}")

    # Verify primary numbers also appear accurately in report.md!
    pt = summary.get("primary_test_b2_vs_b1_base")
    if pt:
        if f"{pt['mean']:+.2f} 分" not in report_md or f"[{pt['ci95_low']}, {pt['ci95_high']}]" not in report_md:
            errors.append("Primary test mean or CI missing/mismatched in report.md")

    # Verify market-wide two-sided per-capita means independently from agents.csv
    mw_checked = 0
    if "market_wide_by_shock" in summary:
        arm_lookup = {
            "B0+S0": "MW_B0_S0", "B1+S1": "MW_B1_S1", "B2+S1": "MW_B2_S1",
            "B2+S2": "REF_B2_S2", "B3+S2": "MW_B3_S2", "B3+S3": "MW_B3_S3",
        }
        for sh, mmap in summary["market_wide_by_shock"].items():
            for combo, st in mmap.items():
                arm = arm_lookup[combo]
                b_vals = [int(a["net_utility_fen"]) for sd in expected_seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "BUYER"]
                s_vals = [int(a["net_utility_fen"]) for sd in expected_seeds for a in agents_by_run[f"{sh}__s{sd}__{arm}"] if a["side"] == "SELLER"]
                b_mean = round(sum(b_vals) / len(b_vals), 2)
                s_mean = round(sum(s_vals) / len(s_vals), 2)
                b_neg = sum(1 for v in b_vals if v < 0)
                if b_mean != st["mean_buyer_utility_fen"] or s_mean != st["mean_seller_utility_fen"] or b_neg != st["buyer_negative_count"]:
                    errors.append(f"Market-wide two-sided mismatch {sh}/{combo}: ind=({b_mean},{s_mean},{b_neg}) vs summary")
                mw_checked += 1

    return {
        "batch_dir": str(batch_dir),
        "batch_id": manifest.get("batch_id"),
        "engine_version": manifest.get("engine_version"),
        "code_fingerprint": manifest.get("code_fingerprint"),
        "runs_verified": len(runs),
        "agents_verified": len(agents),
        "trades_verified": len(trades),
        "paired_rows_verified": len(paired),
        "worlds_verified": len(digests_by_world),
        "market_wide_cells_verified": mw_checked,
        "errors": errors,
        "ok": len(errors) == 0,
        "runs_by_key": runs_by_key,
        "summary": summary,
    }


def _replay_trace(preset: str, shock: str, seed: int, target_agent: str, strat_a: str, strat_b: str, side: str) -> dict[str, Any]:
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


def _verify_doc_consistency(
    doc_path: Path,
    *,
    q_res: dict[str, Any],
    p_res: dict[str, Any],
    f_res: dict[str, Any],
) -> dict[str, Any]:
    """Verify key metadata, tables, and all 30 primary pairs in docs/BACKTEST_ZH.md against actual artifacts."""
    errs: list[str] = []
    text = doc_path.read_text(encoding="utf-8")

    # 1. Batch IDs, code_fingerprint, engine version
    for label, res in (("quick", q_res), ("primary", p_res), ("full", f_res)):
        if res["batch_id"] not in text:
            errs.append(f"doc missing {label} batch_id {res['batch_id']}")
        if res["code_fingerprint"] not in text:
            errs.append(f"doc missing {label} code_fingerprint {res['code_fingerprint']}")

    # 2. Primary summary & decomposition numbers
    ps = p_res["summary"]["primary_test_b2_vs_b1_base"]
    pd = p_res["summary"]["primary_decomposition"]
    for needle in (
        f"+{ps['mean']:.2f}",
        f"+{ps['median']:.2f}",
        f"+{ps['ci95_low']:.2f}",
        f"+{ps['ci95_high']:.2f}",
        f"{ps['win_count']} / {ps['tie_count']} / {ps['loss_count']}",
        f"+{pd['mean_cash_payment_saving_fen']:.2f}",
        f"+{pd['mean_friction_saving_fen']:.2f}",
        f"+{pd['mean_task_value_delta_fen']:.2f}",
    ):
        if needle not in text:
            errs.append(f"doc missing primary metric token: {needle}")

    # 3. All 30 primary pairs (seed, agent, B2, B1, diff, cash_saving, friction_saving, tv_delta)
    p_pairs = sorted(p_res["summary"]["primary_pairs"], key=lambda r: int(r["master_seed"]))
    for row in p_pairs:
        seed = int(row["master_seed"])
        ag = row["agent_id"]
        b2u = int(row["a_utility_fen"])
        b1u = int(row["b_utility_fen"])
        diff = int(row["diff_fen"])
        b2s = f"+{b2u}" if b2u > 0 else str(b2u)
        b1s = f"+{b1u}" if b1u > 0 else str(b1u)
        ds = f"+{diff}" if diff > 0 else str(diff)
        prefix = f"| `{seed}` | `{ag}` |"
        matched_line = next((ln for ln in text.splitlines() if ln.startswith(prefix)), None)
        if matched_line is None:
            errs.append(f"doc missing 30-pair row for seed={seed} ({ag})")
            continue
        for tok in (f"`{b2s}`", f"`{b1s}`", f"`{ds}`"):
            if tok not in matched_line:
                errs.append(f"doc 30-pair row mismatch seed={seed}: expected {tok} in {matched_line}")

    # 4. Key BASE single-buyer, market-wide, and DiD numbers
    sb = f_res["summary"]["single_buyer_by_shock"]["BASE"]
    mw = f_res["summary"]["market_wide_by_shock"]["BASE"]
    did = f_res["summary"]["shock_vs_base_did"]
    for tok in (
        f"{sb['B1']['mean_net_utility_fen']:.2f}",
        f"{sb['B2']['mean_net_utility_fen']:.2f}",
        f"{sb['B3']['mean_net_utility_fen']:.2f}",
        f"{mw['B1+S1']['mean_welfare_fen']:.1f}",
        f"{mw['B1+S1']['mean_buyer_utility_fen']:.2f}",
        f"{mw['B1+S1']['mean_seller_utility_fen']:.2f}",
        f"{mw['B3+S3']['mean_welfare_fen']:.1f}",
        f"{mw['B3+S3']['mean_buyer_utility_fen']:.2f}",
        f"{did['HEAVY_USE']['SB_B2_minus_B1']['mean']:.2f}",
        f"{did['SELLER_RETURN']['SS_S2_minus_S0']['mean']:.2f}",
        f"{did['SLOW_DELIVERY']['MW_B2S2_minus_B0S0']['mean']:.2f}",
    ):
        if tok not in text:
            errs.append(f"doc missing verified full-matrix token: {tok}")

    return {"ok": len(errs) == 0, "doc_path": str(doc_path), "errors": errs}


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent verifier for TokenX v0.3.1 backtest batches")
    parser.add_argument("--quick", required=True, help="Path to quick batch directory")
    parser.add_argument("--primary", required=True, help="Path to primary batch directory")
    parser.add_argument("--full", required=True, help="Path to full batch directory")
    parser.add_argument("--check-doc", default="", help="Optional markdown report path (e.g. docs/BACKTEST_ZH.md) to verify")
    parser.add_argument("--out", default="", help="Optional path to save JSON verification report")
    args = parser.parse_args()

    q_res = verify_batch_dir(Path(args.quick), expected_shocks=["BASE", "SELLER_RETURN"], expected_seeds=[7, 11, 23], expected_arms=QUICK_12_ARMS)
    p_res = verify_batch_dir(Path(args.primary), expected_shocks=["BASE"], expected_seeds=list(range(1001, 1031)), expected_arms=PRIMARY_3_ARMS)
    f_res = verify_batch_dir(Path(args.full), expected_shocks=["BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"], expected_seeds=list(range(1001, 1031)), expected_arms=FULL_14_ARMS)

    # Cross-verify all 90 overlapping runs between primary and full!
    cross_errors: list[str] = []
    for rk, pr in p_res["runs_by_key"].items():
        fr = f_res["runs_by_key"].get(rk)
        if fr is None:
            cross_errors.append(f"Primary key missing in full: {rk}")
            continue
        for fld in ("input_digest", "result_digest", "welfare_fen", "settled_count", "tasks_completed"):
            if pr[fld] != fr[fld]:
                cross_errors.append(f"Primary vs Full mismatch {rk}.{fld}: {pr[fld]} != {fr[fld]}")

    # Compare v0.3.1 BASE B2-B1 vector against read-only historical v0.3 reference vector
    p_pairs = sorted(p_res["summary"]["primary_pairs"], key=lambda r: int(r["master_seed"]))
    v031_vec = [int(r["diff_fen"]) for r in p_pairs]
    changed_seeds = []
    for idx, (old_v, new_v) in enumerate(zip(HISTORICAL_V03_BASE_B2_MINUS_B1, v031_vec)):
        if old_v != new_v:
            changed_seeds.append(
                {
                    "master_seed": 1001 + idx,
                    "agent_id": p_pairs[idx]["agent_id"],
                    "v03_diff_fen": old_v,
                    "v031_diff_fen": new_v,
                    "delta_fen": new_v - old_v,
                }
            )

    # Independent replay of 3 concrete real cases (worst buyer, worst seller return, real markdown S2_D60 win)
    worst_buyer_row = min(p_pairs, key=lambda r: (int(r["diff_fen"]), int(r["master_seed"])))
    worst_buyer_trace = _replay_trace("standard", "BASE", int(worst_buyer_row["master_seed"]), worst_buyer_row["agent_id"], "B2", "B1", "BUYER")

    sr_s2s0 = [r for r in f_res["summary"]["paired_rows"] if r["shock_name"] == "SELLER_RETURN" and r["comparison"] == "SS_S2_minus_S0"]
    worst_seller_row = min(sr_s2s0, key=lambda r: (int(r["diff_fen"]), int(r["master_seed"])))
    worst_seller_trace = _replay_trace("standard", "SELLER_RETURN", int(worst_seller_row["master_seed"]), worst_seller_row["agent_id"], "S2", "S0", "SELLER")

    md_wins = [r for r in f_res["summary"]["paired_rows"] if r["shock_name"] == "BASE" and r["comparison"] == "SS_S2_D60_minus_S2" and int(r["diff_fen"]) > 0]
    md_trace = None
    if md_wins:
        md_row = sorted(md_wins, key=lambda r: int(r["master_seed"]))[0]
        md_trace = _replay_trace("standard", "BASE", int(md_row["master_seed"]), md_row["agent_id"], "S2_D60", "S2", "SELLER")

    invariance_res = _verify_invariances()
    doc_res = None
    if args.check_doc:
        doc_res = _verify_doc_consistency(Path(args.check_doc), q_res=q_res, p_res=p_res, f_res=f_res)

    all_ok = (
        q_res["ok"]
        and p_res["ok"]
        and f_res["ok"]
        and (len(cross_errors) == 0)
        and invariance_res["ok"]
        and (doc_res["ok"] if doc_res is not None else True)
    )
    report = {
        "ok": all_ok,
        "quick": {k: v for k, v in q_res.items() if k not in ("runs_by_key", "summary")},
        "primary": {k: v for k, v in p_res.items() if k not in ("runs_by_key", "summary")},
        "full": {k: v for k, v in f_res.items() if k not in ("runs_by_key", "summary")},
        "primary_vs_full_90_match_ok": len(cross_errors) == 0,
        "primary_vs_full_errors": cross_errors,
        "invariances": invariance_res,
        "doc_consistency": doc_res,
        "primary_v031_b2_minus_b1_vector": v031_vec,
        "primary_v031_summary": p_res["summary"]["primary_test_b2_vs_b1_base"],
        "historical_v03_changed_seeds_count": len(changed_seeds),
        "historical_v03_changed_seeds": changed_seeds,
        "concrete_replays": {
            "worst_buyer_base": worst_buyer_trace,
            "worst_seller_return": worst_seller_trace,
            "markdown_s2_d60_win": md_trace,
        },
    }

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    doc_tag = f" | doc={doc_res['ok']}" if doc_res is not None else ""
    print(
        f"[verify_backtests] ok={all_ok} | quick={q_res['runs_verified']} ({q_res['ok']}) | "
        f"primary={p_res['runs_verified']} ({p_res['ok']}) | full={f_res['runs_verified']} ({f_res['ok']}) | "
        f"cross90={len(cross_errors)==0} | inv={invariance_res['ok']}{doc_tag} | changed_vs_v03={len(changed_seeds)} seeds"
    )
    if not all_ok:
        print(
            json.dumps(
                {
                    "quick_err": q_res["errors"],
                    "primary_err": p_res["errors"],
                    "full_err": f_res["errors"],
                    "cross_err": cross_errors,
                    "inv_err": invariance_res["errors"],
                    "doc_err": doc_res["errors"] if doc_res else [],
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
