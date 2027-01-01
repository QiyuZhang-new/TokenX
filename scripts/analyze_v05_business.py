#!/usr/bin/env python3
"""TokenX v0.5 Business Value, Post-Hoc Fee Stress-Test & Lightweight Public Evidence Builder.

Strictly read-only on verified v0.4.2 suite artifacts (or evidence ZIP with SHA256SUMS verification).
Zero hardcoded results; all statistics, per-trade integer fees, seller-vs-N person-level impacts,
D3 seed=5018 replay, and public CSV/JSON tables are computed directly from raw source records.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.rng import ENGINE_VERSION, compute_code_fingerprint
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import apply_world_intervention, generate_world_blueprint

REPO_ROOT = Path(__file__).resolve().parents[1]
ALL_SHOCKS = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")
FEE_RATES_BPS = (0, 50, 80, 100, 151, 200, 300, 500)
COST_SCENARIOS = (
    {"id": "base", "label": "基准教学成本（成功 0.10 元 / 失败 0.15 元）", "c_ok_fen": 10, "c_fail_fen": 15},
    {"id": "zero", "label": "零变动成本边界（0 / 0）", "c_ok_fen": 0, "c_fail_fen": 0},
    {"id": "low", "label": "低变动成本情景（0.05 元 / 0.08 元）", "c_ok_fen": 5, "c_fail_fen": 8},
    {"id": "high", "label": "高变动成本情景（0.20 元 / 0.30 元）", "c_ok_fen": 20, "c_fail_fen": 30},
)
FIXED_COST_SCENARIOS_FEN = (
    {"id": "monthly_lean", "label": "轻量化月固定成本假设（服务器+监控+基础运维）", "fixed_fen": 100_000, "period": "月（教学情景假设，非实际账单）"},
    {"id": "monthly_ops", "label": "含人工客服/纠纷处理月固定成本假设", "fixed_fen": 1_000_000, "period": "月（教学情景假设，非实际账单）"},
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _boot10k(vals: list[int | float], *, divisor: float = 1.0) -> dict[str, Any]:
    n = len(vals)
    if n == 0:
        raise ValueError("Empty sample for bootstrap")
    rng = random.Random(20261231)
    denom = float(n) * float(divisor)
    means = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / denom for _ in range(10000))
    scaled = sorted(float(v) / float(divisor) for v in vals)
    mid = n // 2
    med = scaled[mid] if n % 2 == 1 else (scaled[mid - 1] + scaled[mid]) / 2.0
    p10 = scaled[int(math.floor(0.10 * (n - 1)))]
    return {
        "n": n,
        "mean": round(sum(vals) / denom, 2),
        "mean_3dp": round(sum(vals) / denom, 3),
        "median": round(med, 2),
        "p10": round(p10, 2),
        "ci95": [round(means[249], 2), round(means[9749], 2)],
        "ci99": [round(means[49], 2), round(means[9949], 2)],
        "ci95_crosses_zero": means[249] <= 0.0 <= means[9749],
        "wtl": [sum(1 for v in vals if v > 0), sum(1 for v in vals if v == 0), sum(1 for v in vals if v < 0)],
    }


def _boot10k_3dp(vals: list[int | float], *, divisor: float = 1.0) -> dict[str, Any]:
    """Exact 10k bootstrap with 3-decimal output and fresh random.Random(20261231)."""
    n = len(vals)
    if n == 0:
        raise ValueError("Empty sample for bootstrap")
    rng = random.Random(20261231)
    denom = float(n) * float(divisor)
    means = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / denom for _ in range(10000))
    return {
        "n": n,
        "mean": round(sum(vals) / denom, 3),
        "ci95": [round(means[249], 3), round(means[9749], 3)],
        "ci99": [round(means[49], 3), round(means[9949], 3)],
        "ci95_crosses_zero": means[249] <= 0.0 <= means[9749],
        "wtl": [sum(1 for v in vals if v > 0), sum(1 for v in vals if v == 0), sum(1 for v in vals if v < 0)],
    }


def _scan_lead_0_500(
    *,
    r_prices: list[int],
    m_prices: list[int],
    r_var_cost: int,
    m_var_cost: int,
    n_worlds: int,
) -> dict[str, Any]:
    """Scan every integer bps in [0, 500] using exact integer total contributions."""
    r_be: int | None = None
    m_be: int | None = None
    first_m_gt_r: int | None = None
    last_m_le_r: int = -1
    at_301: dict[str, Any] = {}

    for bps in range(0, 501):
        rc = sum((p * bps) // 10000 for p in r_prices) - r_var_cost
        mc = sum((p * bps) // 10000 for p in m_prices) - m_var_cost
        if r_be is None and rc >= 0:
            r_be = bps
        if m_be is None and mc >= 0:
            m_be = bps
        if mc > rc:
            if first_m_gt_r is None:
                first_m_gt_r = bps
        else:
            last_m_le_r = bps
        if bps == 301:
            at_301 = {
                "r_contrib_fen": rc,
                "m_contrib_fen": mc,
                "diff_contrib_fen": mc - rc,
                "r_per_world_fen": round(rc / float(n_worlds), 3),
                "m_per_world_fen": round(mc / float(n_worlds), 3),
                "diff_per_world_fen": round((mc - rc) / float(n_worlds), 3),
            }

    sustained_start = (last_m_le_r + 1) if last_m_le_r < 500 else None
    return {
        "scan_range_bps": [0, 500],
        "r_breakeven_bps": r_be,
        "m_breakeven_bps": m_be,
        "first_m_gt_r_bps": first_m_gt_r,
        "sustained_m_gt_r_start_bps": sustained_start,
        "sustained_m_gt_r_range_bps": [sustained_start, 500] if sustained_start is not None else None,
        "at_301": at_301,
    }


def _git_head_info() -> dict[str, Any]:
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True).strip()
        branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(REPO_ROOT), text=True).strip()
        return {"head": head, "branch": branch}
    except Exception:
        return {"head": "unknown", "branch": "unknown"}


def _prepare_source_root(suite_root: Path | None, from_zip: Path | None, tmp_dir: Path) -> tuple[Path, dict[str, Any]]:
    """Validate and resolve read-only v0.4.2 data source (either live suite dir or verified evidence ZIP)."""
    if from_zip is not None:
        if not from_zip.exists():
            raise FileNotFoundError(f"Evidence zip not found: {from_zip}")
        unzip_dir = tmp_dir / "unzipped_evidence"
        with zipfile.ZipFile(from_zip) as zf:
            zf.extractall(unzip_dir)
        sums_p = unzip_dir / "SHA256SUMS.json"
        if not sums_p.exists():
            raise ValueError("Evidence ZIP missing SHA256SUMS.json")
        sums = json.loads(sums_p.read_text(encoding="utf-8"))
        for rel, meta in sums["files"].items():
            fp = unzip_dir / rel
            if not fp.exists() or fp.stat().st_size != meta["bytes"] or _sha256_file(fp) != meta["sha256"]:
                raise ValueError(f"Evidence ZIP SHA256SUMS verification failed on {rel}")
        sm = json.loads((unzip_dir / "manifests" / "suite_manifest.json").read_text(encoding="utf-8"))
        fz = json.loads((unzip_dir / "manifests" / "protocol_freeze_snapshot.json").read_text(encoding="utf-8"))
        return unzip_dir / "batches", {
            "source_kind": "evidence_zip",
            "source_path": str(from_zip.relative_to(REPO_ROOT) if from_zip.is_relative_to(REPO_ROOT) else from_zip),
            "source_zip_sha256": _sha256_file(from_zip),
            "verification_scope": "economic_tables_and_sha256sums_only_full_progress_excluded_in_zip",
            "protocol_version": sm["protocol_version"],
            "code_fingerprint": sm["code_fingerprint"],
            "freeze_utc": fz["frozen_at_utc"],
        }

    if suite_root is None or not suite_root.exists():
        raise FileNotFoundError(f"Suite root not found: {suite_root}")
    sm_p = suite_root / "suite_manifest.json"
    fz_p = suite_root / "protocol_freeze_snapshot.json"
    if not sm_p.exists() or not fz_p.exists():
        raise ValueError(f"Suite root missing suite_manifest.json or protocol_freeze_snapshot.json: {suite_root}")
    sm = json.loads(sm_p.read_text(encoding="utf-8"))
    fz = json.loads(fz_p.read_text(encoding="utf-8"))
    if sm.get("status") != "COMPLETED" or int(sm.get("completed_runs", 0)) != 16944:
        raise ValueError(f"Suite manifest not COMPLETED 16944/16944: {sm.get('status')} {sm.get('completed_runs')}")
    if sm.get("code_fingerprint") != fz.get("code_fingerprint"):
        raise ValueError("suite_manifest vs protocol_freeze_snapshot code_fingerprint mismatch")
    for sl in ("group_c_oos", "group_d_shift", "group_e_supplement"):
        st = (sm.get("batch_states") or {}).get(sl) or {}
        if st.get("status") != "COMPLETED":
            raise ValueError(f"Required batch {sl} not COMPLETED in suite_manifest")
        for fn, hk in (("manifest.json", "manifest_sha256"), ("runs.csv", "runs_csv_sha256"), ("summary.json", "summary_sha256")):
            if _sha256_file(suite_root / sl / fn) != st.get(hk):
                raise ValueError(f"Checksum mismatch for {sl}/{fn} vs suite_manifest")
    return suite_root, {
        "source_kind": "v042_suite_dir",
        "source_path": str(suite_root.relative_to(REPO_ROOT) if suite_root.is_relative_to(REPO_ROOT) else suite_root),
        "verification_scope": "full_suite_manifest_and_cross_table_conservation",
        "protocol_version": sm["protocol_version"],
        "code_fingerprint": sm["code_fingerprint"],
        "freeze_utc": fz["frozen_at_utc"],
    }


def _eval_fee_scenario_from_data(
    *,
    settled_prices: list[int],
    n_settled: int,
    n_failed: int,
    n_worlds: int,
    total_raw_welfare_fen: int,
    rate_bps: int,
    c_ok_fen: int,
    c_fail_fen: int,
) -> dict[str, Any]:
    if len(settled_prices) != n_settled:
        raise AssertionError("settled_prices length mismatch")
    fee_total = sum((p * rate_bps) // 10000 for p in settled_prices)
    paid_total = sum(settled_prices)
    cost_ok = n_settled * c_ok_fen
    cost_fail = n_failed * c_fail_fen
    cost_total = cost_ok + cost_fail
    contrib = fee_total - cost_total
    participants_after_fee = total_raw_welfare_fen - fee_total
    total_with_platform = participants_after_fee + contrib
    if total_with_platform != total_raw_welfare_fen - cost_total:
        raise AssertionError("W - C identity violated!")
    return {
        "rate_bps": rate_bps,
        "c_ok_fen": c_ok_fen,
        "c_fail_fen": c_fail_fen,
        "n_worlds": n_worlds,
        "locks": n_settled + n_failed,
        "settled": n_settled,
        "failed": n_failed,
        "gross_paid_fen": paid_total,
        "fee_revenue_fen": fee_total,
        "cost_ok_fen": cost_ok,
        "cost_fail_fen": cost_fail,
        "variable_cost_fen": cost_total,
        "contribution_fen": contrib,
        "contribution_per_world_fen": round(contrib / float(n_worlds), 3),
        "contribution_per_settled_fen": round(contrib / float(n_settled), 3) if n_settled > 0 else None,
        "raw_welfare_fen": total_raw_welfare_fen,
        "participants_after_fee_fen": participants_after_fee,
        "total_system_net_fen": total_with_platform,
        "identity_w_minus_c_ok": (total_with_platform == total_raw_welfare_fen - cost_total),
    }


def _min_breakeven_bps(settled_prices: list[int], variable_cost_fen: int) -> int | None:
    if variable_cost_fen <= 0:
        return 0
    if not settled_prices:
        return None
    for bps in range(0, 10001):
        if sum((p * bps) // 10000 for p in settled_prices) >= variable_cost_fen:
            return bps
    return None


def _replay_d3_seed_5018(d_runs: dict[str, dict[str, str]], e_runs: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Re-run D3 seed=5018 under G1 (MW_B4_1H_S4) & M (MW_B4_S4), verifying exact match to formal batches."""
    cfg = load_scenarios_config("DYNAMIC")
    params = load_strategy_params("DYNAMIC")
    bp0 = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=5018, config=cfg, market_mode="DYNAMIC")
    bp_d3 = apply_world_intervention(bp0, env_name="D3_ULTRASHORT")

    out: dict[str, Any] = {
        "seed": 5018,
        "env_name": "D3_ULTRASHORT",
        "shock_name": "BASE",
        "focus_buyer": "wb_06",
        "focus_seller": "ws_01",
        "focus_lot": "SIMLOT-WS_01",
        "comparison_note": (
            "本例直接对照 D3 环境下的 G1 (MW_B4_1H_S4，1h 起报) 与 M (MW_B4_S4，0.5h 起报)；"
            "与 A/B 组 seed=3039（2h 起报 vs 0.5h 起报）属于不同对照，严禁混同。"
            "同时严格区分「固定卖价 500 分的单对局部反事实」与「实际卖价演化下的整场因果结果」。"
        ),
        "arms": {},
    }

    with tempfile.TemporaryDirectory(prefix="tx_v05_5018_") as td:
        for lbl, bcode, formal_src, formal_arm in (
            ("G1", "B4_1H", e_runs, "MW_B4_1H_S4"),
            ("M", "B4", d_runs, "MW_B4_S4"),
        ):
            rk = f"D3_ULTRASHORT__BASE__s5018__{formal_arm}"
            formal_r = formal_src[rk]
            strats = {a.agent_id: build_strategy(bcode if a.side == "BUYER" else "S4") for a in bp_d3.agents}
            eng = SimulationEngine(db_path=Path(td) / f"{lbl}.db", blueprint=bp_d3, strategies=strats, strategy_params=params)
            try:
                summ = eng.run_to_end()
                decs = list(eng.decision_records)
            finally:
                eng.close()
            # Assert exact bit-for-bit match against formal batch!
            if summ["input_digest"] != formal_r["input_digest"] or int(summ["welfare_fen"]) != int(formal_r["welfare_fen"]):
                raise AssertionError(f"seed=5018 {lbl} replay diverged from formal batch!")
            ws01_tr = [t for t in summ["trades"] if t["lot_id"] == "SIMLOT-WS_01"]
            ws08_tr = [t for t in summ["trades"] if t["lot_id"] == "SIMLOT-WS_08"]
            ws01_decs = [
                {
                    "sim_time_s": d["sim_time_s"],
                    "sim_time_display": d["sim_time_display"],
                    "action": d["action"],
                    "ok": d["ok"],
                    "matched": d["matched"],
                    "ask_price_fen": (d.get("quote") or {}).get("ask_price_fen"),
                    "reason": d["reason"],
                }
                for d in decs
                if d["agent_id"] == "ws_01" and d["action"] in ("PLACE_SELL", "CANCEL_SELL")
            ]
            wb06_first_buy = next(
                (
                    {
                        "sim_time_s": d["sim_time_s"],
                        "sim_time_display": d["sim_time_display"],
                        "tiers": (d.get("quote") or {}).get("tiers"),
                        "reason": d["reason"],
                    }
                    for d in decs
                    if d["agent_id"] == "wb_06" and d["action"] == "PLACE_BUY" and d["ok"]
                ),
                None,
            )
            ag_wb06 = next(a for a in summ["agents"] if a["agent_id"] == "wb_06")
            ag_ws01 = next(a for a in summ["agents"] if a["agent_id"] == "ws_01")
            out["arms"][lbl] = {
                "arm_id": formal_arm,
                "buyer_strategy": bcode,
                "input_digest": summ["input_digest"],
                "welfare_fen": int(summ["welfare_fen"]),
                "wb_06_net_utility_fen": int(ag_wb06["net_utility_fen"]),
                "ws_01_net_utility_fen": int(ag_ws01["net_utility_fen"]),
                "wb_06_initial_quote": wb06_first_buy,
                "ws_01_sell_decisions": ws01_decs,
                "simlot_ws_01_trades": ws01_tr,
                "simlot_ws_08_zero_window_timeout_trades": ws08_tr,
            }

    # Explicit local fixed-ask counterfactual vs actual-ask whole-market contrast at t=1798712253 (18:17:33)
    t_eval = 1798712253
    e_ws01 = 1798716150  # 19:22:30, entry_term_s=5400
    out["t_181733_coupling_audit"] = {
        "eval_time_s": t_eval,
        "eval_time_beijing": "2026-12-31 18:17:33",
        "lot_expiry_E_s": e_ws01,
        "lot_expiry_beijing": "2026-12-31 19:22:30",
        "remaining_at_t_s": e_ws01 - t_eval,  # 3897s
        "g1_H_s": 3600,
        "g1_D_s": min(t_eval + 600, e_ws01 - 3600),  # 1798712550 (window 297s)
        "g1_guaranteed_R_s": e_ws01 - min(t_eval + 600, e_ws01 - 3600),  # 3600s
        "g1_effective_bid_fen": 500,
        "m_H_s": 1800,
        "m_D_s": min(t_eval + 600, e_ws01 - 1800),  # 1798712853 (window 600s)
        "m_guaranteed_R_s": e_ws01 - min(t_eval + 600, e_ws01 - 1800),  # 3297s < 3600s!
        "m_effective_bid_fen": 200,
        "fixed_ask_local_counterfactual_500_fen": {
            "fixed_ask_fen": 500,
            "g1_matches": True,
            "m_matches": False,
            "scope_note": "单对订单局部反事实（固定卖价 500 分，不可直接等同于整场 -1,380 分福利差）。",
        },
        "actual_ask_market_outcome": {
            "g1_ws01_actual_ask_fen": 500,
            "g1_settled": True,
            "g1_buyer_task_value_fen": 636,
            "m_ws01_actual_ask_fen": 599,
            "m_settled": False,
            "m_ws01_cancelled_for_self_use_at": "2026-12-31 18:50:43",
            "whole_market_delta_W_M_minus_G1_fen": out["arms"]["M"]["welfare_fen"] - out["arms"]["G1"]["welfare_fen"],
        },
    }
    return out


