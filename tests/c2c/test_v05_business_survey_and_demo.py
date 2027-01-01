"""TokenX v0.5 automated verification tests: business stress test, survey isolation, demo grid & tamper guards."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import analyze_v05_survey as survey_mod
from tokenx.c2c.sim.accounting import ENGINE_VERSION
from tokenx.c2c.sim.experiment import compute_code_fingerprint


class TokenXv05IntegrityTests(unittest.TestCase):
    def test_v042_engine_and_fingerprint_preserved(self) -> None:
        self.assertEqual(ENGINE_VERSION, "0.4.2")
        self.assertEqual(
            compute_code_fingerprint(),
            "195ab597021339a3887101c4104610534de84449db433a8e62e407f998d9172c",
        )
        self.assertFalse((REPO_ROOT / "data" / "c2c" / "tokenx_c2c.db").exists())

    def test_public_evidence_stdlib_recompute_passes(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = ""
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / "evidence_v05" / "public" / "recompute_v05_public.py")],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("R=+41.840/world", res.stdout)
        self.assertIn("M=+12.645/world", res.stdout)
        self.assertIn("M SLOW=-69.600 (min=151bps)", res.stdout)
        self.assertIn("G1 1h zero-window timeouts=64", res.stdout)

    def test_exchange_grid_critical_boundaries(self) -> None:
        grid_p = REPO_ROOT / "evidence_v05" / "public" / "exchange_grid.json"
        grid = json.loads(grid_p.read_text(encoding="utf-8"))
        self.assertGreaterEqual(grid["case_count"], 55)

        hero_a = grid["cases"]["WT_175000_T17_A15_B11"]
        self.assertTrue(hero_a["submit"]["matched"])
        self.assertEqual(hero_a["submit"]["match"]["alias"], "ORD-A")
        self.assertEqual(hero_a["submit"]["match"]["locked_price_fen"], 1500)
        self.assertEqual(hero_a["submit"]["match"]["effective_remaining_s"], 14400)
        self.assertEqual(hero_a["submit"]["wallets"]["buyer_chen"]["available_fen"], 2500)
        self.assertEqual(hero_a["submit"]["wallets"]["buyer_chen"]["pending_settlement_frozen_fen"], 1500)
        self.assertEqual(hero_a["branches"]["at_D_still_pending"]["settlement_status"], "PENDING")
        self.assertEqual(hero_a["branches"]["timeout_at_D_plus_1"]["settlement_status"], "TIMEOUT")
        self.assertEqual(hero_a["branches"]["timeout_at_D_plus_1"]["wallets"]["buyer_chen"]["available_fen"], 4000)

        hero_b = grid["cases"]["WT_175001_T17_A15_B11"]
        self.assertTrue(hero_b["submit"]["matched"])
        self.assertEqual(hero_b["submit"]["match"]["alias"], "ORD-B")
        self.assertEqual(hero_b["submit"]["match"]["locked_price_fen"], 1100)
        self.assertEqual(hero_b["submit"]["match"]["effective_remaining_s"], 7200)
        cand_a = [x for x in hero_b["preview"]["candidates"] if x["alias"] == "ORD-A"][0]
        self.assertEqual(cand_a["effective_remaining_s"], 14399)
        self.assertEqual(cand_a["effective_bid_fen"], 1200)
        self.assertFalse(cand_a["eligible"])

        passive = grid["cases"]["BP_175000_2200_A15"]
        self.assertEqual(passive["submit"]["match"]["locked_price_fen"], 1700)
        self.assertEqual(passive["submit"]["match"]["refunded_reserve_fen"], 700)
        self.assertEqual(passive["submit"]["wallets"]["buyer_chen"]["available_fen"], 2300)

        unmatched = grid["cases"]["WT_180001_T17_A15_B11"]
        self.assertFalse(unmatched["submit"]["matched"])
        self.assertEqual(unmatched["submit"]["wallets"]["buyer_chen"]["open_bid_frozen_fen"], 2400)
        self.assertEqual(unmatched["branches"]["cancel_resting"]["wallets"]["buyer_chen"]["available_fen"], 4000)

    def test_survey_empty_synthetic_rejection_and_one_role_overlap_bound(self) -> None:
        # 1. Empty input reports NO_PRIMARY_DATA and zero fake charts
        empty = survey_mod.analyze_survey([], allow_synthetic=False)
        self.assertEqual(empty["status"], "NO_PRIMARY_DATA")
        self.assertEqual(empty["valid_participant_count"], 0)
        self.assertFalse(empty["charts_generated"])

        # 2. Formal run strictly rejects SYNTHETIC_FIXTURE
        syn_path = REPO_ROOT / "survey_v05" / "synthetic_fixture.csv"
        with self.assertRaises(survey_mod.SurveyValidationError):
            survey_mod.analyze_survey([syn_path], allow_synthetic=False)

        # 3. Isolated synthetic run verifies dedup, consent exclusion, non-monotonic preservation & 1-role overlap bound
        res = survey_mod.analyze_survey([syn_path], allow_synthetic=True, fee_bps=100)
        self.assertEqual(res["status"], "SYNTHETIC_TEST_ONLY")
        self.assertEqual(res["no_consent_excluded_count"], 1)  # SYN-007 consent=0
        self.assertEqual(res["valid_participant_count"], 6)
        self.assertEqual(res["capped_plan_user_count"], 5)
        self.assertEqual(res["non_capped_user_count"], 1)  # SYN-006
        # SYN-005 has 2h=15, 4h=12, 8h=20 -> non-monotonic MUST be preserved untouched
        self.assertEqual(res["non_monotonic_preserved"]["buyer_wtp_non_monotonic_count"], 1)
        # Verify 1-role-max zero self-trade upper bound at 4h price=14 CNY among 4 weekly users:
        # SYN-001 (buy 16>=14, sell net 13.86>=12 -> BOTH), SYN-002 (sell net 13.86>=10 -> S_ONLY),
        # SYN-003 (buy 18>=14 -> B_ONLY), SYN-005 (buy 12<14, sell net 13.86>=13 -> S_ONLY)
        # B_only=1, S_only=2, Both=1 -> max_pairs = min(2, 3, 4//2) = 2 (each person <= 1 role!)
        row_14 = [x for x in res["hypothetical_overlap_weekly_all"]["4h"] if x["price_cny"] == 14][0]
        self.assertEqual(row_14["buyer_only_count"], 1)
        self.assertEqual(row_14["seller_only_count"], 2)
        self.assertEqual(row_14["dual_eligible_count"], 1)
        self.assertEqual(row_14["max_hypothetical_pairs_upper_bound"], 2)

        # 4. Mixed real + SYNTHETIC_FIXTURE strictly rejected even with allow_synthetic=True
        with tempfile.TemporaryDirectory() as td:
            with syn_path.open(encoding="utf-8", newline="") as sf:
                rows = list(csv.DictReader(sf))
            r0 = dict(rows[0])
            r0["data_source"] = "REAL_DATA"
            mixed = Path(td) / "mixed.csv"
            with mixed.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(r0.keys()))
                w.writeheader()
                w.writerow(r0)
                w.writerow(rows[1])
            with self.assertRaises(survey_mod.SurveyValidationError):
                survey_mod.analyze_survey([mixed], allow_synthetic=True)

    def test_v051_calculator_unit_tests(self) -> None:
        res = subprocess.run(
            ["node", str(REPO_ROOT / "tests" / "c2c" / "test_v051_calculator.mjs")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("All 9 v0.5.1 calculator tests passed!", res.stdout)

    def test_verify_v05_tamper_suite(self) -> None:
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "verify_v05.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["negative_tamper_tests_passed"]), 9)
        self.assertGreaterEqual(payload["boundary_cases_reexecuted"], 14)


if __name__ == "__main__":
    unittest.main()
