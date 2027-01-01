"""v0.4.2 Section 1.4 negative tests: Strict independent verifier MUST catch EVERY gap from Section 1.4 table:
- shock_windows.csv SELLER_RETURN__s7__MW_B4_S4 affected_agents/IN_SHOCK:
  affected_exposure_json.has_unsold_listable_lot_at_shock_count -> 999,
  true_repricing_testable False -> True,
  delivery_failed 0 -> 999,
  PLUS synchronized progress.json + record_integrity_digest refresh!
- summary.json deleting market_wide_by_shock
- report.md changing comparison mean (+400.00 -> +99999.75) AND stuffing real value into a footnote!
- Suite doc tampers: Group B interaction (-161.30 -> +99999.75), Group D D3 grid (+644.25 -> -12345.67),
  Group C primary W/T/L (78/29/13 -> 98/9/13), median (+362.10 -> -888.88), 99% CI ([+282.51,+512.43] -> [-198.66,+566.66])
- Research JSON / trajectories / freeze snapshot / suite manifest tampers!
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.sim.experiment import _compute_record_integrity_digest, run_backtest_batch

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_verifier(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**dict(os.environ), "PYTHONPATH": str(REPO_ROOT / "src")}
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "verify_backtests.py"), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _rewrite_csv(path: Path, mutate_fn) -> None:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    mutate_fn(rows)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")


class TestV042VerifierNegative(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._td = tempfile.TemporaryDirectory(prefix="tx_v042_verneg_")
        cls.root = Path(cls._td.name)
        cls.clean_dir = cls.root / "dyn_clean"
        run_backtest_batch(
            batch_id="v042-verneg-clean",
            mode="dynamic_quick",
            market_mode="DYNAMIC",
            out_dir=cls.clean_dir,
            preset="demo",
            shocks=["BASE", "SELLER_RETURN"],
            seeds=[7],
            experiments=["dynamic_17"],
            max_workers=2,
            resume=False,
            bootstrap_resamples=200,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._td.cleanup()

    def _clone(self, name: str) -> Path:
        dst = self.root / name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(self.clean_dir, dst)
        return dst

    def test_0_clean_v042_batch_passes_strict_verifier(self) -> None:
        res = _run_verifier("--single-batch", str(self.clean_dir))
        self.assertEqual(res.returncode, 0, f"Clean v0.4.2 batch must pass: {res.stdout} {res.stderr}")

    def test_1_shock_windows_exposure_999_true_repricing_and_delivery_failed_plus_synced_digest(self) -> None:
        """Section 1.4 row 1: SELLER_RETURN__s7__MW_B4_S4 affected_agents/IN_SHOCK exposure=999, true_repricing=True, delivery_failed=999 (incl. synced progress digest!)."""
        target_rk = "SELLER_RETURN__s7__MW_B4_S4"

        # (a) affected_exposure_json.has_unsold_listable_lot_at_shock_count -> 999
        d1 = self._clone("sw_exp_999")
        def _mut_exp(rows):
            for r in rows:
                if r["run_key"] == target_rk and r["scope"] == "affected_agents" and r["phase"] == "IN_SHOCK":
                    obj = json.loads(r["affected_exposure_json"])
                    obj["has_unsold_listable_lot_at_shock_count"] = 999
                    r["affected_exposure_json"] = json.dumps(obj, ensure_ascii=False, sort_keys=True)
        _rewrite_csv(d1 / "shock_windows.csv", _mut_exp)
        r1 = _run_verifier("--single-batch", str(d1))
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("has_unsold_listable_lot_at_shock_count", r1.stderr)

        # (b) true_repricing_testable flipped + synced inside progress.json + recomputed record_integrity_digest!
        d2 = self._clone("sw_true_rep_synced")
        prog = json.loads((d2 / "progress.json").read_text(encoding="utf-8"))
        cur_flag = bool(prog["completed_runs"][target_rk]["shock_window_activity"]["true_repricing_testable"])
        flipped = not cur_flag
        prog["completed_runs"][target_rk]["shock_window_activity"]["true_repricing_testable"] = flipped
        prog["completed_runs"][target_rk]["shock_window_activity"]["affected_agent_exposure"]["true_repricing_testable"] = flipped
        prog["completed_runs"][target_rk]["record_integrity_digest"] = _compute_record_integrity_digest(prog["completed_runs"][target_rk])
        (d2 / "progress.json").write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")
        def _mut_tr(rows):
            for r in rows:
                if r["run_key"] == target_rk and r["scope"] == "affected_agents" and r["phase"] == "IN_SHOCK":
                    r["true_repricing_testable"] = str(flipped)
                    obj = json.loads(r["affected_exposure_json"])
                    obj["true_repricing_testable"] = flipped
                    r["affected_exposure_json"] = json.dumps(obj, ensure_ascii=False, sort_keys=True)
        _rewrite_csv(d2 / "shock_windows.csv", _mut_tr)
        r2 = _run_verifier("--single-batch", str(d2))
        self.assertNotEqual(r2.returncode, 0, "Synced progress+CSV true_repricing_testable tamper MUST STILL fail!")
        self.assertIn("true_repricing_testable", r2.stderr)

        # (c) delivery_failed -> 999
        d3 = self._clone("sw_deliv_fail_999")
        def _mut_df(rows):
            for r in rows:
                if r["run_key"] == target_rk and r["scope"] == "affected_agents" and r["phase"] == "IN_SHOCK":
                    r["delivery_failed"] = "999"
        _rewrite_csv(d3 / "shock_windows.csv", _mut_df)
        r3 = _run_verifier("--single-batch", str(d3))
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("delivery_failed", r3.stderr)

    def test_2_delete_market_wide_by_shock_and_report_md_99999_with_footnote_both_fail(self) -> None:
        """Section 1.4 row 2: deleting market_wide_by_shock in summary.json OR tampering report.md + footnote MUST fail."""
        # (a) Delete market_wide_by_shock in summary.json
        d1 = self._clone("del_mw")
        summ = json.loads((d1 / "summary.json").read_text(encoding="utf-8"))
        del summ["market_wide_by_shock"]
        (d1 / "summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=2), encoding="utf-8")
        r1 = _run_verifier("--single-batch", str(d1))
        self.assertNotEqual(r1.returncode, 0, "Deleting market_wide_by_shock MUST fail verifier!")
        self.assertIn("market_wide_by_shock", r1.stderr)

        # (b) Replace actual comparison mean in report.md with +99999.75 分 AND paste real value in footnote!
        d2 = self._clone("rep_footnote")
        summ2 = json.loads((d2 / "summary.json").read_text(encoding="utf-8"))
        pt_mean = summ2["primary_test_b4_vs_b2_base"]["mean"]
        old_tok = f"{pt_mean:+.2f} 分"
        rep_txt = (d2 / "report.md").read_text(encoding="utf-8")
        self.assertIn(old_tok, rep_txt)
        tampered_rep = rep_txt.replace(old_tok, "+99999.75 分") + f"\n\n[^fn1]: 真实值曾为 {old_tok}\n"
        (d2 / "report.md").write_text(tampered_rep, encoding="utf-8")
        r2 = _run_verifier("--single-batch", str(d2))
        self.assertNotEqual(r2.returncode, 0, "report.md tamper + footnote paste MUST fail verifier!")
        self.assertIn("report.md", r2.stderr)

    def test_3_suite_doc_b_interaction_d3_grid_and_c_primary_median_wtl_ci99_tampers_caught(self) -> None:
        """Section 1.4 rows 3 & 4: test _verify_v041_suite_doc directly against clean + tampered doc copies (incl. footnotes!)."""
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import verify_backtests as vb

        v041_root = REPO_ROOT / "data" / "c2c" / "backtests" / "v041-20270101T0820Z-suite"
        doc_v041 = REPO_ROOT / "docs" / "V0.4.1_RESULTS_ZH.md"
        if not (v041_root.exists() and doc_v041.exists()):
            self.skipTest("Optional local historical v0.4.1 suite not present")

        # Load read-only minimal required CSV maps for val, B, C, D to test _verify_v041_suite_doc quickly & exactly!
        def _load_mini(slot: str) -> dict:
            bdir = v041_root / slot
            runs = {r["run_key"]: r for r in vb._read_csv(bdir / "runs.csv")}
            ag_by = {}
            for a in vb._read_csv(bdir / "agents.csv"):
                ag_by.setdefault(a["run_key"], []).append(a)
            mf = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
            return {"ok": True, "code_fingerprint": mf["code_fingerprint"], "runs_by_key": runs, "agents_by_run": ag_by}

        mini_results = {
            "dynamic_val_3001_3120": _load_mini("dynamic_val_3001_3120"),
            "group_b_ablation": _load_mini("group_b_ablation"),
            "group_c_oos": _load_mini("group_c_oos"),
            "group_d_shift": _load_mini("group_d_shift"),
        }
        orig_txt = doc_v041.read_text(encoding="utf-8")

        # Clean copy MUST pass!
        clean_doc = self.root / "clean_v041_doc.md"
        clean_doc.write_text(orig_txt, encoding="utf-8")
        res_clean = vb._verify_v041_suite_doc(clean_doc, results=mini_results, strict_tables=True)
        self.assertTrue(res_clean["ok"], f"Clean V0.4.1_RESULTS_ZH.md must pass: {res_clean['errors']}")

        # Every single Section 1.4 doc tamper (+ footnote paste!) MUST fail!
        tampers = [
            ("b_interaction", "-161.30", "+99999.75", "Group B"),
            ("d3_grid", "+644.25", "-12345.67", "Group D"),
            ("c_wtl", "78/29/13", "98/9/13", "W/T/L"),
            ("c_median", "+362.10", "-888.88", "median"),
            ("c_ci99", "[+282.51, +512.43]", "[-198.66, +566.66]", "CI99"),
        ]
        for tag, old_s, new_s, exp_err in tampers:
            self.assertIn(old_s, orig_txt, f"Baseline doc missing expected token {old_s!r} for {tag}")
            bad_doc = self.root / f"bad_doc_{tag}.md"
            bad_txt = orig_txt.replace(old_s, new_s) + f"\n\n[^fn_{tag}]: 正确数值粘贴在脚注 {old_s}\n"
            bad_doc.write_text(bad_txt, encoding="utf-8")
            res_bad = vb._verify_v041_suite_doc(bad_doc, results=mini_results, strict_tables=True)
            self.assertFalse(res_bad["ok"], f"Doc tamper {tag} MUST fail!")
            self.assertTrue(any(exp_err in e for e in res_bad["errors"]), f"Expected {exp_err!r} in {res_bad['errors']}")

    def test_4_research_json_trajectories_and_manifest_tampers_caught(self) -> None:
        """Section 1.4 row 5: missing research JSON key, swapped quote tiers, reversed action order, dropped trajectory, tampered suite_manifest/freeze MUST fail."""
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import verify_backtests as vb

        ana = self.root / "fake_ana"
        ana.mkdir(parents=True, exist_ok=True)
        # Minimal synthetic analysis fixtures to unit-test every trajectory & manifest tamper branch directly
        (ana / "group_b_cross_batch_1320.csv").write_text("comparison,master_seed,metric,target_id,value_fen,source_a,source_b\n", encoding="utf-8")
        (ana / "group_c_primary_5shock_per_seed.csv").write_text("master_seed\n", encoding="utf-8")
        (ana / "group_e_joint_comparisons_per_seed.csv").write_text("comparison,master_seed,value_fen\n", encoding="utf-8")
        (ana / "group_e_ref_576.csv").write_text("env_name\n", encoding="utf-8")
        (ana / "v042_research_summary.json").write_text(json.dumps({"group_a": {}}), encoding="utf-8")

        # Build 74 trajectories with swapped tiers & reversed action timestamps!
        bad_74 = []
        for idx in range(74):
            bad_74.append({
                "source_slot": "dynamic_full_1001_1030",
                "run_key": f"BASE__s{1001 + idx}__SB_B4",
                "tier_order_direction": "ASC",
                "quote_series": [
                    {
                        "sim_time_s": 200,
                        "action": "PLACE_BUY",
                        "tiers": [
                            {"min_remaining_s": 7200, "max_limit_fen": 1200},
                            {"min_remaining_s": 3600, "max_limit_fen": 900},
                        ],
                    },
                    {"sim_time_s": 100, "action": "CANCEL_BUY", "tiers": None},
                ],
            })
        (ana / "v042_trajectories_74.json").write_text(json.dumps({"trajectories": bad_74}), encoding="utf-8")
        # Only 127 D4 trajectories (1 dropped!)
        (ana / "v042_d4_trajectories_128.json").write_text(json.dumps({"trajectories": [{"run_key": "x"}] * 127}), encoding="utf-8")

        res_ana, errs = vb._verify_v042_research_and_trajectories(ana, results={})
        self.assertFalse(res_ana["ok"])
        joined = "\n".join(errs)
        self.assertIn("missing top-level key", joined)
        self.assertIn("quote tier direction swapped", joined)
        self.assertIn("non-monotonic action order", joined)
        self.assertIn("expected 128 trajectories, got 127", joined)

        # Tampered suite_manifest.json plan_digest & freeze snapshot protocol_sha256 MUST fail!
        sm_root = self.root / "fake_suite"
        sm_root.mkdir(parents=True, exist_ok=True)
        proto_p = REPO_ROOT / "src" / "tokenx" / "c2c" / "sim" / "configs" / "experiment_protocol_v042.json"
        proto_cfg = json.loads(proto_p.read_text(encoding="utf-8"))
        (sm_root / "suite_manifest.json").write_text(
            json.dumps({
                "suite_schema_version": "v0.4.2-suite-1",
                "status": "COMPLETED",
                "protocol_version": proto_cfg["protocol_version"],
                "code_fingerprint": "BAD_FP",
                "total_planned_runs": 16944,
                "completed_runs": 16944,
                "plan": {"a": 1},
                "plan_digest": "forged_digest",
                "batch_states": {},
            }),
            encoding="utf-8",
        )
        (sm_root / "protocol_freeze_snapshot.json").write_text(
            json.dumps({
                "protocol_version": proto_cfg["protocol_version"],
                "protocol_sha256": "forged_proto_sha",
                "code_fingerprint": "BAD_FP",
                "total_planned_runs": 16944,
            }),
            encoding="utf-8",
        )
        _, mf_errs = vb._verify_suite_manifest_and_freeze(
            sm_root,
            protocol_path=proto_p,
            protocol_cfg=proto_cfg,
            batch_slots=list(proto_cfg["batches"].keys()),
            expected_fp="REAL_FP",
            strict_v042=True,
        )
        mf_joined = "\n".join(mf_errs)
        self.assertIn("plan_digest mismatch", mf_joined)
        self.assertIn("protocol_sha256 mismatch", mf_joined)

    def test_5_node_v042_frontend_sim_view_tests(self) -> None:
        """Execute v0.4.2 Node.js frontend tests for DISPATCH_FAILED, export_ready, and Group E UI."""
        res = subprocess.run(
            ["node", str(REPO_ROOT / "tests" / "c2c" / "test_v042_frontend_sim_view.mjs")],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"Node v0.4.2 frontend test failed:\n{res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