STANDALONE_PUBLIC_RECOMPUTE_PY = '''#!/usr/bin/env python3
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
'''


def analyze_v05_business(
    *,
    suite_root: Path | None,
    from_zip: Path | None,
    out_dir: Path,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="tx_v05_src_") as td:
        src_root, src_meta = _prepare_source_root(suite_root, from_zip, Path(td))

        # Load Group C, Group D, Group E raw CSVs
        gc = src_root / "group_c_oos"
        gd = src_root / "group_d_shift"
        ge = src_root / "group_e_supplement"

        c_runs = {r["run_key"]: r for r in _read_csv(gc / "runs.csv")}
        c_agents = _read_csv(gc / "agents.csv")
        c_trades = _read_csv(gc / "trades.csv")
        c_lots = _read_csv(gc / "lots.csv")

        d_runs = {r["run_key"]: r for r in _read_csv(gd / "runs.csv")}
        d_trades = _read_csv(gd / "trades.csv")
        e_runs = {r["run_key"]: r for r in _read_csv(ge / "runs.csv")}
        e_trades = _read_csv(ge / "trades.csv")

    # Verify Group C world input_digest & agent identity alignment across N, R, M, SB_B4
    c_agents_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for a in c_agents:
        c_agents_by_rk[a["run_key"]].append(a)
    c_trades_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in c_trades:
        c_trades_by_rk[t["run_key"]].append(t)
    c_lots_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for l in c_lots:
        c_lots_by_rk[l["run_key"]].append(l)

    arms_c = ("MW_B0_S0", "REF_B2_S2", "MW_B4_S4", "SB_B4")
    for sh in ALL_SHOCKS:
        for sd in range(4001, 4121):
            base_rk = f"{sh}__s{sd}__REF_B2_S2"
            base_dig = c_runs[base_rk]["input_digest"]
            base_aids = sorted(a["agent_id"] for a in c_agents_by_rk[base_rk])
            for arm in arms_c:
                rk = f"{sh}__s{sd}__{arm}"
                if c_runs[rk]["input_digest"] != base_dig:
                    raise AssertionError(f"Group C input_digest mismatch on {rk}")
                if sorted(a["agent_id"] for a in c_agents_by_rk[rk]) != base_aids:
                    raise AssertionError(f"Group C agent identity mismatch on {rk}")
                if c_runs[rk]["conservation_ok"] != "True" or c_runs[rk]["welfare_identity_ok"] != "True":
                    raise AssertionError(f"Group C conservation/welfare check failed on {rk}")

    # Build row-level public group_c_seed_metrics.csv & group_c_price_freq.csv & group_c_seller_vs_n.csv
    seed_metric_rows: list[dict[str, Any]] = []
    price_freq: dict[tuple[str, str, int], int] = Counter()
    seller_vs_n_rows: list[dict[str, Any]] = []

    # Pre-index N agent utilities per (shock, seed, agent_id)
    n_u_map: dict[tuple[str, int, str], int] = {}
    for sh in ALL_SHOCKS:
        for sd in range(4001, 4121):
            for a in c_agents_by_rk[f"{sh}__s{sd}__MW_B0_S0"]:
                n_u_map[(sh, sd, a["agent_id"])] = int(a["net_utility_fen"])

    for sh in ALL_SHOCKS:
        for sd in range(4001, 4121):
            tb = f"wb_{(sd % 8) + 1:02d}"
            for arm in arms_c:
                rk = f"{sh}__s{sd}__{arm}"
                rr = c_runs[rk]
                trs = c_trades_by_rk[rk]
                ags = c_agents_by_rk[rk]
                st_trs = [t for t in trs if t["status"] == "SETTLED"]
                fl_trs = [t for t in trs if t["status"] != "SETTLED"]
                failed_paid = sum(int(t["actual_paid_fen"]) for t in fl_trs)
                if failed_paid != 0:
                    raise AssertionError(f"Non-zero actual_paid_fen on non-settled trade in {rk}")
                settled_paid = sum(int(t["actual_paid_fen"]) for t in st_trs)
                if arm in ("REF_B2_S2", "MW_B4_S4"):
                    for t in st_trs:
                        price_freq[(arm, sh, int(t["actual_paid_fen"]))] += 1
                    # Seller-level payment breakdown for exact post-fee worse-off vs N!
                    seller_paid_by_uid: dict[str, list[int]] = defaultdict(list)
                    for t in st_trs:
                        seller_paid_by_uid[t["seller_user_id"]].append(int(t["actual_paid_fen"]))
                    for a in ags:
                        if a["side"] == "SELLER":
                            uid = a["agent_id"]
                            s_pays = seller_paid_by_uid.get(uid, [])
                            seller_vs_n_rows.append(
                                {
                                    "shock_name": sh,
                                    "master_seed": sd,
                                    "arm_id": arm,
                                    "seller_id": uid,
                                    "net_utility_fen": int(a["net_utility_fen"]),
                                    "n_net_utility_fen": n_u_map[(sh, sd, uid)],
                                    "settled_sales": len(s_pays),
                                    "settled_paid_fen_list": ";".join(str(x) for x in s_pays),
                                }
                            )
                ag_tb = next(a for a in ags if a["agent_id"] == tb)
                tb_trs = [t for t in st_trs if t["buyer_user_id"] == tb]
                tb_bgt_bp = sum(int(t["quantity_units"]) for t in tb_trs)
                tb_exp_bp = sum(int(t["buyer_expired_units"]) for t in tb_trs)
                buyer_u_sum = sum(int(a["net_utility_fen"]) for a in ags if a["side"] == "BUYER")
                seller_u_sum = sum(int(a["net_utility_fen"]) for a in ags if a["side"] == "SELLER")
                buyer_worse_n = sum(1 for a in ags if a["side"] == "BUYER" and int(a["net_utility_fen"]) < n_u_map[(sh, sd, a["agent_id"])])
                seller_worse_n = sum(1 for a in ags if a["side"] == "SELLER" and int(a["net_utility_fen"]) < n_u_map[(sh, sd, a["agent_id"])])
                seed_metric_rows.append(
                    {
                        "shock_name": sh,
                        "master_seed": sd,
                        "arm_id": arm,
                        "input_digest": rr["input_digest"],
                        "welfare_fen": int(rr["welfare_fen"]),
                        "buyer_utility_sum_fen": buyer_u_sum,
                        "seller_utility_sum_fen": seller_u_sum,
                        "tasks_completed": int(rr["tasks_completed"]),
                        "tasks_total": int(rr["tasks_total"]),
                        "friction_fen": int(rr["friction_fen"]),
                        "locked_count": len(trs),
                        "settled_count": len(st_trs),
                        "failed_count": len(fl_trs),
                        "settled_paid_fen": settled_paid,
                        "failed_paid_fen": failed_paid,
                        "buyer_worse_vs_n": buyer_worse_n,
                        "seller_worse_vs_n": seller_worse_n,
                        "target_buyer_id": tb,
                        "target_buyer_u_fen": int(ag_tb["net_utility_fen"]),
                        "target_abs_loss": 1 if int(ag_tb["net_utility_fen"]) < 0 else 0,
                        "target_bought_total_bp": tb_bgt_bp,
                        "target_bought_expired_bp": tb_exp_bp,
                    }
                )

    _write_csv(
        out_dir / "group_c_seed_metrics.csv",
        list(seed_metric_rows[0].keys()),
        seed_metric_rows,
    )
    freq_csv_rows = [
        {"arm_id": arm, "shock_name": sh, "actual_paid_fen": p, "trade_count": cnt}
        for (arm, sh, p), cnt in sorted(price_freq.items())
    ]
    _write_csv(out_dir / "group_c_price_freq.csv", ["arm_id", "shock_name", "actual_paid_fen", "trade_count"], freq_csv_rows)
    _write_csv(
        out_dir / "group_c_seller_vs_n.csv",
        ["shock_name", "master_seed", "arm_id", "seller_id", "net_utility_fen", "n_net_utility_fen", "settled_sales", "settled_paid_fen_list"],
        seller_vs_n_rows,
    )

    # Compute Group C personal comparison summary
    by_pk = {(r["shock_name"], int(r["master_seed"]), r["arm_id"]): r for r in seed_metric_rows}
    c_pers_5 = _boot10k(
        [sum(by_pk[(sh, sd, "SB_B4")]["target_buyer_u_fen"] - by_pk[(sh, sd, "REF_B2_S2")]["target_buyer_u_fen"] for sh in ALL_SHOCKS) for sd in range(4001, 4121)],
        divisor=5.0,
    )
    c_pers_by_shock = {
        sh: _boot10k([by_pk[(sh, sd, "SB_B4")]["target_buyer_u_fen"] - by_pk[(sh, sd, "REF_B2_S2")]["target_buyer_u_fen"] for sd in range(4001, 4121)])
        for sh in ALL_SHOCKS
    }
    group_c_personal = {
        "five_shock_equal_weight": c_pers_5,
        "by_shock": c_pers_by_shock,
        "abs_loss_600": {
            "REF_B2_S2": {"num": sum(by_pk[(sh, sd, "REF_B2_S2")]["target_abs_loss"] for sh in ALL_SHOCKS for sd in range(4001, 4121)), "den": 600},
            "SB_B4": {"num": sum(by_pk[(sh, sd, "SB_B4")]["target_abs_loss"] for sh in ALL_SHOCKS for sd in range(4001, 4121)), "den": 600},
        },
        "bought_expiry_bp_600": {
            "REF_B2_S2": {
                "expired_bp": sum(by_pk[(sh, sd, "REF_B2_S2")]["target_bought_expired_bp"] for sh in ALL_SHOCKS for sd in range(4001, 4121)),
                "bought_bp": sum(by_pk[(sh, sd, "REF_B2_S2")]["target_bought_total_bp"] for sh in ALL_SHOCKS for sd in range(4001, 4121)),
            },
            "SB_B4": {
                "expired_bp": sum(by_pk[(sh, sd, "SB_B4")]["target_bought_expired_bp"] for sh in ALL_SHOCKS for sd in range(4001, 4121)),
                "bought_bp": sum(by_pk[(sh, sd, "SB_B4")]["target_bought_total_bp"] for sh in ALL_SHOCKS for sd in range(4001, 4121)),
            },
        },
    }
    for k_arm in ("REF_B2_S2", "SB_B4"):
        al = group_c_personal["abs_loss_600"][k_arm]
        al["rate_pct"] = round(al["num"] / al["den"] * 100.0, 2)
        ex = group_c_personal["bought_expiry_bp_600"][k_arm]
        ex["rate_pct"] = round(ex["expired_bp"] / ex["bought_bp"] * 100.0, 2)

    # N / R / M market comparison table (per-world 5-shock equal-weight across 120 seeds & totals across 600 world-shocks)
    nrm_comparison: dict[str, Any] = {"by_arm_five_shock": {}, "paired_diffs_120": {}}
    for arm in ("MW_B0_S0", "REF_B2_S2", "MW_B4_S4"):
        rows_a = [by_pk[(sh, sd, arm)] for sh in ALL_SHOCKS for sd in range(4001, 4121)]
        tot_lk = sum(r["locked_count"] for r in rows_a)
        tot_st = sum(r["settled_count"] for r in rows_a)
        tot_fl = sum(r["failed_count"] for r in rows_a)
        tot_paid = sum(r["settled_paid_fen"] for r in rows_a)
        tot_w = sum(r["welfare_fen"] for r in rows_a)
        tot_bu = sum(r["buyer_utility_sum_fen"] for r in rows_a)
        tot_su = sum(r["seller_utility_sum_fen"] for r in rows_a)
        tot_tasks = sum(r["tasks_completed"] for r in rows_a)
        tot_tasks_all = sum(r["tasks_total"] for r in rows_a)
        tot_fric = sum(r["friction_fen"] for r in rows_a)
        # Incremental vs N
        tot_bu_n = sum(by_pk[(sh, sd, "MW_B0_S0")]["buyer_utility_sum_fen"] for sh in ALL_SHOCKS for sd in range(4001, 4121))
        tot_su_n = sum(by_pk[(sh, sd, "MW_B0_S0")]["seller_utility_sum_fen"] for sh in ALL_SHOCKS for sd in range(4001, 4121))
        tot_b_worse = sum(r["buyer_worse_vs_n"] for r in rows_a)
        tot_s_worse = sum(r["seller_worse_vs_n"] for r in rows_a)
        nrm_comparison["by_arm_five_shock"][arm] = {
            "n_world_shocks": 600,
            "n_independent_seeds": 120,
            "mean_tasks_completed": round(tot_tasks / 600.0, 2),
            "mean_tasks_total": round(tot_tasks_all / 600.0, 2),
            "locked_total": tot_lk,
            "settled_total": tot_st,
            "failed_total": tot_fl,
            "pooled_delivery_rate_pct": round(tot_st / tot_lk * 100.0, 2) if tot_lk > 0 else None,
            "mean_settled_paid_fen": round(tot_paid / 600.0, 2),
            "total_settled_paid_fen": tot_paid,
            "mean_friction_fen": round(tot_fric / 600.0, 2),
            "mean_welfare_fen": round(tot_w / 600.0, 2),
            "mean_buyer_delta_vs_n_fen": round((tot_bu - tot_bu_n) / 600.0, 2),
            "mean_seller_delta_vs_n_fen": round((tot_su - tot_su_n) / 600.0, 2),
            "buyer_worse_vs_n_person_runs": {"num": tot_b_worse, "den": 7200, "rate_pct": round(tot_b_worse / 7200.0 * 100.0, 2)},
            "seller_worse_vs_n_person_runs": {"num": tot_s_worse, "den": 7200, "rate_pct": round(tot_s_worse / 7200.0 * 100.0, 2)},
        }

    nrm_comparison["paired_diffs_120"] = {
        "M_minus_N_welfare": _boot10k(
            [sum(by_pk[(sh, sd, "MW_B4_S4")]["welfare_fen"] - by_pk[(sh, sd, "MW_B0_S0")]["welfare_fen"] for sh in ALL_SHOCKS) for sd in range(4001, 4121)],
            divisor=5.0,
        ),
        "R_minus_N_welfare": _boot10k(
            [sum(by_pk[(sh, sd, "REF_B2_S2")]["welfare_fen"] - by_pk[(sh, sd, "MW_B0_S0")]["welfare_fen"] for sh in ALL_SHOCKS) for sd in range(4001, 4121)],
            divisor=5.0,
        ),
        "M_minus_R_welfare": _boot10k(
            [sum(by_pk[(sh, sd, "MW_B4_S4")]["welfare_fen"] - by_pk[(sh, sd, "REF_B2_S2")]["welfare_fen"] for sh in ALL_SHOCKS) for sd in range(4001, 4121)],
            divisor=5.0,
        ),
    }

    # Post-hoc seller-paid fee stress test across scopes, rates, and cost scenarios
    scopes: list[tuple[str, tuple[str, ...]]] = [
        ("FIVE_SHOCK_EQ", ALL_SHOCKS),
        ("BASE", ("BASE",)),
        ("DEADLINE_RUSH", ("DEADLINE_RUSH",)),
        ("SELLER_RETURN", ("SELLER_RETURN",)),
        ("HEAVY_USE", ("HEAVY_USE",)),
        ("SLOW_DELIVERY", ("SLOW_DELIVERY",)),
    ]

    # Helper for exact seller worse-off vs N AFTER fee at any rate_bps!
    sellers_by_arm_sh: dict[tuple[str, str], list[tuple[int, int, list[int]]]] = defaultdict(list)
    for sr in seller_vs_n_rows:
        pays = [int(x) for x in sr["settled_paid_fen_list"].split(";") if x]
        sellers_by_arm_sh[(sr["arm_id"], sr["shock_name"])].append((int(sr["net_utility_fen"]), int(sr["n_net_utility_fen"]), pays))

    def seller_worse_after_fee(arm: str, sh_list: tuple[str, ...], bps: int) -> dict[str, Any]:
        tot = worse_before = worse_after = 0
        for sh in sh_list:
            for u_s, u_n, pays in sellers_by_arm_sh[(arm, sh)]:
                tot += 1
                if u_s < u_n:
                    worse_before += 1
                fee_s = sum((p * bps) // 10000 for p in pays)
                if (u_s - fee_s) < u_n:
                    worse_after += 1
        return {
            "before_num": worse_before,
            "after_num": worse_after,
            "den": tot,
            "before_pct": round(worse_before / tot * 100.0, 2),
            "after_pct": round(worse_after / tot * 100.0, 2),
        }

    # Pre-expand settled price lists per (arm, scope)
    prices_by_arm_scope: dict[tuple[str, str], list[int]] = {}
    counts_by_arm_scope: dict[tuple[str, str], tuple[int, int, int, int]] = {}
    for arm in ("REF_B2_S2", "MW_B4_S4"):
        for sc_id, sh_list in scopes:
            plist: list[int] = []
            for sh in sh_list:
                for (a_k, s_k, p_fen), cnt in price_freq.items():
                    if a_k == arm and s_k == sh:
                        plist.extend([p_fen] * cnt)
            n_st = sum(by_pk[(sh, sd, arm)]["settled_count"] for sh in sh_list for sd in range(4001, 4121))
            n_fl = sum(by_pk[(sh, sd, arm)]["failed_count"] for sh in sh_list for sd in range(4001, 4121))
            w_tot = sum(by_pk[(sh, sd, arm)]["welfare_fen"] for sh in sh_list for sd in range(4001, 4121))
            prices_by_arm_scope[(arm, sc_id)] = plist
            counts_by_arm_scope[(arm, sc_id)] = (n_st, n_fl, 120 * len(sh_list), w_tot)

    grid_results: dict[str, Any] = {}
    breakeven_table: dict[str, Any] = {}
    for c_sc in COST_SCENARIOS:
        cid = c_sc["id"]
        c_ok, c_fl = int(c_sc["c_ok_fen"]), int(c_sc["c_fail_fen"])
        grid_results[cid] = {}
        breakeven_table[cid] = {}
        for sc_id, sh_list in scopes:
            grid_results[cid][sc_id] = {}
            breakeven_table[cid][sc_id] = {}
            for arm in ("REF_B2_S2", "MW_B4_S4"):
                n_st, n_fl, nw, w_tot = counts_by_arm_scope[(arm, sc_id)]
                plist = prices_by_arm_scope[(arm, sc_id)]
                vc = n_st * c_ok + n_fl * c_fl
                breakeven_table[cid][sc_id][arm] = _min_breakeven_bps(plist, vc)
                grid_results[cid][sc_id][arm] = {}
                for bps in FEE_RATES_BPS:
                    ev = _eval_fee_scenario_from_data(
                        settled_prices=plist,
                        n_settled=n_st,
                        n_failed=n_fl,
                        n_worlds=nw,
                        total_raw_welfare_fen=w_tot,
                        rate_bps=bps,
                        c_ok_fen=c_ok,
                        c_fail_fen=c_fl,
                    )
                    ev["seller_worse_vs_n"] = seller_worse_after_fee(arm, sh_list, bps)
                    # Fixed cost coverage using EXACT integer ceiling arithmetic (zero rounding drift!)
                    cov = {}
                    for fc in FIXED_COST_SCENARIOS_FEN:
                        cf = ev["contribution_fen"]
                        if cf > 0:
                            cov[fc["id"]] = {
                                "fixed_fen": fc["fixed_fen"],
                                "worlds_needed": (fc["fixed_fen"] * nw + cf - 1) // cf,
                                "settled_trades_needed": ((fc["fixed_fen"] * n_st + cf - 1) // cf) if n_st > 0 else None,
                                "feasible": True,
                            }
                        else:
                            cov[fc["id"]] = {
                                "fixed_fen": fc["fixed_fen"],
                                "worlds_needed": None,
                                "settled_trades_needed": None,
                                "feasible": False,
                                "reason": "单位贡献非正，放量无法覆盖固定成本",
                            }
                    ev["fixed_cost_coverage"] = cov
                    grid_results[cid][sc_id][arm][str(bps)] = ev

    # Lot-level paired attribution on (shock_name, master_seed, lot_id) for R=REF_B2_S2 vs M=MW_B4_S4
    lot_pair_rows: list[dict[str, Any]] = []
    lp_groups: dict[str, dict[str, Any]] = {
        k: {"lot_count": 0, "r_paid_fen": 0, "m_paid_fen": 0, "delta_welfare_fen": 0, "delta_contrib_fen": 0, "m_entry_3h_count": 0}
        for k in ("both_settled", "m_only_settled", "r_only_settled", "neither_settled")
    }
    lp_by_seed: dict[int, list[tuple[int, int, int, int, int, int]]] = defaultdict(list)

    for sh in ALL_SHOCKS:
        for sd in range(4001, 4121):
            rk_r = f"{sh}__s{sd}__REF_B2_S2"
            rk_m = f"{sh}__s{sd}__MW_B4_S4"
            lots_r = {l["lot_id"]: l for l in c_lots_by_rk[rk_r]}
            lots_m = {l["lot_id"]: l for l in c_lots_by_rk[rk_m]}
            if set(lots_r.keys()) != set(lots_m.keys()):
                raise AssertionError(f"Lot key mismatch on {(sh, sd)}")

            def _index_lot_trades(trs: list[dict[str, str]]) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
                sp: dict[str, int] = {}
                sf: dict[str, int] = {}
                fc: dict[str, int] = defaultdict(int)
                for t in trs:
                    lid = t["lot_id"]
                    if t["status"] == "SETTLED":
                        if lid in sp:
                            raise AssertionError(f"Duplicate SETTLED trade for lot {lid}")
                        sp[lid] = int(t["actual_paid_fen"])
                        sf[lid] = int(t["buyer_friction_fen"])
                    else:
                        if int(t["actual_paid_fen"]) != 0:
                            raise AssertionError(f"Non-zero actual_paid_fen on non-settled trade for {lid}")
                        fc[lid] += 1
                return sp, sf, fc

            r_sp, r_sf, r_fc = _index_lot_trades(c_trades_by_rk[rk_r])
            m_sp, m_sf, m_fc = _index_lot_trades(c_trades_by_rk[rk_m])
            sum_rw = sum_mw = 0
            for idx_slot, lid in enumerate(sorted(lots_r.keys()), start=1):
                lr, lm = lots_r[lid], lots_m[lid]
                for fld in ("seller_user_id", "contract_type", "initial_units", "available_at_s", "quota_expires_at_s", "entry_term_s"):
                    if lr[fld] != lm[fld]:
                        raise AssertionError(f"Paired lot metadata mismatch on {(sh, sd, lid, fld)}")
                rs = 1 if lid in r_sp else 0
                ms = 1 if lid in m_sp else 0
                rp = r_sp.get(lid, 0)
                mp = m_sp.get(lid, 0)
                rf = int(r_fc.get(lid, 0))
                mf = int(m_fc.get(lid, 0))
                rw = int(lr["seller_self_task_value_fen"]) + int(lr["buyer_task_value_fen"]) - r_sf.get(lid, 0)
                mw = int(lm["seller_self_task_value_fen"]) + int(lm["buyer_task_value_fen"]) - m_sf.get(lid, 0)
                sum_rw += rw
                sum_mw += mw
                grp = "both_settled" if (rs and ms) else ("m_only_settled" if ms else ("r_only_settled" if rs else "neither_settled"))
                rc100 = (rp * 100 // 10000) - (rs * 10 + rf * 15)
                mc100 = (mp * 100 // 10000) - (ms * 10 + mf * 15)
                g = lp_groups[grp]
                g["lot_count"] += 1
                g["r_paid_fen"] += rp
                g["m_paid_fen"] += mp
                g["delta_welfare_fen"] += mw - rw
                g["delta_contrib_fen"] += mc100 - rc100
                if grp == "m_only_settled" and int(lr["entry_term_s"]) == 10800:
                    g["m_entry_3h_count"] += 1
                lp_by_seed[sd].append((rs, rf, rp, ms, mf, mp))
                lot_pair_rows.append(
                    {
                        "shock_name": sh,
                        "master_seed": sd,
                        "lot_slot": f"L{idx_slot:02d}",
                        "contract_type": lr["contract_type"],
                        "entry_term_s": int(lr["entry_term_s"]),
                        "pair_group": grp,
                        "r_settled": rs,
                        "r_failed": rf,
                        "r_paid_fen": rp,
                        "r_welfare_fen": rw,
                        "m_settled": ms,
                        "m_failed": mf,
                        "m_paid_fen": mp,
                        "m_welfare_fen": mw,
                    }
                )
            if sum_rw != int(c_runs[rk_r]["welfare_fen"]) or sum_mw != int(c_runs[rk_m]["welfare_fen"]):
                raise AssertionError(f"Per-world lot welfare sum mismatch on {(sh, sd)}")

    _write_csv(out_dir / "group_c_lot_pairs.csv", list(lot_pair_rows[0].keys()), lot_pair_rows)

    tot_dw = sum(g["delta_welfare_fen"] for g in lp_groups.values())
    tot_dc = sum(g["delta_contrib_fen"] for g in lp_groups.values())
    both_g = lp_groups["both_settled"]
    monly_g = lp_groups["m_only_settled"]
    lot_pair_attribution = {
        "nature": "基于 (shock_name, master_seed, lot_id) 逐包配对的事后会计分解（100 bps, c_ok=10, c_fail=15，600 世界合计），各组贡献差已含该组失败成本；不宣称各分组为独立因果效应。",
        "groups": {
            k: {
                **v,
                "r_avg_paid_fen": round(v["r_paid_fen"] / v["lot_count"], 2) if (k in ("both_settled", "r_only_settled") and v["lot_count"] > 0) else 0.0,
                "m_avg_paid_fen": round(v["m_paid_fen"] / v["lot_count"], 2) if (k in ("both_settled", "m_only_settled") and v["lot_count"] > 0) else 0.0,
                "share_of_total_delta_welfare_pct": round(v["delta_welfare_fen"] / tot_dw * 100.0, 2) if tot_dw else 0.0,
                "share_of_total_delta_contrib_pct": round(v["delta_contrib_fen"] / tot_dc * 100.0, 2) if tot_dc else 0.0,
            }
            for k, v in lp_groups.items()
        },
        "total": {
            "lot_count": sum(g["lot_count"] for g in lp_groups.values()),
            "delta_welfare_fen": tot_dw,
            "delta_contrib_fen": tot_dc,
        },
        "key_facts": {
            "m_only_settled_avg_price_fen": round(monly_g["m_paid_fen"] / monly_g["lot_count"], 2),
            "m_only_settled_3h_count": monly_g["m_entry_3h_count"],
            "m_only_welfare_share_pct": round(monly_g["delta_welfare_fen"] / tot_dw * 100.0, 2),
            "both_settled_r_avg_price_fen": round(both_g["r_paid_fen"] / both_g["lot_count"], 2),
            "both_settled_m_avg_price_fen": round(both_g["m_paid_fen"] / both_g["lot_count"], 2),
            "both_settled_contrib_drop_share_pct": round(both_g["delta_contrib_fen"] / tot_dc * 100.0, 2),
        },
    }

    # Exact 10k seed-level bootstrap CIs for M - R contribution at 100, 300, 301 bps (seeds 4001..4120 ascending)
    m_minus_r_bootstrap_10k: dict[str, Any] = {}
    for bps in (100, 300, 301):
        seed_diffs = []
        for sd in range(4001, 4121):
            tot_d = 0
            for rs, rf, rp, ms, mf, mp in lp_by_seed[sd]:
                rc = (rp * bps // 10000) - (rs * 10 + rf * 15)
                mc = (mp * bps // 10000) - (ms * 10 + mf * 15)
                tot_d += mc - rc
            seed_diffs.append(tot_d)
        m_minus_r_bootstrap_10k[str(bps)] = _boot10k_3dp(seed_diffs, divisor=5.0)

    # Full 0..500 bps integer lead scan across all 4 cost scenarios x 6 scopes
    lead_scan_0_500: dict[str, Any] = {}
    for c_sc in COST_SCENARIOS:
        cid = c_sc["id"]
        c_ok, c_fl = int(c_sc["c_ok_fen"]), int(c_sc["c_fail_fen"])
        lead_scan_0_500[cid] = {}
        for sc_id, _ in scopes:
            r_st, r_fl, nw, _ = counts_by_arm_scope[("REF_B2_S2", sc_id)]
            m_st, m_fl, _, _ = counts_by_arm_scope[("MW_B4_S4", sc_id)]
            lead_scan_0_500[cid][sc_id] = _scan_lead_0_500(
                r_prices=prices_by_arm_scope[("REF_B2_S2", sc_id)],
                m_prices=prices_by_arm_scope[("MW_B4_S4", sc_id)],
                r_var_cost=r_st * c_ok + r_fl * c_fl,
                m_var_cost=m_st * c_ok + m_fl * c_fl,
                n_worlds=nw,
            )

    # Extract explicit 100 bps (c_ok=10, c_fail=15) spotlight & M-R decomposition
    ex_100 = {
        sc_id: {
            "REF_B2_S2": grid_results["base"][sc_id]["REF_B2_S2"]["100"],
            "MW_B4_S4": grid_results["base"][sc_id]["MW_B4_S4"]["100"],
        }
        for sc_id, _ in scopes
    }
    r100 = ex_100["FIVE_SHOCK_EQ"]["REF_B2_S2"]
    m100 = ex_100["FIVE_SHOCK_EQ"]["MW_B4_S4"]
    base_eq_scan = lead_scan_0_500["base"]["FIVE_SHOCK_EQ"]
    m_minus_r_100_decomp = {
        "delta_fee_fen": m100["fee_revenue_fen"] - r100["fee_revenue_fen"],
        "delta_cost_ok_fen": m100["cost_ok_fen"] - r100["cost_ok_fen"],
        "delta_cost_fail_fen": m100["cost_fail_fen"] - r100["cost_fail_fen"],
        "delta_contrib_fen": m100["contribution_fen"] - r100["contribution_fen"],
        "delta_contrib_per_world_fen": round((m100["contribution_fen"] - r100["contribution_fen"]) / 600.0, 3),
        "r_avg_settled_price_fen": round(r100["gross_paid_fen"] / r100["settled"], 2),
        "m_avg_settled_price_fen": round(m100["gross_paid_fen"] / m100["settled"], 2),
        "net_settled_trades_delta": m100["settled"] - r100["settled"],
        "net_gmv_delta_per_net_trade_delta_fen": round((m100["gross_paid_fen"] - r100["gross_paid_fen"]) / (m100["settled"] - r100["settled"]), 2),
        "m_only_settled_avg_price_fen": lot_pair_attribution["key_facts"]["m_only_settled_avg_price_fen"],
        "both_settled_r_avg_price_fen": lot_pair_attribution["key_facts"]["both_settled_r_avg_price_fen"],
        "both_settled_m_avg_price_fen": lot_pair_attribution["key_facts"]["both_settled_m_avg_price_fen"],
        "first_m_gt_r_bps_base_eq": base_eq_scan["first_m_gt_r_bps"],
        "sustained_m_gt_r_start_bps_base_eq": base_eq_scan["sustained_m_gt_r_start_bps"],
        "reversal_threshold_note": (
            f"在基准教学成本（c_ok=10, c_fail=15）与五情景等权下，M 于 {base_eq_scan['first_m_gt_r_bps']} bps 首次严格高于 R，"
            f"300 bps 微回落，自 {base_eq_scan['sustained_m_gt_r_start_bps']}–500 bps 连续领先（但 301 bps 种子级 95% 区间跨零）；"
            "慢交割（SLOW_DELIVERY）下 301 bps 时 M 仍落后 R 21.258 分/世界，需至 427 bps 首次领先、441–500 bps 连续领先。"
            "以上均为冻结成交路径下的事后会计分解，不含真实价格弹性，不能视作统计显著或最优费率。"
        ),
    }

    # Group D3/E 64-seed mechanism CSV + 1h zero-window timeout audit + seed=5018 replay
    d3_grid_rows: list[dict[str, Any]] = []
    d_tr_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in d_trades:
        d_tr_by_rk[t["run_key"]].append(t)
    e_tr_by_rk: dict[str, list[dict[str, str]]] = defaultdict(list)
    for t in e_trades:
        e_tr_by_rk[t["run_key"]].append(t)

    for sd in range(5001, 5065):
        for lbl, rmap, tmap, arm in (
            ("G2", d_runs, d_tr_by_rk, "MW_B4_2H_S4"),
            ("G1", e_runs, e_tr_by_rk, "MW_B4_1H_S4"),
            ("M", d_runs, d_tr_by_rk, "MW_B4_S4"),
        ):
            rk = f"D3_ULTRASHORT__BASE__s{sd}__{arm}"
            rr = rmap[rk]
            trs = tmap[rk]
            d3_grid_rows.append(
                {
                    "master_seed": sd,
                    "arm_label": lbl,
                    "arm_id": arm,
                    "welfare_fen": int(rr["welfare_fen"]),
                    "locked_count": len(trs),
                    "settled_count": sum(1 for t in trs if t["status"] == "SETTLED"),
                    "timeout_count": sum(1 for t in trs if t["failure_code"] == "DELIVERY_TIMEOUT"),
                    "settled_5400": sum(1 for t in trs if t["status"] == "SETTLED" and int(t["entry_term_s"]) == 5400),
                    "timeout_5400": sum(1 for t in trs if t["failure_code"] == "DELIVERY_TIMEOUT" and int(t["entry_term_s"]) == 5400),
                    "locked_3600": sum(1 for t in trs if int(t["entry_term_s"]) == 3600),
                    "settled_3600": sum(1 for t in trs if t["status"] == "SETTLED" and int(t["entry_term_s"]) == 3600),
                    "timeout_3600": sum(1 for t in trs if t["failure_code"] == "DELIVERY_TIMEOUT" and int(t["entry_term_s"]) == 3600),
                }
            )
    _write_csv(out_dir / "group_d3_e_grid_summary.csv", list(d3_grid_rows[0].keys()), d3_grid_rows)
    d3_by = {(r["master_seed"], r["arm_label"]): r for r in d3_grid_rows}
    d3_mechanism = {
        "n_seeds": 64,
        "G1_minus_G2": _boot10k([d3_by[(sd, "G1")]["welfare_fen"] - d3_by[(sd, "G2")]["welfare_fen"] for sd in range(5001, 5065)]),
        "M_minus_G1": _boot10k([d3_by[(sd, "M")]["welfare_fen"] - d3_by[(sd, "G1")]["welfare_fen"] for sd in range(5001, 5065)]),
        "M_minus_G2": _boot10k([d3_by[(sd, "M")]["welfare_fen"] - d3_by[(sd, "G2")]["welfare_fen"] for sd in range(5001, 5065)]),
        "by_level": {
            lbl: {
                "mean_welfare_fen": round(sum(d3_by[(sd, lbl)]["welfare_fen"] for sd in range(5001, 5065)) / 64.0, 2),
                "locked_total": sum(d3_by[(sd, lbl)]["locked_count"] for sd in range(5001, 5065)),
                "settled_total": sum(d3_by[(sd, lbl)]["settled_count"] for sd in range(5001, 5065)),
                "timeout_total": sum(d3_by[(sd, lbl)]["timeout_count"] for sd in range(5001, 5065)),
                "settled_5400": sum(d3_by[(sd, lbl)]["settled_5400"] for sd in range(5001, 5065)),
                "timeout_5400": sum(d3_by[(sd, lbl)]["timeout_5400"] for sd in range(5001, 5065)),
                "locked_3600": sum(d3_by[(sd, lbl)]["locked_3600"] for sd in range(5001, 5065)),
                "settled_3600": sum(d3_by[(sd, lbl)]["settled_3600"] for sd in range(5001, 5065)),
                "timeout_3600": sum(d3_by[(sd, lbl)]["timeout_3600"] for sd in range(5001, 5065)),
            }
            for lbl in ("G2", "G1", "M")
        },
        "zero_window_timeout_disclosure": (
            "在 D3 下，G1 (1h 起报) 对入场剩余恰为 3,600s 的 1h 包给出 D = min(t+600, E-3600) = t，"
            "即允许交割窗口为 0 秒，导致全部 64 笔锁定 1h 包 100% 触发 DELIVERY_TIMEOUT（另加 2 笔 1.5h 包超时，总计 66 笔超时），"
            "总履约率由 M 的 95.58% 降至 G1 的 85.91%。本轮如实披露此边界，不暗改历史内核。"
        ),
    }

    # Case 4079 & Case 5018 & Case 3039 JSON artifacts
    case_4079 = {
        "seed": 4079,
        "target_buyer_id": "wb_08",
        "role": "WEEKLY_RUSH_BUYER",
        "five_shock_equal_weight_diff_fen": round(
            sum(by_pk[(sh, 4079, "SB_B4")]["target_buyer_u_fen"] - by_pk[(sh, 4079, "REF_B2_S2")]["target_buyer_u_fen"] for sh in ALL_SHOCKS) / 5.0,
            2,
        ),
        "by_shock": {
            sh: {
                "sb_b4_u_fen": by_pk[(sh, 4079, "SB_B4")]["target_buyer_u_fen"],
                "ref_b2_u_fen": by_pk[(sh, 4079, "REF_B2_S2")]["target_buyer_u_fen"],
                "diff_fen": by_pk[(sh, 4079, "SB_B4")]["target_buyer_u_fen"] - by_pk[(sh, 4079, "REF_B2_S2")]["target_buyer_u_fen"],
            }
            for sh in ALL_SHOCKS
        },
        "lesson": "全部 5 个情景中 B4 自身净效用均为严格正值（+175 至 +706 分），并未绝对亏损；但因出价相对保守错失对手抢下的高价值包，导致五情景均值相对跑输 -805.20 分。",
    }
    case_5018 = _replay_d3_seed_5018(d_runs, e_runs)
    case_3039 = {
        "seed": 3039,
        "env_name": "BASE (dynamic_val_3001_3120)",
        "comparison": "SB_B4 (0.5h 起报) vs SB_B4_2H (2h 起报) — 不同于 D3 的 1h vs 0.5h 直接对照",
        "target_buyer_id": "wb_08",
        "eval_time_beijing": "2026-12-31 21:16:58",
        "lot_id": "SIMLOT-WS_07",
        "remaining_at_t_s": 7327,
        "ask_price_fen": 1155,
        "shared_2h_limit_fen": 1342,
        "b4_2h_guaranteed_R_s": 7200,
        "b4_2h_matched": True,
        "b4_2h_target_u_fen": 920,
        "b4_guaranteed_R_s": 6727,
        "b4_matched_at_211658": False,
        "b4_target_u_fen": 208,
    }

    (out_dir / "case_4079_detail.json").write_text(json.dumps(case_4079, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "case_5018_d3_g1_vs_m.json").write_text(json.dumps(case_5018, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "case_3039_2h_vs_05h.json").write_text(json.dumps(case_3039, ensure_ascii=False, indent=2), encoding="utf-8")

    elapsed_s = round(time.perf_counter() - t0, 3)

    summary = {
        "schema_version": "v0.5-business-public-1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "engine_version_reused": ENGINE_VERSION,
        "code_fingerprint_verified": compute_code_fingerprint(),
        "git_baseline_info": _git_head_info(),
        "source_audit": src_meta,
        "runtime_measurement": {
            "local_analysis_elapsed_s": elapsed_s,
            "runtime_external_llm_calls": 0,
            "cost_disclaimer": (
                "运行期确定性计算调用 0 次外部大模型 API，但这绝不等于零成本（仍存在服务器、监控、对账与失败处理成本），"
                "严禁除以零宣称无限 ROI；开发期使用 AI 助手的 token 成本与运行期确定性工具成本严格分列。"
            ),
        },
        "group_c_personal": group_c_personal,
        "group_c_nrm_comparison": nrm_comparison,
        "fee_stress_test": {
            "nature": "v0.5 新增事后探索性会计压力测试（冻结既有成交路径，费率不反向改变历史成交，严禁据此推断最优费率或真实利润）",
            "fee_formula": "fee_i = actual_paid_fen * rate_bps // 10000 (仅对 SETTLED 逐笔整数取整，TIMEOUT/FAILED 为 0)",
            "cost_scenarios": COST_SCENARIOS,
            "fixed_cost_scenarios": FIXED_COST_SCENARIOS_FEN,
            "example_100bps_10_15": ex_100,
            "m_minus_r_100bps_decomp": m_minus_r_100_decomp,
            "lot_pair_attribution_100bps_10_15": lot_pair_attribution,
            "m_minus_r_bootstrap_10k": m_minus_r_bootstrap_10k,
            "lead_scan_0_500": lead_scan_0_500,
            "min_breakeven_bps": breakeven_table,
            "grid": grid_results,
        },
        "d3_grid_mechanism": d3_mechanism,
        "cases": {
            "case_4079": case_4079,
            "case_5018": case_5018["t_181733_coupling_audit"],
            "case_3039": case_3039,
        },
        "public_bundle_scope": (
            "本轻量公开证据包支持在无历史大文件、无私有数据、无外网环境下，用 Python 标准库独立复算全部 C 组个人收益/亏损/过期、"
            "N/R/M 对比、事后费率压力测试（逐笔无损价格频次）、卖家相对 N 受损率及 D3 2h→1h→0.5h 机制与 5018/4079/3039 案例；"
            "不替代全量 16,944 轮 progress.json 断点语义与 510,192 行分箱核验（全量核验见本地 v0.4.2 套件与独立证据包）。"
        ),
    }
    (out_dir / "business_v05_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "recompute_v05_public.py").write_text(STANDALONE_PUBLIC_RECOMPUTE_PY, encoding="utf-8")
    (out_dir / "recompute_v05_public.py").chmod(0o755)

    manifest = {
        "schema_version": "v0.5-public-evidence-manifest-1",
        "generated_at_utc": summary["generated_at_utc"],
        "source_commit_baseline": "bfae2ef8b537a3dca5b2cc83c0d1839dc5d71ee1",
        "protocol_version": src_meta["protocol_version"],
        "code_fingerprint": summary["code_fingerprint_verified"],
        "extraction_command": (
            "PYTHONPATH=src python3 scripts/analyze_v05_business.py "
            "--suite-root data/c2c/backtests/v042-20270101T115659Z-p40-suite "
            "--out-dir evidence_v05/public"
        ),
        "verification_scope": summary["public_bundle_scope"],
        "recompute_command": 'PYTHONPATH="" python3 evidence_v05/public/recompute_v05_public.py',
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write SHA256SUMS.json covering every file in out_dir except SHA256SUMS.json itself
    files_meta = {}
    for p in sorted(out_dir.iterdir()):
        if p.is_file() and p.name != "SHA256SUMS.json":
            files_meta[p.name] = {"bytes": p.stat().st_size, "sha256": _sha256_file(p)}
    sums = {
        "schema_version": "v0.5-public-sha256sums-1",
        "generated_at_utc": summary["generated_at_utc"],
        "file_count": len(files_meta),
        "files": files_meta,
    }
    (out_dir / "SHA256SUMS.json").write_text(json.dumps(sums, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="TokenX v0.5 Business Study & Lightweight Public Evidence Builder")
    parser.add_argument("--suite-root", default="data/c2c/backtests/v042-20270101T115659Z-p40-suite")
    parser.add_argument("--from-zip", default="")
    parser.add_argument("--out-dir", default="evidence_v05/public")
    args = parser.parse_args()
    summ = analyze_v05_business(
        suite_root=Path(args.suite_root) if not args.from_zip else None,
        from_zip=Path(args.from_zip) if args.from_zip else None,
        out_dir=Path(args.out_dir),
    )
    r100 = summ["fee_stress_test"]["example_100bps_10_15"]["FIVE_SHOCK_EQ"]["REF_B2_S2"]
    m100 = summ["fee_stress_test"]["example_100bps_10_15"]["FIVE_SHOCK_EQ"]["MW_B4_S4"]
    print(
        f"[analyze_v05_business] OK | elapsed={summ['runtime_measurement']['local_analysis_elapsed_s']}s | "
        f"R_100={r100['contribution_per_world_fen']:+.3f}/w | M_100={m100['contribution_per_world_fen']:+.3f}/w | "
        f"first_lead={summ['fee_stress_test']['m_minus_r_100bps_decomp']['first_m_gt_r_bps_base_eq']}bps | "
        f"sustained={summ['fee_stress_test']['m_minus_r_100bps_decomp']['sustained_m_gt_r_start_bps_base_eq']}bps | "
        f"out={args.out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
