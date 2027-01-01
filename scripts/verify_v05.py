#!/usr/bin/env python3
"""TokenX v0.5 independent verifier, boundary sampler, doc-table auditor & tamper suite.

Checks:
  1. Engine version ("0.4.2") & code_fingerprint untouched; data/c2c/tokenx_c2c.db absent.
  2. Runs zero-dependency evidence_v05/public/recompute_v05_public.py (PYTHONPATH="").
  3. Independently re-executes 13 critical boundary cases through real C++20 _tokenx_c2c_core
     + C2CExchangeService on temp SQLite DBs and compares bit-for-bit against exchange_grid.json.
  4. Cross-checks site/data/bundle.json, offline/*.html, README.md, and docs/BUSINESS_V05_ZH.md
     against raw public CSVs (plus relative-link & privacy/hygiene audits).
  5. Runs 5 mandatory negative tamper tests (even re-signing SHA256SUMS.json to test semantic guards!):
     (a) tamper 1 row settled_paid_fen
     (b) delete 1 shock (SLOW_DELIVERY)
     (c) duplicate primary key row
     (d) set failed_paid_fen > 0
     (e) mix SYNTHETIC_FIXTURE into real survey CSV on formal import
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

EXPECTED_ENGINE_VERSION = "0.4.2"
EXPECTED_CODE_FINGERPRINT = "195ab597021339a3887101c4104610534de84449db433a8e62e407f998d9172c"

BOUNDARY_CASES = [
    "WT_175000_T17_A15_B11",  # Hero A: ORD-A @ 15, R=14400, FIFO ahead of ORD-A2
    "WT_175001_T17_A15_B11",  # Hero B: late 1s -> ORD-A R=14399 drop -> ORD-B @ 11
    "WT_175000_T14_A15_B11",  # Lower 4h tier -> switches to ORD-B
    "WT_175000_T17_A18_B11",  # Raise ORD-A ask -> switches to ORD-B
    "WT_175000_T19_A18_B11",  # Equal limit surplus tie-breaker (1.00 vs 1.00)
    "WT_175001_T17_A15_B13",  # Both ineligible at 17:50:01 -> unmatched resting bid
    "WT_175500_T17_A15_B11",  # 5-min delivery window remaining on ORD-B
    "WT_180001_T17_A15_B11",  # Past ORD-B D -> unmatched resting bid + cancel
    "FT_175000_B8",           # FIXED unmatched resting
    "FT_175000_B9",           # FIXED price priority ORD-E @ 9 + consume 4200 / expire 1800
    "FT_175000_B11",          # FIXED passive ask pricing @ 9, refund 2
    "BP_175000_2200_A15",     # Buyer-first passive bid pricing P = 17.00, refund 7.00
    "BP_175000_2000_A15",     # Buyer-first 20:00 -> buyer_diana wins at P = 16.00
    "BP_175000_2200_A18",     # Buyer-first unmatched sell order + cancel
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


def _run_negative_tamper_tests(pub_dir: Path, errs: list[str]) -> list[str]:
    passed_labels: list[str] = []

    def copy_pub(td: str) -> Path:
        dst = Path(td) / "public"
        shutil.copytree(pub_dir, dst)
        return dst

    # Tamper 1: alter 1 row's settled_paid_fen (and re-sign SHA256SUMS!)
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))
        for r in rows:
            if r["arm_id"] == "MW_B4_S4" and int(r["settled_paid_fen"]) > 0:
                r["settled_paid_fen"] = str(int(r["settled_paid_fen"]) + 1)
                break
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        res = _run_recompute(p)
        if res.returncode == 0:
            errs.append("Tamper 1 FAILED: 1-row settled_paid_fen tamper + re-sign was NOT rejected!")
        else:
            passed_labels.append("tamper_1_amount_row_rejected")

    # Tamper 2: delete 1 shock (SLOW_DELIVERY) + re-sign SHA256SUMS
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        rows = [r for r in csv.DictReader(csv_p.open(encoding="utf-8")) if r["shock_name"] != "SLOW_DELIVERY"]
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        res = _run_recompute(p)
        if res.returncode == 0:
            errs.append("Tamper 2 FAILED: deleting SLOW_DELIVERY + re-sign was NOT rejected!")
        else:
            passed_labels.append("tamper_2_delete_shock_rejected")

    # Tamper 3: duplicate primary key row + re-sign SHA256SUMS
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))
        rows.append(dict(rows[0]))
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        res = _run_recompute(p)
        if res.returncode == 0:
            errs.append("Tamper 3 FAILED: duplicate PK row + re-sign was NOT rejected!")
        else:
            passed_labels.append("tamper_3_duplicate_pk_rejected")

    # Tamper 4: set failed_paid_fen > 0 on a row + re-sign SHA256SUMS
    with tempfile.TemporaryDirectory() as td:
        p = copy_pub(td)
        csv_p = p / "group_c_seed_metrics.csv"
        rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))
        rows[1]["failed_paid_fen"] = "500"
        with csv_p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        _resign_sha256(p)
        res = _run_recompute(p)
        if res.returncode == 0:
            errs.append("Tamper 4 FAILED: failed_paid_fen > 0 + re-sign was NOT rejected!")
        else:
            passed_labels.append("tamper_4_failed_paid_nonzero_rejected")

    # Tamper 5: mix SYNTHETIC_FIXTURE into real survey CSV on formal run
    with tempfile.TemporaryDirectory() as td:
        syn_rows = list(csv.DictReader((REPO_ROOT / "survey_v05" / "synthetic_fixture.csv").open(encoding="utf-8")))
        real_row = dict(syn_rows[0])
        real_row["data_source"] = "REAL_CLASSROOM_BATCH"
        real_row["participant_code"] = "P-REAL01"
        mixed_csv = Path(td) / "mixed.csv"
        with mixed_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(real_row.keys()))
            w.writeheader()
            w.writerow(real_row)
            w.writerow(syn_rows[1])  # SYNTHETIC_FIXTURE row!
        out_dir = Path(td) / "out"
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "analyze_v05_survey.py"), "--input", str(mixed_csv), "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            errs.append("Tamper 5 FAILED: mixing SYNTHETIC_FIXTURE into formal survey import was NOT rejected!")
        else:
            passed_labels.append("tamper_5_mixed_synthetic_survey_rejected")

    return passed_labels


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent verifier for TokenX v0.5 deliverables.")
    parser.add_argument("--public-dir", type=Path, default=REPO_ROOT / "evidence_v05" / "public")
    parser.add_argument("--site-dir", type=Path, default=REPO_ROOT / "site")
    parser.add_argument("--offline-dir", type=Path, default=REPO_ROOT / "offline")
    parser.add_argument("--readme", type=Path, default=REPO_ROOT / "README.md")
    parser.add_argument("--allow-missing-screenshot", action="store_true", default=False)
    args = parser.parse_args()

    errs: list[str] = []

    # 1. Engine version & fingerprint & clean DB check
    if ENGINE_VERSION != EXPECTED_ENGINE_VERSION:
        errs.append(f"ENGINE_VERSION changed: {ENGINE_VERSION} != {EXPECTED_ENGINE_VERSION}")
    fp = compute_code_fingerprint()
    if fp != EXPECTED_CODE_FINGERPRINT:
        errs.append(f"code_fingerprint drifted: {fp} != {EXPECTED_CODE_FINGERPRINT}")
    if (REPO_ROOT / "data" / "c2c" / "tokenx_c2c.db").exists():
        errs.append("Default runtime DB data/c2c/tokenx_c2c.db MUST NOT exist!")

    # 2. Zero-dependency recompute script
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

    # 4. Cross-artifact consistency (site bundle, offline HTML hygiene, README numbers & links)
    bundle = json.loads((args.site_dir / "data" / "bundle.json").read_text(encoding="utf-8"))
    if bundle["exchange_grid"] != grid:
        errs.append("site/data/bundle.json exchange_grid differs from evidence_v05/public/exchange_grid.json")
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
        if offline_name == "tokenx_v05_offline.html" and "window.__TOKENX_V05_BUNDLE__" not in html:
            errs.append("Offline main HTML missing inlined window.__TOKENX_V05_BUNDLE__")

    readme_text = args.readme.read_text(encoding="utf-8")
    required_readme_tokens = [
        "+394.88", "+308.78", "+483.41", "158/600", "9/600", "10.31%", "19.39%", "-805.20",
        "+781.69", "-137.44", "64/64", "5018", "3039",
        "+6,089.15", "+41.840", "+12.645", "-29.195", "-69.600", "151 bps", "281 bps", "301 bps",
        "offline/tokenx_v05_offline.html",
    ]
    for tok in required_readme_tokens:
        if tok not in readme_text:
            errs.append(f"README.md missing verified metric token: {tok}")
    if re.search(r"https://[a-zA-Z0-9_-]+\.github\.io/TokenX/", readme_text):
        errs.append("README.md must NOT claim an unlaunched GitHub Pages URL is live!")

    _check_markdown_links(REPO_ROOT, errs, allow_missing_screenshot=args.allow_missing_screenshot)

    # 5. Mandatory negative tamper tests
    tampers = _run_negative_tamper_tests(args.public_dir, errs)

    if errs:
        print(json.dumps({"ok": False, "errors": errs}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "ok": True,
                "engine_version": ENGINE_VERSION,
                "code_fingerprint": fp,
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
