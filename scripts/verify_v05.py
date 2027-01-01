#!/usr/bin/env python3
"""TokenX v0.5.2 independent verifier, structured doc-table auditor, boundary sampler & 9-attack tamper suite.

Offline mode (default) performs ZERO network access:
  1. Verifies ENGINE_VERSION ("0.4.2"), code_fingerprint untouched, and data/c2c/tokenx_c2c.db absent.
  2. Runs pure-stdlib evidence_v05/public/recompute_v05_public.py (PYTHONPATH="").
  3. Re-executes 14 critical boundary cases directly via C++20 _tokenx_c2c_core + C2CExchangeService.
  4. Cross-checks site/data/bundle.json, offline/*.html, and structured Markdown tables in README.md &
     docs/BUSINESS_V05_ZH.md (stripping HTML comments, footnotes, and code blocks so footnotes CANNOT mask
     corrupted tables!).
  5. Checks relative links, privacy hygiene, and avoids falsely blocking verified live Pages URLs.
  6. Executes 9 negative tamper tests in isolated temp copies (re-signing SHA256SUMS.json on all data attacks!):
     T1: 1-row settled_paid_fen tamper
     T2: delete 1 shock (SLOW_DELIVERY)
     T3: duplicate primary key row
     T4: set failed_paid_fen > 0
     T5: mix SYNTHETIC_FIXTURE into formal survey import
     T6: tamper BASE/4001/REF_B2_S2/ws_01 seller utility 200 -> 10200 + re-sign SHA256SUMS
     T7: misclassify 1 lot pair_group in group_c_lot_pairs.csv + re-sign SHA256SUMS
     T8: alter 1 fixed-cost coverage threshold in business_v05_summary.json + re-sign SHA256SUMS
     T9: corrupt a table cell in README.md while pasting the true number into a footnote/comment
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (SRC_DIR, SCRIPTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tokenx.c2c.sim.accounting import ENGINE_VERSION
from tokenx.c2c.sim.experiment import compute_code_fingerprint
import build_v05_demo_data as demo_builder
import build_v05_site

EXPECTED_ENGINE_VERSION = "0.4.2"
EXPECTED_CODE_FINGERPRINT = "195ab597021339a3887101c4104610534de84449db433a8e62e407f998d9172c"

BOUNDARY_CASES = [
    "WT_175000_T17_A15_B11",
    "WT_175001_T17_A15_B11",
    "WT_175000_T14_A15_B11",
    "WT_175000_T17_A18_B11",
    "WT_175000_T19_A18_B11",
    "WT_175001_T17_A15_B13",
    "WT_175500_T17_A15_B11",
    "WT_180001_T17_A15_B11",
    "FT_175000_B8",
    "FT_175000_B9",
    "FT_175000_B11",
    "BP_175000_2200_A15",
    "BP_175000_2000_A15",
    "BP_175000_2200_A18",
]

DOCS_TO_CHECK_LINKS = [
    "README.md",
    "docs/DEMAND_ZH.md",
    "docs/SURVEY_KIT_ZH.md",
    "docs/BUSINESS_V05_ZH.md",
    "docs/PAGES_DEPLOY_ZH.md",
    "docs/HISTORY_ZH.md",
    "docs/CLASSROOM_DEMO_ZH.md",
]


def _resign_sha256(pub_dir: Path) -> None:
    files: dict[str, dict[str, Any]] = {}
    for p in sorted(pub_dir.iterdir()):
        if not p.is_file() or p.name == "SHA256SUMS.json":
            continue
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        files[p.name] = {"bytes": p.stat().st_size, "sha256": h.hexdigest()}
    (pub_dir / "SHA256SUMS.json").write_text(
        json.dumps({"algorithm": "sha256", "files": files}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _run_recompute(pub_dir: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = ""
    return subprocess.run(
        [sys.executable, str(pub_dir / "recompute_v05_public.py")],
        env=env,
        capture_output=True,
        text=True,
    )


def _extract_markdown_tables(md_text: str) -> list[list[list[str]]]:
    """Strip HTML comments, code fences, and footnote definitions, then parse actual pipe tables."""
    cleaned = re.sub(r"<!--[\s\S]*?-->", "", md_text)
    cleaned = re.sub(r"```[\s\S]*?```", "", cleaned)
    lines = [ln for ln in cleaned.splitlines() if not re.match(r"^\[\^[^\]]+\]:", ln.strip())]
    tables: list[list[list[str]]] = []
    cur: list[list[str]] = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 2:
            cells = [c.strip() for c in s.strip("|").split("|")]
            # Skip separator rows like |---|---:|
            if all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                continue
            cur.append(cells)
        else:
            if len(cur) >= 2:
                tables.append(cur)
            cur = []
    if len(cur) >= 2:
        tables.append(cur)
    return tables


def _norm_cell(cell: str) -> str:
    return re.sub(r"[`*_]", "", cell).replace("−", "-").strip()


def verify_structured_doc_tables(doc_path: Path, pub_dir: Path, errs: list[str], *, doc_label: str) -> None:
    """Verify exact numerical rows in Markdown pipe tables against raw public CSVs (immune to footnote spoofing)."""
    md_text = doc_path.read_text(encoding="utf-8")
    tables = _extract_markdown_tables(md_text)
    if not tables:
        errs.append(f"{doc_label}: no markdown tables found")
        return

    # Recompute authoritative lot-pair 4-group numbers directly from group_c_lot_pairs.csv
    with (pub_dir / "group_c_lot_pairs.csv").open(encoding="utf-8", newline="") as f:
        lp_rows = list(csv.DictReader(f))
    grp_totals: dict[str, dict[str, int]] = {}
    for r in lp_rows:
        g = grp_totals.setdefault(r["pair_group"], {"n": 0, "r_paid": 0, "m_paid": 0, "dw": 0, "dc": 0})
        rs, rf, rp, rw = int(r["r_settled"]), int(r["r_failed"]), int(r["r_paid_fen"]), int(r["r_welfare_fen"])
        ms, mf, mp, mw = int(r["m_settled"]), int(r["m_failed"]), int(r["m_paid_fen"]), int(r["m_welfare_fen"])
        g["n"] += 1
        g["r_paid"] += rp
        g["m_paid"] += mp
        g["dw"] += mw - rw
        g["dc"] += ((mp * 100 // 10000) - (ms * 10 + mf * 15)) - ((rp * 100 // 10000) - (rs * 10 + rf * 15))

    # Locate the 4-group lot-pair attribution table and verify EVERY single row!
    expected_rows = [
        ("两边都成功", grp_totals["both_settled"]),
        ("仅 M 成功", grp_totals["m_only_settled"]),
        ("仅 R 成功", grp_totals["r_only_settled"]),
        ("两边均未成功", grp_totals["neither_settled"]),
    ]
    found_attr_table = False
    for tbl in tables:
        hdr_join = " ".join(_norm_cell(c) for c in tbl[0])
        if "R实付" in hdr_join.replace(" ", "") and "M实付" in hdr_join.replace(" ", ""):
            found_attr_table = True
            body = [[_norm_cell(c) for c in row] for row in tbl[1:]]
            for label, exp in expected_rows:
                matched_row = next((r for r in body if label in r[0]), None)
                if matched_row is None:
                    errs.append(f"{doc_label}: lot-pair attribution table missing row '{label}'")
                    continue
                nums = [c.split()[0].replace(",", "").removeprefix("+") if c else "" for c in matched_row[1:]]
                exp_n = str(exp["n"])
                exp_rp = str(exp["r_paid"])
                exp_mp = str(exp["m_paid"])
                exp_dw = str(exp["dw"])
                exp_dc = str(exp["dc"])
                if not (
                    len(nums) >= 5
                    and exp_n == nums[0]
                    and exp_rp == nums[1]
                    and exp_mp == nums[2]
                    and exp_dw == nums[3]
                    and exp_dc == nums[4]
                ):
                    errs.append(
                        f"{doc_label}: lot-pair row '{label}' mismatch: got {matched_row} expected "
                        f"({exp_n}, {exp_rp}, {exp_mp}, {exp_dw}, {exp_dc})"
                    )
            break
    if not found_attr_table:
        errs.append(f"{doc_label}: missing structured 4-group lot-pair attribution table (headers R实付 & M实付)")

    # Verify N/R/M table in doc matches group_c_seed_metrics.csv!
    with (pub_dir / "group_c_seed_metrics.csv").open(encoding="utf-8", newline="") as f:
        sm_rows = list(csv.DictReader(f))
    m_w = round(sum(int(r["welfare_fen"]) for r in sm_rows if r["arm_id"] == "MW_B4_S4") / 600.0, 2)
    r_w = round(sum(int(r["welfare_fen"]) for r in sm_rows if r["arm_id"] == "REF_B2_S2") / 600.0, 2)
    n_w = round(sum(int(r["welfare_fen"]) for r in sm_rows if r["arm_id"] == "MW_B0_S0") / 600.0, 2)
    normalized = [[[_norm_cell(c) for c in row] for row in t] for t in tables]
    def first(cell):
        return cell.split()[0].replace(",", "") if cell else ""
    welfare = [f"{v:.2f}" for v in (n_w,r_w,m_w)]
    is_report = "BUSINESS_V05_ZH" in doc_label
    if is_report:
        rows = [r for tbl in normalized for r in tbl[1:] if r[0].startswith("系统原始总福利")]
        got = [first(x) for x in rows[0][1:4]] if len(rows) == 1 else []
    else:
        rows = [r for tbl in normalized if tbl[0][0].startswith("市场模式") for r in tbl[1:]]
        got = [first(r[4]) for arm,r in zip("NRM",rows) if len(r)>4 and r[0].startswith(arm+" ")]
    if got != welfare:
        errs.append(f"{doc_label}: wrong N/R/M welfare cells {got}, expected {welfare}")
    if not is_report:
        return

    # The standalone verifier recomputes the JSON grids from transaction-level inputs.
    fee = json.loads((pub_dir/"business_v05_summary.json").read_text(encoding="utf-8"))["fee_stress_test"]
    def check_table(header, expected):
        matches = [t for t in normalized if any(header in cell for cell in t[0])]
        if len(matches)!=1 or len(matches[0])-1 != len(expected):
            errs.append(f"{doc_label}: missing/duplicate table or rows: {header}")
            return
        for row, exp in zip(matches[0][1:],expected):
            if row[:len(exp)] != exp:
                errs.append(f"{doc_label}: {header} mismatch {row[:len(exp)]} expected {exp}")

    names = {"base":"基准 (10/15)", "zero":"零成本 (0/0)", "low":"低成本 (5/8)", "high":"高成本 (20/30)"}
    eq = "FIVESHOCKEQ"
    def raw(scope):
        return "FIVE_SHOCK_EQ" if scope == eq else "SLOW_DELIVERY" if scope == "SLOWDELIVERY" else "BASE"
    lead_rows = []
    for cid, scope in [("base",eq),("base","BASE"),("base","SLOWDELIVERY"),("zero",eq),("low",eq),("high",eq)]:
        v = fee["lead_scan_0_500"][cid][raw(scope)]
        start = v["sustained_m_gt_r_start_bps"]
        fst = v["first_m_gt_r_bps"]
        sl = "五情景等权 (600)" if scope == eq else f"{scope} (120)"
        label = "> 500（未反超）" if fst is None else str(fst)
        if cid=="base" and scope==eq:
            label += "（300 回落）"
        lead_rows.append([names[cid], sl, f"{v['r_breakeven_bps']} / {v['m_breakeven_bps']}", label,
                          f"{start}–500" if start is not None else "无（500 内未反超）",
                          " / ".join(f"{v['at_301'][k+'_per_world_fen']:+.3f}" for k in ("r","m","diff"))])
    check_table("首次严格高于", lead_rows)
    scale_rows = []
    for cid, scope, rate in ([("base",eq,x) for x in (0,100,300,500)] +
         [("base","BASE",100),("base","SLOWDELIVERY",100),("zero",eq,100),("low",eq,100),("high",eq,100)]):
        arms = [fee["grid"][cid][raw(scope)][arm][str(rate)] for arm in ("REF_B2_S2","MW_B4_S4")]
        line = [names[cid], "五情景等权" if scope==eq else scope, f"{rate} bps"]
        line.extend(f"{a['contribution_fen']/a['n_worlds']:+.3f}" for a in arms)
        for a in arms:
            w = a["seller_worse_vs_n"]
            line.append(" → ".join(f"{100*w[key]/w['den']:.2f}%" for key in ("before_num","after_num")))
        for key in ("worlds_needed","settled_trades_needed"):
            values = [a["fixed_cost_coverage"]["monthly_lean"][key] for a in arms]
            line.append(" / ".join(f"{v:,}" if v is not None else "不可行" for v in values))
        scale_rows.append(line)
    check_table("覆盖 100,000 分固成", scale_rows)
    boot = []
    for rate in (100,300,301):
        v = fee["m_minus_r_bootstrap_10k"][str(rate)]
        boot.append([f"{rate} bps ({rate/100:.2f}%)", f"{v['mean']:+.3f}",
                    "[" + ", ".join(f"{x:+.3f}" for x in v["ci95"]) + "]", " / ".join(map(str, v["wtl"]))])
    check_table("种子胜/平/负",boot)
    terms = []
    for h in (3,5,9):
        part = [r for r in lp_rows if int(r["entry_term_s"]) == h*3600]
        def count(key):
            return sum(int(r[key]) for r in part)
        def contribution(side):
            return sum(int(r[side+"_paid_fen"])//100 for r in part)-10*count(side+"_settled")-15*count(side+"_failed")
        terms.append([f"{h} 小时", f"{len(part):,}", f"{count('r_settled'):,}", f"{count('m_settled'):,}",
          f"{count('m_welfare_fen')-count('r_welfare_fen'):+,}", f"{contribution('m')-contribution('r'):+,}"])
    check_table("入场期限",terms)


def _check_markdown_links(repo_root: Path, errs: list[str], allow_missing_screenshot: bool = False) -> None:
    link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
    for rel_doc in DOCS_TO_CHECK_LINKS:
        doc_path = repo_root / rel_doc
        if not doc_path.exists():
            errs.append(f"Missing expected doc: {rel_doc}")
            continue
        text = doc_path.read_text(encoding="utf-8")
        if "file:///" in text:
            errs.append(f"Forbidden file:/// link found in {rel_doc}")
        if "/home/" in text:
            errs.append(f"Forbidden machine absolute path '/home/' found in {rel_doc}")
        for m in link_re.finditer(text):
            target = m.group(1).strip().split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (doc_path.parent / target).resolve()
            if not resolved.exists():
                if allow_missing_screenshot and target.endswith("v05_browser_desktop_workbench.png"):
                    continue
                errs.append(f"Broken relative link in {rel_doc}: {target}")


def _run_negative_tamper_tests(pub_dir: Path, readme_path: Path, errs: list[str]) -> list[str]:
    passed: list[str] = []

    def copy_pub(td: str) -> Path:
        dst = Path(td) / "public"
        shutil.copytree(pub_dir, dst)
        return dst

    # T1: alter 1 row settled_paid_fen + re-sign
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        with csv_p.open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        for r in rows:
            if r["arm_id"] == "MW_B4_S4" and int(r["settled_paid_fen"]) > 0:
                r["settled_paid_fen"] = str(int(r["settled_paid_fen"]) + 1)
                break
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        if _run_recompute(p).returncode == 0:
            errs.append("T1 FAILED: 1-row settled_paid_fen tamper + re-sign was NOT rejected")
        else:
            passed.append("T1_amount_row_rejected")

    # T2: delete SLOW_DELIVERY shock + re-sign
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        with csv_p.open(encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r["shock_name"] != "SLOW_DELIVERY"]
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        if _run_recompute(p).returncode == 0:
            errs.append("T2 FAILED: deleting SLOW_DELIVERY + re-sign was NOT rejected")
        else:
            passed.append("T2_delete_shock_rejected")

    # T3: duplicate PK row + re-sign
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        with csv_p.open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        rows.append(dict(rows[0]))
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        if _run_recompute(p).returncode == 0:
            errs.append("T3 FAILED: duplicate PK + re-sign was NOT rejected")
        else:
            passed.append("T3_duplicate_pk_rejected")

    # T4: set failed_paid_fen > 0 + re-sign
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        with csv_p.open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        rows[1]["failed_paid_fen"] = "500"
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        if _run_recompute(p).returncode == 0:
            errs.append("T4 FAILED: failed_paid_fen > 0 + re-sign was NOT rejected")
        else:
            passed.append("T4_failed_paid_nonzero_rejected")

    # T5: mix SYNTHETIC_FIXTURE into formal survey import
    with tempfile.TemporaryDirectory() as td:
        with (REPO_ROOT / "survey_v05" / "synthetic_fixture.csv").open(encoding="utf-8") as sf:
            syn_rows = list(csv.DictReader(sf))
        real_row = dict(syn_rows[0])
        real_row["data_source"] = "REAL_CLASSROOM_BATCH"
        real_row["participant_code"] = "P-REAL01"
        mixed_csv = Path(td) / "mixed.csv"
        with mixed_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(real_row.keys()))
            w.writeheader()
            w.writerow(real_row)
            w.writerow(syn_rows[1])
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "analyze_v05_survey.py"), "--input", str(mixed_csv), "--out-dir", str(Path(td) / "out")],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            errs.append("T5 FAILED: mixed SYNTHETIC_FIXTURE survey import was NOT rejected")
        else:
            passed.append("T5_mixed_synthetic_survey_rejected")

    # T6: tamper BASE/4001/REF_B2_S2/ws_01 seller net_utility_fen 200 -> 10200 + re-sign SHA256SUMS!
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        scsv = p / "group_c_seller_vs_n.csv"
        with scsv.open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        hit = False
        for r in rows:
            if r["shock_name"] == "BASE" and r["master_seed"] == "4001" and r["arm_id"] == "REF_B2_S2" and r["seller_id"] == "ws_01":
                assert int(r["net_utility_fen"]) == 200, f"Unexpected baseline ws_01 utility: {r['net_utility_fen']}"
                r["net_utility_fen"] = "10200"
                hit = True
                break
        assert hit, "BASE/4001/REF_B2_S2/ws_01 not found"
        with scsv.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        if _run_recompute(p).returncode == 0:
            errs.append("T6 FAILED: BASE/4001/REF_B2_S2/ws_01 200->10200 + re-sign was NOT rejected")
        else:
            passed.append("T6_seller_ws01_200_to_10200_rejected")

    # T7: misclassify 1 lot pair_group in group_c_lot_pairs.csv + re-sign SHA256SUMS!
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        lcsv = p / "group_c_lot_pairs.csv"
        with lcsv.open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        rows[0]["pair_group"] = "neither_settled" if rows[0]["pair_group"] != "neither_settled" else "both_settled"
        with lcsv.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        if _run_recompute(p).returncode == 0:
            errs.append("T7 FAILED: misclassified pair_group + re-sign was NOT rejected")
        else:
            passed.append("T7_lot_pair_misclass_rejected")

    # T8: alter fixed-cost coverage threshold in business_v05_summary.json + re-sign SHA256SUMS!
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        sp = p / "business_v05_summary.json"
        summ = json.loads(sp.read_text(encoding="utf-8"))
        cov = summ["fee_stress_test"]["grid"]["base"]["FIVE_SHOCK_EQ"]["REF_B2_S2"]["100"]["fixed_cost_coverage"]["monthly_lean"]
        cov["worlds_needed"] = int(cov["worlds_needed"]) + 1
        sp.write_text(json.dumps(summ, ensure_ascii=False, indent=2), encoding="utf-8")
        _resign_sha256(p)
        if _run_recompute(p).returncode == 0:
            errs.append("T8 FAILED: altered fixed-cost worlds_needed + re-sign was NOT rejected")
        else:
            passed.append("T8_fixed_cost_threshold_rejected")

    # T9: corrupt a number inside README table cell while pasting the correct number into a footnote & HTML comment!
    with tempfile.TemporaryDirectory() as td:
        bad_md = Path(td) / "README_corrupt.md"
        orig = readme_path.read_text(encoding="utf-8")
        assert "-10,031" in orig, "README.md missing -10,031 for T9 tamper test"
        tampered = orig.replace("-10,031", "-99,999") + "\n[^spoof]: -10,031\n<!-- -10,031 -->\n"
        bad_md.write_text(tampered, encoding="utf-8")
        doc_errs: list[str] = []
        verify_structured_doc_tables(bad_md, pub_dir, doc_errs, doc_label="README_corrupt.md")
        if not doc_errs:
            errs.append("T9 FAILED: footnote-spoofed corrupted README table was NOT rejected")
        else:
            passed.append("T9_footnote_spoofed_table_rejected")

    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent verifier for TokenX v0.5.2 deliverables.")
    parser.add_argument("--public-dir", type=Path, default=REPO_ROOT / "evidence_v05" / "public")
    parser.add_argument("--site-dir", type=Path, default=REPO_ROOT / "site")
    parser.add_argument("--offline-dir", type=Path, default=REPO_ROOT / "offline")
    parser.add_argument("--readme", type=Path, default=REPO_ROOT / "README.md")
    parser.add_argument("--allow-missing-screenshot", action="store_true", default=False)
    parser.add_argument("--verified-live-url", type=str, default="", help="Optional verified live GitHub Pages URL allowed to be marked live.")
    parser.add_argument("--check-live-url", type=str, default="", help="Explicit online check: runs tests/browser/check_live_pages.mjs against URL.")
    args = parser.parse_args()

    if args.check_live_url:
        res = subprocess.run(
            ["node", str(REPO_ROOT / "tests" / "browser" / "check_live_pages.mjs"), args.check_live_url],
            check=False,
        )
        return res.returncode

    errs: list[str] = []

    # 1. Engine version & fingerprint & clean DB check
    if ENGINE_VERSION != EXPECTED_ENGINE_VERSION:
        errs.append(f"ENGINE_VERSION changed: {ENGINE_VERSION} != {EXPECTED_ENGINE_VERSION}")
    fp = compute_code_fingerprint()
    if fp != EXPECTED_CODE_FINGERPRINT:
        errs.append(f"code_fingerprint drifted: {fp} != {EXPECTED_CODE_FINGERPRINT}")
    if (REPO_ROOT / "data" / "c2c" / "tokenx_c2c.db").exists():
        errs.append("Default runtime DB data/c2c/tokenx_c2c.db MUST NOT exist!")

    # 2. Zero-dependency stdlib recompute script
    rec = _run_recompute(args.public_dir)
    if rec.returncode != 0:
        errs.append(f"recompute_v05_public.py failed: {rec.stderr.strip()}")

    # 3. Independent C++20 re-execution of 14 boundary cases
    grid = json.loads((args.public_dir / "exchange_grid.json").read_text(encoding="utf-8"))
    if grid.get("code_fingerprint") != EXPECTED_CODE_FINGERPRINT:
        errs.append("exchange_grid.json code_fingerprint mismatch")
    repro_ok = 0
    for cid in BOUNDARY_CASES:
        with contextlib.redirect_stdout(io.StringIO()):
            rc = demo_builder._repro_single_case(cid, args.public_dir / "exchange_grid.json")
        if rc != 0:
            errs.append(f"Boundary case mismatch on real C++20 re-execution: {cid}")
        else:
            repro_ok += 1

    # 4. Cross-artifact consistency (site bundle, offline HTML hygiene, structured doc tables & links)
    bundle = json.loads((args.site_dir / "data" / "bundle.json").read_text(encoding="utf-8"))
    if bundle["exchange_grid"] != grid:
        errs.append("site/data/bundle.json exchange_grid differs from evidence_v05/public/exchange_grid.json")
    if not (args.site_dir / ".nojekyll").exists() or not (args.site_dir / "assets" / "calculator.js").exists():
        errs.append("site/ missing .nojekyll or assets/calculator.js")
    for offline_name in ("tokenx_v05_offline.html", "tokenx_v05_survey.html"):
        op = args.offline_dir / offline_name
        if not op.exists():
            errs.append(f"Missing offline HTML: {op}")
            continue
        html = op.read_text(encoding="utf-8")
        if re.search(r"https?://(cdn|unpkg|jsdelivr|fonts\.googleapis)", html):
            errs.append(f"External CDN found in {offline_name}")
        if "127.0.0.1" in html or "/home/" in html:
            errs.append(f"Local API or machine path leaked into {offline_name}")
        if offline_name == "tokenx_v05_offline.html":
            if "window.__TOKENX_V05_BUNDLE__" not in html or "TokenXCalculator" not in html:
                errs.append("Offline main HTML missing inlined bundle or TokenXCalculator")

    # Structured table checks on README.md & docs/BUSINESS_V05_ZH.md (immune to footnote spoofing!)
    verify_structured_doc_tables(args.readme, args.public_dir, errs, doc_label="README.md")
    verify_structured_doc_tables(REPO_ROOT / "docs" / "BUSINESS_V05_ZH.md", args.public_dir, errs, doc_label="docs/BUSINESS_V05_ZH.md")

    # Rebuild both targets in isolation. A fresh build must match every published byte.
    with tempfile.TemporaryDirectory() as td:
        fresh = Path(td)
        build_v05_site.build_site(args.public_dir, fresh/"site", fresh/"offline")
        def artifacts(directory):
            return {str(f.relative_to(directory)): f.read_bytes() for f in directory.rglob("*") if f.is_file()}
        for key, actual in (("site",args.site_dir), ("offline",args.offline_dir)):
            if artifacts(actual) != artifacts(fresh/key):
                errs.append(f"{key} differs from clean build. Run make demo-build.")

    # Offline audit of recorded URL and build only. --check-live-url runs the actual browser check.
    readme_text = args.readme.read_text(encoding="utf-8")
    urls = re.findall(r"\[[^\]]+\]\((https://[a-zA-Z0-9_-]+\.github\.io/TokenX/[^\s)]*)\)", readme_text)
    receipt = REPO_ROOT/"docs"/"pages_deployment.json"
    published = json.loads(receipt.read_text(encoding="utf-8")) if receipt.is_file() else {}
    allowed_url = args.verified_live_url or published.get("url","")
    if urls and (not allowed_url or any(url.split("#")[0] != allowed_url for url in urls)):
        errs.append("README Pages URL does not match the verified deployment URL.")
    if urls and not args.verified_live_url and published.get("build_marker") != bundle["build_marker"]:
        errs.append("Deployment record does not match current build.")

    _check_markdown_links(REPO_ROOT, errs, allow_missing_screenshot=args.allow_missing_screenshot)

    # 5. Mandatory 9 negative tamper tests
    tampers = _run_negative_tamper_tests(args.public_dir, args.readme, errs)

    if errs:
        print(json.dumps({"ok": False, "errors": errs}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "ok": True,
                "engine_version": ENGINE_VERSION,
                "code_fingerprint": fp,
                "build_marker": bundle.get("build_marker"),
                "boundary_cases_reexecuted": repro_ok,
                "negative_tamper_tests_passed": tampers,
                "default_db_absent": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
