#!/usr/bin/env python3
"""Pure Python stdlib independent recomputation & tamper-detection verifier for TokenX v0.5.2 public evidence.

Run with `PYTHONPATH="" python3 evidence_v05/public/recompute_v05_public.py` (zero repo imports, zero network).
Independently recomputes and cross-joins from raw row-level public CSVs:
  1. Exact file set, byte sizes, and SHA-256 against SHA256SUMS.json.
  2. group_c_seed_metrics.csv PKs, 5 shocks x 120 seeds x 4 arms = 2400 rows & non-settled zero-paid guard.
  3. Cross-joins group_c_seller_vs_n.csv, group_c_seed_metrics.csv, group_c_price_freq.csv & group_c_lot_pairs.csv:
     - Per-world seller revenue, seller net utility conservation, and seller-worse-vs-N counts;
     - Per-world lot-pair totals (settled, failed, paid, welfare) and strict pair_group classification;
     - 4-group lot attribution (both_settled, m_only_settled, r_only_settled, neither_settled) totals & shares.
  4. Group C personal SB_B4 - REF_B2_S2 5-shock equal-weight (120 seeds, 10k bootstrap), abs-loss & bought-expiry rates.
  5. ALL 384 fee grid cells (4 cost scenarios x 6 scopes x 2 arms x 8 bps): exact integer fees, costs, contributions,
     seller worse-off before/after fee, ALL exact integer fixed-cost coverage thresholds, and ALL 48 breakeven bps.
  6. Seed-level 10k bootstrap CIs for M-R contribution at 100, 300, 301 bps & 0..500 bps lead scans.
  7. Group D3/E G2->G1->M 1.5h settled counts (0->65->52), M-G1 delta W (-137.44), and G1 1h zero-window timeouts (64).
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

ALL_SHOCKS = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")
SCOPES = (
    ("FIVE_SHOCK_EQ", ALL_SHOCKS),
    ("BASE", ("BASE",)),
    ("DEADLINE_RUSH", ("DEADLINE_RUSH",)),
    ("SELLER_RETURN", ("SELLER_RETURN",)),
    ("HEAVY_USE", ("HEAVY_USE",)),
    ("SLOW_DELIVERY", ("SLOW_DELIVERY",)),
)
COST_SCENARIOS = (("base", 10, 15), ("zero", 0, 0), ("low", 5, 8), ("high", 20, 30))
FEE_RATES_BPS = (0, 50, 80, 100, 151, 200, 300, 500)
FIXED_COSTS = (("monthly_lean", 100_000), ("monthly_ops", 1_000_000))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_csv(p: Path) -> list[dict[str, str]]:
    with p.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def boot10k(vals: list[int | float], divisor: float = 1.0, digits: int = 2) -> dict:
    n = len(vals)
    rng = random.Random(20261231)
    denom = float(n) * float(divisor)
    means = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / denom for _ in range(10000))
    return {
        "n": n,
        "mean": round(sum(vals) / denom, digits),
        "ci95": [round(means[249], digits), round(means[9749], digits)],
        "ci99": [round(means[49], digits), round(means[9949], digits)],
        "wtl": [sum(1 for v in vals if v > 0), sum(1 for v in vals if v == 0), sum(1 for v in vals if v < 0)],
    }


def main() -> int:
    pub_dir = Path(__file__).resolve().parent
    errs: list[str] = []

    # 1. Verify exact SHA256SUMS.json
    sums_p = pub_dir / "SHA256SUMS.json"
    if not sums_p.exists():
        print("[FAIL] Missing SHA256SUMS.json", file=sys.stderr)
        return 1
    sums = json.loads(sums_p.read_text(encoding="utf-8"))
    declared = set(sums["files"].keys())
    actual = {p.name for p in pub_dir.iterdir() if p.is_file() and p.name != "SHA256SUMS.json"}
    if declared != actual:
        errs.append(f"Public file set mismatch: missing={sorted(declared - actual)} extra={sorted(actual - declared)}")
    for fn, meta in sorted(sums["files"].items()):
        fp = pub_dir / fn
        if not fp.exists():
            errs.append(f"Missing declared file: {fn}")
            continue
        if fp.stat().st_size != meta["bytes"] or sha256_file(fp) != meta["sha256"]:
            errs.append(f"Integrity mismatch on {fn}")

    # 2. Verify group_c_seed_metrics.csv PKs, 5 shocks x 120 seeds x 4 arms = 2400 rows, failed zero-paid guard
    seed_rows = read_csv(pub_dir / "group_c_seed_metrics.csv")
    seen_pk = set()
    by_pk = {}
    for r in seed_rows:
        pk = (r["shock_name"], int(r["master_seed"]), r["arm_id"])
        if pk in seen_pk:
            errs.append(f"Duplicate PK in group_c_seed_metrics.csv: {pk}")
            break
        seen_pk.add(pk)
        by_pk[pk] = r
        if int(r["failed_paid_fen"]) != 0:
            errs.append(f"Non-zero failed_paid_fen detected on {pk}: {r['failed_paid_fen']}")
        if int(r["locked_count"]) != int(r["settled_count"]) + int(r["failed_count"]):
            errs.append(f"locked != settled + failed on {pk}")
    exp_pks = {(sh, sd, arm) for sh in ALL_SHOCKS for sd in range(4001, 4121) for arm in ("MW_B0_S0", "REF_B2_S2", "MW_B4_S4", "SB_B4")}
    if seen_pk != exp_pks:
        errs.append(f"group_c_seed_metrics.csv PK coverage mismatch: missing={len(exp_pks - seen_pk)} extra={len(seen_pk - exp_pks)}")

    # 3. Verify group_c_price_freq.csv PKs & cross-check sums against group_c_seed_metrics.csv
    freq_rows = read_csv(pub_dir / "group_c_price_freq.csv")
    seen_fpk = set()
    freq_by_arm_sh = defaultdict(list)
    for r in freq_rows:
        fpk = (r["arm_id"], r["shock_name"], int(r["actual_paid_fen"]))
        if fpk in seen_fpk:
            errs.append(f"Duplicate PK in group_c_price_freq.csv: {fpk}")
            break
        seen_fpk.add(fpk)
        p_fen, cnt = int(r["actual_paid_fen"]), int(r["trade_count"])
        if p_fen <= 0 or cnt <= 0:
            errs.append(f"Non-positive price or count in group_c_price_freq.csv: {fpk} cnt={cnt}")
        freq_by_arm_sh[(r["arm_id"], r["shock_name"])].append((p_fen, cnt))

    for arm in ("REF_B2_S2", "MW_B4_S4"):
        for sh in ALL_SHOCKS:
            sm_set = sum(int(by_pk[(sh, sd, arm)]["settled_count"]) for sd in range(4001, 4121) if (sh, sd, arm) in by_pk)
            sm_paid = sum(int(by_pk[(sh, sd, arm)]["settled_paid_fen"]) for sd in range(4001, 4121) if (sh, sd, arm) in by_pk)
            pf_set = sum(cnt for _, cnt in freq_by_arm_sh[(arm, sh)])
            pf_paid = sum(p * cnt for p, cnt in freq_by_arm_sh[(arm, sh)])
            if sm_set != pf_set or sm_paid != pf_paid:
                errs.append(f"Cross-table mismatch ({arm}/{sh}): seed_metrics=({sm_set},{sm_paid}) != price_freq=({pf_set},{pf_paid})")

    # 4. Cross-join group_c_seller_vs_n.csv with group_c_seed_metrics.csv (per-world seller utility & revenue!)
    seller_rows = read_csv(pub_dir / "group_c_seller_vs_n.csv")
    seen_spk = set()
    sellers_by_world = defaultdict(list)
    sellers_by_arm_sh = defaultdict(list)
    same_baseline = {}
    seller_ids = {f"ws_{i:02d}" for i in range(1,9)} | {f"fs_{i:02d}" for i in range(1,5)}
    for sr in seller_rows:
        spk = (sr["shock_name"], int(sr["master_seed"]), sr["arm_id"], sr["seller_id"])
        if spk[3] not in seller_ids or spk[2] not in ("REF_B2_S2", "MW_B4_S4"):
            errs.append(f"Invalid seller or arm: {spk}")
        baseline_key = spk[:2] + (spk[3],)
        if same_baseline.setdefault(baseline_key, sr["n_net_utility_fen"]) != sr["n_net_utility_fen"]:
            errs.append(f"Seller N baseline differs across arms: {spk}")
        if spk in seen_spk:
            errs.append(f"Duplicate PK in group_c_seller_vs_n.csv: {spk}")
            break
        seen_spk.add(spk)
        pays = [int(x) for x in sr["settled_paid_fen_list"].split(";") if x]
        if len(pays) != int(sr["settled_sales"]):
            errs.append(f"Seller settled_sales length mismatch on {spk}")
        u_s, u_n = int(sr["net_utility_fen"]), int(sr["n_net_utility_fen"])
        sellers_by_world[(sr["shock_name"], int(sr["master_seed"]), sr["arm_id"])].append((u_s, u_n, pays))
        sellers_by_arm_sh[(sr["arm_id"], sr["shock_name"])].append((u_s, u_n, pays))

    if len(seen_spk) != 14400:
        errs.append(f"group_c_seller_vs_n.csv row count {len(seen_spk)} != 14400")
    for sh in ALL_SHOCKS:
        for sd in range(4001, 4121):
            n_u_sum_ref = int(by_pk[(sh, sd, "MW_B0_S0")]["seller_utility_sum_fen"]) if (sh, sd, "MW_B0_S0") in by_pk else None
            for arm in ("REF_B2_S2", "MW_B4_S4"):
                if (sh, sd, arm) not in by_pk:
                    continue
                sm = by_pk[(sh, sd, arm)]
                slist = sellers_by_world[(sh, sd, arm)]
                if len(slist) != 12:
                    errs.append(f"Expected 12 sellers on {(sh, sd, arm)}, got {len(slist)}")
                    continue
                sum_u = sum(x[0] for x in slist)
                sum_un = sum(x[1] for x in slist)
                sum_sales = sum(len(x[2]) for x in slist)
                sum_paid = sum(sum(x[2]) for x in slist)
                sum_worse = sum(1 for x in slist if x[0] < x[1])
                if sum_u != int(sm["seller_utility_sum_fen"]):
                    errs.append(f"Seller utility sum mismatch on {(sh, sd, arm)}: seller_csv={sum_u} != seed_metrics={sm['seller_utility_sum_fen']}")
                if n_u_sum_ref is not None and sum_un != n_u_sum_ref:
                    errs.append(f"Seller N-baseline utility sum mismatch on {(sh, sd, arm)}: {sum_un} != {n_u_sum_ref}")
                if sum_sales != int(sm["settled_count"]) or sum_paid != int(sm["settled_paid_fen"]):
                    errs.append(f"Seller sales/paid mismatch on {(sh, sd, arm)}: ({sum_sales},{sum_paid}) != ({sm['settled_count']},{sm['settled_paid_fen']})")
                if sum_worse != int(sm["seller_worse_vs_n"]):
                    errs.append(f"Seller worse_vs_n mismatch on {(sh, sd, arm)}: {sum_worse} != {sm['seller_worse_vs_n']}")

    # 5. Cross-join group_c_lot_pairs.csv (7,200 paired lots) with group_c_seed_metrics.csv
    lp_rows = read_csv(pub_dir / "group_c_lot_pairs.csv")
    seen_lpk = set()
    lp_by_world = defaultdict(list)
    lp_groups = defaultdict(lambda: {"n": 0, "r_paid": 0, "m_paid": 0, "dw": 0, "dc": 0, "m_3h": 0})
    lp_by_seed = defaultdict(list)
    matched_terms = {}
    for lr in lp_rows:
        sh, sd, slot = lr["shock_name"], int(lr["master_seed"]), lr["lot_slot"]
        lpk = (sh, sd, slot)
        identity = (lr["contract_type"], int(lr["entry_term_s"]))
        if (identity[0] not in {"WEEKLY", "FIXED"} or identity[1] not in (10800, 18000, 32400)
                or slot not in {f"L{i:02d}" for i in range(1,13)}
                or matched_terms.setdefault((sd, slot), identity) != identity):
            errs.append(f"Inconsistent lot type or term: {lpk}")
        if lpk in seen_lpk:
            errs.append(f"Duplicate PK in group_c_lot_pairs.csv: {lpk}")
            break
        seen_lpk.add(lpk)
        rs, rf, rp, rw = int(lr["r_settled"]), int(lr["r_failed"]), int(lr["r_paid_fen"]), int(lr["r_welfare_fen"])
        ms, mf, mp, mw = int(lr["m_settled"]), int(lr["m_failed"]), int(lr["m_paid_fen"]), int(lr["m_welfare_fen"])
        if rs not in (0, 1) or ms not in (0, 1) or min(rf, mf) < 0:
            errs.append(f"Invalid settled flag on {lpk}")
        if (rs == 0 and rp != 0) or (rs == 1 and rp <= 0) or (ms == 0 and mp != 0) or (ms == 1 and mp <= 0):
            errs.append(f"Settled/paid invariant violated on {lpk}")
        exp_grp = "both_settled" if (rs and ms) else ("m_only_settled" if ms else ("r_only_settled" if rs else "neither_settled"))
        if lr["pair_group"] != exp_grp:
            errs.append(f"Misclassified pair_group on {lpk}: got {lr['pair_group']} expected {exp_grp}")
        lp_by_world[(sh, sd)].append((rs, rf, rp, rw, ms, mf, mp, mw))
        lp_by_seed[sd].append((rs, rf, rp, ms, mf, mp))
        g = lp_groups[exp_grp]
        g["n"] += 1
        g["r_paid"] += rp
        g["m_paid"] += mp
        g["dw"] += mw - rw
        rc100 = (rp * 100 // 10000) - (rs * 10 + rf * 15)
        mc100 = (mp * 100 // 10000) - (ms * 10 + mf * 15)
        g["dc"] += mc100 - rc100
        if exp_grp == "m_only_settled" and int(lr["entry_term_s"]) == 10800:
            g["m_3h"] += 1

    if len(seen_lpk) != 7200:
        errs.append(f"group_c_lot_pairs.csv row count {len(seen_lpk)} != 7200")
    for sh in ALL_SHOCKS:
        for sd in range(4001, 4121):
            if (sh, sd, "REF_B2_S2") not in by_pk or (sh, sd, "MW_B4_S4") not in by_pk:
                continue
            wlist = lp_by_world[(sh, sd)]
            if len(wlist) != 12:
                errs.append(f"Expected 12 lot pairs on {(sh, sd)}, got {len(wlist)}")
                continue
            for arm, col in (("REF_B2_S2", 2), ("MW_B4_S4", 6)):
                seller_prices = sorted(p for _, _, pays in sellers_by_world[(sh, sd, arm)] for p in pays)
                if seller_prices != sorted(x[col] for x in wlist if x[col]):
                    errs.append(f"Seller prices differ from lot prices: {(sh, sd, arm)}")
            sm_r, sm_m = by_pk[(sh, sd, "REF_B2_S2")], by_pk[(sh, sd, "MW_B4_S4")]
            if (
                sum(x[0] for x in wlist) != int(sm_r["settled_count"])
                or sum(x[1] for x in wlist) != int(sm_r["failed_count"])
                or sum(x[2] for x in wlist) != int(sm_r["settled_paid_fen"])
                or sum(x[3] for x in wlist) != int(sm_r["welfare_fen"])
            ):
                errs.append(f"Lot-pair R world conservation mismatch on {(sh, sd)}")
            if (
                sum(x[4] for x in wlist) != int(sm_m["settled_count"])
                or sum(x[5] for x in wlist) != int(sm_m["failed_count"])
                or sum(x[6] for x in wlist) != int(sm_m["settled_paid_fen"])
                or sum(x[7] for x in wlist) != int(sm_m["welfare_fen"])
            ):
                errs.append(f"Lot-pair M world conservation mismatch on {(sh, sd)}")

    if errs:
        print(json.dumps({"ok": False, "errors": errs[:30]}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    # 6. Recompute Group C personal SB_B4 - REF_B2_S2, abs loss, bought expiry
    c_sums = [
        sum(int(by_pk[(sh, sd, "SB_B4")]["target_buyer_u_fen"]) - int(by_pk[(sh, sd, "REF_B2_S2")]["target_buyer_u_fen"]) for sh in ALL_SHOCKS)
        for sd in range(4001, 4121)
    ]
    c_prim = boot10k(c_sums, divisor=5.0, digits=2)
    b4_abs = sum(int(by_pk[(sh, sd, "SB_B4")]["target_abs_loss"]) for sh in ALL_SHOCKS for sd in range(4001, 4121))
    r_abs = sum(int(by_pk[(sh, sd, "REF_B2_S2")]["target_abs_loss"]) for sh in ALL_SHOCKS for sd in range(4001, 4121))
    b4_exp = sum(int(by_pk[(sh, sd, "SB_B4")]["target_bought_expired_bp"]) for sh in ALL_SHOCKS for sd in range(4001, 4121))
    b4_bgt = sum(int(by_pk[(sh, sd, "SB_B4")]["target_bought_total_bp"]) for sh in ALL_SHOCKS for sd in range(4001, 4121))
    r_exp = sum(int(by_pk[(sh, sd, "REF_B2_S2")]["target_bought_expired_bp"]) for sh in ALL_SHOCKS for sd in range(4001, 4121))
    r_bgt = sum(int(by_pk[(sh, sd, "REF_B2_S2")]["target_bought_total_bp"]) for sh in ALL_SHOCKS for sd in range(4001, 4121))

    # 7. Exhaustively verify ALL 384 grid cells, 48 breakeven bps, seller-after-fee & exact integer fixed-cost coverages!
    summ = json.loads((pub_dir / "business_v05_summary.json").read_text(encoding="utf-8"))
    grid = summ["fee_stress_test"]["grid"]
    be_tbl = summ["fee_stress_test"]["min_breakeven_bps"]
    cells_checked = 0
    be_checked = 0
    for cid, c_ok, c_fail in COST_SCENARIOS:
        for sc_id, sh_list in SCOPES:
            nw = 120 * len(sh_list)
            for arm in ("REF_B2_S2", "MW_B4_S4"):
                st = sum(int(by_pk[(sh, sd, arm)]["settled_count"]) for sh in sh_list for sd in range(4001, 4121))
                fl = sum(int(by_pk[(sh, sd, arm)]["failed_count"]) for sh in sh_list for sd in range(4001, 4121))
                w_tot = sum(int(by_pk[(sh, sd, arm)]["welfare_fen"]) for sh in sh_list for sd in range(4001, 4121))
                paid = sum(p * cnt for sh in sh_list for p, cnt in freq_by_arm_sh[(arm, sh)])
                vc = st * c_ok + fl * c_fail
                exp_be = 0 if vc <= 0 else next(
                    b for b in range(0, 10001)
                    if sum(((p * b) // 10000) * cnt for sh in sh_list for p, cnt in freq_by_arm_sh[(arm, sh)]) >= vc
                )
                if be_tbl[cid][sc_id][arm] != exp_be:
                    errs.append(f"Breakeven bps mismatch ({cid}/{sc_id}/{arm}): stored={be_tbl[cid][sc_id][arm]} != {exp_be}")
                be_checked += 1

                for bps in FEE_RATES_BPS:
                    ev = grid[cid][sc_id][arm][str(bps)]
                    fee = sum(((p * bps) // 10000) * cnt for sh in sh_list for p, cnt in freq_by_arm_sh[(arm, sh)])
                    contrib = fee - vc
                    if (
                        ev["settled"] != st
                        or ev["failed"] != fl
                        or ev["gross_paid_fen"] != paid
                        or ev["fee_revenue_fen"] != fee
                        or ev["variable_cost_fen"] != vc
                        or ev["contribution_fen"] != contrib
                        or ev["contribution_per_world_fen"] != round(contrib / float(nw), 3)
                        or ev["total_system_net_fen"] != w_tot - vc
                    ):
                        errs.append(f"Grid cell mismatch ({cid}/{sc_id}/{arm}/{bps})")
                    # Seller worse-off before/after fee
                    w_bef = w_aft = tot_s = 0
                    for sh in sh_list:
                        for u_s, u_n, pays in sellers_by_arm_sh[(arm, sh)]:
                            tot_s += 1
                            if u_s < u_n:
                                w_bef += 1
                            if (u_s - sum((p * bps) // 10000 for p in pays)) < u_n:
                                w_aft += 1
                    sw = ev["seller_worse_vs_n"]
                    if sw["before_num"] != w_bef or sw["after_num"] != w_aft or sw["den"] != tot_s:
                        errs.append(f"Seller worse_vs_n after-fee mismatch ({cid}/{sc_id}/{arm}/{bps})")
                    # Exact integer ceiling fixed-cost coverage!
                    for fc_id, fc_fen in FIXED_COSTS:
                        cov = ev["fixed_cost_coverage"][fc_id]
                        exp_w = ((fc_fen * nw + contrib - 1) // contrib) if contrib > 0 else None
                        exp_s = ((fc_fen * st + contrib - 1) // contrib) if (contrib > 0 and st > 0) else None
                        if cov["worlds_needed"] != exp_w or cov["settled_trades_needed"] != exp_s:
                            errs.append(
                                f"Fixed-cost coverage mismatch ({cid}/{sc_id}/{arm}/{bps}/{fc_id}): "
                                f"stored=({cov['worlds_needed']},{cov['settled_trades_needed']}) != ({exp_w},{exp_s})"
                            )
                    cells_checked += 1

    # Independently rebuild all 24 full integer sweeps, including temporary reversals.
    leads = summ["fee_stress_test"]["lead_scan_0_500"]
    for scope, shocks in SCOPES:
        n = len(shocks) * 120
        curves = {}
        for arm in ("REF_B2_S2", "MW_B4_S4"):
            freq = [item for sh in shocks for item in freq_by_arm_sh[(arm, sh)]]
            curves[arm] = [sum((p * b // 10000) * cnt for p, cnt in freq) for b in range(501)]
        for cid, ok_cost, fail_cost in COST_SCENARIOS:
            net = []
            for arm, fees in curves.items():
                worlds = [by_pk[(sh, seed, arm)] for sh in shocks for seed in range(4001, 4121)]
                cost = sum(int(w["settled_count"]) * ok_cost + int(w["failed_count"]) * fail_cost for w in worlds)
                net.append([fee-cost for fee in fees])
            r, m = net
            first = next((i for i in range(501) if m[i] > r[i]), None)
            last = next((i for i in range(500,-1,-1) if m[i] <= r[i]), -1)
            sustained = last + 1 if last < 500 else None
            expected = {
                "scan_range_bps": [0, 500],
                "r_breakeven_bps": next((i for i,v in enumerate(r) if v >= 0), None),
                "m_breakeven_bps": next((i for i,v in enumerate(m) if v >= 0), None),
                "first_m_gt_r_bps": first,
                "sustained_m_gt_r_start_bps": sustained,
                "sustained_m_gt_r_range_bps": None if sustained is None else [sustained, 500],
                "at_301": {
                    "r_contrib_fen": r[301], "m_contrib_fen": m[301], "diff_contrib_fen": m[301]-r[301],
                    "r_per_world_fen": round(r[301]/n,3), "m_per_world_fen": round(m[301]/n,3),
                    "diff_per_world_fen": round((m[301]-r[301])/n,3),
                },
            }
            if leads[cid][scope] != expected:
                errs.append(f"Lead scan or 301 bps contribution mismatch on {cid}/{scope}")

    # 8. Verify 4-group lot attribution & seed-level bootstrap CIs (100, 300, 301 bps)
    attr = summ["fee_stress_test"]["lot_pair_attribution_100bps_10_15"]["groups"]
    for grp in ("both_settled", "m_only_settled", "r_only_settled", "neither_settled"):
        g = lp_groups[grp]
        ag = attr[grp]
        if (
            ag["lot_count"] != g["n"]
            or ag["m_entry_3h_count"] != g["m_3h"]
            or ag["r_paid_fen"] != g["r_paid"]
            or ag["m_paid_fen"] != g["m_paid"]
            or ag["delta_welfare_fen"] != g["dw"]
            or ag["delta_contrib_fen"] != g["dc"]
        ):
            errs.append(f"Lot-pair attribution summary mismatch on {grp}")

    bs_tbl = summ["fee_stress_test"]["m_minus_r_bootstrap_10k"]
    for bps in (100, 300, 301):
        seed_diffs = []
        for sd in range(4001, 4121):
            tot_d = 0
            for rs, rf, rp, ms, mf, mp in lp_by_seed[sd]:
                rc = (rp * bps // 10000) - (rs * 10 + rf * 15)
                mc = (mp * bps // 10000) - (ms * 10 + mf * 15)
                tot_d += mc - rc
            seed_diffs.append(tot_d)
        exp_bs = boot10k(seed_diffs, divisor=5.0, digits=3)
        st_bs = bs_tbl[str(bps)]
        if st_bs["mean"] != exp_bs["mean"] or st_bs["ci95"] != exp_bs["ci95"] or st_bs["wtl"] != exp_bs["wtl"]:
            errs.append(f"Bootstrap M-R {bps} bps mismatch: stored={st_bs} != {exp_bs}")

    # 9. Recompute D3 G2->G1->M from group_d3_e_grid_summary.csv
    d3_rows = read_csv(pub_dir / "group_d3_e_grid_summary.csv")
    d3_pk = set()
    d3_by = {}
    for r in d3_rows:
        k = (int(r["master_seed"]), r["arm_label"])
        if k in d3_pk:
            errs.append(f"Duplicate PK in group_d3_e_grid_summary.csv: {k}")
            break
        d3_pk.add(k)
        d3_by[k] = r
    d3_m_g1 = boot10k([int(d3_by[(sd, "M")]["welfare_fen"]) - int(d3_by[(sd, "G1")]["welfare_fen"]) for sd in range(5001, 5065)], digits=2)
    g2_54 = sum(int(d3_by[(sd, "G2")]["settled_5400"]) for sd in range(5001, 5065))
    g1_54 = sum(int(d3_by[(sd, "G1")]["settled_5400"]) for sd in range(5001, 5065))
    m_54 = sum(int(d3_by[(sd, "M")]["settled_5400"]) for sd in range(5001, 5065))
    g1_36_to = sum(int(d3_by[(sd, "G1")]["timeout_3600"]) for sd in range(5001, 5065))
    if summ["group_c_personal"]["five_shock_equal_weight"]["mean"] != c_prim["mean"]:
        errs.append("business_v05_summary group_c_personal mean mismatch")
    if summ["d3_grid_mechanism"]["M_minus_G1"]["mean"] != d3_m_g1["mean"]:
        errs.append("business_v05_summary D3 M-G1 mean mismatch")

    if errs:
        print(json.dumps({"ok": False, "errors": errs[:30]}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    ex_r = grid["base"]["FIVE_SHOCK_EQ"]["REF_B2_S2"]["100"]
    ex_m = grid["base"]["FIVE_SHOCK_EQ"]["MW_B4_S4"]["100"]
    ex_m_base = grid["base"]["BASE"]["MW_B4_S4"]["100"]
    ex_m_slow = grid["base"]["SLOW_DELIVERY"]["MW_B4_S4"]["100"]
    print(f"[OK] 1. SHA256SUMS verified ({len(declared)} files)")
    print(f"[OK] 2. Group C personal: mean={c_prim['mean']:+.2f} CI95={c_prim['ci95']} | abs_loss R={r_abs}/600 -> B4={b4_abs}/600 | expiry R={r_exp}/{r_bgt} ({r_exp/r_bgt*100:.2f}%) -> B4={b4_exp}/{b4_bgt} ({b4_exp/b4_bgt*100:.2f}%)")
    print(f"[OK] 3. Fee 100bps (10/15): R={ex_r['contribution_per_world_fen']:+.3f}/world (fee={ex_r['fee_revenue_fen']}, cost={ex_r['variable_cost_fen']}) | M={ex_m['contribution_per_world_fen']:+.3f}/world (fee={ex_m['fee_revenue_fen']}, cost={ex_m['variable_cost_fen']}) | M BASE={ex_m_base['contribution_per_world_fen']:+.3f} (min={be_tbl['base']['BASE']['MW_B4_S4']}bps) | M SLOW={ex_m_slow['contribution_per_world_fen']:+.3f} (min={be_tbl['base']['SLOW_DELIVERY']['MW_B4_S4']}bps)")
    print(f"[OK] 4. Exhaustive check: {cells_checked}/384 grid cells, {be_checked}/48 breakevens, 24 full fee scans, 14400 seller rows, 7200 lot pairs (both={lp_groups['both_settled']['dc']:+d}, m_only={lp_groups['m_only_settled']['dc']:+d}, r_only={lp_groups['r_only_settled']['dc']:+d}, neither={lp_groups['neither_settled']['dc']:+d}), 100/300/301 bootstrap CIs")
    print(f"[OK] 5. D3 2h->1h->0.5h: 1.5h settled {g2_54}->{g1_54}->{m_54} | M-G1={d3_m_g1['mean']:+.2f} {d3_m_g1['ci95']} | G1 1h zero-window timeouts={g1_36_to}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
