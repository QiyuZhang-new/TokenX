"""v0.4.2 Section 1.2 tests: Strict suite CLI & Makefile validation, read-only preflight,
atomic suite_manifest.json, batch #1 byte-preservation on corrupt batch #2, and worker-count resume equivalence.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.sim.rng import SUITE_SCHEMA_VERSION

REPO_ROOT = Path(__file__).resolve().parents[2]


def _tree_sha256(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root).as_posix())] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**dict(os.environ), "PYTHONPATH": str(REPO_ROOT / "src")}
    return subprocess.run(
        [sys.executable, "-m", "tokenx.c2c.sim.cli", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_make(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["make", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


class TestV042SuiteCliAndResume(unittest.TestCase):
    def test_1_strict_only_and_empty_resume_rejected_across_v04_v041_v042_cli(self) -> None:
        """All invalid --only values & --resume on empty dir MUST fail non-zero WITHOUT writing a single file."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_12cli_") as td:
            root = Path(td)
            for subcmd in ("backtest-v04-suite", "backtest-v041-suite", "backtest-v042-suite"):
                # 1. --resume on nonexistent/empty dir MUST fail & create nothing
                d_empty = root / f"{subcmd}_empty_resume"
                res = _run_cli(subcmd, "--out-dir", str(d_empty), "--resume", "--only", "legacy_b1_4h")
                self.assertNotEqual(res.returncode, 0, f"{subcmd} --resume on empty dir MUST fail: {res.stdout} {res.stderr}")
                self.assertFalse(d_empty.exists(), f"{subcmd} preflight created dir on failed --resume!")

                # 2. Invalid --only forms: unknown, blank, whitespace, duplicate, mixed valid+invalid, trailing comma
                for tag, bad_only in (
                    ("unknown", "misspelled"),
                    ("empty", ""),
                    ("spaces", "   "),
                    ("dup", "legacy_b1_4h,legacy_b1_4h"),
                    ("mixed", "legacy_b1_4h,misspelled"),
                    ("comma_only", ","),
                ):
                    d_bad = root / f"{subcmd}_{tag}"
                    r = _run_cli(subcmd, "--out-dir", str(d_bad), "--only", bad_only)
                    self.assertNotEqual(r.returncode, 0, f"{subcmd} --only={bad_only!r} MUST fail")
                    self.assertFalse(d_bad.exists(), f"{subcmd} --only={bad_only!r} MUST NOT create out_dir")

                # 3. Invalid --workers <= 0 rejected
                d_w0 = root / f"{subcmd}_w0"
                r_w0 = _run_cli(subcmd, "--out-dir", str(d_w0), "--workers", "0", "--only", "legacy_b1_4h")
                self.assertNotEqual(r_w0.returncode, 0)
                self.assertFalse(d_w0.exists())

    def test_2_makefile_bt_resume_0_1_invalid_and_only_forwarding(self) -> None:
        """Makefile correctly handles BT_RESUME=0 (no --resume), BT_RESUME=1 (--resume), invalid BT_RESUME, and BT_V041_ONLY / BT_V042_ONLY."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_12mk_") as td:
            root = Path(td)
            # 1. BT_V041_ONLY=misspelled & BT_V042_ONLY=misspelled & BT_V042_ONLY="" fail non-zero via Make!
            for target, var_dir, var_only, val_only in (
                ("backtest-v041-suite", "BT_V041_DIR", "BT_V041_ONLY", "misspelled"),
                ("backtest-v042-suite", "BT_V042_DIR", "BT_V042_ONLY", "misspelled"),
                ("backtest-v042-suite", "BT_V042_DIR", "BT_V042_ONLY", ""),
            ):
                d = root / f"mk_{target}_{var_only}_{val_only or 'blank'}"
                r = _run_make(target, f"{var_dir}={d}", f"{var_only}={val_only}")
                self.assertNotEqual(r.returncode, 0, f"Make {target} {var_only}={val_only!r} MUST fail")
                self.assertFalse(d.exists())

            # 2. BT_RESUME=1 on empty dir fails via Make!
            d_r1 = root / "mk_resume1_empty"
            r1 = _run_make("backtest-v042-suite", f"BT_V042_DIR={d_r1}", "BT_V042_ONLY=legacy_b1_4h", "BT_RESUME=1")
            self.assertNotEqual(r1.returncode, 0, "Make BT_RESUME=1 on empty dir MUST fail")
            self.assertFalse(d_r1.exists())

            # 3. BT_RESUME=0 does NOT pass --resume (dry-run check with make -n!)
            d_r0 = root / "mk_resume0_dry"
            r0 = _run_make("-n", "backtest-v042-suite", f"BT_V042_DIR={d_r0}", "BT_V042_ONLY=legacy_b1_4h", "BT_RESUME=0", "SIM_WORKERS=2")
            self.assertEqual(r0.returncode, 0, r0.stderr)
            self.assertNotIn("--resume", r0.stdout, f"BT_RESUME=0 erroneously emitted --resume: {r0.stdout}")
            self.assertTrue('--only "legacy_b1_4h"' in r0.stdout or "--only legacy_b1_4h" in r0.stdout, r0.stdout)
            self.assertIn("--workers 2", r0.stdout)

            # 4. Invalid BT_RESUME=bogus fails cleanly!
            rb = _run_make("-n", "backtest-v042-suite", f"BT_V042_DIR={root / 'mk_bogus'}", "BT_RESUME=bogus")
            self.assertNotEqual(rb.returncode, 0, "Invalid BT_RESUME=bogus MUST fail Make")

    def test_3_partial_subset_fresh_overwrite_guard_and_corrupt_batch2_preserves_batch1(self) -> None:
        """Running subset writes PARTIAL_COMPLETED manifest; fresh overwrite refused; corrupt batch #2 keeps batch #1 byte-for-byte identical."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_12sub_") as td:
            root = Path(td)
            suite_dir = root / "s_partial"

            # 1. Run subset legacy_b1_4h (30 runs, fast ~1-2s) via v042 suite CLI
            r_ok = _run_cli("backtest-v042-suite", "--out-dir", str(suite_dir), "--only", "legacy_b1_4h", "--workers", "2")
            self.assertEqual(r_ok.returncode, 0, f"Subset run failed: {r_ok.stdout} {r_ok.stderr}")
            sm = json.loads((suite_dir / "suite_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(sm["suite_schema_version"], SUITE_SCHEMA_VERSION)
            self.assertEqual(sm["status"], "PARTIAL_COMPLETED")
            self.assertEqual(sm["completed_runs"], 30)
            self.assertEqual(sm["batch_states"]["legacy_b1_4h"]["status"], "COMPLETED")
            self.assertEqual(sm["batch_states"]["legacy_quick"]["status"], "PENDING")
            self.assertIn("legacy_b1_4h_vs_legacy_full", sm.get("pending_cross_batch_dependencies") or {})

            # 2. Fresh run (without --resume) onto non-empty suite_dir MUST fail without changing a byte!
            snap_before = _tree_sha256(suite_dir)
            r_ow = _run_cli("backtest-v042-suite", "--out-dir", str(suite_dir), "--only", "legacy_b1_4h")
            self.assertNotEqual(r_ow.returncode, 0, "Fresh run on non-empty suite dir MUST be refused")
            self.assertEqual(_tree_sha256(suite_dir), snap_before)

            # 3. Corrupt batch #2 (legacy_quick/progress.json) -> --resume --only legacy_b1_4h,legacy_quick MUST fail
            #    AND batch #1 (legacy_b1_4h) + suite_manifest.json MUST remain byte-for-byte identical!
            b1_snap = _tree_sha256(suite_dir / "legacy_b1_4h")
            sm_bytes = (suite_dir / "suite_manifest.json").read_bytes()
            (suite_dir / "legacy_quick").mkdir(parents=True, exist_ok=True)
            (suite_dir / "legacy_quick" / "progress.json").write_text("{corrupt_batch2", encoding="utf-8")

            r_bad2 = _run_cli("backtest-v042-suite", "--out-dir", str(suite_dir), "--resume", "--only", "legacy_b1_4h,legacy_quick")
            self.assertNotEqual(r_bad2.returncode, 0, "Corrupt batch #2 MUST fail preflight")
            self.assertEqual(_tree_sha256(suite_dir / "legacy_b1_4h"), b1_snap, "Batch #1 was mutated when batch #2 failed preflight!")
            self.assertEqual((suite_dir / "suite_manifest.json").read_bytes(), sm_bytes)

            # 4. Removing corrupt batch #2 and resuming with --only legacy_b1_4h,legacy_quick runs ONLY pending batch #2!
            shutil.rmtree(suite_dir / "legacy_quick")
            r_res2 = _run_cli("backtest-v042-suite", "--out-dir", str(suite_dir), "--resume", "--only", "legacy_b1_4h,legacy_quick", "--workers", "2")
            self.assertEqual(r_res2.returncode, 0, f"Valid suite resume failed: {r_res2.stdout} {r_res2.stderr}")
            self.assertEqual(_tree_sha256(suite_dir / "legacy_b1_4h"), b1_snap, "Completed batch #1 MUST stay read-only untouched on resume!")
            sm2 = json.loads((suite_dir / "suite_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(sm2["completed_runs"], 102)  # 30 + 72
            self.assertEqual(sm2["batch_states"]["legacy_quick"]["status"], "COMPLETED")

    def test_4_mid_batch_interrupt_resume_with_different_workers_equivalence(self) -> None:
        """Interrupted valid mid-batch checkpoint resumed with different --workers produces bit-for-bit identical economic results."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_12eq_") as td:
            root = Path(td)
            d_clean = root / "s_w1"
            d_res = root / "s_w2"
            r1 = _run_cli("backtest-v042-suite", "--out-dir", str(d_clean), "--only", "legacy_b1_4h", "--workers", "1")
            self.assertEqual(r1.returncode, 0, r1.stderr)

            # Create a genuine interrupted copy at 15/30 runs, update suite_manifest to IN_PROGRESS, resume with --workers 2
            shutil.copytree(d_clean, d_res)
            bdir = d_res / "legacy_b1_4h"
            for fn in ("manifest.json", "summary.json", "report.md", "runs.csv"):
                (bdir / fn).unlink()
            prog = json.loads((bdir / "progress.json").read_text(encoding="utf-8"))
            keep_keys = sorted(prog["completed_runs"].keys())[:15]
            prog["completed_runs"] = {k: prog["completed_runs"][k] for k in keep_keys}
            prog["completed_count"] = 15
            (bdir / "progress.json").write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")
            sm = json.loads((d_res / "suite_manifest.json").read_text(encoding="utf-8"))
            sm["status"] = "IN_PROGRESS"
            sm["batch_states"]["legacy_b1_4h"]["status"] = "IN_PROGRESS"
            (d_res / "suite_manifest.json").write_text(json.dumps(sm, ensure_ascii=False), encoding="utf-8")

            r2 = _run_cli("backtest-v042-suite", "--out-dir", str(d_res), "--resume", "--only", "legacy_b1_4h", "--workers", "2")
            self.assertEqual(r2.returncode, 0, f"Resume with workers=2 failed: {r2.stdout} {r2.stderr}")

            # Compare runs.csv economic columns (excluding elapsed_s) -> 100% identical!
            import csv

            def _econ(p: Path) -> list[dict]:
                with (p / "legacy_b1_4h" / "runs.csv").open(encoding="utf-8") as fh:
                    return [{k: v for k, v in r.items() if k != "elapsed_s"} for r in csv.DictReader(fh)]

            self.assertEqual(_econ(d_clean), _econ(d_res))


if __name__ == "__main__":
    unittest.main()
