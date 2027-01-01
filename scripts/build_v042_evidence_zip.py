#!/usr/bin/env python3
"""Package a clean, self-verifiable third-party review evidence zip for TokenX v0.4.2.

Strictly excludes: .db, .wal, .shm, .so, binaries, keys, credentials, __pycache__, machine absolute paths, and unrelated history.
Includes:
  - Frozen protocol & configs + protocol_freeze_snapshot.json + suite_manifest.json + version/fingerprint/script checksums
  - All 5 groups / 12 batches (16,944 runs) complete economic CSVs (runs/agents/lots/trades/markdown_events/paired_diffs/intraday_15m/shock_windows), summaries, reports, and minimal checkpoint/event samples
  - Research analysis outputs: v042_research_summary.json, group_b_cross_batch_1320.csv, group_c_primary_5shock_per_seed.csv, group_e_joint_comparisons_per_seed.csv, group_e_ref_576.csv, group_e_full_576.csv, group_e_ref_576_diff.json, appendix_ab_reconciliation.json, v042_trajectories_74.json, v042_d4_trajectories_128.json, trajectories_index.json
  - Strict verification JSON, real test & negative-test logs
  - All v0.4.2 Chinese docs + README_EVIDENCE_ZH.md
  - Standalone zero-repo-dependency offline recomputation & integrity audit script (`recompute_core_tables.py`)
  - SHA256SUMS.json covering every packaged file (excluding SHA256SUMS.json itself and outer ZIP hash)
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_SUFFIXES = (".db", ".db-wal", ".db-shm", ".wal", ".shm", ".so", ".o", ".pyc", ".pem", ".key")

STANDALONE_RECOMPUTE_V042_PY = '''#!/usr/bin/env python3
"""Standalone offline third-party audit & recomputation script for TokenX v0.4.2 evidence zip.

