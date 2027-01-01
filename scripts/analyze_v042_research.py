#!/usr/bin/env python3
"""Comprehensive TokenX v0.4.2 research analysis, Group A-E statistical reconstruction,
Group B 1,320-row cross-batch table, Group E x D Q1/Q2/Q3 joint analyses (incl. D4 4-cell & triple diff),
complete 74 trajectory replays + 128 formal D4 trajectory extraction, and Appendix A/B reconciliation.

Every number is reconstructed directly from the current suite's raw CSV/JSON artifacts and real SimulationEngine replays.
Reference CSV / Appendix digests are NEVER used as simulation or reporting inputs; they are checked strictly post-hoc.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.accounting import format_term_label_s
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.rng import (
    ENGINE_VERSION,
    atomic_write_text,
    compute_analysis_script_checksums,
    compute_code_fingerprint,
)
from tokenx.c2c.sim.scenario import load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint

ALL_SHOCKS: tuple[str, ...] = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")
A_SLOTS: tuple[str, ...] = (
    "legacy_quick",
    "legacy_primary",
    "legacy_full",
    "legacy_b1_4h",
    "legacy_base_2001_2120",
    "dynamic_quick",
    "dynamic_full_1001_1030",
    "dynamic_val_3001_3120",
)
AD_SLOTS: tuple[str, ...] = (*A_SLOTS, "group_b_ablation", "group_c_oos", "group_d_shift")

GROUP_E_ORDER: tuple[tuple[str, str], ...] = (
    ("D0_BASE", "MW_B4_1H_S4"),
    ("D0_BASE", "SS_S4"),
    ("D3_ULTRASHORT", "MW_B4_1H_S4"),
    ("D3_ULTRASHORT", "MW_B4_2H_S2"),
    ("D3_ULTRASHORT", "MW_B4_2H_S3"),
    ("D3_ULTRASHORT", "MW_B4_S2"),
    ("D3_ULTRASHORT", "MW_B4_S3"),
    ("D3_ULTRASHORT", "SB_B4_2H_S4"),
    ("D3_ULTRASHORT", "SB_B4_S4"),
)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    import io

    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    w.writeheader()
    for row in rows:
        w.writerow(row)
    atomic_write_text(path, buf.getvalue())


def _ref_digest(rows: list[list[Any]]) -> str:
    payload = json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _boot10k(vals: list[int], *, divisor: float = 1.0, nominal_exploratory: bool = False) -> dict[str, Any]:
    """Unified v0.4.2 10,000-resample seed-level bootstrap: Random(20261231), 0-based [249]/[9749] & [49]/[9949]."""
    n = len(vals)
    if n == 0:
        return {
            "n": 0,
            "mean": None,
            "mean_exact": None,
            "median": None,
            "p10": None,
            "ci95": [None, None],
            "ci99": [None, None],
            "wtl": [0, 0, 0],
            "nonzero_count": 0,
            "underperform_rate": None,
            "nominal_exploratory": nominal_exploratory,
        }
    rng = random.Random(20261231)
    denom = float(n) * float(divisor)
    bmeans = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / denom for _ in range(10000))
    sv = sorted(v / float(divisor) for v in vals)
    mid = n // 2
    med = sv[mid] if n % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0
    p10 = sv[int(math.floor(0.10 * (n - 1)))]
    w = sum(1 for v in vals if v > 0)
    t = sum(1 for v in vals if v == 0)
    l = sum(1 for v in vals if v < 0)
    ci95 = [round(bmeans[249], 2), round(bmeans[9749], 2)]
    ci99 = [round(bmeans[49], 2), round(bmeans[9949], 2)]
    return {
        "n": n,
        "mean": round(sum(vals) / denom, 2),
        "mean_exact": sum(vals) / denom,
        "median": round(med, 2),
        "p10": round(p10, 2) if divisor != 1.0 else int(p10),
        "ci95": ci95,
        "ci95_exact": [bmeans[249], bmeans[9749]],
        "ci95_crosses_zero": (ci95[0] <= 0.0 <= ci95[1]),
        "ci99": ci99,
        "ci99_crosses_zero": (ci99[0] <= 0.0 <= ci99[1]),
        "wtl": [w, t, l],
        "nonzero_count": w + l,
        "win_rate": round(w / n, 4),
        "underperform_rate": round(l / n, 4),
        "nominal_exploratory": nominal_exploratory,
    }


def _boot_group_diff(vals_a: list[int], vals_b: list[int], *, divisor: float = 1.0) -> dict[str, Any]:
    na, nb = len(vals_a), len(vals_b)
    if na == 0 or nb == 0:
        return {"available": False, "n_a": na, "n_b": nb}
    rng = random.Random(20261231)
    da = float(na) * float(divisor)
    db = float(nb) * float(divisor)
    obs = sum(vals_a) / da - sum(vals_b) / db
    bdiffs = sorted(
        sum(vals_a[rng.randrange(na)] for _ in range(na)) / da
        - sum(vals_b[rng.randrange(nb)] for _ in range(nb)) / db
        for _ in range(10000)
    )
    ci95 = [round(bdiffs[249], 2), round(bdiffs[9749], 2)]
    return {
        "available": True,
        "n_a": na,
        "n_b": nb,
        "mean_a": round(sum(vals_a) / da, 2),
        "mean_b": round(sum(vals_b) / db, 2),
        "diff": round(obs, 2),
        "ci95": ci95,
        "ci95_crosses_zero": (ci95[0] <= 0.0 <= ci95[1]),
    }


def _pooled_ratio_boot(num_by_seed: list[int], den_by_seed: list[int]) -> dict[str, Any]:
    """Seed-cluster bootstrap for pooled ratio sum(num)/sum(den) + world-equal-weight mean."""
    n = len(num_by_seed)
    tot_n = sum(num_by_seed)
    tot_d = sum(den_by_seed)
    if tot_d == 0:
        return {
            "pooled_ratio": None,
            "numerator": tot_n,
            "denominator": 0,
            "ci95": [None, None],
            "world_equal_weight_mean": None,
            "world_equal_weight_n": 0,
            "null_reason": "分母为零",
        }
    rng = random.Random(20261231)
    boots: list[float] = []
    for _ in range(10000):
        sn = 0
        sd = 0
        for _ in range(n):
            idx = rng.randrange(n)
            sn += num_by_seed[idx]
            sd += den_by_seed[idx]
        if sd > 0:
            boots.append(sn / float(sd))
    boots.sort()
    ci95 = [round(boots[int(0.025 * (len(boots) - 1))], 6), round(boots[int(0.975 * (len(boots) - 1))], 6)] if boots else [None, None]
    ew_vals = [num_by_seed[i] / float(den_by_seed[i]) for i in range(n) if den_by_seed[i] > 0]
    return {
        "pooled_ratio": round(tot_n / float(tot_d), 6),
        "numerator": tot_n,
        "denominator": tot_d,
        "ci95": ci95,
        "world_equal_weight_mean": round(sum(ew_vals) / len(ew_vals), 6) if ew_vals else None,
        "world_equal_weight_n": len(ew_vals),
        "null_reason": None,
    }


def _load_batch_tables(bdir: Path) -> dict[str, Any]:
    if not (bdir / "runs.csv").exists():
        raise FileNotFoundError(f"Batch directory incomplete or missing runs.csv: {bdir}")
    runs = _read_csv(bdir / "runs.csv")
    agents = _read_csv(bdir / "agents.csv")
    lots = _read_csv(bdir / "lots.csv")
    trades = _read_csv(bdir / "trades.csv")
    runs_by_key = {r["run_key"]: r for r in runs}
    if len(runs_by_key) != len(runs):
        raise ValueError(f"Duplicate run_key in {bdir / 'runs.csv'}")
    agents_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    for a in agents:
        agents_by_run[a["run_key"]].append(a)
    lots_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    for l in lots:
        lots_by_run[l["run_key"]].append(l)
    trades_by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in trades:
        trades_by_run[t["run_key"]].append(t)
    out: dict[str, Any] = {
        "runs": runs,
        "runs_by_key": runs_by_key,
        "agents_by_run": agents_by_run,
        "lots_by_run": lots_by_run,
        "trades_by_run": trades_by_run,
        "summary": json.loads((bdir / "summary.json").read_text(encoding="utf-8")),
    }
    if (bdir / "shock_windows.csv").exists():
        out["shock_windows"] = _read_csv(bdir / "shock_windows.csv")
    if (bdir / "intraday_15m.csv").exists():
        out["intraday_15m"] = _read_csv(bdir / "intraday_15m.csv")
    return out


def _require_run(tbl: dict[str, Any], run_key: str, slot_label: str) -> dict[str, str]:
    r = tbl["runs_by_key"].get(run_key)
    if r is None:
        raise KeyError(f"Missing required run_key={run_key!r} in slot={slot_label!r} (refusing silent drop or zero fill)")
    return r


def _require_agent(tbl: dict[str, Any], run_key: str, agent_id: str, slot_label: str) -> dict[str, str]:
    for a in tbl["agents_by_run"].get(run_key, []):
        if a["agent_id"] == agent_id:
            return a
    raise KeyError(f"Missing agent_id={agent_id!r} in run_key={run_key!r} slot={slot_label!r}")


def _lot_level_m_vs_r_decomp(tbl: dict[str, Any], shock: str, seeds: list[int], *, env_prefix: str = "") -> dict[str, Any]:
    """Exact per-lot accounting contribution decomposition between M (MW_B4_S4) and R (REF_B2_S2)."""
    n = len(seeds)
    by_bucket_dw: dict[str, list[int]] = defaultdict(lambda: [0] * n)
    by_term_stats: dict[str, Counter[str]] = defaultdict(Counter)
    total_dw_worlds: list[int] = []

    for idx, sd in enumerate(sorted(seeds)):
        rkm = f"{env_prefix}{shock}__s{sd}__MW_B4_S4"
        rkr = f"{env_prefix}{shock}__s{sd}__REF_B2_S2"
        lots_m = {l["lot_id"]: l for l in tbl["lots_by_run"][rkm]}
        lots_r = {l["lot_id"]: l for l in tbl["lots_by_run"][rkr]}
        dw_sum_lots = 0
        for lid, lm in lots_m.items():
            lr = lots_r[lid]
            ct = lm["contract_type"]
            t_lbl = format_term_label_s(int(lm["entry_term_s"]))
            bkey = f"{ct}_{t_lbl}"
            settled_m = lm["settled_trade_id"] not in ("", "None")
            settled_r = lr["settled_trade_id"] not in ("", "None")
            fric_m = 100 if settled_m else 0
            fric_r = 100 if settled_r else 0
            cm = int(lm["seller_self_task_value_fen"]) + int(lm["buyer_task_value_fen"]) - fric_m
            cr = int(lr["seller_self_task_value_fen"]) + int(lr["buyer_task_value_fen"]) - fric_r
            dl = cm - cr
            dw_sum_lots += dl
            by_bucket_dw[bkey][idx] += dl
            by_bucket_dw[f"TERM_{t_lbl}"][idx] += dl
            by_term_stats[bkey]["lots_total"] += 1
            if settled_m and not settled_r:
                by_term_stats[bkey]["newly_settled_in_M"] += 1
            elif settled_r and not settled_m:
                by_term_stats[bkey]["lost_in_M"] += 1
            elif settled_m and settled_r:
                by_term_stats[bkey]["both_settled"] += 1
                if lm["buyer_user_id"] != lr["buyer_user_id"]:
                    by_term_stats[bkey]["swapped_buyer"] += 1
            else:
                by_term_stats[bkey]["neither_settled"] += 1
        wm = int(tbl["runs_by_key"][rkm]["welfare_fen"])
        wr = int(tbl["runs_by_key"][rkr]["welfare_fen"])
        if dw_sum_lots != (wm - wr):
            raise AssertionError(f"Lot decomposition mismatch on {rkm}: {dw_sum_lots} != {wm - wr}")
        total_dw_worlds.append(wm - wr)

    tot_dw_mean = sum(total_dw_worlds) / float(n)
    bucket_summary = {}
    for bk, arr in sorted(by_bucket_dw.items()):
        m_val = sum(arr) / float(n)
        bucket_summary[bk] = {
            "mean_contribution_fen": round(m_val, 2),
            "share_of_total_dw": round(m_val / tot_dw_mean, 4) if abs(tot_dw_mean) > 1e-9 else None,
            "boot10k": _boot10k(arr),
            "lot_transitions": dict(by_term_stats.get(bk, {})),
        }

    ben_r = {"BUYER": Counter(), "SELLER": Counter()}
    ben_n = {"BUYER": Counter(), "SELLER": Counter()}
    for sd in sorted(seeds):
        rkm = f"{env_prefix}{shock}__s{sd}__MW_B4_S4"
        rkr = f"{env_prefix}{shock}__s{sd}__REF_B2_S2"
        rkn = f"{env_prefix}{shock}__s{sd}__MW_B0_S0"
        am = {a["agent_id"]: a for a in tbl["agents_by_run"][rkm]}
        ar = {a["agent_id"]: a for a in tbl["agents_by_run"][rkr]}
        an = {a["agent_id"]: a for a in tbl["agents_by_run"].get(rkn, [])}
        for aid, a in am.items():
            side = a["side"]
            dr = int(a["net_utility_fen"]) - int(ar[aid]["net_utility_fen"])
            ben_r[side]["total"] += 1
            ben_r[side]["better" if dr > 0 else ("worse" if dr < 0 else "same")] += 1
            if aid in an:
                dn = int(a["net_utility_fen"]) - int(an[aid]["net_utility_fen"])
                ben_n[side]["total"] += 1
                ben_n[side]["better" if dn > 0 else ("worse" if dn < 0 else "same")] += 1

    return {
        "n_seeds": n,
        "total_dw_boot10k": _boot10k(total_dw_worlds),
        "exact_lot_sum_verified": True,
        "counterfactual_disclaimer": "逐包事后会计分解不等价于移除该类供给的反事实实验。",
        "by_bucket": bucket_summary,
        "agents_vs_R": {k: dict(v) for k, v in ben_r.items()},
        "agents_vs_N": {k: dict(v) for k, v in ben_n.items()},
    }


def _temporal_retry_audit(tbl: dict[str, Any], shock: str, seeds: list[int], arms: tuple[str, ...]) -> dict[str, Any]:
    """Strict temporal other-lot replacement audit across worlds (per-failed-lot & deduplicated (world, buyer_id))."""
    out: dict[str, Any] = {}
    for arm in arms:
        c_lots: Counter[str] = Counter()
        u_buyers: dict[str, set[tuple[str, str]]] = defaultdict(set)
        u_denom_replaced: set[tuple[str, str]] = set()
        u_denom_never: set[tuple[str, str]] = set()
        u_denom_merged: set[tuple[str, str]] = set()
        att_s = att_l = ulot_s = ulot_l = ubuy_s = ubuy_l = 0
        ew_rates: list[float] = []
        for sd in sorted(seeds):
            rk = f"{shock}__s{sd}__{arm}"
            trs = tbl["trades_by_run"].get(rk, [])
            settled = [t for t in trs if t["status"] == "SETTLED"]
            att_l += len(trs)
            att_s += len(settled)
            if trs:
                ew_rates.append(len(settled) / float(len(trs)))
            ulot_l += len({t["lot_id"] for t in trs})
            ulot_s += len({t["lot_id"] for t in settled})
            ubuy_l += len({t["buyer_user_id"] for t in trs})
            ubuy_s += len({t["buyer_user_id"] for t in settled})

            settled_by_lot = {t["lot_id"]: t for t in settled}
            settled_by_buyer: dict[str, list[dict[str, str]]] = defaultdict(list)
            for t in settled:
                settled_by_buyer[t["buyer_user_id"]].append(t)
            atts_by_lot: dict[str, list[dict[str, str]]] = defaultdict(list)
            for t in sorted(trs, key=lambda x: (int(x["locked_at_s"]), x["settlement_id"])):
                atts_by_lot[t["lot_id"]].append(t)

            for lid, atts in atts_by_lot.items():
                if atts[0]["status"] == "SETTLED":
                    continue
                c_lots["lots_with_first_failure"] += 1
                orig_b = atts[0]["buyer_user_id"]
                fail_ts = int(atts[0]["executed_at_s"]) if atts[0]["executed_at_s"] not in ("", "None") else int(atts[0]["delivery_deadline_at_s"])
                win = settled_by_lot.get(lid)
                if win is not None and win["buyer_user_id"] == orig_b:
                    c_lots["original_buyer_succeeded"] += 1
                    continue
                cat = "replaced" if win is not None else "never_delivered"
                c_lots[cat] += 1
                if cat == "replaced":
                    u_denom_replaced.add((rk, orig_b))
                else:
                    u_denom_never.add((rk, orig_b))
                u_denom_merged.add((rk, orig_b))

                others = [o for o in settled_by_buyer[orig_b] if o["lot_id"] != lid]
                o_before = [o for o in others if int(o["executed_at_s"]) <= fail_ts]
                o_after = [o for o in others if int(o["executed_at_s"]) > fail_ts]
                o_new_lock = [o for o in o_after if int(o["locked_at_s"]) > fail_ts]
                for tag, lst in (
                    ("any_time", others),
                    ("before_or_at", o_before),
                    ("strictly_after", o_after),
                    ("newly_locked_and_settled_after", o_new_lock),
                ):
                    if lst:
                        c_lots[f"{cat}_{tag}"] += 1
                        c_lots[f"merged_{tag}"] += 1
                        u_buyers[f"{cat}_{tag}"].add((rk, orig_b))
                        u_buyers[f"merged_{tag}"].add((rk, orig_b))
        out[arm] = {
            "delivery_rates_4way": {
                "by_attempt": {"settled": att_s, "locked": att_l, "rate": round(att_s / att_l, 6) if att_l else None},
                "by_world_equal_weight": {"n_worlds": len(ew_rates), "rate": round(sum(ew_rates) / len(ew_rates), 6) if ew_rates else None},
                "by_unique_lot": {"settled": ulot_s, "locked": ulot_l, "rate": round(ulot_s / ulot_l, 6) if ulot_l else None},
                "by_unique_buyer": {"settled": ubuy_s, "locked": ubuy_l, "rate": round(ubuy_s / ubuy_l, 6) if ubuy_l else None},
            },
            "by_failed_lot": dict(c_lots),
            "by_unique_world_buyer_denominators": {
                "replaced_unique_buyers": len(u_denom_replaced),
                "never_delivered_unique_buyers": len(u_denom_never),
                "merged_unique_buyers": len(u_denom_merged),
            },
            "by_unique_world_buyer": {k: len(v) for k, v in sorted(u_buyers.items())},
        }
    return out


def _aggregate_shock_exposure(tbl: dict[str, Any], shock: str, seeds: list[int], arms: tuple[str, ...], *, env_prefix: str = "") -> dict[str, Any]:
    sw_rows = tbl.get("shock_windows") or []
    by_rk: dict[str, dict[str, Any]] = {}
    for row in sw_rows:
        if row["scope"] == "affected_agents" and row["phase"] == "IN_SHOCK":
            by_rk[row["run_key"]] = json.loads(row.get("affected_exposure_json") or "{}")
    out: dict[str, Any] = {}
    for arm in arms:
        agg: Counter[str] = Counter()
        true_rep_worlds = 0
        for sd in sorted(seeds):
            rk = f"{env_prefix}{shock}__s{sd}__{arm}"
            exp = by_rk.get(rk) or {}
            for k, v in exp.items():
                if isinstance(v, int) and not isinstance(v, bool):
                    agg[k] += v
            if exp.get("true_repricing_testable"):
                true_rep_worlds += 1
        out[arm] = {"n_seeds": len(seeds), "true_repricing_testable_worlds": true_rep_worlds, **dict(agg)}
    return out


def _run_replay_single(
    *,
    shock: str,
    seed: int,
    target_agent: str | None,
    target_strategy: str | None,
    bg_buyer: str = "B2",
    bg_seller: str = "S2",
    market_mode: str = "DYNAMIC",
) -> tuple[Any, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    params = load_strategy_params(market_mode)
    bp = generate_world_blueprint(preset="standard", shock_name=shock, master_seed=seed, market_mode=market_mode)
    strats = {a.agent_id: build_strategy(bg_buyer if a.side == "BUYER" else bg_seller) for a in bp.agents}
    if target_agent and target_strategy:
        strats[target_agent] = build_strategy(target_strategy)
    with tempfile.TemporaryDirectory(prefix="tx_v042_rep_") as td:
        eng = SimulationEngine(db_path=Path(td) / "sim.db", blueprint=bp, strategies=strats, strategy_params=params, record_snapshots=False)
        try:
            summ = eng.run_to_end()
            decs = list(eng.decision_records)
            tasks = list(eng.task_records)
        finally:
            eng.close()
    return bp, summ, decs, tasks


def _detect_tier_direction(quote_series: list[dict[str, Any]]) -> str:
    for q in quote_series:
        tiers = q.get("tiers")
        if isinstance(tiers, list) and len(tiers) >= 2:
            mins = [int(t["min_remaining_s"]) for t in tiers]
            if all(mins[i] < mins[i + 1] for i in range(len(mins) - 1)):
                return "ASC"
            if all(mins[i] > mins[i + 1] for i in range(len(mins) - 1)):
                return "DESC"
    return "ASC"


def _build_full_trajectory_record(
    *,
    block_name: str,
    source_slot: str,
    run_key: str,
    shock: str,
    seed: int,
    target_agent: str,
    strategy_code: str,
    bp: Any,
    summ: dict[str, Any],
    decs: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    formal_tbl: dict[str, Any],
) -> dict[str, Any]:
    """Build complete Section 3.3 trajectory record and assert exact bit-level alignment with formal suite."""
    rf = _require_run(formal_tbl, run_key, source_slot)
    ag_f = _require_agent(formal_tbl, run_key, target_agent, source_slot)
    ag_x = next(a for a in summ["agents"] if a["agent_id"] == target_agent)

    if bp.input_digest != rf["input_digest"]:
        raise AssertionError(f"Trajectory {run_key} input_digest mismatch vs formal {source_slot}")
    if int(summ["welfare_fen"]) != int(rf["welfare_fen"]):
        raise AssertionError(f"Trajectory {run_key} welfare mismatch vs formal {source_slot}")
    if str(summ["result_digest"]) != str(rf["result_digest"]):
        raise AssertionError(f"Trajectory {run_key} result_digest mismatch vs formal {source_slot}")
    if int(ag_x["net_utility_fen"]) != int(ag_f["net_utility_fen"]):
        raise AssertionError(f"Trajectory {run_key} target utility mismatch vs formal {source_slot}")

    tr_by_sid = {t["settlement_id"]: t for t in summ["trades"]}
    quote_series: list[dict[str, Any]] = []
    for d in decs:
        if d["agent_id"] != target_agent:
            continue
        q = d.get("quote") or {}
        tiers = q.get("tiers")
        # Confirm ZERO internal SIMLOT- leak in strategy quote payloads!
        if "SIMLOT-" in json.dumps(q):
            raise AssertionError(f"Trajectory {run_key} leaked internal lot_id in quote payload")
        matched_tr = tr_by_sid.get(d.get("settlement_id")) if d.get("matched") else None
        match_detail = None
        if matched_tr is not None:
            e_s = int(matched_tr["quota_expires_at_s"])
            t_dec = int(d["sim_time_s"])
            dl_s = int(matched_tr["delivery_deadline_at_s"])
            match_detail = {
                "trade_id": matched_tr["trade_id"],
                "lot_id_expost": matched_tr["lot_id"],
                "ask_expiry_E_s": e_s,
                "remaining_at_t_s": e_s - t_dec,
                "delivery_deadline_D_s": dl_s,
                "guaranteed_E_minus_D_s": e_s - dl_s,
                "matched_tier_index": matched_tr["matched_tier_index"],
                "price_fen": int(matched_tr["price_fen"]),
                "status": matched_tr["status"],
                "executed_at_s": matched_tr.get("executed_at_s"),
            }
        quote_series.append(
            {
                "sim_time_s": int(d["sim_time_s"]),
                "sim_time_display": d.get("sim_time_display", ""),
                "trigger": d.get("trigger", ""),
                "action": d["action"],
                "ok": bool(d.get("ok")),
                "matched": bool(d.get("matched")),
                "available_fen": int(d.get("available_fen", 0)),
                "frozen_fen": int(d.get("frozen_fen", 0)),
                "tiers": tiers,
                "ask_price_fen": q.get("ask_price_fen"),
                "prediction": d.get("prediction"),
                "reason": d.get("reason", ""),
                "match_detail": match_detail,
            }
        )

    target_trades = [
        {
            "trade_id": t["trade_id"],
            "lot_id_expost": t["lot_id"],
            "entry_term_s": int(t["entry_term_s"]),
            "locked_at_s": int(t["locked_at_s"]),
            "E_s": int(t["quota_expires_at_s"]),
            "lock_remaining_s": int(t["lock_remaining_s"]),
            "D_s": int(t["delivery_deadline_at_s"]),
            "guaranteed_E_minus_D_s": int(t["guaranteed_remaining_s"]),
            "post_settlement_usable_s": t.get("post_settlement_usable_s"),
            "matched_tier_index": t["matched_tier_index"],
            "price_fen": int(t["price_fen"]),
            "actual_paid_fen": int(t["actual_paid_fen"]),
            "buyer_friction_fen": int(t["buyer_friction_fen"]),
            "status": t["status"],
            "failure_code": t.get("failure_code", ""),
            "executed_at_s": t.get("executed_at_s"),
            "buyer_tasks_completed": int(t["buyer_tasks_completed"]),
            "buyer_task_value_fen": int(t["buyer_task_value_fen"]),
            "buyer_expired_units": int(t["buyer_expired_units"]),
        }
        for t in summ["trades"]
        if t["buyer_user_id"] == target_agent or t["seller_user_id"] == target_agent
    ]
    target_tasks = [
        {
            "task_id": tk["task_id"],
            "use_at": int(tk["use_at"]),
            "required_units": int(tk["required_units"]),
            "value_fen": int(tk["value_fen"]),
            "completed": bool(tk["completed"]),
            "lot_id": tk.get("lot_id"),
            "miss_reason": tk.get("miss_reason"),
        }
        for tk in tasks
        if tk["agent_id"] == target_agent
    ]
    return {
        "block": block_name,
        "source_slot": source_slot,
        "run_key": run_key,
        "market_mode": "DYNAMIC",
        "shock_name": shock,
        "master_seed": int(seed),
        "target_agent_id": target_agent,
        "strategy_code": strategy_code,
        "strategy_name": ag_x["strategy"],
        "input_digest": bp.input_digest,
        "result_digest": summ["result_digest"],
        "welfare_fen": int(summ["welfare_fen"]),
        "target_utility_fen": int(ag_x["net_utility_fen"]),
        "target_cash_delta_fen": int(ag_x["cash_delta_fen"]),
        "target_completed_task_value_fen": int(ag_x["completed_task_value_fen"]),
        "target_friction_fen": int(ag_x["friction_fen"]),
        "tier_order_direction": _detect_tier_direction(quote_series),
        "quote_series": quote_series,
        "target_trades": target_trades,
        "target_tasks": target_tasks,
        "replay_command": (
            f"PYTHONPATH=src python3 -m tokenx.c2c.sim.cli replay --market-mode DYNAMIC --preset standard "
            f"--shock {shock} --seed {seed} --bg-buyer B2 --bg-seller S2 "
            f"--target-agent {target_agent} --target-strategy {strategy_code}"
        ),
    }


def _execute_74_trajectories(
    tbl_dyn_full: dict[str, Any], tbl_dyn_val: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute ALL 74 exact trajectory replays specified in Section 3.3 (strictly separate from 16,944 formal runs!)."""
    all_trajs: list[dict[str, Any]] = []
    replays_count = 0

    # Block 1: 60 replays (DYNAMIC 1001..1030, BASE vs DEADLINE_RUSH, SB_B4)
    block_60_pairs: list[dict[str, Any]] = []
    did_all: list[int] = []
    did_lock_changed: list[int] = []
    did_lock_unchanged: list[int] = []
    n_target_shocked = n_quote_seq_changed = n_lock_path_changed = 0
    n_common_ts_price_changed = n_pre_shock_notice_diff = n_timing_changed = n_cancel_changed = 0

    for sd in range(1001, 1031):
        tb = f"wb_{(sd % 8) + 1:02d}"
        bp_b, sum_b, dec_b, tsk_b = _run_replay_single(shock="BASE", seed=sd, target_agent=tb, target_strategy="B4")
        replays_count += 1
        bp_r, sum_r, dec_r, tsk_r = _run_replay_single(shock="DEADLINE_RUSH", seed=sd, target_agent=tb, target_strategy="B4")
        replays_count += 1

        trj_b = _build_full_trajectory_record(
            block_name="block_60_deadline_rush",
            source_slot="dynamic_full_1001_1030",
            run_key=f"BASE__s{sd}__SB_B4",
            shock="BASE",
            seed=sd,
            target_agent=tb,
            strategy_code="B4",
            bp=bp_b,
            summ=sum_b,
            decs=dec_b,
            tasks=tsk_b,
            formal_tbl=tbl_dyn_full,
        )
        trj_r = _build_full_trajectory_record(
            block_name="block_60_deadline_rush",
            source_slot="dynamic_full_1001_1030",
            run_key=f"DEADLINE_RUSH__s{sd}__SB_B4",
            shock="DEADLINE_RUSH",
            seed=sd,
            target_agent=tb,
            strategy_code="B4",
            bp=bp_r,
            summ=sum_r,
            decs=dec_r,
            tasks=tsk_r,
            formal_tbl=tbl_dyn_full,
        )
        all_trajs.extend([trj_b, trj_r])

        shock_trigger_s = bp_r.shocks[0].trigger_at_s
        target_shocked = tb in set(bp_r.shocks[0].affected_agents)
        if target_shocked:
            n_target_shocked += 1

        qb = [x for x in trj_b["quote_series"] if x["action"] in ("PLACE_BUY", "CANCEL_BUY") and x["ok"]]
        qr = [x for x in trj_r["quote_series"] if x["action"] in ("PLACE_BUY", "CANCEL_BUY") and x["ok"]]
        seq_b = [(x["sim_time_s"], x["action"], x["tiers"]) for x in qb]
        seq_r = [(x["sim_time_s"], x["action"], x["tiers"]) for x in qr]
        quote_seq_changed = seq_b != seq_r
        if quote_seq_changed:
            n_quote_seq_changed += 1

        pre_notices = [t.task_id for t in bp_r.tasks if t.agent_id == tb and t.from_shock and t.notice_at < shock_trigger_s]
        if pre_notices:
            n_pre_shock_notice_diff += 1

        place_b_t = {x["sim_time_s"]: x["tiers"] for x in qb if x["action"] == "PLACE_BUY"}
        place_r_t = {x["sim_time_s"]: x["tiers"] for x in qr if x["action"] == "PLACE_BUY"}
        common_ts = sorted(set(place_b_t.keys()) & set(place_r_t.keys()))
        common_price_changed = any(place_b_t[t] != place_r_t[t] for t in common_ts)
        timing_changed = set(place_b_t.keys()) != set(place_r_t.keys())
        cancel_changed = [x["sim_time_s"] for x in qb if x["action"] == "CANCEL_BUY"] != [x["sim_time_s"] for x in qr if x["action"] == "CANCEL_BUY"]
        if common_price_changed:
            n_common_ts_price_changed += 1
        if timing_changed:
            n_timing_changed += 1
        if cancel_changed:
            n_cancel_changed += 1

        lk_b = [(t["locked_at_s"], t["lot_id_expost"], t["price_fen"], t["status"]) for t in trj_b["target_trades"]]
        lk_r = [(t["locked_at_s"], t["lot_id_expost"], t["price_fen"], t["status"]) for t in trj_r["target_trades"]]
        lock_changed = lk_b != lk_r
        if lock_changed:
            n_lock_path_changed += 1

        u_r_b = int(_require_agent(tbl_dyn_full, f"BASE__s{sd}__REF_B2_S2", tb, "dynamic_full_1001_1030")["net_utility_fen"])
        u_r_r = int(_require_agent(tbl_dyn_full, f"DEADLINE_RUSH__s{sd}__REF_B2_S2", tb, "dynamic_full_1001_1030")["net_utility_fen"])
        diff_base = trj_b["target_utility_fen"] - u_r_b
        diff_rush = trj_r["target_utility_fen"] - u_r_r
        did_val = diff_rush - diff_base
        did_all.append(did_val)
        (did_lock_changed if lock_changed else did_lock_unchanged).append(did_val)
        block_60_pairs.append(
            {
                "seed": sd,
                "target_buyer_id": tb,
                "target_directly_shocked": target_shocked,
                "pre_shock_rush_notices_count": len(pre_notices),
                "quote_seq_changed": quote_seq_changed,
                "common_ts_price_changed": common_price_changed,
                "timing_changed": timing_changed,
                "cancel_changed": cancel_changed,
                "lock_path_changed": lock_changed,
                "base_diff_b4_minus_r_fen": diff_base,
                "rush_diff_b4_minus_r_fen": diff_rush,
                "did_fen": did_val,
            }
        )

    # Block 2: 8 replays (DYNAMIC BASE 3005, 3039, 3093, 3108: SB_B4 vs SB_B4_2H)
    block_8_cases: list[dict[str, Any]] = []
    for sd in (3005, 3039, 3093, 3108):
        tb = f"wb_{(sd % 8) + 1:02d}"
        c8: dict[str, Any] = {"seed": sd, "target_buyer_id": tb}
        for arm_lbl, st_code in (("SB_B4", "B4"), ("SB_B4_2H", "B4_2H")):
            bp_x, sum_x, dec_x, tsk_x = _run_replay_single(shock="BASE", seed=sd, target_agent=tb, target_strategy=st_code)
            replays_count += 1
            trj = _build_full_trajectory_record(
                block_name="block_8_grid_coupling",
                source_slot="dynamic_val_3001_3120",
                run_key=f"BASE__s{sd}__{arm_lbl}",
                shock="BASE",
                seed=sd,
                target_agent=tb,
                strategy_code=st_code,
                bp=bp_x,
                summ=sum_x,
                decs=dec_x,
                tasks=tsk_x,
                formal_tbl=tbl_dyn_val,
            )
            all_trajs.append(trj)
            c8[arm_lbl] = {
                "target_utility_fen": trj["target_utility_fen"],
                "welfare_fen": trj["welfare_fen"],
                "place_buy_events": [q for q in trj["quote_series"] if q["action"] == "PLACE_BUY" and q["ok"]],
                "target_trades": trj["target_trades"],
            }
        c8["delta_u_b4_minus_2h_fen"] = c8["SB_B4"]["target_utility_fen"] - c8["SB_B4_2H"]["target_utility_fen"]
        c8["delta_w_b4_minus_2h_fen"] = c8["SB_B4"]["welfare_fen"] - c8["SB_B4_2H"]["welfare_fen"]
        block_8_cases.append(c8)

    # Block 3: 6 replays (DYNAMIC BASE 3028, 3029, 3111: SB_B4 vs REF_B2_S2)
    block_6_cases: list[dict[str, Any]] = []
    for sd in (3028, 3029, 3111):
        tb = f"wb_{(sd % 8) + 1:02d}"
        c6: dict[str, Any] = {"seed": sd, "target_buyer_id": tb}
        for arm_lbl, st_code in (("SB_B4", "B4"), ("REF_B2_S2", "B2")):
            bp_x, sum_x, dec_x, tsk_x = _run_replay_single(shock="BASE", seed=sd, target_agent=tb, target_strategy=st_code)
            replays_count += 1
            trj = _build_full_trajectory_record(
                block_name="block_6_single_buyer_cases",
                source_slot="dynamic_val_3001_3120",
                run_key=f"BASE__s{sd}__{arm_lbl}",
                shock="BASE",
                seed=sd,
                target_agent=tb,
                strategy_code=st_code,
                bp=bp_x,
                summ=sum_x,
                decs=dec_x,
                tasks=tsk_x,
                formal_tbl=tbl_dyn_val,
            )
            all_trajs.append(trj)
            pkgs = [
                {
                    "lot_id_expost": t["lot_id_expost"],
                    "entry_term_s": t["entry_term_s"],
                    "price_fen": t["actual_paid_fen"],
                    "friction_fen": t["buyer_friction_fen"],
                    "buyer_tasks_completed": t["buyer_tasks_completed"],
                    "buyer_task_value_fen": t["buyer_task_value_fen"],
                    "package_net_pnl_fen": t["buyer_task_value_fen"] - t["actual_paid_fen"] - t["buyer_friction_fen"],
                    "buyer_expired_units": t["buyer_expired_units"],
                }
                for t in trj["target_trades"]
                if t["status"] == "SETTLED"
            ]
            if sum(p["package_net_pnl_fen"] for p in pkgs) != trj["target_utility_fen"]:
                raise AssertionError(f"Package PnL sum mismatch on {sd}/{arm_lbl}")
            c6[arm_lbl] = {
                "target_utility_fen": trj["target_utility_fen"],
                "welfare_fen": trj["welfare_fen"],
                "packages": pkgs,
            }
        c6["delta_u_b4_minus_r_fen"] = c6["SB_B4"]["target_utility_fen"] - c6["REF_B2_S2"]["target_utility_fen"]
        block_6_cases.append(c6)

    assert replays_count == 74 and len(all_trajs) == 74
    summary_74 = {
        "total_extra_replays": replays_count,
        "excluded_from_16944_formal_count": True,
        "block_60_deadline_rush": {
            "n_replays": 60,
            "n_worlds": 30,
            "target_directly_shocked_count": n_target_shocked,
            "quote_seq_changed_count": n_quote_seq_changed,
            "pre_shock_rush_notice_worlds": n_pre_shock_notice_diff,
            "common_ts_price_changed_count": n_common_ts_price_changed,
            "timing_changed_count": n_timing_changed,
            "cancel_changed_count": n_cancel_changed,
            "lock_path_changed_count": n_lock_path_changed,
            "did_all_30_boot10k": _boot10k(did_all),
            "did_contribution_lock_changed_sum_fen": sum(did_lock_changed),
            "did_contribution_lock_changed_mean_over_30_fen": round(sum(did_lock_changed) / 30.0, 2),
            "did_contribution_lock_unchanged_sum_fen": sum(did_lock_unchanged),
            "did_contribution_lock_unchanged_mean_over_30_fen": round(sum(did_lock_unchanged) / 30.0, 2),
            "per_seed": block_60_pairs,
        },
        "block_8_grid_coupling": {"n_replays": 8, "cases": block_8_cases},
        "block_6_single_buyer_cases": {"n_replays": 6, "cases": block_6_cases},
    }
    full_payload_74 = {
        "engine_version": ENGINE_VERSION,
        "code_fingerprint": compute_code_fingerprint(),
        "total_extra_replays": 74,
        "excluded_from_16944_formal_count": True,
        "summary": summary_74,
        "trajectories": all_trajs,
    }
    return full_payload_74, summary_74


