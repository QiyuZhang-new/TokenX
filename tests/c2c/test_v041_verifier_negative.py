"""Section 1.1 full negative-test suite for the independent strict verifier on DYNAMIC batches, synced tampers, and docs."""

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
VERIFIER = REPO_ROOT / "scripts" / "verify_backtests.py"


def _run_verifier(*extra_args: str) -> subprocess.CompletedProcess[str]:
    env = {**dict(os.environ), "PYTHONPATH": str(REPO_ROOT / "src")}
    return subprocess.run(
        [sys.executable, str(VERIFIER), *extra_args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )


def _rewrite_csv(path: Path, mutator) -> None:
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    mutator(rows)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for r in rows:
        w.writerow(r)
    path.write_text(buf.getvalue(), encoding="utf-8")


class TestV041VerifierNegative(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._td = tempfile.TemporaryDirectory(prefix="tx_v041_ver_neg_")
        cls.root = Path(cls._td.name)
        cls.dyn_batch = cls.root / "dyn_clean"
        run_backtest_batch(
            batch_id="dyn_clean",
            mode="dynamic_quick",
            market_mode="DYNAMIC",
            out_dir=cls.dyn_batch,
            preset="demo",
            shocks=["BASE", "SELLER_RETURN"],
            seeds=[7, 11],
            experiments=["dynamic_17"],
            include_ablations=True,
            max_workers=2,
            bootstrap_resamples=10000,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._td.cleanup()

    def _clone(self, name: str) -> Path:
        dst = self.root / f"copy_{name}"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(self.dyn_batch, dst)
        return dst

    def test_0_clean_dynamic_batch_passes_strict_verifier(self) -> None:
        res = _run_verifier("--single-batch", str(self.dyn_batch))
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_1_intraday_15m_header_only_delete_row_dup_row_and_world_swap_all_fail(self) -> None:
        # Header-only
        d1 = self._clone("intra_hdr")
        lines = (d1 / "intraday_15m.csv").read_text(encoding="utf-8").splitlines()
        (d1 / "intraday_15m.csv").write_text(lines[0] + "\n", encoding="utf-8")
        r1 = _run_verifier("--single-batch", str(d1))
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("intraday_15m.csv PK mismatch", r1.stderr)

        # Delete 1 row
        d2 = self._clone("intra_del")
        _rewrite_csv(d2 / "intraday_15m.csv", lambda rows: rows.pop(5))
        r2 = _run_verifier("--single-batch", str(d2))
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("intraday_15m.csv PK mismatch", r2.stderr)

        # Duplicate 1 row
        d3 = self._clone("intra_dup")
        _rewrite_csv(d3 / "intraday_15m.csv", lambda rows: rows.append(dict(rows[0])))
        r3 = _run_verifier("--single-batch", str(d3))
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("Duplicate (run_key, bin_index)", r3.stderr)

        # World swap metadata
        d4 = self._clone("intra_swap")
        _rewrite_csv(d4 / "intraday_15m.csv", lambda rows: rows[0].__setitem__("master_seed", "9999"))
        r4 = _run_verifier("--single-batch", str(d4))
        self.assertNotEqual(r4.returncode, 0)
        self.assertIn("world metadata swap", r4.stderr)

    def test_2_shock_windows_header_only_delete_row_dup_row_and_world_swap_all_fail(self) -> None:
        d1 = self._clone("sw_hdr")
        lines = (d1 / "shock_windows.csv").read_text(encoding="utf-8").splitlines()
        (d1 / "shock_windows.csv").write_text(lines[0] + "\n", encoding="utf-8")
        r1 = _run_verifier("--single-batch", str(d1))
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("shock_windows.csv PK mismatch", r1.stderr)

        d2 = self._clone("sw_del")
        _rewrite_csv(d2 / "shock_windows.csv", lambda rows: rows.pop(0))
        r2 = _run_verifier("--single-batch", str(d2))
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("shock_windows.csv PK mismatch", r2.stderr)

        d3 = self._clone("sw_dup")
        _rewrite_csv(d3 / "shock_windows.csv", lambda rows: rows.append(dict(rows[0])))
        r3 = _run_verifier("--single-batch", str(d3))
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("Duplicate (run_key, scope, phase)", r3.stderr)

        d4 = self._clone("sw_swap")
        _rewrite_csv(d4 / "shock_windows.csv", lambda rows: rows[0].__setitem__("shock_name", "HEAVY_USE"))
        r4 = _run_verifier("--single-batch", str(d4))
        self.assertNotEqual(r4.returncode, 0)
        self.assertIn("world swap", r4.stderr)

    def test_3_primary_win876_and_synced_99999_75_in_primary_copy_and_report_md_caught(self) -> None:
        d = self._clone("sync_tamper")
        s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
        old_mean = f"{s['primary_test_b4_vs_b2_base']['mean']:+.2f} 分"
        s["primary_test_b4_vs_b2_base"]["win_count"] = 876
        s["primary_test_b4_vs_b2_base"]["mean"] = 99999.75
        (d / "summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
        rmd = (d / "report.md").read_text(encoding="utf-8").replace(old_mean, "+99999.75 分")
        (d / "report.md").write_text(rmd, encoding="utf-8")

        res = _run_verifier("--single-batch", str(d))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("primary_test_b4_vs_b2_base", res.stderr)
        self.assertIn("report.md", res.stderr)

    def test_4_delete_did_delete_comparison_modify_ci_post_close_99999_and_engine_999_all_fail_cleanly(self) -> None:
        # Delete shock_vs_base_did
        d1 = self._clone("del_did")
        s = json.loads((d1 / "summary.json").read_text(encoding="utf-8"))
        s.pop("shock_vs_base_did", None)
        (d1 / "summary.json").write_text(json.dumps(s), encoding="utf-8")
        r1 = _run_verifier("--single-batch", str(d1))
        self.assertNotEqual(r1.returncode, 0)
        self.assertNotIn("Traceback", r1.stderr)
        self.assertIn("shock_vs_base_did", r1.stderr)

        # Delete a paired comparison (zero uncaught KeyError!)
        d2 = self._clone("del_comp")
        s = json.loads((d2 / "summary.json").read_text(encoding="utf-8"))
        s["paired_comparisons_by_shock"]["BASE"].pop("SB_B4_minus_B4_STATIC", None)
        (d2 / "summary.json").write_text(json.dumps(s), encoding="utf-8")
        r2 = _run_verifier("--single-batch", str(d2))
        self.assertNotEqual(r2.returncode, 0)
        self.assertNotIn("Traceback", r2.stderr)
        self.assertIn("missing expected comparisons", r2.stderr)

        # Modify CI
        d3 = self._clone("mod_ci")
        s = json.loads((d3 / "summary.json").read_text(encoding="utf-8"))
        s["paired_comparisons_by_shock"]["BASE"]["SB_B4_minus_B2"]["ci95_low"] = -12345.67
        (d3 / "summary.json").write_text(json.dumps(s), encoding="utf-8")
        r3 = _run_verifier("--single-batch", str(d3))
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("ci95_low", r3.stderr)

        # post_close_tasks_completed = 99999
        d4 = self._clone("post_99999")
        _rewrite_csv(d4 / "runs.csv", lambda rows: rows[0].__setitem__("post_close_tasks_completed", "99999"))
        r4 = _run_verifier("--single-batch", str(d4))
        self.assertNotEqual(r4.returncode, 0)
        self.assertIn("post_close", r4.stderr)

        # engine_version = 9.9.9
        d5 = self._clone("eng_999")
        for fn in ("manifest.json", "summary.json"):
            obj = json.loads((d5 / fn).read_text(encoding="utf-8"))
            obj["engine_version"] = "9.9.9"
            (d5 / fn).write_text(json.dumps(obj), encoding="utf-8")
        r5 = _run_verifier("--single-batch", str(d5))
        self.assertNotEqual(r5.returncode, 0)
        self.assertIn("engine_version mismatch", r5.stderr)

    def test_5_simultaneous_content_and_outer_checksum_tamper_still_caught_semantically(self) -> None:
        """Section 1.1: tampering BOTH intraday_15m content AND recomputing record_integrity_digest MUST STILL fail!"""
        d = self._clone("sync_checksum")
        _rewrite_csv(
            d / "intraday_15m.csv",
            lambda rows: rows[0].__setitem__("locks", "999"),
        )
        prog = json.loads((d / "progress.json").read_text(encoding="utf-8"))
        rk = next(iter(prog["completed_runs"]))
        rec = prog["completed_runs"][rk]
        rec["intraday_15m_bins"][0]["locks"] = 999
        rec["record_integrity_digest"] = _compute_record_integrity_digest(rec)
        (d / "progress.json").write_text(json.dumps(prog), encoding="utf-8")

        res = _run_verifier("--single-batch", str(d))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("lock/settled mismatch vs trades.csv", res.stderr)

    def test_6_explicit_missing_historical_diff_fails_exit_code(self) -> None:
        """Explicitly requesting --v032-full pointing to a nonexistent dir MUST fail with non-zero exit code."""
        res = _run_verifier(
            "--quick", str(self.dyn_batch),
            "--primary", str(self.dyn_batch),
            "--full", str(self.dyn_batch),
            "--v032-full", str(self.root / "nonexistent_v032"),
            "--skip-invariances",
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Explicitly requested historical v032", res.stderr)


if __name__ == "__main__":
    unittest.main()