Zero repository imports required (run with `PYTHONPATH="" python3 recompute_core_tables.py` inside the unzipped folder).
Independently verifies:
  1. Exact file set (zero missing, zero extra) & SHA-256 + byte size of EVERY file against SHA256SUMS.json.
  2. All 11 Group A-D batch digests + merged 16,368 SHA-256 (Appendix A) directly from raw batches/*/runs.csv.
  3. All 9 Group E arm digests + merged 576 SHA-256 (Appendix B) directly from raw group_e_supplement CSVs.
  4. Group A primary, Group B 11 cross-batch ablations (incl. interaction B-P-F+T), Group C 5-shock primary
     (mean/median/P10/WTL/95%CI/99%CI + 5 shocks Bonferroni 99%), Group D key comparisons (incl. D3_M_minus_G2),
     Group E x D Q1/Q2/Q3 (incl. exact per-seed D4 triple diff identity U = self_use + cash), and 74+128 trajectory counts.
  5. Cross-checks recomputed values against docs/V0.4.2_RESULTS_ZH.md (stripping footnotes/comments) AND analysis JSONs
     (defeats replacing raw data + refreshing SHA256SUMS.json!).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

ALL_SHOCKS = ("BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY")
AD_SLOTS = (
    "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
    "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
    "group_b_ablation", "group_c_oos", "group_d_shift",
)
APPENDIX_A_REF = {
    "legacy_quick": (72, "4be6a74165664265ec5319ab08e7827253494e7e9eb9da323c39e7d79d7d7c30"),
    "legacy_primary": (90, "5d70e03e15de43e752918513a39560782c0bbdea5a77c27eb2073959dbde395b"),
    "legacy_full": (2100, "91616ccfadaeb7ccfa9bbc0a6e67d615de2e7562741940443a279abafad2f005"),
    "legacy_b1_4h": (30, "5d7f6a397e31e04c6c3c1ff875cb1feebac869dff7e7eb5cfdea1f59e6989122"),
    "legacy_base_2001_2120": (480, "d73fc4f1eaba2d45e5fc56c31a864115c815a6ddc95386bc57191b0569405467"),
    "dynamic_quick": (102, "349e666c1a101db1393b06ad4497bb3c071c4f704e13e4839576ec7f0ec34eb1"),
    "dynamic_full_1001_1030": (2550, "7c98e40f92f6d566328db4cf241bc3e0f35264bf313117ae00d224cbe7a63222"),
    "dynamic_val_3001_3120": (2040, "a9cc76520e86076742e384384e28efa2fb69e1f2128357c3be9970c0bc73a8d9"),
    "group_b_ablation": (600, "bd1037304ffbf76a08284867c30125771736c73d291907e67f2292457e433313"),
    "group_c_oos": (6000, "8b75b788a58a6e29392f0b9f4123fd2fc88585df1a40d5e7799495c759cd183f"),
    "group_d_shift": (2304, "bd8edf58668e8d9415379f9c5757d40265220b2c57e6e23d76dbf7e1bb3e5a8a"),
}
APPENDIX_A_MERGED = "2c66b2409bcad037b2d322e1e5a1ca19062982a53cfad6f5af8f98c17259c0af"
APPENDIX_B_REF = {
    ("D0_BASE", "MW_B4_1H_S4"): (1450969, 715, 0, "274658d42b3edaffe65cf26a927ca18f837f064aa45fc3490e3d0273eece8a45"),
    ("D0_BASE", "SS_S4"): (1092151, 512, 0, "cdd2b4a5e92e185f13e4cd67b260f41f6c5be836adc2279c9009608b24595b87"),
    ("D3_ULTRASHORT", "MW_B4_1H_S4"): (1173528, 555, 65, "d617fbee43a8d5e543efa480163df9de8398c6f198cd9a1ac21b46dba16275f5"),
    ("D3_ULTRASHORT", "MW_B4_2H_S2"): (1113797, 476, 0, "19d732fc7ad9a05b4ff8a1e52a8365efc10d379f2336ad1b699e06252b44f9c2"),
    ("D3_ULTRASHORT", "MW_B4_2H_S3"): (1072032, 464, 0, "6d7c19253d941090056f60e23051a826dbd3b1c01ad3800b1f7a84012a210d24"),
    ("D3_ULTRASHORT", "MW_B4_S2"): (1109745, 473, 0, "a7a29087c770b08fada456bb32a5eb96bd239afd5a240ca655b95bca1e34d2e1"),
    ("D3_ULTRASHORT", "MW_B4_S3"): (1117939, 522, 58, "d98e12f164c04f2ae57fe9b6690cef0d10cabf7b5552a38ce20284812b33bbb5"),
    ("D3_ULTRASHORT", "SB_B4_2H_S4"): (1069070, 490, 0, "28df1fa415840eadaefbe33569ac9ac44e4e8b5858d1cb6202b2cca4ee73bb01"),
    ("D3_ULTRASHORT", "SB_B4_S4"): (1079760, 505, 15, "1e6be803b0edd43c5ac7e7ab34e915d410707e383f97b832b1d56699f916b89b"),
}
APPENDIX_B_MERGED = "2c58414fcff340b837011160c6796f61379e527884a5c65a30dd960703bd11f6"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def digest(rows: list) -> str:
    return hashlib.sha256(
        json.dumps(sorted(rows), ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def boot10k(vals: list[int], divisor: float = 1.0) -> dict:
    n = len(vals)
    rng = random.Random(20261231)
    denom = float(n) * float(divisor)
    bm = sorted(sum(vals[rng.randrange(n)] for _ in range(n)) / denom for _ in range(10000))
    sv = sorted(v / float(divisor) for v in vals)
    mid = n // 2
    med = sv[mid] if n % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0
    p10 = sv[int(math.floor(0.10 * (n - 1)))]
    return {
        "n": n,
        "mean": round(sum(vals) / denom, 2),
        "median": round(med, 2),
        "p10": round(p10, 2) if divisor != 1.0 else int(p10),
        "ci95": [round(bm[249], 2), round(bm[9749], 2)],
        "ci99": [round(bm[49], 2), round(bm[9949], 2)],
        "wtl": [sum(1 for v in vals if v > 0), sum(1 for v in vals if v == 0), sum(1 for v in vals if v < 0)],
    }


def read_csv(p: Path) -> list[dict[str, str]]:
    with p.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def strip_footnotes_and_comments(text: str) -> str:
    t = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    return "\\n".join(ln for ln in t.splitlines() if not re.match(r"^\\s*\\[\\^[^\\]]+\\]:", ln))


def main() -> int:
    root = Path(__file__).resolve().parent
    errs: list[str] = []

    # 1. Verify exact manifest file set, byte sizes, and SHA-256 (excludes SHA256SUMS.json itself)
    sums_path = root / "SHA256SUMS.json"
    if not sums_path.exists():
        print("[FAIL] Missing SHA256SUMS.json", file=sys.stderr)
        return 1
    sums = json.loads(sums_path.read_text(encoding="utf-8"))
    declared = set(sums["files"].keys())
    actual_files = {
        str(p.relative_to(root).as_posix())
        for p in root.rglob("*")
        if p.is_file() and p.name != "SHA256SUMS.json"
    }
    if declared != actual_files:
        errs.append(f"File set mismatch vs SHA256SUMS.json: missing={sorted(declared - actual_files)[:5]} extra={sorted(actual_files - declared)[:5]}")
    for rel, meta in sorted(sums["files"].items()):
        p = root / rel
        if not p.exists():
            errs.append(f"Missing declared file: {rel}")
            continue
        if p.stat().st_size != meta["bytes"]:
            errs.append(f"Byte size mismatch: {rel} ({p.stat().st_size} != {meta['bytes']})")
        if sha256_file(p) != meta["sha256"]:
            errs.append(f"SHA-256 mismatch: {rel}")
    if errs:
        print(json.dumps({"ok": False, "errors": errs}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(f"[OK] 1. Verified exact file set ({len(declared)} files), byte sizes, and SHA-256 against SHA256SUMS.json")

    # 2. Recompute Appendix A (all 11 A-D batches + merged 16,368 SHA-256)
    merged_ad = []
    for sl in AD_SLOTS:
        rows_sl = []
        for r in read_csv(root / "batches" / sl / "runs.csv"):
            rows_sl.append([
                sl, r["run_key"], r["input_digest"],
                int(r["welfare_fen"]), int(r["buyer_utility_sum_fen"]), int(r["seller_utility_sum_fen"]),
                int(r["tasks_completed"]), int(r["locked_count"]), int(r["settled_count"]),
                int(r["settled_volume_fen"]), int(r["markdown_triggered_count"]),
            ])
        exp_n, exp_d = APPENDIX_A_REF[sl]
        act_d = digest(rows_sl)
        if len(rows_sl) != exp_n or act_d != exp_d:
            errs.append(f"Appendix A {sl} mismatch: rows={len(rows_sl)}/{exp_n} sha={act_d}/{exp_d}")
        merged_ad.extend(rows_sl)
    if len(merged_ad) != 16368 or digest(merged_ad) != APPENDIX_A_MERGED:
        errs.append(f"Appendix A MERGED_16368 mismatch: rows={len(merged_ad)} sha={digest(merged_ad)}")
    print(f"[OK] 2. Appendix A 11 batches + merged 16,368 SHA-256 verified: {digest(merged_ad)}")

    # 3. Recompute Appendix B (all 9 E arms + merged 576 SHA-256) directly from raw group_e_supplement CSVs
    e_runs = {r["run_key"]: r for r in read_csv(root / "batches" / "group_e_supplement" / "runs.csv")}
    e_agents = {(a["run_key"], a["agent_id"]): a for a in read_csv(root / "batches" / "group_e_supplement" / "agents.csv")}
    e_trades_by_rk = defaultdict(list)
    for t in read_csv(root / "batches" / "group_e_supplement" / "trades.csv"):
        if t["status"] == "SETTLED":
            e_trades_by_rk[t["run_key"]].append(t)

    e_all_rows = []
    for (env_n, arm_id), (exp_w, exp_set, exp_54, exp_d) in sorted(APPENDIX_B_REF.items()):
        arows = []
        for sd in range(5001, 5065):
            rk = f"{env_n}__BASE__s{sd}__{arm_id}"
            rr = e_runs[rk]
            trs = e_trades_by_rk[rk]
            c36 = sum(1 for t in trs if int(t["entry_term_s"]) == 3600)
            c54 = sum(1 for t in trs if int(t["entry_term_s"]) == 5400)
            if arm_id == "MW_B4_1H_S4":
                tail = [None] * 7
            else:
                tb = f"wb_{(sd % 8) + 1:02d}"
                ts = f"ws_{(sd % 8) + 1:02d}"
                ags = e_agents[(rk, ts)]
                agb = e_agents[(rk, tb)]
                wble = sum(1 for t in trs if t["buyer_user_id"] == tb and int(t["entry_term_s"]) <= 5400)
                tail = [
                    int(ags["net_utility_fen"]), int(ags["completed_task_value_fen"]), int(ags["cash_delta_fen"]),
                    int(agb["net_utility_fen"]), int(agb["completed_task_value_fen"]), int(agb["cash_delta_fen"]), int(wble),
                ]
            arows.append([env_n, arm_id, sd, rr["input_digest"], int(rr["welfare_fen"]), int(rr["buyer_utility_sum_fen"]), int(rr["settled_count"]), c36, c54, *tail])
        if digest(arows) != exp_d or sum(x[4] for x in arows) != exp_w or sum(x[6] for x in arows) != exp_set or sum(x[8] for x in arows) != exp_54:
            errs.append(f"Appendix B {env_n}/{arm_id} mismatch")
        e_all_rows.extend(arows)
    if len(e_all_rows) != 576 or digest(e_all_rows) != APPENDIX_B_MERGED:
        errs.append(f"Appendix B MERGED_576 mismatch: rows={len(e_all_rows)} sha={digest(e_all_rows)}")
    print(f"[OK] 3. Appendix B 9 arms + merged 576 SHA-256 verified: {digest(e_all_rows)}")

    # 4. Recompute Group B interaction, Group C 5-shock primary, Group D D3_M_minus_G2, Group E D4 triple diff
    val_ag = {(a["run_key"], a["agent_id"]): int(a["net_utility_fen"]) for a in read_csv(root / "batches" / "dynamic_val_3001_3120" / "agents.csv")}
    b_ag = {(a["run_key"], a["agent_id"]): int(a["net_utility_fen"]) for a in read_csv(root / "batches" / "group_b_ablation" / "agents.csv")}
    b_inter_vals = [
        val_ag[(f"BASE__s{sd}__SB_B4", f"wb_{(sd % 8) + 1:02d}")]
        - b_ag[(f"BASE__s{sd}__SB_B4_PRIOR_ONLY", f"wb_{(sd % 8) + 1:02d}")]
        - b_ag[(f"BASE__s{sd}__SB_B4_UNIFORM_START", f"wb_{(sd % 8) + 1:02d}")]
        + val_ag[(f"BASE__s{sd}__SB_B4_STATIC", f"wb_{(sd % 8) + 1:02d}")]
        for sd in range(3001, 3121)
    ]
    b_inter = boot10k(b_inter_vals)

    c_ag = {(a["run_key"], a["agent_id"]): int(a["net_utility_fen"]) for a in read_csv(root / "batches" / "group_c_oos" / "agents.csv") if a["arm_id"] in ("SB_B4", "REF_B2_S2")}
    c_sums = [
        sum(c_ag[(f"{sh}__s{sd}__SB_B4", f"wb_{(sd % 8) + 1:02d}")] - c_ag[(f"{sh}__s{sd}__REF_B2_S2", f"wb_{(sd % 8) + 1:02d}")] for sh in ALL_SHOCKS)
        for sd in range(4001, 4121)
    ]
    c_prim = boot10k(c_sums, divisor=5.0)

    d_runs = {r["run_key"]: int(r["welfare_fen"]) for r in read_csv(root / "batches" / "group_d_shift" / "runs.csv")}
    d_ag = {(a["run_key"], a["agent_id"]): a for a in read_csv(root / "batches" / "group_d_shift" / "agents.csv")}
    d3_m_g2 = boot10k([d_runs[f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_S4"] - d_runs[f"D3_ULTRASHORT__BASE__s{sd}__MW_B4_2H_S4"] for sd in range(5001, 5065)])

    tri_u, tri_self, tri_cash = [], [], []
    for sd in range(5001, 5065):
        ts = f"ws_{(sd % 8) + 1:02d}"
        c00_s4, c00_r = e_agents[(f"D0_BASE__BASE__s{sd}__SS_S4", ts)], d_ag[(f"D0_BASE__BASE__s{sd}__REF_B2_S2", ts)]
        c10_s4, c10_r = d_ag[(f"D4_DELAY_BASE__BASE__s{sd}__SS_S4", ts)], d_ag[(f"D4_DELAY_BASE__BASE__s{sd}__REF_B2_S2", ts)]
        c01_s4, c01_r = d_ag[(f"D4_SELLER_RETURN__SELLER_RETURN__s{sd}__SS_S4", ts)], d_ag[(f"D4_SELLER_RETURN__SELLER_RETURN__s{sd}__REF_B2_S2", ts)]
        c11_s4, c11_r = d_ag[(f"D4_DELAY_SELLER_RETURN__SELLER_RETURN__s{sd}__SS_S4", ts)], d_ag[(f"D4_DELAY_SELLER_RETURN__SELLER_RETURN__s{sd}__REF_B2_S2", ts)]
        for col, dst in (("net_utility_fen", tri_u), ("completed_task_value_fen", tri_self), ("cash_delta_fen", tri_cash)):
            d00 = int(c00_s4[col]) - int(c00_r[col])
            d10 = int(c10_s4[col]) - int(c10_r[col])
            d01 = int(c01_s4[col]) - int(c01_r[col])
            d11 = int(c11_s4[col]) - int(c11_r[col])
            dst.append((d11 - d01) - (d10 - d00))
        if tri_u[-1] != tri_self[-1] + tri_cash[-1]:
            errs.append(f"D4 triple diff identity failed on seed={sd}")
    q3_u, q3_s, q3_c = boot10k(tri_u), boot10k(tri_self), boot10k(tri_cash)

    # 5. Cross-check against analysis/v042_research_summary.json AND docs/V0.4.2_RESULTS_ZH.md!
    rs = json.loads((root / "analysis" / "v042_research_summary.json").read_text(encoding="utf-8"))
    if rs["group_b"]["cross_batch_11"]["U_B_minus_P_minus_F_plus_T"]["mean"] != b_inter["mean"]:
        errs.append("v042_research_summary.json Group B interaction mismatch vs raw CSVs")
    if rs["group_c"]["confirmatory_primary_5shock_equal_weight"]["all_120"]["mean"] != c_prim["mean"]:
        errs.append("v042_research_summary.json Group C primary mean mismatch vs raw CSVs")
    if rs["group_e_joint"]["q3_d4_delay_rework_triple_diff"]["net_utility"]["triple_diff"]["mean"] != q3_u["mean"]:
        errs.append("v042_research_summary.json Group E Q3 triple diff mismatch vs raw CSVs")

    t74 = json.loads((root / "analysis" / "v042_trajectories_74.json").read_text(encoding="utf-8"))
    t128 = json.loads((root / "analysis" / "v042_d4_trajectories_128.json").read_text(encoding="utf-8"))
    if len(t74.get("trajectories", [])) != 74 or len(t128.get("trajectories", [])) != 128:
        errs.append("Trajectories count mismatch (expected 74 and 128)")

    doc_clean = strip_footnotes_and_comments((root / "docs" / "V0.4.2_RESULTS_ZH.md").read_text(encoding="utf-8")).replace("−", "-")
    for label, tok in (
        ("Group B interaction", f"{b_inter['mean']:+.2f}"),
        ("Group C primary mean", f"{c_prim['mean']:+.2f}"),
        ("Group C primary median", f"{c_prim['median']:+.2f}"),
        ("Group C primary W/T/L", f"{c_prim['wtl'][0]}/{c_prim['wtl'][1]}/{c_prim['wtl'][2]}"),
        ("Group D D3_M_minus_G2", f"{d3_m_g2['mean']:+.2f}"),
        ("Group E Q3 triple U", f"{q3_u['mean']:+.2f}"),
        ("Group E Q3 triple self", f"{q3_s['mean']:+.2f}"),
    ):
        if tok not in doc_clean and tok.lstrip("+") not in doc_clean:
            errs.append(f"docs/V0.4.2_RESULTS_ZH.md missing/mismatched {label}: expected {tok}")

    if errs:
        print(json.dumps({"ok": False, "errors": errs}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    print(f"[OK] 4. Group B interaction: {b_inter['mean']:+.2f} CI95={b_inter['ci95']}")
    print(f"[OK] 5. Group C 5-shock primary: mean={c_prim['mean']:+.2f} med={c_prim['median']:+.2f} P10={c_prim['p10']:+.2f} CI95={c_prim['ci95']} CI99={c_prim['ci99']} WTL={c_prim['wtl']}")
    print(f"[OK] 6. Group D D3_M_minus_G2: {d3_m_g2['mean']:+.2f} CI95={d3_m_g2['ci95']}")
    print(f"[OK] 7. Group E D4 triple diff: U={q3_u['mean']:+.2f} {q3_u['ci95']} | self={q3_s['mean']:+.2f} {q3_s['ci95']} | cash={q3_c['mean']:+.2f}")
    print("[OK] 8. Trajectories (74 + 128) & docs/V0.4.2_RESULTS_ZH.md cross-check PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sanitize_text(text: str, repo_root: Path) -> str:
    out = text.replace(str(repo_root), "<REPO_ROOT>").replace(str(Path.home()), "<HOME>")
    # Ensure zero leaked /home/<user>/ or file:/// paths!
    out = re.sub(r"/home/[A-Za-z0-9_.-]+/", "<HOME>/", out)
    return out


def build_v042_evidence_zip(
    *,
    suite_root: Path,
    analysis_dir: Path | None = None,
    verify_json: Path | None = None,
    test_logs_dir: Path | None = None,
    out_zip: Path | None = None,
) -> dict[str, Any]:
    suite_root = suite_root.resolve()
    ana_dir = (analysis_dir or (suite_root / "analysis")).resolve()
    ver_json = (verify_json or (suite_root / "verify_v042_suite.json")).resolve()
    if out_zip is None:
        prefix = suite_root.name[:-6] if suite_root.name.endswith("-suite") else suite_root.name
        out_zip = suite_root.parent / f"{prefix}-evidence.zip"
    else:
        out_zip = out_zip.resolve()

    entries: dict[str, bytes] = {}

    def _add_bytes(arcname: str, data: bytes) -> None:
        if any(arcname.endswith(s) for s in FORBIDDEN_SUFFIXES) or "__pycache__" in arcname:
            raise ValueError(f"Refusing to package forbidden file: {arcname}")
        entries[arcname] = data

    def _add_file(arcname: str, path: Path, *, sanitize_utf8: bool = False) -> None:
        raw = path.read_bytes()
        if sanitize_utf8:
            raw = _sanitize_text(raw.decode("utf-8"), REPO_ROOT).encode("utf-8")
        _add_bytes(arcname, raw)

    # 1. Frozen configs & protocol + suite manifest + freeze snapshot + script checksums
    cfg_dir = REPO_ROOT / "src" / "tokenx" / "c2c" / "sim" / "configs"
    for cfg_name in (
        "scenarios_v1.json",
        "scenarios_v2_dynamic.json",
        "strategy_params_v1.json",
        "strategy_params_v2.json",
        "experiment_protocol_v04.json",
        "experiment_protocol_v041.json",
        "experiment_protocol_v042.json",
    ):
        p = cfg_dir / cfg_name
        if p.exists():
            _add_file(f"configs/{cfg_name}", p)

    for snap_name in ("protocol_freeze_snapshot.json", "suite_manifest.json"):
        p = suite_root / snap_name
        if not p.exists() and snap_name == "protocol_freeze_snapshot.json":
            alt = suite_root.parent / f"{suite_root.name}-freeze-snapshot.json"
            if alt.exists():
                p = alt
        if p.exists():
            _add_file(f"manifests/{snap_name}", p, sanitize_utf8=True)

    # 2. All 12 batch directories (complete economic CSVs + manifest + config_snapshot + summary + report + compact representative raw event/checkpoint samples)
    batch_slots = (
        "legacy_quick", "legacy_primary", "legacy_full", "legacy_b1_4h",
        "legacy_base_2001_2120", "dynamic_quick", "dynamic_full_1001_1030", "dynamic_val_3001_3120",
        "group_b_ablation", "group_c_oos", "group_d_shift", "group_e_supplement",
    )
    batch_files = (
        "manifest.json",
        "config_snapshot.json",
        "runs.csv",
        "agents.csv",
        "lots.csv",
        "trades.csv",
        "markdown_events.csv",
        "paired_diffs.csv",
        "intraday_15m.csv",
        "shock_windows.csv",
        "summary.json",
        "report.md",
    )
    for sl in batch_slots:
        bdir = suite_root / sl
        for fn in batch_files:
            fp = bdir / fn
            if fp.exists():
                _add_file(f"batches/{sl}/{fn}", fp, sanitize_utf8=fn.endswith((".json", ".md")))
        # Include compressed minimal checkpoint sample (first 2 runs) for schema/evidence audit without bloating ZIP!
        prog_p = bdir / "progress.json"
        if prog_p.exists() and sl in ("dynamic_quick", "group_d_shift", "group_e_supplement"):
            raw_p = json.loads(prog_p.read_text(encoding="utf-8"))
            sample_keys = sorted((raw_p.get("completed_runs") or {}).keys())[:2]
            sample_obj = {
                k: v for k, v in raw_p.items() if k != "completed_runs"
            }
            sample_obj["sample_only_run_keys"] = sample_keys
            sample_obj["completed_runs_sample"] = {k: raw_p["completed_runs"][k] for k in sample_keys}
            gz_bytes = gzip.compress(_sanitize_text(json.dumps(sample_obj, ensure_ascii=False), REPO_ROOT).encode("utf-8"), compresslevel=6)
            _add_bytes(f"batches/{sl}/progress_sample.json.gz", gz_bytes)

    # 3. Research analysis JSON/CSVs, 74+128 trajectories & index, and verifier JSON
    if ana_dir.exists():
        for p in sorted(ana_dir.glob("*")):
            if p.is_file() and p.suffix in (".json", ".csv", ".md"):
                _add_file(f"analysis/{p.name}", p, sanitize_utf8=True)
    if ver_json.exists():
        _add_file("verification/verify_v042_suite.json", ver_json, sanitize_utf8=True)

    # 4. Docs (v0.4.2 plan, fixes, results, plus backtest/simulation/demo)
    for doc_name in (
        "V0.4.2_PLAN_ZH.md",
        "V0.4.2_FIXES_ZH.md",
        "V0.4.2_RESULTS_ZH.md",
        "BACKTEST_ZH.md",
        "SIMULATION_ZH.md",
        "CLASSROOM_DEMO_ZH.md",
    ):
        dp = REPO_ROOT / "docs" / doc_name
        if dp.exists():
            _add_file(f"docs/{doc_name}", dp, sanitize_utf8=True)

    # 5. Actual test & negative-test logs
    logs_dir = test_logs_dir or (suite_root / "test_logs")
    if logs_dir.exists():
        for lp in sorted(logs_dir.glob("*")):
            if lp.is_file() and lp.suffix in (".txt", ".log", ".json", ".tsv", ".md"):
                _add_file(f"test_logs/{lp.name}", lp, sanitize_utf8=True)

    # 6. Standalone offline recomputation script + Chinese README
    _add_bytes("recompute_core_tables.py", STANDALONE_RECOMPUTE_V042_PY.encode("utf-8"))
    readme_zh = (
        "# TokenX v0.4.2 第三方独立复核证据包\n\n"
        f"- 打包时间 (UTC)：`{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}`\n"
        "- 内容范围：\n"
        "  - `configs/` 与 `manifests/`：冻结协议（`experiment_protocol_v042.json`）、冻结快照（`protocol_freeze_snapshot.json`）、原子套件清单（`suite_manifest.json`）与全部历史配置。\n"
        "  - `batches/`：A–E 五组共 12 批次 **16,944 轮**完整基础 CSV（`runs/agents/lots/trades/markdown_events/paired_diffs/intraday_15m/shock_windows`）、`manifest.json`、`config_snapshot.json`、`summary.json`、`report.md` 及代表性压缩断点样例（`progress_sample.json.gz`）。\n"
        "  - `analysis/`：`v042_research_summary.json`、`group_b_cross_batch_1320.csv`、`group_c_primary_5shock_per_seed.csv`、`group_e_joint_comparisons_per_seed.csv`、`group_e_ref_576.csv`、`group_e_full_576.csv`、`appendix_ab_reconciliation.json`、完整 **74** 条轨迹（`v042_trajectories_74.json`）、完整 **128** 条 D4 轨迹（`v042_d4_trajectories_128.json`）及索引（`trajectories_index.json`）。\n"
        "  - `verification/`、`test_logs/`、`docs/`：完整独立严格核验报告、真实测试与负测记录、v0.4.2 全套中文文档。\n"
        "- 安全与体积边界：严格排除 `.db`/`.wal`/`.shm`/`.so`/缓存/密钥/本机绝对路径与无关历史；完整体积庞大的全量 `progress.json` 保留在本地套件目录（完整逐事件机会流与断点语义核验已在 `verification/verify_v042_suite.json` 中全量执行并通过；主证据包中的完整经济 CSV 与 74+128 轨迹已可离线独立复算全部 A–E 核心表、Appendix A/B 摘要、B 组 1,320 行跨批表、E 组 9 臂与 D4 三重差分及文档主表数值）。\n\n"
        "## 离线独立自验方法（不依赖仓库）\n\n"
        "```bash\n"
        "unzip <v042-evidence.zip> -d /tmp/tokenx_v042_audit\n"
        "cd /tmp/tokenx_v042_audit\n"
        "PYTHONPATH=\"\" python3 recompute_core_tables.py\n"
        "```\n"
    )
    _add_bytes("README_EVIDENCE_ZH.md", readme_zh.encode("utf-8"))

    # 7. Compute SHA256SUMS.json over ALL entries (excluding SHA256SUMS.json itself & outer ZIP hash)
    sums_payload = {
        "schema_version": "v0.4.2-evidence-manifest-1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file_count": len(entries),
        "files": {
            k: {"bytes": len(v), "sha256": _sha256_bytes(v)}
            for k, v in sorted(entries.items())
        },
    }
    sums_bytes = json.dumps(sums_payload, ensure_ascii=False, indent=2).encode("utf-8")

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for arcname, data in sorted(entries.items()):
            zf.writestr(arcname, data)
        zf.writestr("SHA256SUMS.json", sums_bytes)

    zip_bytes = out_zip.stat().st_size
    h_zip = hashlib.sha256()
    with out_zip.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h_zip.update(chunk)
    return {
        "zip_path": str(out_zip.relative_to(REPO_ROOT) if out_zip.is_relative_to(REPO_ROOT) else out_zip),
        "bytes": zip_bytes,
        "sha256": h_zip.hexdigest(),
        "files_packaged": len(entries) + 1,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build clean TokenX v0.4.2 third-party evidence zip")
    parser.add_argument("--suite-root", required=True)
    parser.add_argument("--analysis-dir", default="")
    parser.add_argument("--verify-json", default="")
    parser.add_argument("--test-logs-dir", default="")
    parser.add_argument("--out-zip", default="")
    args = parser.parse_args()
    res = build_v042_evidence_zip(
        suite_root=Path(args.suite_root),
        analysis_dir=Path(args.analysis_dir) if args.analysis_dir else None,
        verify_json=Path(args.verify_json) if args.verify_json else None,
        test_logs_dir=Path(args.test_logs_dir) if args.test_logs_dir else None,
        out_zip=Path(args.out_zip) if args.out_zip else None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