def _extract_128_d4_trajectories(
    suite_root: Path, tbl_d: dict[str, Any], d_prog: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ALL 128 D4 MW_B4_S4 trajectories directly from formal group_d_shift progress.json (0 extra replays!)."""
    trajs_128: list[dict[str, Any]] = []
    agg_by_env: dict[str, Counter[str]] = {
        "D4_SELLER_RETURN": Counter(),
        "D4_DELAY_SELLER_RETURN": Counter(),
    }
    worlds_with_testable: Counter[str] = Counter()

    for env_name in ("D4_SELLER_RETURN", "D4_DELAY_SELLER_RETURN"):
        for sd in range(5001, 5065):
            rk = f"{env_name}__SELLER_RETURN__s{sd}__MW_B4_S4"
            rf = _require_run(tbl_d, rk, "group_d_shift")
            prec = d_prog[rk]
            if prec["input_digest"] != rf["input_digest"] or int(prec["welfare_fen"]) != int(rf["welfare_fen"]) or prec["result_digest"] != rf["result_digest"]:
                raise AssertionError(f"D4 formal progress vs runs.csv mismatch on {rk}")

            swa = prec.get("shock_window_activity") or {}
            aae = swa.get("affected_agent_exposure") or {}
            per_ag = aae.get("per_agent") or []
            opps_ev = prec.get("opportunity_events") or []
            oi = prec.get("order_intervals") or {}
            aff_dq = oi.get("affected_decision_quotes") or {}
            md_ev = prec.get("markdown_events") or []

            if aae.get("true_repricing_testable"):
                worlds_with_testable[env_name] += 1

            sellers_list: list[dict[str, Any]] = []
            for pa in per_ag:
                aid = str(pa["agent_id"])
                a0 = int(pa["window_start_s"])
                a1 = int(pa["window_end_s"])
                own_opps = sorted(
                    [ev for ev in opps_ev if str(ev[2]) == aid and a0 <= int(ev[0]) < a1],
                    key=lambda x: int(x[0]),
                )
                dq = aff_dq.get(aid) or {}
                pre_last_q = dq.get("pre_last_quote")
                pre_last_h = dq.get("pre_last_quote_hash")
                win_places = dq.get("window_place_quotes") or []
                price_changed_on_relist = False
                if pa.get("relisted_in_window"):
                    for wq in win_places:
                        if pre_last_h is None or wq[2] != pre_last_h:
                            price_changed_on_relist = True
                            break
                auto_md_win = [m for m in md_ev if m["seller_user_id"] == aid and a0 <= int(m["triggered_at_s"]) < a1]
                win_events = [
                    {
                        "sim_time_s": int(ev[0]),
                        "action": str(ev[5]),
                        "ok": bool(int(ev[6]) == 1),
                        "category": str(ev[7]),
                        "best_spread_fen": ev[8],
                        "matched": bool(int(ev[9]) == 1),
                    }
                    for ev in own_opps
                ]
                sellers_list.append(
                    {
                        "agent_id": aid,
                        "window_start_s": a0,
                        "window_end_s": a1,
                        "has_unsold_listable_lot_at_shock": bool(pa.get("has_unsold_listable_lot_at_shock")),
                        "had_open_order_in_window": bool(pa.get("had_open_order_in_window")),
                        "encountered_two_sided_compatible_quote": bool(pa.get("encountered_two_sided_compatible_quote")),
                        "true_repricing_testable": bool(pa.get("true_repricing_testable")),
                        "cancelled_in_window": bool(pa.get("cancelled_in_window")),
                        "relisted_in_window": bool(pa.get("relisted_in_window")),
                        "sequential_relisted_in_window": bool(pa.get("sequential_relisted_in_window")),
                        "price_changed_on_relist": price_changed_on_relist,
                        "auto_markdown_count_in_window": len(auto_md_win),
                        "repriced_in_window": bool(pa.get("repriced_in_window")),
                        "locked_in_window": bool(pa.get("locked_in_window")),
                        "settled_in_window": bool(pa.get("settled_in_window")),
                        "pre_last_quote": pre_last_q,
                        "window_place_quotes": win_places,
                        "window_events": win_events,
                    }
                )
                agg_by_env[env_name]["affected_seller_person_runs"] += 1
                for flag_k in (
                    "has_unsold_listable_lot_at_shock",
                    "true_repricing_testable",
                    "cancelled_in_window",
                    "relisted_in_window",
                    "sequential_relisted_in_window",
                    "repriced_in_window",
                    "settled_in_window",
                ):
                    if pa.get(flag_k):
                        agg_by_env[env_name][flag_k] += 1
                if price_changed_on_relist:
                    agg_by_env[env_name]["price_changed_on_relist"] += 1
                if auto_md_win:
                    agg_by_env[env_name]["had_auto_markdown_in_window"] += 1

            trajs_128.append(
                {
                    "env_name": env_name,
                    "shock_name": "SELLER_RETURN",
                    "master_seed": sd,
                    "run_key": rk,
                    "input_digest": rf["input_digest"],
                    "result_digest": rf["result_digest"],
                    "welfare_fen": int(rf["welfare_fen"]),
                    "true_repricing_testable": bool(aae.get("true_repricing_testable")),
                    "affected_sellers": sellers_list,
                }
            )

    summary_128 = {
        "total_trajectories": len(trajs_128),
        "extracted_from_formal_group_d": True,
        "extra_replays_executed": 0,
        "by_env": {
            env: {
                "n_worlds": 64,
                "true_repricing_testable_worlds": int(worlds_with_testable[env]),
                **dict(agg_by_env[env]),
            }
            for env in ("D4_SELLER_RETURN", "D4_DELAY_SELLER_RETURN")
        },
    }
    full_128 = {
        "engine_version": ENGINE_VERSION,
        "code_fingerprint": compute_code_fingerprint(),
        "extracted_from_formal_group_d": True,
        "extra_replays_executed": 0,
        "summary": summary_128,
        "trajectories": trajs_128,
    }
    return full_128, summary_128


def analyze_v042_suite(
    suite_root: Path,
    out_dir: Path,
    *,
    skip_replays: bool = False,
    ref_576_path: Path | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    all_slots = (*AD_SLOTS, "group_e_supplement")
    tables: dict[str, dict[str, Any]] = {sl: _load_batch_tables(suite_root / sl) for sl in all_slots}

    # ---- 1. Group A summary & Appendix A batch digests ----
    def _ad_row(sl: str, r: dict[str, str]) -> list[Any]:
        return [
            sl,
            str(r["run_key"]),
            str(r["input_digest"]),
            int(r["welfare_fen"]),
            int(r["buyer_utility_sum_fen"]),
            int(r["seller_utility_sum_fen"]),
            int(r["tasks_completed"]),
            int(r["locked_count"]),
            int(r["settled_count"]),
            int(r["settled_volume_fen"]),
            int(r["markdown_triggered_count"]),
        ]

    appendix_a: dict[str, Any] = {}
    merged_ad_rows: list[list[Any]] = []
    ad_totals: Counter[str] = Counter()
    for sl in AD_SLOTS:
        t = tables[sl]
        sl_rows = [_ad_row(sl, r) for r in t["runs"]]
        merged_ad_rows.extend(sl_rows)
        appendix_a[sl] = {"rows": len(sl_rows), "sha256": _ref_digest(sl_rows)}
        ad_totals["runs"] += len(t["runs"])
        ad_totals["agents"] += sum(len(v) for v in t["agents_by_run"].values())
        ad_totals["lots"] += sum(len(v) for v in t["lots_by_run"].values())
        ad_totals["locked"] += sum(int(r["locked_count"]) for r in t["runs"])
        ad_totals["settled"] += sum(int(r["settled_count"]) for r in t["runs"])
        ad_totals["markdown"] += sum(int(r["markdown_triggered_count"]) for r in t["runs"])
        ad_totals["bins"] += len(t.get("intraday_15m") or [])
        ad_totals["shock_windows"] += len(t.get("shock_windows") or [])
    appendix_a["MERGED_16368"] = {"rows": len(merged_ad_rows), "sha256": _ref_digest(merged_ad_rows)}

    tv = tables["dynamic_val_3001_3120"]
    val_seeds = list(range(3001, 3121))
    b4_minus_b2_val, reg_diffs_val, rush_diffs_val = [], [], []
    for sd in val_seeds:
        rk4, rk2 = f"BASE__s{sd}__SB_B4", f"BASE__s{sd}__REF_B2_S2"
        tb = _require_run(tv, rk4, "dynamic_val_3001_3120")["target_buyer_id"]
        a4 = _require_agent(tv, rk4, tb, "dynamic_val_3001_3120")
        a2 = _require_agent(tv, rk2, tb, "dynamic_val_3001_3120")
        du = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
        b4_minus_b2_val.append(du)
        (reg_diffs_val if "REGULAR" in a4["role"] else rush_diffs_val).append(du)

    group_a_analysis = {
        "ad_totals": dict(ad_totals),
        "dynamic_val_3001_3120": {
            "primary_b4_minus_b2": _boot10k(b4_minus_b2_val),
            "regular_b4_minus_b2": _boot10k(reg_diffs_val),
            "rush_b4_minus_b2": _boot10k(rush_diffs_val),
            "rush_minus_regular_direct": _boot_group_diff(rush_diffs_val, reg_diffs_val),
            "market_m_vs_r_lot_decomp": _lot_level_m_vs_r_decomp(tv, "BASE", val_seeds),
        },
        "dynamic_full_1001_1030": {
            "seller_return_exposure": _aggregate_shock_exposure(tables["dynamic_full_1001_1030"], "SELLER_RETURN", list(range(1001, 1031)), ("REF_B2_S2", "MW_B4_S4")),
            "slow_delivery_temporal_retry": _temporal_retry_audit(tables["dynamic_full_1001_1030"], "SLOW_DELIVERY", list(range(1001, 1031)), ("REF_B2_S2", "MW_B4_S4")),
        },
    }

    # ---- 2. Group B 11-comparison cross-batch table (1,320 rows, explicit source slot/arm!) ----
    tb_tbl = tables["group_b_ablation"]
    b_u: dict[str, list[int]] = defaultdict(list)
    b_w: dict[str, list[int]] = defaultdict(list)
    b_cross_rows: list[dict[str, Any]] = []

    b_comp_meta = [
        ("U_P_minus_T", "target_buyer_U", "group_b_ablation:SB_B4_PRIOR_ONLY", "dynamic_val_3001_3120:SB_B4_STATIC", "U(P) - U(T)", "cross_batch"),
        ("U_B_minus_P", "target_buyer_U", "dynamic_val_3001_3120:SB_B4", "group_b_ablation:SB_B4_PRIOR_ONLY", "U(B) - U(P)", "cross_batch"),
        ("U_F_minus_T", "target_buyer_U", "group_b_ablation:SB_B4_UNIFORM_START", "dynamic_val_3001_3120:SB_B4_STATIC", "U(F) - U(T)", "cross_batch"),
        ("U_B_minus_F", "target_buyer_U", "dynamic_val_3001_3120:SB_B4", "group_b_ablation:SB_B4_UNIFORM_START", "U(B) - U(F)", "cross_batch"),
        ("U_B_minus_P_minus_F_plus_T", "target_buyer_U_interaction", "dynamic_val+group_b:B,T", "group_b:P,F", "U(B) - U(P) - U(F) + U(T)", "cross_batch"),
        ("U_H_minus_P", "target_buyer_U", "group_b_ablation:SB_B4_HOLD_RATE", "group_b_ablation:SB_B4_PRIOR_ONLY", "U(H) - U(P)", "within_group_b"),
        ("U_B_minus_H", "target_buyer_U", "dynamic_val_3001_3120:SB_B4", "group_b_ablation:SB_B4_HOLD_RATE", "U(B) - U(H)", "cross_batch"),
        ("U_B_minus_Q", "target_buyer_U", "dynamic_val_3001_3120:SB_B4", "group_b_ablation:SB_B4_NO_WAIT", "U(B) - U(Q)", "cross_batch"),
        ("U_B_minus_Y", "target_buyer_U", "dynamic_val_3001_3120:SB_B4", "dynamic_val_3001_3120:SB_B4_2H", "U(B) - U(Y)", "pure_group_a_ref"),
        ("W_B_minus_Y", "market_W", "dynamic_val_3001_3120:SB_B4", "dynamic_val_3001_3120:SB_B4_2H", "W(B) - W(Y)", "pure_group_a_ref"),
        ("W_M_minus_G2", "market_W", "dynamic_val_3001_3120:MW_B4_S4", "group_b_ablation:MW_B4_2H_S4", "W(M) - W(G2)", "cross_batch"),
    ]
    b_vals_by_cid: dict[str, list[int]] = defaultdict(list)

    for sd in val_seeds:
        tb_id = _require_run(tv, f"BASE__s{sd}__SB_B4", "dynamic_val_3001_3120")["target_buyer_id"]
        ref_dig = _require_run(tv, f"BASE__s{sd}__REF_B2_S2", "dynamic_val_3001_3120")["input_digest"]
        vals_u_sd: dict[str, int] = {}
        vals_w_sd: dict[str, int] = {}
        for lbl, src, s_lbl, arm in (
            ("B", tv, "dynamic_val_3001_3120", "SB_B4"),
            ("T", tv, "dynamic_val_3001_3120", "SB_B4_STATIC"),
            ("Y", tv, "dynamic_val_3001_3120", "SB_B4_2H"),
            ("P", tb_tbl, "group_b_ablation", "SB_B4_PRIOR_ONLY"),
            ("F", tb_tbl, "group_b_ablation", "SB_B4_UNIFORM_START"),
            ("H", tb_tbl, "group_b_ablation", "SB_B4_HOLD_RATE"),
            ("Q", tb_tbl, "group_b_ablation", "SB_B4_NO_WAIT"),
        ):
            rk = f"BASE__s{sd}__{arm}"
            r = _require_run(src, rk, s_lbl)
            if r["input_digest"] != ref_dig:
                raise AssertionError(f"Group B input_digest mismatch on {s_lbl}/{rk}")
            ag = _require_agent(src, rk, tb_id, s_lbl)
            vals_u_sd[lbl] = int(ag["net_utility_fen"])
            vals_w_sd[lbl] = int(r["welfare_fen"])
            b_u[lbl].append(vals_u_sd[lbl])
            b_w[lbl].append(vals_w_sd[lbl])
        rm = _require_run(tv, f"BASE__s{sd}__MW_B4_S4", "dynamic_val_3001_3120")
        rg2 = _require_run(tb_tbl, f"BASE__s{sd}__MW_B4_2H_S4", "group_b_ablation")
        if rg2["input_digest"] != ref_dig:
            raise AssertionError(f"Group B G2 input_digest mismatch on seed={sd}")
        vals_w_sd["M"] = int(rm["welfare_fen"])
        vals_w_sd["G2"] = int(rg2["welfare_fen"])

        computed_sd = {
            "U_P_minus_T": (vals_u_sd["P"] - vals_u_sd["T"], tb_id),
            "U_B_minus_P": (vals_u_sd["B"] - vals_u_sd["P"], tb_id),
            "U_F_minus_T": (vals_u_sd["F"] - vals_u_sd["T"], tb_id),
            "U_B_minus_F": (vals_u_sd["B"] - vals_u_sd["F"], tb_id),
            "U_B_minus_P_minus_F_plus_T": (vals_u_sd["B"] - vals_u_sd["P"] - vals_u_sd["F"] + vals_u_sd["T"], tb_id),
            "U_H_minus_P": (vals_u_sd["H"] - vals_u_sd["P"], tb_id),
            "U_B_minus_H": (vals_u_sd["B"] - vals_u_sd["H"], tb_id),
            "U_B_minus_Q": (vals_u_sd["B"] - vals_u_sd["Q"], tb_id),
            "U_B_minus_Y": (vals_u_sd["B"] - vals_u_sd["Y"], tb_id),
            "W_B_minus_Y": (vals_w_sd["B"] - vals_w_sd["Y"], "MARKET"),
            "W_M_minus_G2": (vals_w_sd["M"] - vals_w_sd["G2"], "MARKET"),
        }
        for cid, metric, src_a, src_b, formula, origin_tag in b_comp_meta:
            val, tid = computed_sd[cid]
            b_vals_by_cid[cid].append(val)
            b_cross_rows.append(
                {
                    "comparison": cid,
                    "master_seed": sd,
                    "shock_name": "BASE",
                    "metric": metric,
                    "unit": "fen",
                    "target_id": tid,
                    "value_fen": val,
                    "source_a": src_a,
                    "source_b": src_b,
                    "formula": formula,
                    "origin": origin_tag,
                }
            )

    _write_csv(
        out_dir / "group_b_cross_batch_1320.csv",
        ["comparison", "master_seed", "shock_name", "metric", "unit", "target_id", "value_fen", "source_a", "source_b", "formula", "origin"],
        b_cross_rows,
    )
    group_b_analysis = {
        "n_seeds": 120,
        "cross_batch_rows": len(b_cross_rows),
        "input_digest_cross_ref_verified": True,
        "mean_u_by_arm_fen": {k: round(sum(v) / len(v), 2) for k, v in b_u.items()},
        "cross_batch_11": {
            cid: {
                "metric": metric,
                "source_a": src_a,
                "source_b": src_b,
                "formula": formula,
                "origin": origin_tag,
                **_boot10k(b_vals_by_cid[cid]),
            }
            for cid, metric, src_a, src_b, formula, origin_tag in b_comp_meta
        },
    }

    # ---- 3. Group C Confirmatory 5-shock OOS Reproduction (4001..4120) ----
    tc = tables["group_c_oos"]
    c_seeds = list(range(4001, 4121))
    c_5shock_sums, c_5shock_reg, c_5shock_rush = [], [], []
    c_5shock_per_seed_csv: list[dict[str, Any]] = []
    c_b4_hr_5shock_sums: list[int] = []
    c_m_r_5shock_sums: list[int] = []
    c_inter_5shock_sums: list[int] = []

    for sd in c_seeds:
        tb = _require_run(tc, f"BASE__s{sd}__SB_B4", "group_c_oos")["target_buyer_id"]
        role = _require_agent(tc, f"BASE__s{sd}__SB_B4", tb, "group_c_oos")["role"]
        h_vals: dict[str, int] = {}
        s5_hr = s5_mr = s5_int = 0
        for sh in ALL_SHOCKS:
            a4 = _require_agent(tc, f"{sh}__s{sd}__SB_B4", tb, "group_c_oos")
            a2 = _require_agent(tc, f"{sh}__s{sd}__REF_B2_S2", tb, "group_c_oos")
            ahr = _require_agent(tc, f"{sh}__s{sd}__SB_B4_HOLD_RATE", tb, "group_c_oos")
            h_vals[sh] = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
            s5_hr += int(a4["net_utility_fen"]) - int(ahr["net_utility_fen"])
            w44 = int(_require_run(tc, f"{sh}__s{sd}__MW_B4_S4", "group_c_oos")["welfare_fen"])
            w42 = int(_require_run(tc, f"{sh}__s{sd}__MW_B4_S2", "group_c_oos")["welfare_fen"])
            w24 = int(_require_run(tc, f"{sh}__s{sd}__MW_B2_S4", "group_c_oos")["welfare_fen"])
            w22 = int(_require_run(tc, f"{sh}__s{sd}__REF_B2_S2", "group_c_oos")["welfare_fen"])
            s5_mr += w44 - w22
            s5_int += w44 - w42 - w24 + w22
        s5 = sum(h_vals.values())
        c_5shock_sums.append(s5)
        c_b4_hr_5shock_sums.append(s5_hr)
        c_m_r_5shock_sums.append(s5_mr)
        c_inter_5shock_sums.append(s5_int)
        (c_5shock_reg if "REGULAR" in role else c_5shock_rush).append(s5)
        c_5shock_per_seed_csv.append(
            {
                "master_seed": sd,
                "target_buyer_id": tb,
                "role": role,
                **h_vals,
                "sum_5shock_fen": s5,
                "mean_5shock_fen": round(s5 / 5.0, 2),
            }
        )

    _write_csv(
        out_dir / "group_c_primary_5shock_per_seed.csv",
        ["master_seed", "target_buyer_id", "role", *ALL_SHOCKS, "sum_5shock_fen", "mean_5shock_fen"],
        c_5shock_per_seed_csv,
    )

    c_by_shock: dict[str, Any] = {}
    all_5_bonf_pos = True
    for sh in ALL_SHOCKS:
        d_b4_r, d_b4_hr, d_b4_st, d_s4_s2, d_s4_s3 = [], [], [], [], []
        d_m_r, d_m_n, d_r_n, d_42_r, d_24_r, inter_tot, inter_b, inter_s = [], [], [], [], [], [], [], []
        decomp_tv, decomp_cash, decomp_fric = [], [], []
        dw_sb, other11_sb, sell12_sb = [], [], []
        worst_cases: list[dict[str, Any]] = []
        for sd in c_seeds:
            tb = _require_run(tc, f"{sh}__s{sd}__SB_B4", "group_c_oos")["target_buyer_id"]
            ts = _require_run(tc, f"{sh}__s{sd}__SS_S4", "group_c_oos")["target_seller_id"]
            a4 = _require_agent(tc, f"{sh}__s{sd}__SB_B4", tb, "group_c_oos")
            a2 = _require_agent(tc, f"{sh}__s{sd}__REF_B2_S2", tb, "group_c_oos")
            ahr = _require_agent(tc, f"{sh}__s{sd}__SB_B4_HOLD_RATE", tb, "group_c_oos")
            ast = _require_agent(tc, f"{sh}__s{sd}__SB_B4_STATIC", tb, "group_c_oos")
            du = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
            dtv = int(a4["completed_task_value_fen"]) - int(a2["completed_task_value_fen"])
            dcash = int(a4["cash_delta_fen"]) - int(a2["cash_delta_fen"])
            dfric = -(int(a4["friction_fen"]) - int(a2["friction_fen"]))
            if dtv + dcash + dfric != du:
                raise AssertionError(f"Group C decomposition identity failed on {sh}/s{sd}")
            d_b4_r.append(du)
            decomp_tv.append(dtv)
            decomp_cash.append(dcash)
            decomp_fric.append(dfric)
            d_b4_hr.append(int(a4["net_utility_fen"]) - int(ahr["net_utility_fen"]))
            d_b4_st.append(int(a4["net_utility_fen"]) - int(ast["net_utility_fen"]))

            # Target + other 11 buyers + 12 sellers == ΔW check!
            r_sb4 = _require_run(tc, f"{sh}__s{sd}__SB_B4", "group_c_oos")
            r_ref = _require_run(tc, f"{sh}__s{sd}__REF_B2_S2", "group_c_oos")
            dw_s = int(r_sb4["welfare_fen"]) - int(r_ref["welfare_fen"])
            db_other = (int(r_sb4["buyer_utility_sum_fen"]) - int(a4["net_utility_fen"])) - (int(r_ref["buyer_utility_sum_fen"]) - int(a2["net_utility_fen"]))
            ds_all = int(r_sb4["seller_utility_sum_fen"]) - int(r_ref["seller_utility_sum_fen"])
            if du + db_other + ds_all != dw_s:
                raise AssertionError(f"Group C stakeholder sum != ΔW on {sh}/s{sd}")
            dw_sb.append(dw_s)
            other11_sb.append(db_other)
            sell12_sb.append(ds_all)
            if du < 0:
                worst_cases.append({"seed": sd, "target_buyer_id": tb, "role": a4["role"], "u_b4": int(a4["net_utility_fen"]), "u_r": int(a2["net_utility_fen"]), "diff_fen": du})

            as4 = _require_agent(tc, f"{sh}__s{sd}__SS_S4", ts, "group_c_oos")
            as3 = _require_agent(tc, f"{sh}__s{sd}__SS_S3", ts, "group_c_oos")
            as2 = _require_agent(tc, f"{sh}__s{sd}__REF_B2_S2", ts, "group_c_oos")
            d_s4_s2.append(int(as4["net_utility_fen"]) - int(as2["net_utility_fen"]))
            d_s4_s3.append(int(as4["net_utility_fen"]) - int(as3["net_utility_fen"]))

            r44 = _require_run(tc, f"{sh}__s{sd}__MW_B4_S4", "group_c_oos")
            r42 = _require_run(tc, f"{sh}__s{sd}__MW_B4_S2", "group_c_oos")
            r24 = _require_run(tc, f"{sh}__s{sd}__MW_B2_S4", "group_c_oos")
            r00 = _require_run(tc, f"{sh}__s{sd}__MW_B0_S0", "group_c_oos")
            d_m_r.append(int(r44["welfare_fen"]) - int(r_ref["welfare_fen"]))
            d_m_n.append(int(r44["welfare_fen"]) - int(r00["welfare_fen"]))
            d_r_n.append(int(r_ref["welfare_fen"]) - int(r00["welfare_fen"]))
            d_42_r.append(int(r42["welfare_fen"]) - int(r_ref["welfare_fen"]))
            d_24_r.append(int(r24["welfare_fen"]) - int(r_ref["welfare_fen"]))
            inter_tot.append(int(r44["welfare_fen"]) - int(r42["welfare_fen"]) - int(r24["welfare_fen"]) + int(r_ref["welfare_fen"]))
            inter_b.append(int(r44["buyer_utility_sum_fen"]) - int(r42["buyer_utility_sum_fen"]) - int(r24["buyer_utility_sum_fen"]) + int(r_ref["buyer_utility_sum_fen"]))
            inter_s.append(int(r44["seller_utility_sum_fen"]) - int(r42["seller_utility_sum_fen"]) - int(r24["seller_utility_sum_fen"]) + int(r_ref["seller_utility_sum_fen"]))

        b_main = _boot10k(d_b4_r)
        if b_main["ci99"][0] <= 0.0:
            all_5_bonf_pos = False
        worst_cases.sort(key=lambda x: (x["diff_fen"], x["seed"]))
        c_by_shock[sh] = {
            "SB_B4_minus_R": b_main,
            "SB_B4_minus_R_decomp_means_fen": {
                "task_value_delta": round(sum(decomp_tv) / len(c_seeds), 2),
                "cash_saving": round(sum(decomp_cash) / len(c_seeds), 2),
                "friction_saving": round(sum(decomp_fric) / len(c_seeds), 2),
                "target_u": round(sum(d_b4_r) / len(c_seeds), 2),
                "other_11_buyers": round(sum(other11_sb) / len(c_seeds), 2),
                "all_12_sellers": round(sum(sell12_sb) / len(c_seeds), 2),
                "delta_welfare": round(sum(dw_sb) / len(c_seeds), 2),
            },
            "worst_negative_cases_top5": worst_cases[:5],
            "SB_B4_minus_HOLD_RATE": _boot10k(d_b4_hr),
            "SB_B4_minus_STATIC": _boot10k(d_b4_st),
            "SS_S4_minus_S2": _boot10k(d_s4_s2),
            "SS_S4_minus_S3": _boot10k(d_s4_s3),
            "MW_M_minus_R": _boot10k(d_m_r),
            "MW_M_minus_N": _boot10k(d_m_n),
            "MW_R_minus_N": _boot10k(d_r_n),
            "MW_B4S2_minus_R": _boot10k(d_42_r),
            "MW_B2S4_minus_R": _boot10k(d_24_r),
            "interaction_total": _boot10k(inter_tot),
            "interaction_buyer": _boot10k(inter_b),
            "interaction_seller": _boot10k(inter_s),
            "market_m_vs_r_lot_decomp": _lot_level_m_vs_r_decomp(tc, sh, c_seeds),
        }

    group_c_analysis = {
        "n_seeds": 120,
        "reproduction_note": "复现 v0.4.1 当时的唯一确认性主检验（4001–4120 五情景等权）；本轮已看过原数据，定位为冻结口径复现。",
        "confirmatory_primary_5shock_equal_weight": {
            "all_120": _boot10k(c_5shock_sums, divisor=5.0),
            "regular_60": _boot10k(c_5shock_reg, divisor=5.0),
            "rush_60": _boot10k(c_5shock_rush, divisor=5.0),
            "rush_minus_regular_direct": _boot_group_diff(c_5shock_rush, c_5shock_reg, divisor=5.0),
            "all_five_shocks_bonferroni_99_strictly_positive": all_5_bonf_pos,
        },
        "equal_weight_5shock_exploratory": {
            "SB_B4_minus_HOLD_RATE": _boot10k(c_b4_hr_5shock_sums, divisor=5.0),
            "MW_M_minus_R": _boot10k(c_m_r_5shock_sums, divisor=5.0),
            "MW_interaction_W44_W42_W24_W22": _boot10k(c_inter_5shock_sums, divisor=5.0),
        },
        "by_shock": c_by_shock,
        "shock_vs_base_did": tc["summary"].get("shock_vs_base_did", {}),
        "seller_return_exposure": _aggregate_shock_exposure(tc, "SELLER_RETURN", c_seeds, ("REF_B2_S2", "SS_S4", "MW_B4_S4")),
        "slow_delivery_temporal_retry": _temporal_retry_audit(tc, "SLOW_DELIVERY", c_seeds, ("REF_B2_S2", "MW_B4_S4")),
    }

    # ---- 4. Group D (5001..5064) + 128 formal D4 trajectories ----
    td_tbl = tables["group_d_shift"]
    d_seeds = list(range(5001, 5065))
    d_prog = json.loads((suite_root / "group_d_shift" / "progress.json").read_text(encoding="utf-8"))["completed_runs"]

    d4_windows_rem: list[int] = []
    d4_zero_rem_total = d4_zero_ticks_total = 0
    for sd in d_seeds:
        ia = d_prog[f"D4_DELAY_BASE__BASE__s{sd}__REF_B2_S2"].get("intervention_audit") or {}
        d4_zero_rem_total += int(ia.get("zero_remaining_window_buyers", 0))
        d4_zero_ticks_total += int(ia.get("zero_order_opportunity_buyers", 0))
        for binfo in (ia.get("buyer_order_windows") or {}).values():
            d4_windows_rem.append(int(binfo["remaining_order_window_s"]))

    d4_full_128, d4_summary_128 = _extract_128_d4_trajectories(suite_root, td_tbl, d_prog)
    atomic_write_text(out_dir / "v042_d4_trajectories_128.json", json.dumps(d4_full_128, ensure_ascii=False, indent=2))

    # D3 MW_B4_S4 52 ultra-short trades exact matched-tier audit from formal group_d_shift progress.json!
    d3_m_ultrashort_trades: list[dict[str, Any]] = []
    d3_m_tier_counts: Counter[int] = Counter()
    for sd in d_seeds:
        rk = f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_S4"
        prec = d_prog[rk]
        mtd = (prec.get("order_intervals") or {}).get("matched_tier_details") or {}
        for tr in prec.get("trades", []):
            if tr.get("status") == "SETTLED" and int(tr["entry_term_s"]) <= 5400:
                tdet = mtd.get(str(tr["trade_id"]))
                tier_h = int(tdet[0]) if tdet else None
                tier_lim = int(tdet[1]) if tdet else None
                min_h_all = int(tdet[2]) if tdet else None
                if tier_h is not None:
                    d3_m_tier_counts[tier_h] += 1
                d3_m_ultrashort_trades.append(
                    {
                        "seed": sd,
                        "run_key": rk,
                        "trade_id": tr["trade_id"],
                        "lot_id": tr["lot_id"],
                        "contract_type": tr["contract_type"],
                        "entry_term_s": int(tr["entry_term_s"]),
                        "t_lock_s": int(tr["locked_at_s"]),
                        "E_s": int(tr["quota_expires_at_s"]),
                        "lock_remaining_s": int(tr["lock_remaining_s"]),
                        "D_s": int(tr["delivery_deadline_at_s"]),
                        "guaranteed_E_minus_D_s": int(tr["guaranteed_remaining_s"]),
                        "post_settlement_usable_s": tr.get("post_settlement_usable_s"),
                        "matched_tier_index": tr["matched_tier_index"],
                        "matched_tier_min_remaining_s": tier_h,
                        "matched_tier_limit_fen": tier_lim,
                        "buyer_order_min_H_s": min_h_all,
                        "price_fen": int(tr["price_fen"]),
                        "executed_at_s": tr.get("executed_at_s"),
                    }
                )

    group_d_analysis = {
        "n_seeds": 64,
        "comparisons": td_tbl["summary"].get("group_d_summary", {}).get("comparisons", {}),
        "d3_m_ultrashort_tier_audit": {
            "total_settled_ultrashort_trades": len(d3_m_ultrashort_trades),
            "by_matched_tier_min_remaining_s": {str(k): int(v) for k, v in sorted(d3_m_tier_counts.items())},
            "all_used_1h_3600s_tier": (len(d3_m_ultrashort_trades) > 0 and set(d3_m_tier_counts.keys()) == {3600}),
            "trades_sample_first10": d3_m_ultrashort_trades[:10],
        },
        "d4_delay_window_audit": {
            "total_buyer_world_slots": len(d4_windows_rem),
            "mean_remaining_order_window_s": round(sum(d4_windows_rem) / len(d4_windows_rem), 1) if d4_windows_rem else None,
            "zero_remaining_window_buyer_slots": d4_zero_rem_total,
            "zero_order_opportunity_buyer_slots": d4_zero_ticks_total,
            "exposure_nodelay_seller_return": _aggregate_shock_exposure(td_tbl, "SELLER_RETURN", d_seeds, ("REF_B2_S2", "SS_S4", "MW_B4_S4"), env_prefix="D4_SELLER_RETURN__"),
            "exposure_delay_seller_return": _aggregate_shock_exposure(td_tbl, "SELLER_RETURN", d_seeds, ("REF_B2_S2", "SS_S4", "MW_B4_S4"), env_prefix="D4_DELAY_SELLER_RETURN__"),
        },
    }

    # ---- 5. Group E (576 runs) + Appendix B 16-col CSVs + Joint E x D Q1/Q2/Q3 Analysis! ----
    te_tbl = tables["group_e_supplement"]
    cols16 = [
        "env_name", "arm_id", "master_seed", "input_digest", "welfare_fen", "buyer_utility_sum_fen",
        "settled_count", "settled_entry_3600_count", "settled_entry_5400_count",
        "ws_net_utility_fen", "ws_completed_task_value_fen", "ws_cash_delta_fen",
        "wb_net_utility_fen", "wb_completed_task_value_fen", "wb_cash_delta_fen",
        "wb_settled_entry_le5400_count",
    ]
    e_ref_csv_rows: list[dict[str, Any]] = []
    e_full_csv_rows: list[dict[str, Any]] = []
    e_proj_by_arm: dict[tuple[str, str], list[list[Any]]] = defaultdict(list)
    e_proj_all: list[list[Any]] = []
    e_proj_by_key: dict[tuple[str, str, int], list[Any]] = {}
    arm_totals_9: dict[str, Any] = {}

    for env_name, arm_id in GROUP_E_ORDER:
        w_tot = bu_tot = set_tot = c36_tot = c54_tot = 0
        for sd in d_seeds:
            rk = f"{env_name}__BASE__s{sd}__{arm_id}"
            rr = _require_run(te_tbl, rk, "group_e_supplement")
            # Cross-check exact world input_digest against Group D reference R in same env!
            d_ref = _require_run(td_tbl, f"{env_name}__BASE__s{sd}__REF_B2_S2", "group_d_shift")
            if rr["input_digest"] != d_ref["input_digest"]:
                raise AssertionError(f"Group E {rk} input_digest != Group D {env_name} R")
            tb = f"wb_{(sd % 8) + 1:02d}"
            ts = f"ws_{(sd % 8) + 1:02d}"
            ag_s = _require_agent(te_tbl, rk, ts, "group_e_supplement")
            ag_b = _require_agent(te_tbl, rk, tb, "group_e_supplement")
            trs = [t for t in te_tbl["trades_by_run"][rk] if t["status"] == "SETTLED"]
            c36 = sum(1 for t in trs if int(t["entry_term_s"]) == 3600)
            c54 = sum(1 for t in trs if int(t["entry_term_s"]) == 5400)
            wb_le54 = sum(1 for t in trs if t["buyer_user_id"] == tb and int(t["entry_term_s"]) <= 5400)

            w_tot += int(rr["welfare_fen"])
            bu_tot += int(rr["buyer_utility_sum_fen"])
            set_tot += int(rr["settled_count"])
            c36_tot += c36
            c54_tot += c54

            full_tail = [
                int(ag_s["net_utility_fen"]),
                int(ag_s["completed_task_value_fen"]),
                int(ag_s["cash_delta_fen"]),
                int(ag_b["net_utility_fen"]),
                int(ag_b["completed_task_value_fen"]),
                int(ag_b["cash_delta_fen"]),
                int(wb_le54),
            ]
            ref_tail = [None] * 7 if arm_id == "MW_B4_1H_S4" else full_tail
            row16_ref = [
                env_name, arm_id, int(sd), rr["input_digest"],
                int(rr["welfare_fen"]), int(rr["buyer_utility_sum_fen"]),
                int(rr["settled_count"]), int(c36), int(c54), *ref_tail,
            ]
            e_proj_by_arm[(env_name, arm_id)].append(row16_ref)
            e_proj_all.append(row16_ref)
            e_proj_by_key[(env_name, arm_id, int(sd))] = row16_ref

            e_ref_csv_rows.append({c: ("" if v is None else v) for c, v in zip(cols16, row16_ref)})
            e_full_csv_rows.append({c: v for c, v in zip(cols16, [*row16_ref[:9], *full_tail])})

        arm_totals_9[f"{env_name}__{arm_id}"] = {
            "env_name": env_name,
            "arm_id": arm_id,
            "n_seeds": 64,
            "sum_welfare_fen": w_tot,
            "mean_welfare_fen": round(w_tot / 64.0, 2),
            "sum_buyer_utility_fen": bu_tot,
            "sum_settled_count": set_tot,
            "settled_entry_3600_count": c36_tot,
            "settled_entry_5400_count": c54_tot,
            "appendix_b_sha256": _ref_digest(e_proj_by_arm[(env_name, arm_id)]),
        }

    _write_csv(out_dir / "group_e_ref_576.csv", cols16, e_ref_csv_rows)
    _write_csv(out_dir / "group_e_full_576.csv", cols16, e_full_csv_rows)

    appendix_b: dict[str, Any] = {
        "by_arm": {k: {"rows": 64, "sha256": v["appendix_b_sha256"], "sum_welfare_fen": v["sum_welfare_fen"], "sum_settled_count": v["sum_settled_count"], "settled_5400": v["settled_entry_5400_count"]} for k, v in arm_totals_9.items()},
        "MERGED_576": {
            "rows": len(e_proj_all),
            "sha256": _ref_digest(e_proj_all),
            "sum_welfare_fen": sum(int(x[4]) for x in e_proj_all),
            "sum_buyer_utility_fen": sum(int(x[5]) for x in e_proj_all),
            "sum_settled_count": sum(int(x[6]) for x in e_proj_all),
            "settled_3600": sum(int(x[7]) for x in e_proj_all),
            "settled_5400": sum(int(x[8]) for x in e_proj_all),
        },
    }

    # Optional post-hoc Reference-576 CSV diff (NEVER used as input!)
    ref_576_diff: dict[str, Any] = {"status": "UNAVAILABLE", "available": False}
    if ref_576_path is not None and ref_576_path.exists():
        ref_rows = _read_csv(ref_576_path)
        ref_map: dict[tuple[str, str, int], list[Any]] = {}
        for rr in ref_rows:
            k3 = (rr["env_name"], rr["arm_id"], int(rr["master_seed"]))
            ref_map[k3] = [
                rr["env_name"], rr["arm_id"], int(rr["master_seed"]), rr["input_digest"],
                int(rr["welfare_fen"]), int(rr["buyer_utility_sum_fen"]),
                int(rr["settled_count"]), int(rr["settled_entry_3600_count"]), int(rr["settled_entry_5400_count"]),
                *[None if rr[c] == "" else int(rr[c]) for c in cols16[9:]],
            ]
        matched = 0
        diffs = []
        for k3 in sorted(set(ref_map.keys()) & set(e_proj_by_key.keys())):
            if ref_map[k3] == e_proj_by_key[k3]:
                matched += 1
            else:
                for ci, coln in enumerate(cols16):
                    if ref_map[k3][ci] != e_proj_by_key[k3][ci]:
                        diffs.append({"key": list(k3), "field": coln, "ref": ref_map[k3][ci], "actual": e_proj_by_key[k3][ci]})
                        break
        raw_bytes = ref_576_path.read_bytes()
        ref_576_diff = {
            "status": "MATCHED" if (matched == 576 and len(diffs) == 0 and len(ref_map) == 576) else "MISMATCHED",
            "available": True,
            "file_sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "matched": matched,
            "missing": len(set(ref_map.keys()) - set(e_proj_by_key.keys())),
            "extra": len(set(e_proj_by_key.keys()) - set(ref_map.keys())),
            "mismatched": len(diffs),
            "diffs_sample": diffs[:10],
        }
        atomic_write_text(out_dir / "group_e_ref_576_diff.json", json.dumps(ref_576_diff, ensure_ascii=False, indent=2))

    # ---- Joint E x D Q1, Q2, Q3 Analyses ----
    e_joint_csv_rows: list[dict[str, Any]] = []

    def _rec_e_row(cid: str, sd: int, val: int, env_s: str, metric: str, src_a: str, src_b: str, formula: str) -> None:
        e_joint_csv_rows.append(
            {
                "comparison": cid,
                "master_seed": sd,
                "env_scope": env_s,
                "metric": metric,
                "unit": "fen",
                "value_fen": val,
                "source_a": src_a,
                "source_b": src_b,
                "formula": formula,
                "exploratory_nominal": True,
            }
        )

    # Q1: Seller strategy effect on short-grid buyers in D3_ULTRASHORT
    q1_s2_w, q1_s3_w, q1_s4_w = [], [], []
    q1_s2_b, q1_s3_b, q1_s4_b = [], [], []
    q1_s2_s, q1_s3_s, q1_s4_s = [], [], []
    q1_s4_s3, q1_s4_s2 = [], []
    q1_sb_s2_u, q1_sb_s2_w, q1_sb_s4_u, q1_sb_s4_w = [], [], [], []
    q1_ultra_counts = Counter()

    for sd in d_seeds:
        tb = f"wb_{(sd % 8) + 1:02d}"
        r_s2_4 = _require_run(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_S2", "group_e_supplement")
        r_s2_2 = _require_run(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_2H_S2", "group_e_supplement")
        r_s3_4 = _require_run(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_S3", "group_e_supplement")
        r_s3_2 = _require_run(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_2H_S3", "group_e_supplement")
        r_s4_4 = _require_run(td_tbl, f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_S4", "group_d_shift")
        r_s4_2 = _require_run(td_tbl, f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_2H_S4", "group_d_shift")

        dw2 = int(r_s2_4["welfare_fen"]) - int(r_s2_2["welfare_fen"])
        dw3 = int(r_s3_4["welfare_fen"]) - int(r_s3_2["welfare_fen"])
        dw4 = int(r_s4_4["welfare_fen"]) - int(r_s4_2["welfare_fen"])
        q1_s2_w.append(dw2)
        q1_s3_w.append(dw3)
        q1_s4_w.append(dw4)
        q1_s2_b.append(int(r_s2_4["buyer_utility_sum_fen"]) - int(r_s2_2["buyer_utility_sum_fen"]))
        q1_s3_b.append(int(r_s3_4["buyer_utility_sum_fen"]) - int(r_s3_2["buyer_utility_sum_fen"]))
        q1_s4_b.append(int(r_s4_4["buyer_utility_sum_fen"]) - int(r_s4_2["buyer_utility_sum_fen"]))
        q1_s2_s.append(int(r_s2_4["seller_utility_sum_fen"]) - int(r_s2_2["seller_utility_sum_fen"]))
        q1_s3_s.append(int(r_s3_4["seller_utility_sum_fen"]) - int(r_s3_2["seller_utility_sum_fen"]))
        q1_s4_s.append(int(r_s4_4["seller_utility_sum_fen"]) - int(r_s4_2["seller_utility_sum_fen"]))
        q1_s4_s3.append(dw4 - dw3)
        q1_s4_s2.append(dw4 - dw2)

        _rec_e_row("E_Q1_D3_S2", sd, dw2, "D3_ULTRASHORT", "market_W", "group_e:MW_B4_S2", "group_e:MW_B4_2H_S2", "W(B4+S2) - W(B4_2H+S2)")
        _rec_e_row("E_Q1_D3_S3", sd, dw3, "D3_ULTRASHORT", "market_W", "group_e:MW_B4_S3", "group_e:MW_B4_2H_S3", "W(B4+S3) - W(B4_2H+S3)")
        _rec_e_row("E_Q1_D3_S4", sd, dw4, "D3_ULTRASHORT", "market_W", "group_d:MW_B4_S4", "group_d:MW_B4_2H_S4", "W(B4+S4) - W(B4_2H+S4)")
        _rec_e_row("E_Q1_D3_S4_minus_S3", sd, dw4 - dw3, "D3_ULTRASHORT", "market_W_interaction", "D_S4_grid", "E_S3_grid", "[W(B4+S4)-W(B4_2H+S4)] - [W(B4+S3)-W(B4_2H+S3)]")
        _rec_e_row("E_Q1_D3_S4_minus_S2", sd, dw4 - dw2, "D3_ULTRASHORT", "market_W_interaction", "D_S4_grid", "E_S2_grid", "[W(B4+S4)-W(B4_2H+S4)] - [W(B4+S2)-W(B4_2H+S2)]")

        # Single-buyer under S2 (D) & S4 (E)
        du_sb_s2 = int(_require_agent(td_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4", tb, "group_d_shift")["net_utility_fen"]) - int(_require_agent(td_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4_2H", tb, "group_d_shift")["net_utility_fen"])
        dw_sb_s2 = int(_require_run(td_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4", "group_d_shift")["welfare_fen"]) - int(_require_run(td_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4_2H", "group_d_shift")["welfare_fen"])
        du_sb_s4 = int(_require_agent(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4_S4", tb, "group_e_supplement")["net_utility_fen"]) - int(_require_agent(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4_2H_S4", tb, "group_e_supplement")["net_utility_fen"])
        dw_sb_s4 = int(_require_run(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4_S4", "group_e_supplement")["welfare_fen"]) - int(_require_run(te_tbl, f"D3_ULTRASHORT__BASE__s{sd}__SB_B4_2H_S4", "group_e_supplement")["welfare_fen"])
        q1_sb_s2_u.append(du_sb_s2)
        q1_sb_s2_w.append(dw_sb_s2)
        q1_sb_s4_u.append(du_sb_s4)
        q1_sb_s4_w.append(dw_sb_s4)
        _rec_e_row("E_Q1_D3_SB_S2", sd, du_sb_s2, "D3_ULTRASHORT", "target_buyer_U", "group_d:SB_B4", "group_d:SB_B4_2H", "U(B4|bg=B2/S2) - U(B4_2H|bg=B2/S2)")
        _rec_e_row("E_Q1_D3_SB_S4", sd, du_sb_s4, "D3_ULTRASHORT", "target_buyer_U", "group_e:SB_B4_S4", "group_e:SB_B4_2H_S4", "U(B4|bg=B2/S4) - U(B4_2H|bg=B2/S4)")

        for tag, src, arm, buyer_only in (
            ("MW_B4_S2", te_tbl, "MW_B4_S2", None),
            ("MW_B4_S3", te_tbl, "MW_B4_S3", None),
            ("MW_B4_S4", td_tbl, "MW_B4_S4", None),
            ("SB_B4_S2_target", td_tbl, "SB_B4", tb),
            ("SB_B4_S4_target", te_tbl, "SB_B4_S4", tb),
        ):
            q1_ultra_counts[tag] += sum(
                1
                for tr in src["trades_by_run"][f"D3_ULTRASHORT__BASE__s{sd}__{arm}"]
                if tr["status"] == "SETTLED" and int(tr["entry_term_s"]) <= 5400 and (buyer_only is None or tr["buyer_user_id"] == buyer_only)
            )

    q1_summary = {
        "D3_MW_S2": _boot10k(q1_s2_w, nominal_exploratory=True),
        "D3_MW_S2_buyer_sum": _boot10k(q1_s2_b, nominal_exploratory=True),
        "D3_MW_S2_seller_sum": _boot10k(q1_s2_s, nominal_exploratory=True),
        "D3_MW_S3": _boot10k(q1_s3_w, nominal_exploratory=True),
        "D3_MW_S3_buyer_sum": _boot10k(q1_s3_b, nominal_exploratory=True),
        "D3_MW_S3_seller_sum": _boot10k(q1_s3_s, nominal_exploratory=True),
        "D3_MW_S4": _boot10k(q1_s4_w, nominal_exploratory=True),
        "D3_MW_S4_buyer_sum": _boot10k(q1_s4_b, nominal_exploratory=True),
        "D3_MW_S4_seller_sum": _boot10k(q1_s4_s, nominal_exploratory=True),
        "D3_MW_S4_minus_S3": _boot10k(q1_s4_s3, nominal_exploratory=True),
        "D3_MW_S4_minus_S2": _boot10k(q1_s4_s2, nominal_exploratory=True),
        "D3_SB_S2": _boot10k(q1_sb_s2_u, nominal_exploratory=True),
        "D3_SB_S2_market_W": _boot10k(q1_sb_s2_w, nominal_exploratory=True),
        "D3_SB_S4": _boot10k(q1_sb_s4_u, nominal_exploratory=True),
        "D3_SB_S4_market_W": _boot10k(q1_sb_s4_w, nominal_exploratory=True),
        "ultrashort_settled_counts": dict(q1_ultra_counts),
    }

    # Q2: 2h -> 1h -> 0.5h (G2, G1, M) under S4 in D0_BASE and D3_ULTRASHORT
    q2_summary: dict[str, Any] = {}
    q2_vecs: dict[str, dict[str, list[int]]] = {}
    for env_q in ("D0_BASE", "D3_ULTRASHORT"):
        v_g1_g2, v_m_g1, v_m_g2, v_m_r = [], [], [], []
        arm_levels: dict[str, Any] = {}
        for lbl, src, arm in (("G2", td_tbl, "MW_B4_2H_S4"), ("G1", te_tbl, "MW_B4_1H_S4"), ("M", td_tbl, "MW_B4_S4"), ("R", td_tbl, "REF_B2_S2")):
            w_l, b_l, s_l = [], [], []
            set_tot = lck_tot = s36 = s54 = 0
            for sd in d_seeds:
                rk = f"{env_q}__BASE__s{sd}__{arm}"
                rr = _require_run(src, rk, "group_e_supplement" if src is te_tbl else "group_d_shift")
                w_l.append(int(rr["welfare_fen"]))
                b_l.append(int(rr["buyer_utility_sum_fen"]))
                s_l.append(int(rr["seller_utility_sum_fen"]))
                set_tot += int(rr["settled_count"])
                lck_tot += int(rr["locked_count"])
                for tr in src["trades_by_run"][rk]:
                    if tr["status"] == "SETTLED":
                        et = int(tr["entry_term_s"])
                        if et == 3600:
                            s36 += 1
                        elif et == 5400:
                            s54 += 1
            arm_levels[lbl] = {
                "mean_welfare_fen": round(sum(w_l) / 64.0, 2),
                "mean_buyer_sum_fen": round(sum(b_l) / 64.0, 2),
                "mean_seller_sum_fen": round(sum(s_l) / 64.0, 2),
                "settled_total": set_tot,
                "locked_total": lck_tot,
                "pooled_dsr": round(set_tot / lck_tot, 6) if lck_tot else None,
                "settled_entry_3600_count": s36,
                "settled_entry_5400_count": s54,
            }
        for sd in d_seeds:
            wm = int(_require_run(td_tbl, f"{env_q}__BASE__s{sd}__MW_B4_S4", "group_d_shift")["welfare_fen"])
            wg1 = int(_require_run(te_tbl, f"{env_q}__BASE__s{sd}__MW_B4_1H_S4", "group_e_supplement")["welfare_fen"])
            wg2 = int(_require_run(td_tbl, f"{env_q}__BASE__s{sd}__MW_B4_2H_S4", "group_d_shift")["welfare_fen"])
            wr = int(_require_run(td_tbl, f"{env_q}__BASE__s{sd}__REF_B2_S2", "group_d_shift")["welfare_fen"])
            d12, dm1, dm2 = wg1 - wg2, wm - wg1, wm - wg2
            if d12 + dm1 != dm2:
                raise AssertionError(f"Q2 additive identity failed on {env_q}/s{sd}")
            v_g1_g2.append(d12)
            v_m_g1.append(dm1)
            v_m_g2.append(dm2)
            v_m_r.append(wm - wr)
            tag_e = "D0" if env_q == "D0_BASE" else "D3"
            _rec_e_row(f"E_Q2_{tag_e}_G1_minus_G2", sd, d12, env_q, "market_W", "group_e:MW_B4_1H_S4", "group_d:MW_B4_2H_S4", "W(G1) - W(G2)")
            _rec_e_row(f"E_Q2_{tag_e}_M_minus_G1", sd, dm1, env_q, "market_W", "group_d:MW_B4_S4", "group_e:MW_B4_1H_S4", "W(M) - W(G1)")
            _rec_e_row(f"E_Q2_{tag_e}_M_minus_G2", sd, dm2, env_q, "market_W", "group_d:MW_B4_S4", "group_d:MW_B4_2H_S4", "W(M) - W(G2)")

        q2_vecs[env_q] = {"G1_minus_G2": v_g1_g2, "M_minus_G1": v_m_g1, "M_minus_G2": v_m_g2}
        q2_summary[env_q] = {
            "levels": arm_levels,
            "G1_minus_G2": _boot10k(v_g1_g2, nominal_exploratory=True),
            "M_minus_G1": _boot10k(v_m_g1, nominal_exploratory=True),
            "M_minus_G2": _boot10k(v_m_g2, nominal_exploratory=True),
            "M_minus_R": _boot10k(v_m_r, nominal_exploratory=True),
            "additive_identity_verified": True,
        }
    q2_summary["D3_vs_D0_interactions"] = {
        k: _boot10k([a - b for a, b in zip(q2_vecs["D3_ULTRASHORT"][k], q2_vecs["D0_BASE"][k])], nominal_exploratory=True)
        for k in ("G1_minus_G2", "M_minus_G1", "M_minus_G2")
    }

    # Q3: D4 4-cell & Triple Difference (net_utility, self_use_task_value, cash_delta) + M welfare shift!
    cells_u: dict[str, list[int]] = defaultdict(list)
    cells_self: dict[str, list[int]] = defaultdict(list)
    cells_cash: dict[str, list[int]] = defaultdict(list)
    d4_m_delay_shift: list[int] = []

    for sd in d_seeds:
        ts = f"ws_{(sd % 8) + 1:02d}"
        for ck, s_src, s_lbl, r_src, r_lbl, env_c, sh_c in (
            ("c00", te_tbl, "group_e_supplement", td_tbl, "group_d_shift", "D0_BASE", "BASE"),
            ("c10", td_tbl, "group_d_shift", td_tbl, "group_d_shift", "D4_DELAY_BASE", "BASE"),
            ("c01", td_tbl, "group_d_shift", td_tbl, "group_d_shift", "D4_SELLER_RETURN", "SELLER_RETURN"),
            ("c11", td_tbl, "group_d_shift", td_tbl, "group_d_shift", "D4_DELAY_SELLER_RETURN", "SELLER_RETURN"),
        ):
            a_s4 = _require_agent(s_src, f"{env_c}__{sh_c}__s{sd}__SS_S4", ts, s_lbl)
            a_r = _require_agent(r_src, f"{env_c}__{sh_c}__s{sd}__REF_B2_S2", ts, r_lbl)
            cells_u[ck].append(int(a_s4["net_utility_fen"]) - int(a_r["net_utility_fen"]))
            cells_self[ck].append(int(a_s4["completed_task_value_fen"]) - int(a_r["completed_task_value_fen"]))
            cells_cash[ck].append(int(a_s4["cash_delta_fen"]) - int(a_r["cash_delta_fen"]))
        w_d_sr = int(_require_run(td_tbl, f"D4_DELAY_SELLER_RETURN__SELLER_RETURN__s{sd}__MW_B4_S4", "group_d_shift")["welfare_fen"])
        w_nd_sr = int(_require_run(td_tbl, f"D4_SELLER_RETURN__SELLER_RETURN__s{sd}__MW_B4_S4", "group_d_shift")["welfare_fen"])
        d4_m_delay_shift.append(w_d_sr - w_nd_sr)

    def _build_q3_metric(m_dict: dict[str, list[int]], cid_prefix: str, metric_name: str) -> dict[str, Any]:
        d_sr = [a - b for a, b in zip(m_dict["c11"], m_dict["c01"])]
        d_no = [a - b for a, b in zip(m_dict["c10"], m_dict["c00"])]
        tri = [a - b for a, b in zip(d_sr, d_no)]
        for idx, sd in enumerate(d_seeds):
            _rec_e_row(f"{cid_prefix}", sd, tri[idx], "D4_4CELL", metric_name, "D4_DELAY_SR-D4_SR", "D4_DELAY_BASE-D0_BASE", "[Δ(1,1)-Δ(0,1)] - [Δ(1,0)-Δ(0,0)]")
        return {
            "cell_00_D0_BASE": _boot10k(m_dict["c00"], nominal_exploratory=True),
            "cell_10_D4_DELAY_BASE": _boot10k(m_dict["c10"], nominal_exploratory=True),
            "cell_01_D4_SELLER_RETURN": _boot10k(m_dict["c01"], nominal_exploratory=True),
            "cell_11_D4_DELAY_SELLER_RETURN": _boot10k(m_dict["c11"], nominal_exploratory=True),
            "delay_with_sr": _boot10k(d_sr, nominal_exploratory=True),
            "delay_without_sr": _boot10k(d_no, nominal_exploratory=True),
            "triple_diff": _boot10k(tri, nominal_exploratory=True),
            "_tri_raw": tri,
        }

    q3_u = _build_q3_metric(cells_u, "E_Q3_TRIPLE_U", "target_seller_net_utility")
    q3_self = _build_q3_metric(cells_self, "E_Q3_TRIPLE_SELF", "target_seller_full_session_self_use_value")
    q3_cash = _build_q3_metric(cells_cash, "E_Q3_TRIPLE_CASH", "target_seller_cash_delta")
    for idx, sd in enumerate(d_seeds):
        if q3_u["_tri_raw"][idx] != q3_self["_tri_raw"][idx] + q3_cash["_tri_raw"][idx]:
            raise AssertionError(f"Q3 triple-diff identity U != self_use + cash on seed={sd}")
    for d_m in (q3_u, q3_self, q3_cash):
        d_m.pop("_tri_raw", None)

    q3_summary = {
        "self_use_scope_note": "自用任务价值统计覆盖目标卖家全场任务（并非仅限返工任务）。",
        "identity_triple_u_eq_self_plus_cash_verified": True,
        "net_utility": q3_u,
        "self_use_task_value": q3_self,
        "cash_delta": q3_cash,
        "d4_sr_M_delay_minus_nodelay_welfare": _boot10k(d4_m_delay_shift, nominal_exploratory=True),
        "d4_sr_M_exposure_shift": d4_summary_128["by_env"],
    }

    _write_csv(
        out_dir / "group_e_joint_comparisons_per_seed.csv",
        ["comparison", "master_seed", "env_scope", "metric", "unit", "value_fen", "source_a", "source_b", "formula", "exploratory_nominal"],
        e_joint_csv_rows,
    )

    group_e_joint = {
        "exploratory_notice": "E 组与 D 组联合分析均基于已看过样本（5001–5064）的事后探索性机制拆解；所有 95% 区间均为名义区间。",
        "arm_totals_9": arm_totals_9,
        "q1_seller_grid_effect": q1_summary,
        "q2_grid_step_2h_1h_05h": q2_summary,
        "q3_d4_delay_rework_triple_diff": q3_summary,
    }

    # ---- 6. Execute 74 Full Trajectories & Write Trajectories Index ----
    if skip_replays:
        full_74 = None
        summary_74 = {"skipped": True, "total_extra_replays": 0}
    else:
        full_74, summary_74 = _execute_74_trajectories(tables["dynamic_full_1001_1030"], tv)
        atomic_write_text(out_dir / "v042_trajectories_74.json", json.dumps(full_74, ensure_ascii=False, indent=2))

    # Build searchable trajectories_index.json for both 74 + 128 trajectories
    traj_index = {
        "trajectories_74": [
            {
                "file": "v042_trajectories_74.json",
                "block": t["block"],
                "source_slot": t["source_slot"],
                "run_key": t["run_key"],
                "master_seed": t["master_seed"],
                "target_agent_id": t["target_agent_id"],
                "strategy_code": t["strategy_code"],
                "input_digest": t["input_digest"],
                "result_digest": t["result_digest"],
                "replay_command": t["replay_command"],
            }
            for t in (full_74["trajectories"] if full_74 else [])
        ],
        "d4_trajectories_128": [
            {
                "file": "v042_d4_trajectories_128.json",
                "env_name": t["env_name"],
                "run_key": t["run_key"],
                "master_seed": t["master_seed"],
                "input_digest": t["input_digest"],
                "result_digest": t["result_digest"],
                "true_repricing_testable": t["true_repricing_testable"],
            }
            for t in d4_full_128["trajectories"]
        ],
    }
    atomic_write_text(out_dir / "trajectories_index.json", json.dumps(traj_index, ensure_ascii=False, indent=2))

    # ---- 7. Write master v042_research_summary.json & appendix_ab_reconciliation.json ----
    research_summary = {
        "engine_version": ENGINE_VERSION,
        "code_fingerprint": compute_code_fingerprint(),
        "analysis_script_checksums": compute_analysis_script_checksums(),
        "suite_root": str(suite_root),
        "formal_planned_runs": 16944,
        "extra_replays_74": 0 if skip_replays else 74,
        "d4_trajectories_128_extracted_from_formal": 128,
        "d4_extra_replays": 0,
        "group_a": group_a_analysis,
        "group_b": group_b_analysis,
        "group_c": group_c_analysis,
        "group_d": group_d_analysis,
        "group_e_joint": group_e_joint,
        "appendix_a": appendix_a,
        "appendix_b": appendix_b,
        "reference_576_diff": ref_576_diff,
        "trajectories_74_summary": summary_74,
        "d4_trajectories_128_summary": d4_summary_128,
    }
    atomic_write_text(out_dir / "v042_research_summary.json", json.dumps(research_summary, ensure_ascii=False, indent=2))
    atomic_write_text(
        out_dir / "appendix_ab_reconciliation.json",
        json.dumps({"appendix_a": appendix_a, "appendix_b": appendix_b, "reference_576_diff": ref_576_diff}, ensure_ascii=False, indent=2),
    )
    return research_summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze TokenX v0.4.2 5-group 12-batch suite, 74+128 trajectories, and E x D joint questions")
    parser.add_argument("--suite-root", required=True, help="Root directory of completed v0.4.2 12-batch suite")
    parser.add_argument("--out-dir", required=True, help="Output directory for research analysis JSON/CSV/trajectories")
    parser.add_argument("--ref-576", default="", help="Optional read-only path to TokenX-v0.4.2-Reference-576.csv for post-hoc diff")
    parser.add_argument("--skip-replays", action="store_true", help="Skip 74 trajectory replays (for quick dry-runs only)")
    args = parser.parse_args()
    ref_p = Path(args.ref_576) if args.ref_576 else None
    if ref_p is None:
        default_ref = Path(__file__).resolve().parents[1] / "TokenX-v0.4.2-Reference-576.csv"
        if default_ref.exists():
            ref_p = default_ref
    rep = analyze_v042_suite(Path(args.suite_root), Path(args.out_dir), skip_replays=args.skip_replays, ref_576_path=ref_p)
    c_main = rep["group_c"]["confirmatory_primary_5shock_equal_weight"]["all_120"]
    e_q3 = rep["group_e_joint"]["q3_d4_delay_rework_triple_diff"]["net_utility"]["triple_diff"]
    print(
        f"[analyze_v042_research] A-D_16368={rep['appendix_a']['MERGED_16368']['sha256'][:12]} | "
        f"E_576={rep['appendix_b']['MERGED_576']['sha256'][:12]} | "
        f"Ref576={rep['reference_576_diff']['status']} | "
        f"GroupC_5shock={c_main['mean']:+.2f} CI95={c_main['ci95']} | "
        f"D4_triple_U={e_q3['mean']:+.2f} CI95={e_q3['ci95']} | "
        f"replays_74={rep['extra_replays_74']} | d4_128={rep['d4_trajectories_128_extracted_from_formal']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
