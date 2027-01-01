"""Report and evidence regressions for the classroom release, using temporary copies only."""
import csv
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "evidence_v05/public"
sys.path.insert(0, str(ROOT/"scripts"))
import analyze_v05_survey as survey
import verify_v05 as audit


class TestRelease(unittest.TestCase):
    def test_pair_price_and_survey_file(self):
        with self.assertRaises(survey.SurveyValidationError):
            survey.analyze_survey([ROOT/"does-not-exist.csv"])
        rows = [{"_parsed": {"buyer_wtp_4h": ("AMOUNT", 13), "seller_wta_4h": ("REFUSE", None)}},
                {"_parsed": {"buyer_wtp_4h": ("REFUSE", None), "seller_wta_4h": ("AMOUNT", 12)}}]
        curve = survey._compute_overlap_curve(rows,horizon="4h")
        viable = [r for r in curve if r["max_hypothetical_pairs_upper_bound"]]
        self.assertEqual([(x["price_cny"], x["seller_net_cny"]) for x in viable], [(13, 12.87)])

    def test_wrong_cells_with_correct_digits_elsewhere(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, source, wrong in [
                ("README.md", "| `4,414` |", "| `14,414` |"),
                ("README.md", "`15,912.95`", "`115,912.95`"),
                ("docs/BUSINESS_V05_ZH.md", "`241`", "`265`"),
                ("docs/BUSINESS_V05_ZH.md", "`13,432`", "`12,844`"),
                ("docs/BUSINESS_V05_ZH.md", "[-7.452, +8.907]", "[-7.452, +9.907]"),
                ("docs/BUSINESS_V05_ZH.md", "+3,234,246", "+3,234,245"),
            ]:
                with self.subTest(incorrect=wrong):
                    md = (ROOT/name).read_text(encoding="utf-8")
                    self.assertIn(source, md)
                    target = Path(folder)/"audit.md"
                    target.write_text(md.replace(source,wrong)+"\n"+source+"\n",encoding="utf-8")
                    errors = []
                    audit.verify_structured_doc_tables(target,PUBLIC,errors,doc_label=name)
                    self.assertTrue(errors)

    def test_resigned_fee_scan_and_term(self):
        for key in ("scan", "term"):
            with tempfile.TemporaryDirectory() as folder, self.subTest(key=key):
                dest = Path(folder)/"public"
                shutil.copytree(PUBLIC,dest)
                if key=="scan":
                    path = dest/"business_v05_summary.json"
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["fee_stress_test"]["lead_scan_0_500"]["base"]["BASE"]["first_m_gt_r_bps"] = 265
                    path.write_text(json.dumps(data),encoding="utf-8")
                else:
                    path = dest/"group_c_lot_pairs.csv"
                    with path.open(encoding="utf-8",newline="") as f:
                        data = list(csv.DictReader(f))
                    row = next(r for r in data if r["entry_term_s"]=="10800" and r["pair_group"]=="m_only_settled")
                    row["entry_term_s"]="18000"
                    with path.open("w",encoding="utf-8",newline="") as f:
                        writer = csv.DictWriter(f,fieldnames=list(data[0]))
                        writer.writeheader()
                        writer.writerows(data)
                audit._resign_sha256(dest)
                proc = audit._run_recompute(dest)
                self.assertNotEqual(proc.returncode,0)
                self.assertIn("Lead scan" if key=="scan" else "lot type or term",proc.stdout+proc.stderr)
