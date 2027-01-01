#!/usr/bin/env python3
"""Comprehensive v0.4.1 research analysis, Group A/B/C/D statistical decomposition, 74 exact trajectory replays,
and independent Appendix 7 reference-digest reconciliation.

All statistics are computed directly from actual disk CSV/JSON outputs and real SimulationEngine replays
(ZERO hardcoded experimental outcomes in simulation, sampling, or statistical code).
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
from tokenx.c2c.sim.rng import ENGINE_VERSION, compute_analysis_script_checksums, compute_code_fingerprint
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import generate_world_blueprint

ALL_SHOCKS: tuple[str, ...] = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")

APPENDIX_REF_DIGESTS: dict[str, str] = {
    "A_ALL": "d6489c626fc8b9555f4a6d533b8ab90d28dc9f7508ec9f18bccb6ae15200ce6e",
    "A_PRIMARY": "49bb082f47e5e2c5b01b294b54c258ef57b118f4b8c80ea2555ad45a74373f2e",
    "PRIOR_ONLY": "5e8fea390e0c8296f8104e004684c71ce75d6ee5a7d8ef47969b52c115463a46",
    "UNIFORM_START": "58d3aeb158b5d74699ccc365d69be354ba7277a026d25c6ce36206308497aba0",
    "HOLD_RATE": "e89cfa99da2618ed0d963ad8227b6c02d297aa29dad8c08781faf1961a4b6145",
    "NO_WAIT": "2f962bd7df39d09cba2f3b965089beb122443220921631fd7b8f4574da3e7c2c",
    "G2": "68bab3093426a31f7ebe614177896e8ece740c8d5af259d5577702b4dacf2f2f",
}


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _boot10k(vals: list[int], *, divisor: float = 1.0) -> dict[str, Any]:
    """Unified v0.4/v0.4.1 10,000-resample seed-level bootstrap: Random(20261231), [249]/[9749] & [49]/[9949]."""
    n = len(vals)
    if n == 0:
        return {"n": 0, "mean": None, "median": None, "p10": None, "ci95": [None, None], "ci99": [None, None], "wtl": [0, 0, 0], "underperform_rate": None}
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
        "median": round(med, 2),
        "p10": round(p10, 2) if divisor != 1.0 else int(p10),
        "ci95": ci95,
        "ci95_crosses_zero": (ci95[0] <= 0.0 <= ci95[1]),
        "ci99": ci99,
        "ci99_crosses_zero": (ci99[0] <= 0.0 <= ci99[1]),
        "wtl": [w, t, l],
        "win_rate": round(w / n, 4),
        "underperform_rate": round(l / n, 4),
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
        return {"pooled_ratio": None, "numerator": tot_n, "denominator": 0, "ci95": [None, None], "world_equal_weight_mean": None, "null_reason": "分母为零"}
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


def _ref_digest(rows: list[list[Any]]) -> str:
    return hashlib.sha256(json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _load_batch_tables(bdir: Path) -> dict[str, Any]:
    runs = _read_csv(bdir / "runs.csv")
    agents = _read_csv(bdir / "agents.csv")
    lots = _read_csv(bdir / "lots.csv")
    trades = _read_csv(bdir / "trades.csv")
    runs_by_key = {r["run_key"]: r for r in runs}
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


def _lot_level_m_vs_r_decomp(tbl: dict[str, Any], shock: str, seeds: list[int], *, env_prefix: str = "") -> dict[str, Any]:
    """Exact per-lot accounting contribution decomposition between M (MW_B4_S4) and R (REF_B2_S2)."""
    n = len(seeds)
    by_bucket_dw: dict[str, list[int]] = defaultdict(lambda: [0] * n)
    by_term_stats: dict[str, Counter[str]] = defaultdict(Counter)
    weekly_5h_both_settled = 0
    weekly_5h_swapped_buyer = 0
    weekly_5h_swap_val_up = 0
    weekly_5h_swap_val_down = 0
    weekly_5h_swap_val_tie = 0
    total_dw_worlds: list[int] = []

    for idx, sd in enumerate(sorted(seeds)):
        rkm = f"{env_prefix}{shock}__s{sd}__MW_B4_S4"
        rkr = f"{env_prefix}{shock}__s{sd}__REF_B2_S2"
        lots_m = {l["lot_id"]: l for l in tbl["lots_by_run"][rkm]}
        lots_r = {l["lot_id"]: l for l in tbl["lots_by_run"][rkr]}
        # Buyer friction = 100 per settled lot
        dw_sum_lots = 0
        for lid, lm in lots_m.items():
            lr = lots_r[lid]
            ct = lm["contract_type"]
            t_lbl = format_term_label_s(int(lm["entry_term_s"]))
            bkey = f"{ct}_{t_lbl}"
            settled_m = (lm["settled_trade_id"] not in ("", "None"))
            settled_r = (lr["settled_trade_id"] not in ("", "None"))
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
                if ct == "WEEKLY" and t_lbl == "5h":
                    weekly_5h_both_settled += 1
                    if lm["buyer_user_id"] != lr["buyer_user_id"]:
                        weekly_5h_swapped_buyer += 1
                        vm = int(lm["buyer_task_value_fen"]) + int(lm["seller_self_task_value_fen"])
                        vr = int(lr["buyer_task_value_fen"]) + int(lr["seller_self_task_value_fen"])
                        if vm > vr:
                            weekly_5h_swap_val_up += 1
                        elif vm < vr:
                            weekly_5h_swap_val_down += 1
                        else:
                            weekly_5h_swap_val_tie += 1
            else:
                by_term_stats[bkey]["neither_settled"] += 1

        wm = int(tbl["runs_by_key"][rkm]["welfare_fen"])
        wr = int(tbl["runs_by_key"][rkr]["welfare_fen"])
        assert dw_sum_lots == (wm - wr), f"Lot decomposition mismatch on {rkm}: {dw_sum_lots} != {wm - wr}"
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

    # Beneficiaries vs harmed agents (M vs R and M vs N)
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
        "by_bucket": bucket_summary,
        "weekly_5h_both_settled_swap_audit": {
            "both_settled": weekly_5h_both_settled,
            "swapped_buyer": weekly_5h_swapped_buyer,
            "actual_task_value_up": weekly_5h_swap_val_up,
            "actual_task_value_down": weekly_5h_swap_val_down,
            "actual_task_value_tie": weekly_5h_swap_val_tie,
        },
        "agents_vs_R": {k: dict(v) for k, v in ben_r.items()},
        "agents_vs_N": {k: dict(v) for k, v in ben_n.items()},
    }


def _temporal_retry_audit(tbl: dict[str, Any], shock: str, seeds: list[int], arms: tuple[str, ...]) -> dict[str, Any]:
    """Section 3.5 strict temporal other-lot replacement audit across worlds (per-failed-lot & unique (world,buyer_id))."""
    out: dict[str, Any] = {}
    for arm in arms:
        c_lots: Counter[str] = Counter()
        u_buyers: dict[str, set[tuple[str, str]]] = defaultdict(set)
        att_s, att_l = 0, 0
        ulot_s, ulot_l = 0, 0
        ubuy_s, ubuy_l = 0, 0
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
                others = [o for o in settled_by_buyer[orig_b] if o["lot_id"] != lid]
                o_before = [o for o in others if int(o["executed_at_s"]) <= fail_ts]
                o_after = [o for o in others if int(o["executed_at_s"]) > fail_ts]
                o_new_lock = [o for o in o_after if int(o["locked_at_s"]) > fail_ts]
                for tag, lst in (("any_time", others), ("before_or_at", o_before), ("strictly_after", o_after), ("newly_locked_and_settled_after", o_new_lock)):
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
            "by_unique_world_buyer": {k: len(v) for k, v in sorted(u_buyers.items())},
        }
    return out


def _aggregate_shock_exposure(tbl: dict[str, Any], shock: str, seeds: list[int], arms: tuple[str, ...], *, env_prefix: str = "") -> dict[str, Any]:
    """Aggregate Section 3.6 affected_agent_exposure from shock_windows.csv across seeds."""
    sw_rows = tbl.get("shock_windows") or []
    by_rk: dict[str, dict[str, Any]] = {}
    for row in sw_rows:
        if row["scope"] == "affected_agents" and row["phase"] == "IN_SHOCK":
            raw_exp = row.get("affected_exposure_json") or "{}"
            by_rk[row["run_key"]] = json.loads(raw_exp)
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
    with tempfile.TemporaryDirectory(prefix="tx_v041_rep_") as td:
        eng = SimulationEngine(db_path=Path(td) / "sim.db", blueprint=bp, strategies=strats, strategy_params=params, record_snapshots=False)
        try:
            summ = eng.run_to_end()
            decs = list(eng.decision_records)
            tasks = list(eng.task_records)
        finally:
            eng.close()
    return bp, summ, decs, tasks


def _execute_74_replays(suite_root: Path, tbl_dyn_full: dict[str, Any], tbl_dyn_val: dict[str, Any]) -> dict[str, Any]:
    """Execute ALL 74 exact trajectory replays specified in Section 4 (strictly separate from 16,368 formal count!)."""
    cfg_dyn = load_scenarios_config("DYNAMIC")
    replays_count = 0

    # ---- Block 4.1: 60 replays (DYNAMIC 1001..1030, BASE vs DEADLINE_RUSH, SB_B4) ----
    block_60: list[dict[str, Any]] = []
    did_all: list[int] = []
    did_lock_changed: list[int] = []
    did_lock_unchanged: list[int] = []
    n_target_shocked = 0
    n_quote_seq_changed = 0
    n_lock_path_changed = 0
    n_common_ts_price_changed = 0
    n_pre_shock_notice_diff = 0
    n_timing_changed = 0
    n_cancel_changed = 0

    for sd in range(1001, 1031):
        tb = f"wb_{(sd % 8) + 1:02d}"
        # Formal reference rows for verification
        rk_b4_base = f"BASE__s{sd}__SB_B4"
        rk_b4_rush = f"DEADLINE_RUSH__s{sd}__SB_B4"
        rk_r_base = f"BASE__s{sd}__REF_B2_S2"
        rk_r_rush = f"DEADLINE_RUSH__s{sd}__REF_B2_S2"

        bp_b, sum_b, dec_b, _ = _run_replay_single(shock="BASE", seed=sd, target_agent=tb, target_strategy="B4")
        replays_count += 1
        bp_r, sum_r, dec_r, _ = _run_replay_single(shock="DEADLINE_RUSH", seed=sd, target_agent=tb, target_strategy="B4")
        replays_count += 1

        # Cross-verify replay against formal dynamic_full_1001_1030 100%!
        for label, bp_x, sum_x, rk_f in (("BASE", bp_b, sum_b, rk_b4_base), ("DEADLINE_RUSH", bp_r, sum_r, rk_b4_rush)):
            rf = tbl_dyn_full["runs_by_key"][rk_f]
            assert bp_x.input_digest == rf["input_digest"], f"Replay {label} s{sd} input_digest mismatch"
            assert sum_x["welfare_fen"] == int(rf["welfare_fen"]), f"Replay {label} s{sd} W mismatch"
            ag_x = next(a for a in sum_x["agents"] if a["agent_id"] == tb)
            ag_f = next(a for a in tbl_dyn_full["agents_by_run"][rk_f] if a["agent_id"] == tb)
            assert ag_x["net_utility_fen"] == int(ag_f["net_utility_fen"]), f"Replay {label} s{sd} target U mismatch"

        shock_trigger_s = bp_r.shocks[0].trigger_at_s
        target_shocked = tb in set(bp_r.shocks[0].affected_agents)
        if target_shocked:
            n_target_shocked += 1

        # Extract target buyer's real successful quotes (PLACE_BUY / CANCEL_BUY)
        def _extract_quotes(decs: list[dict[str, Any]]) -> list[dict[str, Any]]:
            out_q = []
            for d in decs:
                if d["agent_id"] == tb and d["action"] in ("PLACE_BUY", "CANCEL_BUY") and d["ok"]:
                    q = d.get("quote") or {}
                    out_q.append(
                        {
                            "sim_time_s": int(d["sim_time_s"]),
                            "action": d["action"],
                            "trigger": d["trigger"],
                            "tiers": q.get("tiers"),
                            "matched": bool(d.get("matched")),
                            "notified_count": (d.get("prediction") or {}).get("notified_tasks_count", 0),
                        }
                    )
            return out_q

        qb = _extract_quotes(dec_b)
        qr = _extract_quotes(dec_r)
        seq_b = [(x["sim_time_s"], x["action"], x["tiers"]) for x in qb]
        seq_r = [(x["sim_time_s"], x["action"], x["tiers"]) for x in qr]
        quote_seq_changed = (seq_b != seq_r)
        if quote_seq_changed:
            n_quote_seq_changed += 1

        # Check pre-trigger advance notice of rush tasks (notice_at < shock_trigger_s <= use_at)
        pre_shock_rush_notices = [
            t.task_id for t in bp_r.tasks
            if t.agent_id == tb and t.from_shock and t.notice_at < shock_trigger_s
        ]
        if pre_shock_rush_notices:
            n_pre_shock_notice_diff += 1

        # Common decision timestamps with changed quote price/tiers
        place_b_by_t = {x["sim_time_s"]: x["tiers"] for x in qb if x["action"] == "PLACE_BUY"}
        place_r_by_t = {x["sim_time_s"]: x["tiers"] for x in qr if x["action"] == "PLACE_BUY"}
        common_ts = sorted(set(place_b_by_t.keys()) & set(place_r_by_t.keys()))
        common_price_changed = any(place_b_by_t[t] != place_r_by_t[t] for t in common_ts)
        timing_changed = (set(place_b_by_t.keys()) != set(place_r_by_t.keys()))
        cancel_b = [x["sim_time_s"] for x in qb if x["action"] == "CANCEL_BUY"]
        cancel_r = [x["sim_time_s"] for x in qr if x["action"] == "CANCEL_BUY"]
        cancel_changed = (cancel_b != cancel_r)
        if common_price_changed:
            n_common_ts_price_changed += 1
        if timing_changed:
            n_timing_changed += 1
        if cancel_changed:
            n_cancel_changed += 1

        # Target lock path comparison
        def _target_locks(sum_x: dict[str, Any]) -> list[tuple[int, str, int, str]]:
            return [
                (int(t["locked_at_s"]), str(t["lot_id"]), int(t["price_fen"]), str(t["status"]))
                for t in sum_x["trades"]
                if t["buyer_user_id"] == tb
            ]

        lk_b = _target_locks(sum_b)
        lk_r = _target_locks(sum_r)
        lock_changed = (lk_b != lk_r)
        if lock_changed:
            n_lock_path_changed += 1

        # Compute DiD vs formal R row
        u_b4_b = int(next(a["net_utility_fen"] for a in sum_b["agents"] if a["agent_id"] == tb))
        u_b4_r = int(next(a["net_utility_fen"] for a in sum_r["agents"] if a["agent_id"] == tb))
        u_r_b = int(next(a["net_utility_fen"] for a in tbl_dyn_full["agents_by_run"][rk_r_base] if a["agent_id"] == tb))
        u_r_r = int(next(a["net_utility_fen"] for a in tbl_dyn_full["agents_by_run"][rk_r_rush] if a["agent_id"] == tb))
        diff_base = u_b4_b - u_r_b
        diff_rush = u_b4_r - u_r_r
        did_val = diff_rush - diff_base
        did_all.append(did_val)
        if lock_changed:
            did_lock_changed.append(did_val)
        else:
            did_lock_unchanged.append(did_val)

        block_60.append(
            {
                "seed": sd,
                "target_buyer_id": tb,
                "target_directly_shocked": target_shocked,
                "pre_shock_rush_notices_count": len(pre_shock_rush_notices),
                "quote_seq_changed": quote_seq_changed,
                "common_ts_price_changed": common_price_changed,
                "timing_changed": timing_changed,
                "cancel_changed": cancel_changed,
                "lock_path_changed": lock_changed,
                "base_diff_b4_minus_r_fen": diff_base,
                "rush_diff_b4_minus_r_fen": diff_rush,
                "did_fen": did_val,
                "base_locks": lk_b,
                "rush_locks": lk_r,
                "base_quotes_count": len(qb),
                "rush_quotes_count": len(qr),
            }
        )

    # ---- Block 4.2: 8 replays (DYNAMIC BASE 3005, 3039, 3093, 3108: SB_B4 vs SB_B4_2H) ----
    block_8: list[dict[str, Any]] = []
    for sd in (3005, 3039, 3093, 3108):
        tb = f"wb_{(sd % 8) + 1:02d}"
        case_out: dict[str, Any] = {"seed": sd, "target_buyer_id": tb}
        for arm_lbl, st_code in (("SB_B4", "B4"), ("SB_B4_2H", "B4_2H")):
            bp_x, sum_x, dec_x, _ = _run_replay_single(shock="BASE", seed=sd, target_agent=tb, target_strategy=st_code)
            replays_count += 1
            rf = tbl_dyn_val["runs_by_key"][f"BASE__s{sd}__{arm_lbl}"]
            assert bp_x.input_digest == rf["input_digest"]
            assert sum_x["welfare_fen"] == int(rf["welfare_fen"])
            ag_x = next(a for a in sum_x["agents"] if a["agent_id"] == tb)
            # Capture every PLACE_BUY decision + exact matching arithmetic (H, E, t, D=min(t+600, E-H), E-D, tier, limit, outcome)
            lot_exp_map = {l["lot_id"]: int(l["quota_expires_at_s"]) for l in sum_x["lots"]}
            tr_by_sid = {t["settlement_id"]: t for t in sum_x["trades"]}
            quote_events = []
            for d in dec_x:
                if d["agent_id"] == tb and d["action"] == "PLACE_BUY" and d["ok"]:
                    q = d.get("quote") or {}
                    tiers = q.get("tiers") or []
                    h_first = min(int(ti["min_remaining_s"]) for ti in tiers) if tiers else None
                    t_dec = int(d["sim_time_s"])
                    matched_tr = tr_by_sid.get(d.get("settlement_id")) if d.get("matched") else None
                    match_detail = None
                    if matched_tr:
                        e_s = int(matched_tr["quota_expires_at_s"])
                        dl_s = int(matched_tr["delivery_deadline_at_s"])
                        match_detail = {
                            "lot_id": matched_tr["lot_id"],
                            "ask_expiry_E_s": e_s,
                            "remaining_at_t_s": e_s - t_dec,
                            "delivery_deadline_D_s": dl_s,
                            "guaranteed_E_minus_D_s": e_s - dl_s,
                            "matched_tier_index": matched_tr["matched_tier_index"],
                            "price_fen": int(matched_tr["price_fen"]),
                            "status": matched_tr["status"],
                        }
                    quote_events.append(
                        {
                            "t_s": t_dec,
                            "t_display": d["sim_time_display"],
                            "first_tier_H_s": h_first,
                            "tiers": tiers,
                            "matched": bool(d.get("matched")),
                            "match_detail": match_detail,
                        }
                    )
            # Also record all target settled/failed trades with exact coupling fields
            my_trs = [
                {
                    "trade_id": t["trade_id"],
                    "lot_id": t["lot_id"],
                    "locked_at_s": int(t["locked_at_s"]),
                    "E_s": int(t["quota_expires_at_s"]),
                    "lock_remaining_s": int(t["lock_remaining_s"]),
                    "D_s": int(t["delivery_deadline_at_s"]),
                    "guaranteed_E_minus_D_s": int(t["guaranteed_remaining_s"]),
                    "matched_tier_index": t["matched_tier_index"],
                    "price_fen": int(t["price_fen"]),
                    "status": t["status"],
                    "buyer_task_value_fen": int(t["buyer_task_value_fen"]),
                    "buyer_friction_fen": int(t["buyer_friction_fen"]),
                }
                for t in sum_x["trades"]
                if t["buyer_user_id"] == tb
            ]
            case_out[arm_lbl] = {
                "target_utility_fen": int(ag_x["net_utility_fen"]),
                "welfare_fen": int(sum_x["welfare_fen"]),
                "quote_events": quote_events,
                "target_trades": my_trs,
            }
        case_out["delta_u_b4_minus_2h_fen"] = case_out["SB_B4"]["target_utility_fen"] - case_out["SB_B4_2H"]["target_utility_fen"]
        case_out["delta_w_b4_minus_2h_fen"] = case_out["SB_B4"]["welfare_fen"] - case_out["SB_B4_2H"]["welfare_fen"]
        block_8.append(case_out)

    # ---- Block 4.3: 6 replays (DYNAMIC BASE 3028, 3029, 3111: SB_B4 vs REF_B2_S2) ----
    block_6: list[dict[str, Any]] = []
    for sd in (3028, 3029, 3111):
        tb = f"wb_{(sd % 8) + 1:02d}"
        c6: dict[str, Any] = {"seed": sd, "target_buyer_id": tb}
        for arm_lbl, st_code in (("SB_B4", "B4"), ("REF_B2_S2", "B2")):
            bp_x, sum_x, dec_x, _ = _run_replay_single(shock="BASE", seed=sd, target_agent=tb, target_strategy=st_code)
            replays_count += 1
            rf = tbl_dyn_val["runs_by_key"][f"BASE__s{sd}__{arm_lbl}"]
            assert bp_x.input_digest == rf["input_digest"]
            assert sum_x["welfare_fen"] == int(rf["welfare_fen"])
            ag_x = next(a for a in sum_x["agents"] if a["agent_id"] == tb)
            pkg_breakdown = []
            for t in sum_x["trades"]:
                if t["buyer_user_id"] == tb and t["status"] == "SETTLED":
                    pnl = int(t["buyer_task_value_fen"]) - int(t["actual_paid_fen"]) - int(t["buyer_friction_fen"])
                    pkg_breakdown.append(
                        {
                            "lot_id_internal_expost": t["lot_id"],
                            "entry_term_s": int(t["entry_term_s"]),
                            "price_fen": int(t["actual_paid_fen"]),
                            "friction_fen": int(t["buyer_friction_fen"]),
                            "buyer_tasks_completed": int(t["buyer_tasks_completed"]),
                            "buyer_task_value_fen": int(t["buyer_task_value_fen"]),
                            "package_net_pnl_fen": pnl,
                            "buyer_expired_units": int(t["buyer_expired_units"]),
                        }
                    )
            assert sum(x["package_net_pnl_fen"] for x in pkg_breakdown) == int(ag_x["net_utility_fen"])
            # Confirm strategies only saw opaque LOT- aliases (never raw internal SIMLOT-* in quote payloads!)
            raw_lot_leaked = any("SIMLOT-" in json.dumps(d.get("quote") or {}) for d in dec_x if d["agent_id"] == tb)
            assert not raw_lot_leaked
            c6[arm_lbl] = {
                "target_utility_fen": int(ag_x["net_utility_fen"]),
                "welfare_fen": int(sum_x["welfare_fen"]),
                "packages": pkg_breakdown,
                "packages_pnl_sum_fen": sum(x["package_net_pnl_fen"] for x in pkg_breakdown),
            }
        c6["delta_u_b4_minus_r_fen"] = c6["SB_B4"]["target_utility_fen"] - c6["REF_B2_S2"]["target_utility_fen"]
        block_6.append(c6)

    assert replays_count == 74, f"Expected 74 extra replays, ran {replays_count}"
    return {
        "total_extra_replays": replays_count,
        "excluded_from_16368_formal_count": True,
        "block_4_1_deadline_rush_60": {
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
            "per_seed": block_60,
        },
        "block_4_2_grid_coupling_8": {
            "n_replays": 8,
            "cases": block_8,
        },
        "block_4_3_single_buyer_cases_6": {
            "n_replays": 6,
            "cases": block_6,
        },
    }


def analyze_suite(suite_root: Path, out_dir: Path, *, skip_replays: bool = False) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    a_slots = [
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
    ]
    tables: dict[str, dict[str, Any]] = {}
    for sl in a_slots + ["group_b_ablation", "group_c_oos", "group_d_shift"]:
        tables[sl] = _load_batch_tables(suite_root / sl)

    # ---- 1. Group A summary & Section 3.7 fact audit ----
    a_total_runs = 0
    a_locked = 0
    a_settled = 0
    a_fail_codes: Counter[str] = Counter()
    a_software_failed = 0
    a_all_rows: list[list[Any]] = []
    for sl in a_slots:
        t = tables[sl]
        a_total_runs += len(t["runs"])
        a_software_failed += len(t["summary"].get("failed_runs") or {})
        for r in t["runs"]:
            a_locked += int(r["locked_count"])
            a_settled += int(r["settled_count"])
            a_all_rows.append([
                sl, str(r["run_key"]), str(r["input_digest"]),
                int(r["welfare_fen"]), int(r["buyer_utility_sum_fen"]), int(r["seller_utility_sum_fen"]),
                int(r["tasks_completed"]), int(r["locked_count"]), int(r["settled_count"]),
                int(r["settled_volume_fen"]), int(r["markdown_triggered_count"]),
            ])
        for trs in t["trades_by_run"].values():
            for tr in trs:
                if tr["status"] != "SETTLED":
                    a_fail_codes[tr["failure_code"]] += 1

    # Group A dynamic_val_3001_3120 detailed buyer/seller/market audit
    tv = tables["dynamic_val_3001_3120"]
    val_seeds = list(range(3001, 3121))
    a_primary_rows = []
    b4_minus_b2_val = []
    reg_diffs_val, rush_diffs_val = [], []
    b2_trades_cnt, b4_trades_cnt = 0, 0
    b2_traded_w, b4_traded_w = 0, 0
    b2_repeat_w, b4_repeat_w = 0, 0
    b2_neg_u, b4_neg_u = 0, 0
    b2_purch_u, b2_purch_exp = 0, 0
    b4_purch_u, b4_purch_exp = 0, 0
    b4_3h_lots_bought = 0
    b4_3h_min_guar_s = None
    s2_3h_total, s2_3h_sold, s4_3h_sold = 0, 0, 0
    s2_all_sold, s4_all_sold = 0, 0
    posthoc_buy_pattern: dict[str, list[int]] = defaultdict(list)

    for sd in val_seeds:
        rk4, rk2 = f"BASE__s{sd}__SB_B4", f"BASE__s{sd}__REF_B2_S2"
        rks4 = f"BASE__s{sd}__SS_S4"
        tb = tv["runs_by_key"][rk4]["target_buyer_id"]
        ts = tv["runs_by_key"][rks4]["target_seller_id"]
        a4 = next(a for a in tv["agents_by_run"][rk4] if a["agent_id"] == tb)
        a2 = next(a for a in tv["agents_by_run"][rk2] if a["agent_id"] == tb)
        d_u = int(a4["net_utility_fen"]) - int(a2["net_utility_fen"])
        a_primary_rows.append([sd, d_u])
        b4_minus_b2_val.append(d_u)
        if "REGULAR" in a4["role"]:
            reg_diffs_val.append(d_u)
        else:
            rush_diffs_val.append(d_u)
        sb2, sb4 = int(a2["settled_buys"]), int(a4["settled_buys"])
        b2_trades_cnt += sb2
        b4_trades_cnt += sb4
        if sb2 > 0:
            b2_traded_w += 1
        if sb4 > 0:
            b4_traded_w += 1
        if sb2 >= 2:
            b2_repeat_w += 1
        if sb4 >= 2:
            b4_repeat_w += 1
        if int(a2["net_utility_fen"]) < 0:
            b2_neg_u += 1
        if int(a4["net_utility_fen"]) < 0:
            b4_neg_u += 1
        b2_purch_u += int(a2["purchased_units"])
        b2_purch_exp += int(a2["purchased_expired_units"])
        b4_purch_u += int(a4["purchased_units"])
        b4_purch_exp += int(a4["purchased_expired_units"])
        pat = ("BOTH_BUY" if (sb2 > 0 and sb4 > 0) else ("ONLY_B2" if sb2 > 0 else ("ONLY_B4" if sb4 > 0 else "NEITHER")))
        posthoc_buy_pattern[pat].append(d_u)

        for tr in tv["trades_by_run"][rk4]:
            if tr["buyer_user_id"] == tb and tr["status"] == "SETTLED" and int(tr["entry_term_s"]) == 10800:
                b4_3h_lots_bought += 1
                gr = int(tr["guaranteed_remaining_s"])
                b4_3h_min_guar_s = gr if b4_3h_min_guar_s is None else min(b4_3h_min_guar_s, gr)

        s2_ag = next(a for a in tv["agents_by_run"][rk2] if a["agent_id"] == ts)
        s4_ag = next(a for a in tv["agents_by_run"][rks4] if a["agent_id"] == ts)
        s2_lot = next(l for l in tv["lots_by_run"][rk2] if l["seller_user_id"] == ts)
        s2_all_sold += int(s2_ag["settled_sells"])
        s4_all_sold += int(s4_ag["settled_sells"])
        if int(s2_lot["entry_term_s"]) == 10800:
            s2_3h_total += 1
            s2_3h_sold += int(s2_ag["settled_sells"])
            s4_3h_sold += int(s4_ag["settled_sells"])

    group_a_analysis = {
        "total_runs": a_total_runs,
        "software_failed_runs": a_software_failed,
        "total_locked": a_locked,
        "total_settled": a_settled,
        "delivery_failures_by_code": dict(a_fail_codes),
        "dynamic_val_3001_3120": {
            "primary_b4_minus_b2": _boot10k(b4_minus_b2_val),
            "regular_b4_minus_b2": _boot10k(reg_diffs_val),
            "rush_b4_minus_b2": _boot10k(rush_diffs_val),
            "rush_minus_regular_direct": _boot_group_diff(rush_diffs_val, reg_diffs_val),
            "buyer_counts": {
                "b2_settled_trades": b2_trades_cnt, "b4_settled_trades": b4_trades_cnt,
                "b2_traded_worlds": b2_traded_w, "b4_traded_worlds": b4_traded_w,
                "b2_repeat_worlds": b2_repeat_w, "b4_repeat_worlds": b4_repeat_w,
                "b2_abs_neg_u": b2_neg_u, "b4_abs_neg_u": b4_neg_u,
                "b2_purchased_expiry_rate": round(b2_purch_exp / b2_purch_u, 6) if b2_purch_u else None,
                "b4_purchased_expiry_rate": round(b4_purch_exp / b4_purch_u, 6) if b4_purch_u else None,
                "b4_3h_lots_bought": b4_3h_lots_bought,
                "b4_3h_min_guaranteed_remaining_s": b4_3h_min_guar_s,
            },
            "posthoc_purchase_pattern_decomp": {
                k: {"n": len(v), "mean_fen": round(sum(v) / len(v), 2), "contribution_to_120_mean_fen": round(sum(v) / 120.0, 2)}
                for k, v in sorted(posthoc_buy_pattern.items())
            },
            "seller_short_vs_all": {
                "s2_3h_sold": s2_3h_sold, "s4_3h_sold": s4_3h_sold, "total_3h_target_sellers": s2_3h_total,
                "s2_all_sold": s2_all_sold, "s4_all_sold": s4_all_sold, "total_target_sellers": 120,
            },
            "market_m_vs_r_lot_decomp": _lot_level_m_vs_r_decomp(tv, "BASE", val_seeds),
        },
        "dynamic_full_1001_1030": {
            "seller_return_exposure": _aggregate_shock_exposure(tables["dynamic_full_1001_1030"], "SELLER_RETURN", list(range(1001, 1031)), ("REF_B2_S2", "MW_B4_S4")),
            "slow_delivery_temporal_retry": _temporal_retry_audit(tables["dynamic_full_1001_1030"], "SLOW_DELIVERY", list(range(1001, 1031)), ("REF_B2_S2", "MW_B4_S4")),
        },
    }

    # ---- 2. Group B Supplemental Ablations (3001..3120 BASE, cross-ref Group A dynamic_val) ----
    tb_tbl = tables["group_b_ablation"]
    b_u: dict[str, list[int]] = defaultdict(list)
    b_w: dict[str, list[int]] = defaultdict(list)
    b_digest_rows: dict[str, list[list[Any]]] = defaultdict(list)

    for sd in val_seeds:
        tb_id = tv["runs_by_key"][f"BASE__s{sd}__SB_B4"]["target_buyer_id"]
        # Cross-check input_digest 120/120!
        ref_dig = tv["runs_by_key"][f"BASE__s{sd}__REF_B2_S2"]["input_digest"]
        for lbl, tbl_src, arm in (
            ("R", tv, "REF_B2_S2"),
            ("B4", tv, "SB_B4"),
            ("STATIC", tv, "SB_B4_STATIC"),
            ("B4_2H", tv, "SB_B4_2H"),
            ("PRIOR_ONLY", tb_tbl, "SB_B4_PRIOR_ONLY"),
            ("UNIFORM_START", tb_tbl, "SB_B4_UNIFORM_START"),
            ("HOLD_RATE", tb_tbl, "SB_B4_HOLD_RATE"),
            ("NO_WAIT", tb_tbl, "SB_B4_NO_WAIT"),
        ):
            rk = f"BASE__s{sd}__{arm}"
            r = tbl_src["runs_by_key"][rk]
            assert r["input_digest"] == ref_dig
            ag = next(a for a in tbl_src["agents_by_run"][rk] if a["agent_id"] == tb_id)
            b_u[lbl].append(int(ag["net_utility_fen"]))
            b_w[lbl].append(int(r["welfare_fen"]))
            if lbl in ("PRIOR_ONLY", "UNIFORM_START", "HOLD_RATE", "NO_WAIT"):
                b_digest_rows[lbl].append([
                    sd, int(ag["net_utility_fen"]), int(r["welfare_fen"]),
                    int(ag["completed_task_value_fen"]), int(ag["tasks_completed"]),
                    -int(ag["cash_delta_fen"]), int(ag["settled_buys"]),
                ])
        rk_m = f"BASE__s{sd}__MW_B4_S4"
        rk_g2 = f"BASE__s{sd}__MW_B4_2H_S4"
        rm, rg2 = tv["runs_by_key"][rk_m], tb_tbl["runs_by_key"][rk_g2]
        assert rg2["input_digest"] == ref_dig
        b_w["M"].append(int(rm["welfare_fen"]))
        b_w["G2"].append(int(rg2["welfare_fen"]))
        trs_g2 = [t for t in tb_tbl["trades_by_run"][rk_g2] if t["status"] == "SETTLED"]
        b_digest_rows["G2"].append([
            sd, int(rg2["welfare_fen"]), int(rg2["buyer_utility_sum_fen"]), int(rg2["seller_utility_sum_fen"]),
            int(rg2["tasks_completed"]), int(rg2["settled_count"]),
            sum(1 for t in trs_g2 if int(t["entry_term_s"]) == 10800),
            sum(1 for t in trs_g2 if int(t["lock_remaining_s"]) < 7200),
        ])

    def _vsub(x: list[int], y: list[int]) -> list[int]:
        return [a - b for a, b in zip(x, y)]

    group_b_analysis = {
        "n_seeds": 120,
        "input_digest_cross_ref_verified": True,
        "mean_u_by_arm_fen": {k: round(sum(v) / len(v), 2) for k, v in b_u.items()},
        "paired_u": {
            "P_minus_T": _boot10k(_vsub(b_u["PRIOR_ONLY"], b_u["STATIC"])),
            "B_minus_P": _boot10k(_vsub(b_u["B4"], b_u["PRIOR_ONLY"])),
            "F_minus_T": _boot10k(_vsub(b_u["UNIFORM_START"], b_u["STATIC"])),
            "B_minus_F": _boot10k(_vsub(b_u["B4"], b_u["UNIFORM_START"])),
            "interaction_B_minus_P_minus_F_plus_T": _boot10k([b - p - f + t for b, p, f, t in zip(b_u["B4"], b_u["PRIOR_ONLY"], b_u["UNIFORM_START"], b_u["STATIC"])]),
            "B_minus_HOLD_RATE": _boot10k(_vsub(b_u["B4"], b_u["HOLD_RATE"])),
            "HOLD_RATE_minus_P": _boot10k(_vsub(b_u["HOLD_RATE"], b_u["PRIOR_ONLY"])),
            "B_minus_NO_WAIT": _boot10k(_vsub(b_u["B4"], b_u["NO_WAIT"])),
            "B_minus_B4_2H": _boot10k(_vsub(b_u["B4"], b_u["B4_2H"])),
        },
        "paired_w": {
            "SB_B4_minus_SB_B4_2H_dw": _boot10k(_vsub(b_w["B4"], b_w["B4_2H"])),
            "M_minus_G2_dw": _boot10k(_vsub(b_w["M"], b_w["G2"])),
        },
    }

    # ---- 3. Group C Brand-New 5-Shock OOS Validation (4001..4120) ----
    tc = tables["group_c_oos"]
    c_seeds = list(range(4001, 4121))
    c_by_shock: dict[str, Any] = {}
    c_5shock_sums: list[int] = []
    c_5shock_reg: list[int] = []
    c_5shock_rush: list[int] = []
    for sd in c_seeds:
        tb = tc["runs_by_key"][f"BASE__s{sd}__SB_B4"]["target_buyer_id"]
        role = next(a["role"] for a in tc["agents_by_run"][f"BASE__s{sd}__SB_B4"] if a["agent_id"] == tb)
        s5 = sum(
            int(next(a["net_utility_fen"] for a in tc["agents_by_run"][f"{sh}__s{sd}__SB_B4"] if a["agent_id"] == tb))
            - int(next(a["net_utility_fen"] for a in tc["agents_by_run"][f"{sh}__s{sd}__REF_B2_S2"] if a["agent_id"] == tb))
            for sh in ALL_SHOCKS
        )
        c_5shock_sums.append(s5)
        if "REGULAR" in role:
            c_5shock_reg.append(s5)
        else:
            c_5shock_rush.append(s5)

    all_5_bonf_pos = True
    for sh in ALL_SHOCKS:
        d_b4_r, d_b4_hr, d_b4_st, d_hr_st = [], [], [], []
        d_s4_s2, d_s4_s3 = [], []
        d_m_r, d_m_n, d_r_n, d_42_r, d_24_r = [], [], [], [], []
        inter_tot, inter_b, inter_s = [], [], []
        reg_sh, rush_sh = [], []
        b4_n_num, b4_n_den = [], []
        r_n_num, r_n_den = [], []
        for sd in c_seeds:
            tb = tc["runs_by_key"][f"{sh}__s{sd}__SB_B4"]["target_buyer_id"]
            ts = tc["runs_by_key"][f"{sh}__s{sd}__SS_S4"]["target_seller_id"]
            ag = lambda arm, aid: next(a for a in tc["agents_by_run"][f"{sh}__s{sd}__{arm}"] if a["agent_id"] == aid)
            u_b4 = int(ag("SB_B4", tb)["net_utility_fen"])
            u_r = int(ag("REF_B2_S2", tb)["net_utility_fen"])
            u_st = int(ag("SB_B4_STATIC", tb)["net_utility_fen"])
            u_hr = int(ag("SB_B4_HOLD_RATE", tb)["net_utility_fen"])
            d_b4_r.append(u_b4 - u_r)
            d_b4_hr.append(u_b4 - u_hr)
            d_b4_st.append(u_b4 - u_st)
            d_hr_st.append(u_hr - u_st)
            if "REGULAR" in ag("SB_B4", tb)["role"]:
                reg_sh.append(u_b4 - u_r)
            else:
                rush_sh.append(u_b4 - u_r)
            b4_n_num.append(int(ag("SB_B4", tb)["purchased_expired_units"]))
            b4_n_den.append(int(ag("SB_B4", tb)["purchased_units"]))
            r_n_num.append(int(ag("REF_B2_S2", tb)["purchased_expired_units"]))
            r_n_den.append(int(ag("REF_B2_S2", tb)["purchased_units"]))

            u_s4 = int(ag("SS_S4", ts)["net_utility_fen"])
            u_s3 = int(ag("SS_S3", ts)["net_utility_fen"])
            u_s2 = int(ag("REF_B2_S2", ts)["net_utility_fen"])
            d_s4_s2.append(u_s4 - u_s2)
            d_s4_s3.append(u_s4 - u_s3)

            r44 = tc["runs_by_key"][f"{sh}__s{sd}__MW_B4_S4"]
            r42 = tc["runs_by_key"][f"{sh}__s{sd}__MW_B4_S2"]
            r24 = tc["runs_by_key"][f"{sh}__s{sd}__MW_B2_S4"]
            r22 = tc["runs_by_key"][f"{sh}__s{sd}__REF_B2_S2"]
            r00 = tc["runs_by_key"][f"{sh}__s{sd}__MW_B0_S0"]
            d_m_r.append(int(r44["welfare_fen"]) - int(r22["welfare_fen"]))
            d_m_n.append(int(r44["welfare_fen"]) - int(r00["welfare_fen"]))
            d_r_n.append(int(r22["welfare_fen"]) - int(r00["welfare_fen"]))
            d_42_r.append(int(r42["welfare_fen"]) - int(r22["welfare_fen"]))
            d_24_r.append(int(r24["welfare_fen"]) - int(r22["welfare_fen"]))
            inter_tot.append(int(r44["welfare_fen"]) - int(r42["welfare_fen"]) - int(r24["welfare_fen"]) + int(r22["welfare_fen"]))
            inter_b.append(int(r44["buyer_utility_sum_fen"]) - int(r42["buyer_utility_sum_fen"]) - int(r24["buyer_utility_sum_fen"]) + int(r22["buyer_utility_sum_fen"]))
            inter_s.append(int(r44["seller_utility_sum_fen"]) - int(r42["seller_utility_sum_fen"]) - int(r24["seller_utility_sum_fen"]) + int(r22["seller_utility_sum_fen"]))

        b_main = _boot10k(d_b4_r)
        if b_main["ci99"][0] <= 0.0:
            all_5_bonf_pos = False
        c_by_shock[sh] = {
            "SB_B4_minus_R": b_main,
            "SB_B4_minus_R_regular": _boot10k(reg_sh),
            "SB_B4_minus_R_rush": _boot10k(rush_sh),
            "SB_B4_minus_R_rush_minus_regular": _boot_group_diff(rush_sh, reg_sh),
            "SB_B4_minus_HOLD_RATE": _boot10k(d_b4_hr),
            "SB_B4_minus_STATIC": _boot10k(d_b4_st),
            "SB_HOLD_RATE_minus_STATIC": _boot10k(d_hr_st),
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
            "b4_purchased_expiry_ratio_boot": _pooled_ratio_boot(b4_n_num, b4_n_den),
            "r_purchased_expiry_ratio_boot": _pooled_ratio_boot(r_n_num, r_n_den),
            "market_m_vs_r_lot_decomp": _lot_level_m_vs_r_decomp(tc, sh, c_seeds),
        }

    group_c_analysis = {
        "n_seeds": 120,
        "confirmatory_primary_5shock_equal_weight": {
            "all_120": _boot10k(c_5shock_sums, divisor=5.0),
            "regular_60": _boot10k(c_5shock_reg, divisor=5.0),
            "rush_60": _boot10k(c_5shock_rush, divisor=5.0),
            "rush_minus_regular_direct": _boot_group_diff(c_5shock_rush, c_5shock_reg, divisor=5.0),
            "all_five_shocks_bonferroni_99_strictly_positive": all_5_bonf_pos,
        },
        "by_shock": c_by_shock,
        "shock_vs_base_did": tc["summary"].get("shock_vs_base_did", {}),
        "seller_return_exposure": _aggregate_shock_exposure(tc, "SELLER_RETURN", c_seeds, ("REF_B2_S2", "SS_S4", "MW_B4_S4")),
        "slow_delivery_temporal_retry": _temporal_retry_audit(tc, "SLOW_DELIVERY", c_seeds, ("REF_B2_S2", "MW_B4_S4")),
    }

    # ---- 4. Group D Distribution-Shift Stress Suite (5001..5064) ----
    td_tbl = tables["group_d_shift"]
    d_seeds = list(range(5001, 5065))
    d_prog = json.loads((suite_root / "group_d_shift" / "progress.json").read_text(encoding="utf-8"))["completed_runs"]

    # D1 split by regular (4->6 overestimate) vs rush (6->4 underestimate)
    d1_reg_b4_vs_hr, d1_rush_b4_vs_hr = [], []
    d1_reg_did, d1_rush_did = [], []
    for sd in d_seeds:
        tb = td_tbl["runs_by_key"][f"D0_BASE__BASE__s{sd}__SB_B4"]["target_buyer_id"]
        ag_d = lambda env, arm: next(a for a in td_tbl["agents_by_run"][f"{env}__BASE__s{sd}__{arm}"] if a["agent_id"] == tb)
        u_d1_b4 = int(ag_d("D1_WRONG_PRIOR", "SB_B4")["net_utility_fen"])
        u_d1_hr = int(ag_d("D1_WRONG_PRIOR", "SB_B4_HOLD_RATE")["net_utility_fen"])
        u_d0_b4 = int(ag_d("D0_BASE", "SB_B4")["net_utility_fen"])
        u_d0_hr = int(ag_d("D0_BASE", "SB_B4_HOLD_RATE")["net_utility_fen"])
        mit = (u_d1_b4 - u_d0_b4) - (u_d1_hr - u_d0_hr)
        if "REGULAR" in ag_d("D0_BASE", "SB_B4")["role"]:
            d1_reg_b4_vs_hr.append(u_d1_b4 - u_d1_hr)
            d1_reg_did.append(mit)
        else:
            d1_rush_b4_vs_hr.append(u_d1_b4 - u_d1_hr)
            d1_rush_did.append(mit)

    # D2 supply/demand half detailed metrics (potential vs actual participants, sell rate, neg rate, expiry)
    d2_metrics: dict[str, Any] = {}
    for env_d2, n_pot_b, n_pot_s in (("D0_BASE", 12, 12), ("D2_SUPPLY_HALF", 12, 6), ("D2_DEMAND_HALF", 6, 12)):
        env_out: dict[str, Any] = {"potential_buyers": n_pot_b, "potential_sellers": n_pot_s, "arms": {}}
        for arm in ("MW_B0_S0", "REF_B2_S2", "MW_B4_S4"):
            w_arr, g_arr = [], []
            act_b_sum, act_s_sum = 0, 0
            pot_s_sold, pot_s_tot = 0, 0
            pot_b_neg, pot_b_tot = 0, 0
            w_exp_num, w_exp_den = [], []
            for sd in d_seeds:
                rk = f"{env_d2}__BASE__s{sd}__{arm}"
                rkn = f"{env_d2}__BASE__s{sd}__MW_B0_S0"
                r = td_tbl["runs_by_key"][rk]
                rn = td_tbl["runs_by_key"][rkn]
                w_arr.append(int(r["welfare_fen"]))
                g_arr.append(int(r["welfare_fen"]) - int(rn["welfare_fen"]))
                w_exp_num.append(int(r["weekly_expired_bp"]))
                w_exp_den.append(int(r["weekly_initial_native_bp"]))
                for a in td_tbl["agents_by_run"][rk]:
                    is_forced_off = (env_d2 == "D2_SUPPLY_HALF" and a["side"] == "SELLER" and a["strategy"] == "S0_HOLD") or (
                        env_d2 == "D2_DEMAND_HALF" and a["side"] == "BUYER" and a["strategy"] == "B0_PASS"
                    )
                    if a["side"] == "BUYER":
                        if int(a["settled_buys"]) > 0:
                            act_b_sum += 1
                        if not is_forced_off:
                            pot_b_tot += 1
                            if int(a["net_utility_fen"]) < 0:
                                pot_b_neg += 1
                    else:
                        if int(a["settled_sells"]) > 0:
                            act_s_sum += 1
                        if not is_forced_off:
                            pot_s_tot += 1
                            if int(a["settled_sells"]) > 0:
                                pot_s_sold += 1
            n_pot_tot = n_pot_b + n_pot_s
            env_out["arms"][arm] = {
                "mean_welfare_fen": round(sum(w_arr) / len(w_arr), 2),
                "mean_gain_over_N_fen": round(sum(g_arr) / len(g_arr), 2),
                "mean_gain_per_potential_participant_fen": round(sum(g_arr) / (len(g_arr) * n_pot_tot), 2),
                "mean_actual_settled_buyers_per_world": round(act_b_sum / len(d_seeds), 2),
                "mean_actual_settled_sellers_per_world": round(act_s_sum / len(d_seeds), 2),
                "potential_seller_sell_rate": round(pot_s_sold / pot_s_tot, 4) if pot_s_tot else None,
                "potential_buyer_neg_u_rate": round(pot_b_neg / pot_b_tot, 4) if pot_b_tot else None,
                "weekly_overall_expiry_ratio": _pooled_ratio_boot(w_exp_num, w_exp_den),
            }
        d2_metrics[env_d2] = env_out

    # D3 ultrashort 4-term breakdown (entry_term, lock_remaining, guaranteed_remaining, post_settlement_usable)
    d3_term_audit: dict[str, Any] = {}
    for env_d3 in ("D0_BASE", "D3_ULTRASHORT"):
        arm_map: dict[str, Any] = {}
        for arm in ("SB_B4", "SB_B4_2H", "MW_B4_S4", "MW_B4_2H_S4"):
            c_entry: Counter[str] = Counter()
            c_lock: Counter[str] = Counter()
            c_guar: Counter[str] = Counter()
            c_post: Counter[str] = Counter()
            for sd in d_seeds:
                rk = f"{env_d3}__BASE__s{sd}__{arm}"
                tb = td_tbl["runs_by_key"][f"D0_BASE__BASE__s{sd}__SB_B4"]["target_buyer_id"]
                for tr in td_tbl["trades_by_run"][rk]:
                    if tr["status"] != "SETTLED":
                        continue
                    if arm.startswith("SB_") and tr["buyer_user_id"] != tb:
                        continue
                    c_entry[format_term_label_s(int(tr["entry_term_s"]))] += 1
                    for sec_val, ctr in (
                        (int(tr["lock_remaining_s"]), c_lock),
                        (int(tr["guaranteed_remaining_s"]), c_guar),
                        (int(tr["post_settlement_usable_s"]), c_post),
                    ):
                        bk = "<1h" if sec_val < 3600 else ("1h-2h" if sec_val < 7200 else ("2h-4h" if sec_val < 14400 else ">=4h"))
                        ctr[bk] += 1
            arm_map[arm] = {
                "by_entry_term": dict(sorted(c_entry.items())),
                "by_lock_remaining": dict(sorted(c_lock.items())),
                "by_guaranteed_remaining": dict(sorted(c_guar.items())),
                "by_post_settlement_usable": dict(sorted(c_post.items())),
            }
        d3_term_audit[env_d3] = arm_map

    # D4 delay buyer windows + zero-order-opportunity count + SELLER_RETURN exposure shift (paired across 64 seeds!)
    d4_windows_rem: list[int] = []
    d4_zero_rem_total = 0
    d4_zero_ticks_total = 0
    for sd in d_seeds:
        ia = d_prog[f"D4_DELAY_BASE__BASE__s{sd}__REF_B2_S2"].get("intervention_audit") or {}
        d4_zero_rem_total += int(ia.get("zero_remaining_window_buyers", 0))
        d4_zero_ticks_total += int(ia.get("zero_order_opportunity_buyers", 0))
        for binfo in (ia.get("buyer_order_windows") or {}).values():
            d4_windows_rem.append(int(binfo["remaining_order_window_s"]))

    d4_sr_exp_nodelay = _aggregate_shock_exposure(td_tbl, "SELLER_RETURN", d_seeds, ("REF_B2_S2", "SS_S4", "MW_B4_S4"), env_prefix="D4_SELLER_RETURN__")
    d4_sr_exp_delay = _aggregate_shock_exposure(td_tbl, "SELLER_RETURN", d_seeds, ("REF_B2_S2", "SS_S4", "MW_B4_S4"), env_prefix="D4_DELAY_SELLER_RETURN__")

    # Seed-level paired exposure delta (D4_DELAY_SELLER_RETURN - D4_SELLER_RETURN) for has_unsold_listable_lot_at_shock_count
    sw_d_map = {
        r["run_key"]: json.loads(r.get("affected_exposure_json") or "{}")
        for r in (td_tbl.get("shock_windows") or [])
        if r["scope"] == "affected_agents" and r["phase"] == "IN_SHOCK"
    }
    d4_exp_paired_shift: dict[str, Any] = {}
    for arm in ("REF_B2_S2", "SS_S4", "MW_B4_S4"):
        diffs_unsold = [
            int(sw_d_map[f"D4_DELAY_SELLER_RETURN__SELLER_RETURN__s{sd}__{arm}"].get("has_unsold_listable_lot_at_shock_count", 0))
            - int(sw_d_map[f"D4_SELLER_RETURN__SELLER_RETURN__s{sd}__{arm}"].get("has_unsold_listable_lot_at_shock_count", 0))
            for sd in d_seeds
        ]
        d4_exp_paired_shift[arm] = _boot10k(diffs_unsold)

    group_d_analysis = {
        "n_seeds": 64,
        "comparisons": td_tbl["summary"].get("group_d_summary", {}).get("comparisons", {}),
        "d1_wrong_prior_by_role": {
            "regular_4_to_6_B4_minus_HOLD_RATE": _boot10k(d1_reg_b4_vs_hr),
            "rush_6_to_4_B4_minus_HOLD_RATE": _boot10k(d1_rush_b4_vs_hr),
            "regular_DiD_mitigation": _boot10k(d1_reg_did),
            "rush_DiD_mitigation": _boot10k(d1_rush_did),
        },
        "d2_imbalance_metrics": d2_metrics,
        "d3_ultrashort_4term_audit": d3_term_audit,
        "d4_delay_window_audit": {
            "total_buyer_world_slots": len(d4_windows_rem),
            "mean_remaining_order_window_s": round(sum(d4_windows_rem) / len(d4_windows_rem), 1) if d4_windows_rem else None,
            "min_remaining_order_window_s": min(d4_windows_rem) if d4_windows_rem else None,
            "max_remaining_order_window_s": max(d4_windows_rem) if d4_windows_rem else None,
            "zero_remaining_window_buyer_slots": d4_zero_rem_total,
            "zero_order_opportunity_buyer_slots": d4_zero_ticks_total,
            "exposure_nodelay_seller_return": d4_sr_exp_nodelay,
            "exposure_delay_seller_return": d4_sr_exp_delay,
            "paired_unsold_listable_exposure_shift_delay_minus_nodelay": d4_exp_paired_shift,
        },
    }

    # ---- 5. Appendix 7 Reconciliation ----
    appendix_recon = {
        "A_ALL": {"rows": len(a_all_rows), "actual": _ref_digest(a_all_rows), "expected": APPENDIX_REF_DIGESTS["A_ALL"]},
        "A_PRIMARY": {"rows": len(a_primary_rows), "sum": sum(x[1] for x in a_primary_rows), "actual": _ref_digest(a_primary_rows), "expected": APPENDIX_REF_DIGESTS["A_PRIMARY"]},
    }
    for k in ("PRIOR_ONLY", "UNIFORM_START", "HOLD_RATE", "NO_WAIT", "G2"):
        appendix_recon[k] = {"rows": len(b_digest_rows[k]), "actual": _ref_digest(b_digest_rows[k]), "expected": APPENDIX_REF_DIGESTS[k]}
    for k, v in appendix_recon.items():
        v["match"] = (v["actual"] == v["expected"])

    # ---- 6. Section 4 Extra 74 Replays ----
    replays_res = None if skip_replays else _execute_74_replays(suite_root, tables["dynamic_full_1001_1030"], tv)

    full_report = {
        "engine_version": ENGINE_VERSION,
        "code_fingerprint": compute_code_fingerprint(),
        "analysis_script_checksums": compute_analysis_script_checksums(),
        "suite_root": str(suite_root),
        "appendix_reconciliation": appendix_recon,
        "group_a": group_a_analysis,
        "group_b": group_b_analysis,
        "group_c": group_c_analysis,
        "group_d": group_d_analysis,
        "replays_74": replays_res,
    }
    (out_dir / "v041_research_summary.json").write_text(json.dumps(full_report, ensure_ascii=False, indent=2), encoding="utf-8")
    if replays_res is not None:
        (out_dir / "v041_replays_74.json").write_text(json.dumps(replays_res, ensure_ascii=False, indent=2), encoding="utf-8")

    # Export clean CSVs for independent third-party inspection
    with (out_dir / "group_c_primary_5shock_per_seed.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["master_seed", "target_buyer_id", "role", "BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY", "sum_5shock_fen", "mean_5shock_fen"])
        for sd in c_seeds:
            tb = tc["runs_by_key"][f"BASE__s{sd}__SB_B4"]["target_buyer_id"]
            role = next(a["role"] for a in tc["agents_by_run"][f"BASE__s{sd}__SB_B4"] if a["agent_id"] == tb)
            vals_h = [
                int(next(a["net_utility_fen"] for a in tc["agents_by_run"][f"{sh}__s{sd}__SB_B4"] if a["agent_id"] == tb))
                - int(next(a["net_utility_fen"] for a in tc["agents_by_run"][f"{sh}__s{sd}__REF_B2_S2"] if a["agent_id"] == tb))
                for sh in ALL_SHOCKS
            ]
            w.writerow([sd, tb, role, *vals_h, sum(vals_h), round(sum(vals_h) / 5.0, 2)])

    return full_report


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze TokenX v0.4.1 4-group suite and execute 74 exact replays")
    parser.add_argument("--suite-root", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--skip-replays", action="store_true")
    args = parser.parse_args()
    rep = analyze_suite(Path(args.suite_root), Path(args.out_dir), skip_replays=args.skip_replays)
    app_ok = all(v["match"] for v in rep["appendix_reconciliation"].values())
    c_main = rep["group_c"]["confirmatory_primary_5shock_equal_weight"]["all_120"]
    print(
        f"[analyze_v041_research] appendix_all_match={app_ok} | "
        f"Group C 5-shock primary={c_main['mean']:+.2f} CI95={c_main['ci95']} W/T/L={c_main['wtl']} | "
        f"replays={rep['replays_74']['total_extra_replays'] if rep['replays_74'] else 0}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
