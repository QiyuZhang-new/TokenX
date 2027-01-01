"""Phase 4 integration tests: DYNAMIC serial=parallel, PYTHONHASHSEED, resume, SimManager DYNAMIC, and Node UI tests."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.sim.experiment import run_backtest_batch
from tokenx.c2c.sim.web_api import SimManager

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestV04Phase4IntegrationAndUI(unittest.TestCase):
    def test_1_dynamic_serial_vs_parallel_and_resume_consistency(self) -> None:
        """DYNAMIC 17-arm batch produces bit-for-bit identical summaries across serial, parallel, and safe --resume."""
        with tempfile.TemporaryDirectory(prefix="tx_v04_sp_") as td:
            root = Path(td)
            s_ser = run_backtest_batch(
                batch_id="dyn-ser",
                mode="dynamic_quick",
                market_mode="DYNAMIC",
                out_dir=root / "ser",
                preset="demo",
                shocks=["BASE"],
                seeds=[7, 11],
                experiments=["dynamic_17"],
                include_ablations=True,
                max_workers=1,
                resume=False,
                bootstrap_resamples=10000,
            )
            s_par = run_backtest_batch(
                batch_id="dyn-par",
                mode="dynamic_quick",
                market_mode="DYNAMIC",
                out_dir=root / "par",
                preset="demo",
                shocks=["BASE"],
                seeds=[7, 11],
                experiments=["dynamic_17"],
                include_ablations=True,
                max_workers=4,
                resume=False,
                bootstrap_resamples=10000,
            )
            self.assertTrue(s_ser["validation_ok"])
            self.assertTrue(s_par["validation_ok"])
            self.assertEqual(s_ser["completed_runs"], 34)
            self.assertEqual(s_par["completed_runs"], 34)
            self.assertEqual(s_ser["primary_test_b4_vs_b2_base"], s_par["primary_test_b4_vs_b2_base"])
            self.assertEqual(s_ser["paired_comparisons_by_shock"], s_par["paired_comparisons_by_shock"])
            self.assertEqual(s_ser["externalities_by_shock"], s_par["externalities_by_shock"])
            self.assertTrue((root / "par" / "intraday_15m.csv").exists())
            self.assertTrue((root / "par" / "shock_windows.csv").exists())

            # Safe --resume over completed directory succeeds with identical numbers
            s_res = run_backtest_batch(
                batch_id="dyn-par",
                mode="dynamic_quick",
                market_mode="DYNAMIC",
                out_dir=root / "par",
                preset="demo",
                shocks=["BASE"],
                seeds=[7, 11],
                experiments=["dynamic_17"],
                include_ablations=True,
                max_workers=2,
                resume=True,
                bootstrap_resamples=10000,
            )
            self.assertEqual(s_res["paired_comparisons_by_shock"], s_par["paired_comparisons_by_shock"])

            # Verify independent verifier accepts this DYNAMIC batch cleanly!
            import importlib.util

            spec = importlib.util.spec_from_file_location("verify_backtests", REPO_ROOT / "scripts" / "verify_backtests.py")
            assert spec and spec.loader
            vb = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(vb)
            vres = vb.verify_batch_dir(root / "par", expected_min_runs=34)
            self.assertTrue(vres["ok"], f"Verifier failed on DYNAMIC batch: {vres['errors']}")

    def test_2_dynamic_pythonhashseed_invariance(self) -> None:
        """DYNAMIC B4+S4 produces bit-for-bit identical result_digest under different PYTHONHASHSEED values."""
        code = (
            "import tempfile; from pathlib import Path; "
            "from tokenx.c2c.sim.workload import generate_world_blueprint; "
            "from tokenx.c2c.sim.scenario import load_strategy_params; "
            "from tokenx.c2c.sim.strategies import build_strategy; "
            "from tokenx.c2c.sim.engine import SimulationEngine; "
            "bp = generate_world_blueprint(preset='demo', shock_name='DEADLINE_RUSH', master_seed=7, market_mode='DYNAMIC'); "
            "strats = {a.agent_id: build_strategy('B4' if a.side=='BUYER' else 'S4') for a in bp.agents}; "
            "td = tempfile.TemporaryDirectory(); "
            "eng = SimulationEngine(db_path=Path(td.name)/'s.db', blueprint=bp, strategies=strats, strategy_params=load_strategy_params('DYNAMIC')); "
            "s = eng.run_to_end(); eng.close(); print(s['result_digest'])"
        )
        d1 = subprocess.check_output(
            [sys.executable, "-c", code],
            env={**dict(os.environ), "PYTHONPATH": str(REPO_ROOT / "src"), "PYTHONHASHSEED": "42"},
            text=True,
        ).strip()
        d2 = subprocess.check_output(
            [sys.executable, "-c", code],
            env={**dict(os.environ), "PYTHONPATH": str(REPO_ROOT / "src"), "PYTHONHASHSEED": "987654"},
            text=True,
        ).strip()
        self.assertEqual(len(d1), 64)
        self.assertEqual(d1, d2)

    def test_3_sim_manager_dynamic_restart_and_compare(self) -> None:
        """SimManager supports DYNAMIC B4+S4 creation, pause/advance/restart recovery, and cross-strategy compare."""
        with tempfile.TemporaryDirectory(prefix="tx_v04_mgr_") as td:
            root = Path(td)
            m1 = SimManager(root / "runs", root / "bt")
            cr = m1.create_run(
                market_mode="DYNAMIC",
                preset="demo",
                shock_name="BASE",
                master_seed=7,
                buyer_strategy="B4",
                seller_strategy="S4",
            )
            rid = cr["meta"]["run_id"]
            self.assertEqual(cr["meta"]["market_mode"], "DYNAMIC")
            st1 = m1.advance_run(rid, delta_minutes=120)
            m1.close_all()

            # Restart SimManager from disk and continue cleanly
            m2 = SimManager(root / "runs", root / "bt")
            try:
                st_loaded = m2.get_run_state(rid)
                self.assertEqual(st_loaded["meta"]["sim_time_s"], st1["meta"]["sim_time_s"])
                self.assertEqual(st_loaded["live_book"], st1["live_book"])
                st2 = m2.advance_run(rid, delta_minutes=60)
                self.assertEqual(st2["meta"]["sim_time_s"], st1["meta"]["sim_time_s"] + 3600)

                cmp = m2.compare_agent_strategies(rid, "wb_01", strategies_to_compare=["B2", "B4", "B4_STATIC"])
                self.assertEqual(cmp["input_digest"], cr["meta"]["input_digest"])
                self.assertEqual([c["strategy"] for c in cmp["comparisons"]], ["B2", "B4", "B4_STATIC"])
            finally:
                m2.close_all()

    def test_4_node_v04_frontend_and_syntax_checks(self) -> None:
        """Run node --check on all frontend JS files and execute Node v0.4 sim_view.js test suite."""
        for js_file in sorted((REPO_ROOT / "web" / "dist" / "assets").glob("*.js")):
            rc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, check=False)
            self.assertEqual(rc.returncode, 0, f"node --check failed on {js_file.name}: {rc.stderr}")
        res = subprocess.run(
            ["node", str(REPO_ROOT / "tests" / "c2c" / "test_v04_frontend_sim_view.mjs")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"v0.4 frontend test failed:\n{res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
