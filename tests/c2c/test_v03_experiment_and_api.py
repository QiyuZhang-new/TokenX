"""Tests for v0.3 paired backtesting, bootstrap inference, checkpoint resume, CLI replay, and /api/c2c/sim/* API."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import httpx

from tokenx.c2c.api import create_app
from tokenx.c2c.sim.cli import main as sim_cli_main
from tokenx.c2c.sim.experiment import paired_bootstrap_summary, run_backtest_batch


class TestV03ExperimentAndApi(unittest.TestCase):
    def test_paired_bootstrap_deterministic_and_small_sample_warning(self) -> None:
        pairs = [
            {"master_seed": 1001 + i, "agent_id": f"b_{i}", "diff_fen": (i % 5 - 1) * 100, "a_utility_fen": 1000, "b_utility_fen": 1000}
            for i in range(15)
        ]
        s1 = paired_bootstrap_summary(pairs, n_resamples=2000, bootstrap_seed=999)
        s2 = paired_bootstrap_summary(pairs, n_resamples=2000, bootstrap_seed=999)
        self.assertEqual(s1, s2)
        self.assertEqual(s1["n_seeds"], 15)
        self.assertFalse(s1["small_sample_warning"])
        self.assertLessEqual(s1["ci95_low"], s1["mean"])
        self.assertGreaterEqual(s1["ci95_high"], s1["mean"])

        # Small sample warning when n < 10
        small = paired_bootstrap_summary(pairs[:3], n_resamples=500, bootstrap_seed=999)
        self.assertTrue(small["small_sample_warning"])
        self.assertIn("样本量", small["evidence_note"])

    def test_backtest_batch_artifacts_and_checkpoint_resume(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_bt_test_") as td:
            out_dir = Path(td) / "batch_1"
            s1 = run_backtest_batch(
                batch_id="batch_1",
                mode="quick",
                out_dir=out_dir,
                preset="demo",
                shocks=["BASE"],
                seeds=[7, 11],
                experiments=["single_buyer", "single_seller", "market_wide"],
                include_ablations=False,
                max_workers=1,
                bootstrap_resamples=500,
            )
            self.assertTrue(s1["synthetic_data"])
            self.assertEqual(s1["n_seeds"], 2)
            self.assertEqual(len(s1["failed_runs"]), 0)
            for fname in (
                "manifest.json",
                "config_snapshot.json",
                "progress.json",
                "runs.csv",
                "agents.csv",
                "paired_diffs.csv",
                "summary.json",
                "report.md",
            ):
                self.assertTrue((out_dir / fname).exists(), f"Missing artifact: {fname}")

            # Verify representative sample SQLite + JSONL exists
            samples = list((out_dir / "samples").iterdir())
            self.assertGreaterEqual(len(samples), 1)
            self.assertTrue((samples[0] / "sim.db").exists())
            self.assertTrue((samples[0] / "decisions.jsonl").exists())

            # Resume with identical config skips already-completed runs and produces identical primary summary
            s2 = run_backtest_batch(
                batch_id="batch_1",
                mode="quick",
                out_dir=out_dir,
                preset="demo",
                shocks=["BASE"],
                seeds=[7, 11],
                experiments=["single_buyer", "single_seller", "market_wide"],
                include_ablations=False,
                max_workers=1,
                resume=True,
                bootstrap_resamples=500,
            )
            self.assertEqual(s1["config_digest"], s2["config_digest"])
            self.assertEqual(s1["primary_test_b2_vs_b1_base"], s2["primary_test_b2_vs_b1_base"])

            # Resume with mismatched config MUST reject
            with self.assertRaises(ValueError):
                run_backtest_batch(
                    batch_id="batch_1",
                    mode="quick",
                    out_dir=out_dir,
                    preset="standard",  # changed!
                    shocks=["BASE"],
                    seeds=[7, 11],
                    experiments=["single_buyer"],
                    max_workers=1,
                    resume=True,
                )

    def test_cli_replay_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_cli_rep_") as td:
            out_dir = Path(td) / "rep"
            rc = sim_cli_main(
                [
                    "replay",
                    "--preset",
                    "demo",
                    "--shock",
                    "BASE",
                    "--seed",
                    "7",
                    "--bg-buyer",
                    "B2",
                    "--bg-seller",
                    "S2",
                    "--out-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "sim.db").exists())
            self.assertTrue((out_dir / "summary.json").exists())
            self.assertTrue((out_dir / "decisions.jsonl").exists())

    def test_sim_http_api_lifecycle_idempotency_agent_compare_and_reload(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_sim_api_") as td:
            db_path = Path(td) / "demo.db"
            sim_dir = Path(td) / "sim_runs"
            bt_dir = Path(td) / "backtests"
            app = create_app(db_path=db_path, sim_runs_dir=sim_dir, backtests_dir=bt_dir)

            async def flow() -> str:
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                    r_opt = await client.get("/api/c2c/sim/options")
                    self.assertEqual(r_opt.status_code, 200)
                    self.assertIn("B3", r_opt.json()["buyer_strategies"])
                    self.assertIn("S3", r_opt.json()["seller_strategies"])

                    # Static JS module served cleanly
                    r_js = await client.get("/assets/sim_view.js")
                    self.assertEqual(r_js.status_code, 200)
                    self.assertIn("createSimController", r_js.text)

                    # Create paused run with Idempotency-Key (duplicate button click returns same run_id!)
                    payload = {
                        "preset": "demo",
                        "shock_name": "BASE",
                        "master_seed": 7,
                        "buyer_strategy": "B2",
                        "seller_strategy": "S2",
                        "auto_run": False,
                    }
                    r1 = await client.post("/api/c2c/sim/runs", json=payload, headers={"Idempotency-Key": "idem-run-1"})
                    self.assertEqual(r1.status_code, 201)
                    run_id = r1.json()["meta"]["run_id"]

                    r1_dup = await client.post("/api/c2c/sim/runs", json=payload, headers={"Idempotency-Key": "idem-run-1"})
                    self.assertEqual(r1_dup.status_code, 201)
                    self.assertEqual(r1_dup.json()["meta"]["run_id"], run_id)

                    # Same key with different payload -> 409 conflict
                    r1_bad = await client.post(
                        "/api/c2c/sim/runs",
                        json={**payload, "master_seed": 99},
                        headers={"Idempotency-Key": "idem-run-1"},
                    )
                    self.assertEqual(r1_bad.status_code, 409)

                    # Step & advance
                    r_step = await client.post(f"/api/c2c/sim/runs/{run_id}/step", json={"steps": 5})
                    self.assertEqual(r_step.status_code, 200)
                    self.assertGreaterEqual(r_step.json()["meta"]["events_processed"], 5)

                    r_adv = await client.post(f"/api/c2c/sim/runs/{run_id}/advance", json={"delta_minutes": 30})
                    self.assertEqual(r_adv.status_code, 200)

                    # Run to completion in background while manual /api/c2c/state remains responsive
                    r_go = await client.post(f"/api/c2c/sim/runs/{run_id}/run", json={})
                    self.assertEqual(r_go.status_code, 202)
                    r_manual = await client.get("/api/c2c/state")
                    self.assertEqual(r_manual.status_code, 200)

                    # Wait for background completion
                    deadline = time.time() + 15.0
                    state_json = None
                    while time.time() < deadline:
                        rs = await client.get(f"/api/c2c/sim/runs/{run_id}")
                        state_json = rs.json()
                        if state_json["status"] == "COMPLETED":
                            break
                        await asyncio.sleep(0.08)
                    self.assertEqual(state_json["status"], "COMPLETED")
                    self.assertTrue(state_json["summary"]["conservation_ok"])
                    self.assertTrue(state_json["summary"]["welfare_identity_ok"])

                    # Reconcile HTTP summary against underlying isolated SQLite ledger
                    sim_db = sim_dir / run_id / "sim.db"
                    self.assertTrue(sim_db.exists())
                    conn = sqlite3.connect(str(sim_db))
                    try:
                        db_settled = conn.execute("SELECT COUNT(*) FROM settlements WHERE status = 'SETTLED'").fetchone()[0]
                        self.assertEqual(db_settled, state_json["summary"]["market_metrics"]["settled_count"])
                    finally:
                        conn.close()

                    # Paginated events & agent detail + cross-strategy comparison
                    r_ev = await client.get(f"/api/c2c/sim/runs/{run_id}/events?stream=decisions&offset=0&limit=10")
                    self.assertEqual(r_ev.status_code, 200)
                    self.assertGreater(r_ev.json()["total"], 0)

                    first_agent = state_json["summary"]["agents"][0]["agent_id"]
                    r_ag = await client.get(f"/api/c2c/sim/runs/{run_id}/agents/{first_agent}")
                    self.assertEqual(r_ag.status_code, 200)
                    self.assertEqual(r_ag.json()["agent"]["agent_id"], first_agent)

                    r_cmp = await client.post(
                        f"/api/c2c/sim/runs/{run_id}/agents/{first_agent}/compare",
                        json={"strategies": ["B0", "B2"]},
                    )
                    self.assertEqual(r_cmp.status_code, 200)
                    self.assertEqual(len(r_cmp.json()["comparisons"]), 2)

                    r_exp = await client.get(f"/api/c2c/sim/runs/{run_id}/export")
                    self.assertEqual(r_exp.status_code, 200)
                    self.assertTrue(r_exp.json()["synthetic_data"])

                    return run_id

            run_id = asyncio.run(flow())

            # Simulate server restart / page refresh: brand-new app instance must reload saved run from disk!
            app2 = create_app(db_path=db_path, sim_runs_dir=sim_dir, backtests_dir=bt_dir)

            async def check_reload() -> None:
                transport = httpx.ASGITransport(app=app2)
                async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                    r_list = await client.get("/api/c2c/sim/runs")
                    self.assertEqual(r_list.status_code, 200)
                    self.assertTrue(any(r["run_id"] == run_id for r in r_list.json()["runs"]))
                    r_get = await client.get(f"/api/c2c/sim/runs/{run_id}")
                    self.assertEqual(r_get.status_code, 200)
                    self.assertEqual(r_get.json()["status"], "COMPLETED")

            asyncio.run(check_reload())


if __name__ == "__main__":
    unittest.main()
