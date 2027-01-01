"""Regression tests for TokenX v0.3.1 Bugs C (concurrency/pause), D (frontend races), E (exact resume), and F (checkpoint integrity)."""

from __future__ import annotations

import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx
import uvicorn

from tokenx.c2c.api import create_app
from tokenx.c2c.clock import parse_beijing_time
from tokenx.c2c.sim.cli import main as sim_cli_main
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import run_backtest_batch
from tokenx.c2c.sim.rng import ENGINE_VERSION
from tokenx.c2c.sim.scenario import load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.web_api import SimManager
from tokenx.c2c.sim.workload import generate_world_blueprint


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LiveAppServer:
    def __init__(self, app) -> None:
        self.port = _find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        deadline = time.time() + 10.0
        with httpx.Client(trust_env=False, timeout=1.5) as c:
            while time.time() < deadline:
                try:
                    if c.get(f"{self.base_url}/api/c2c/health").status_code == 200:
                        return
                except Exception:
                    pass
                time.sleep(0.05)
        raise RuntimeError("Server failed to start")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5.0)


class TestV031FixesCDEF(unittest.TestCase):
    # ------------------------------------------------------------------
    # Bug C: Non-blocking live HTTP polling, pause at clean boundary, resume matches uninterrupted
    # ------------------------------------------------------------------
    def test_c_nonblocking_live_http_query_pause_and_resume_equivalence(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_c_") as td:
            root = Path(td)
            app = create_app(db_path=root / "term.db", sim_runs_dir=root / "runs", backtests_dir=root / "bt")
            mgr: SimManager = app.state.sim_manager

            # Controllable barrier: pauses worker after 15 events until test queries HTTP & sends pause!
            entered_gate = threading.Event()
            release_gate = threading.Event()

            def step_hook(run_id: str, events_processed: int) -> None:
                if events_processed == 15 and not entered_gate.is_set():
                    entered_gate.set()
                    release_gate.wait(timeout=10.0)

            mgr.set_step_hook(step_hook)

            srv = _LiveAppServer(app)
            srv.start()
            try:
                with httpx.Client(base_url=srv.base_url, trust_env=False, timeout=5.0) as client:
                    # 1. Create paused run & launch in background
                    r_cr = client.post(
                        "/api/c2c/sim/runs",
                        json={
                            "preset": "demo",
                            "shock_name": "BASE",
                            "master_seed": 7,
                            "buyer_strategy": "B2",
                            "seller_strategy": "S2",
                            "auto_run": False,
                        },
                    )
                    self.assertEqual(r_cr.status_code, 201)
                    run_id = r_cr.json()["meta"]["run_id"]

                    r_go = client.post(f"/api/c2c/sim/runs/{run_id}/run", json={})
                    self.assertEqual(r_go.status_code, 202)
                    self.assertTrue(entered_gate.wait(timeout=8.0), "Worker never reached barrier")

                    # 2. While worker is STILL RUNNING (blocked at barrier), GET state, events, and manual API MUST return fast!
                    t0 = time.perf_counter()
                    r_st = client.get(f"/api/c2c/sim/runs/{run_id}")
                    r_ev = client.get(f"/api/c2c/sim/runs/{run_id}/events?stream=events&limit=20")
                    r_manual = client.get("/api/c2c/state")
                    elapsed = time.perf_counter() - t0
                    self.assertEqual(r_st.status_code, 200)
                    self.assertEqual(r_st.json()["status"], "RUNNING")
                    self.assertEqual(r_ev.status_code, 200)
                    self.assertEqual(r_manual.status_code, 200)
                    self.assertLess(elapsed, 2.0, f"GET blocked while RUNNING ({elapsed:.2f}s)!")

                    # Competing step while RUNNING must immediately return 409 Conflict!
                    r_conf = client.post(f"/api/c2c/sim/runs/{run_id}/step", json={"steps": 1})
                    self.assertEqual(r_conf.status_code, 409)

                    # 3. Issue pause in a thread, release gate so worker hits event boundary and pauses cleanly!
                    pause_holder: dict = {}

                    def do_pause() -> None:
                        with httpx.Client(base_url=srv.base_url, trust_env=False, timeout=8.0) as c2:
                            pause_holder["resp"] = c2.post(f"/api/c2c/sim/runs/{run_id}/pause", json={})

                    pt = threading.Thread(target=do_pause)
                    pt.start()
                    time.sleep(0.05)
                    release_gate.set()
                    pt.join(timeout=8.0)
                    self.assertEqual(pause_holder["resp"].status_code, 200)
                    paused_state = pause_holder["resp"].json()
                    self.assertEqual(paused_state["status"], "PAUSED")
                    self.assertFalse(paused_state["meta"]["finished"])
                    self.assertLess(paused_state["meta"]["events_processed"], 100)

                    # 4. Step once, then resume to completion
                    r_s1 = client.post(f"/api/c2c/sim/runs/{run_id}/step", json={"steps": 1})
                    self.assertEqual(r_s1.status_code, 200)
                    mgr.set_step_hook(None)
                    r_go2 = client.post(f"/api/c2c/sim/runs/{run_id}/run", json={})
                    self.assertEqual(r_go2.status_code, 202)
                    deadline = time.time() + 15.0
                    final_st = None
                    while time.time() < deadline:
                        final_st = client.get(f"/api/c2c/sim/runs/{run_id}").json()
                        if final_st["status"] == "COMPLETED":
                            break
                        time.sleep(0.05)
                    self.assertEqual(final_st["status"], "COMPLETED")

                    # Compare against uninterrupted fresh run!
                    r_ref = client.post(
                        "/api/c2c/sim/runs",
                        json={
                            "preset": "demo",
                            "shock_name": "BASE",
                            "master_seed": 7,
                            "buyer_strategy": "B2",
                            "seller_strategy": "S2",
                            "auto_run": True,
                        },
                    )
                    ref_id = r_ref.json()["meta"]["run_id"]
                    deadline = time.time() + 15.0
                    ref_st = None
                    while time.time() < deadline:
                        ref_st = client.get(f"/api/c2c/sim/runs/{ref_id}").json()
                        if ref_st["status"] == "COMPLETED":
                            break
                        time.sleep(0.05)
                    self.assertEqual(ref_st["status"], "COMPLETED")
                    self.assertEqual(final_st["summary"]["result_digest"], ref_st["summary"]["result_digest"])
                    self.assertEqual(final_st["summary"]["trades"], ref_st["summary"]["trades"])
                    self.assertEqual(final_st["summary"]["welfare_fen"], ref_st["summary"]["welfare_fen"])
            finally:
                release_gate.set()
                srv.stop()

    def test_c_compare_preserves_other_custom_agent_strategy(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_ccmp_") as td:
            root = Path(td)
            mgr = SimManager(sim_runs_dir=root / "runs", backtests_dir=root / "bt")
            created = mgr.create_run(
                preset="demo",
                shock_name="BASE",
                master_seed=7,
                buyer_strategy="B2",
                seller_strategy="S2",
                target_agent_id="ws_01",
                target_strategy="S0",
                auto_run=False,
            )
            run_id = created["meta"]["run_id"]
            cmp = mgr.compare_agent_strategies(run_id, "wb_01", ["B1", "B2"])
            self.assertEqual(cmp["run_id"], run_id)
            self.assertEqual(cmp["agent_id"], "wb_01")
            self.assertEqual(cmp["input_digest"], created["meta"]["input_digest"])
            # Verify ws_01 stayed S0 in the comparison runs!
            for row in cmp["comparisons"]:
                self.assertEqual(row["strategy_map"]["ws_01"], "S0")

    # ------------------------------------------------------------------
    # Bug D: Frontend state isolation & out-of-order response protection (Node.js ESM harness)
    # ------------------------------------------------------------------
    def test_d_frontend_sim_view_out_of_order_and_cross_run_isolation(self) -> None:
        script = Path(__file__).resolve().parent / "test_v031_frontend_sim_view.mjs"
        res = subprocess.run(["node", str(script)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"Frontend Node test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")

    # ------------------------------------------------------------------
    # Bug E: Exact clock/book/event resume across manager restart (17:50 -> 18:23 -> 18:53)
    # ------------------------------------------------------------------
    def test_e_exact_resume_1750_to_1823_restart_to_1853_and_tamper_guard(self) -> None:
        t_1823 = parse_beijing_time("2026-12-31T18:23:00+08:00")
        t_1853 = parse_beijing_time("2026-12-31T18:53:00+08:00")

        with tempfile.TemporaryDirectory(prefix="tokenx_v031_e_") as td:
            root = Path(td)
            # Path 1: Restarted path
            mgr1 = SimManager(sim_runs_dir=root / "runs1", backtests_dir=root / "bt1")
            r1 = mgr1.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2", auto_run=False)
            run_id = r1["meta"]["run_id"]
            st_1823_before = mgr1.advance_run(run_id, delta_minutes=33)
            self.assertEqual(st_1823_before["live_book"]["sim_time_s"], t_1823)
            self.assertEqual(st_1823_before["live_book"]["buyers_count"], 6)
            self.assertEqual(st_1823_before["live_book"]["sellers_count"], 6)
            mgr1.close_all()

            # Brand-new manager simulating full server restart!
            mgr2 = SimManager(sim_runs_dir=root / "runs1", backtests_dir=root / "bt1")
            # First GET after restart MUST immediately return exact 18:23:00 book (NOT empty!)
            st_1823_after = mgr2.get_run_state(run_id)
            self.assertEqual(st_1823_after["live_book"], st_1823_before["live_book"])
            self.assertEqual(st_1823_after["meta"]["sim_time_s"], t_1823)

            # Fast-forward +30 min MUST land at EXACT 18:53:00 (NOT 18:52:32!)
            st_1853_restarted = mgr2.advance_run(run_id, delta_minutes=30)
            self.assertEqual(st_1853_restarted["live_book"]["sim_time_s"], t_1853)
            self.assertEqual(st_1853_restarted["meta"]["sim_time_display"], "2026-12-31 18:53:00")

            # Finish restarted run
            mgr2.start_run_background(run_id)
            deadline = time.time() + 15.0
            final_restarted = None
            while time.time() < deadline:
                final_restarted = mgr2.get_run_state(run_id)
                if final_restarted["status"] == "COMPLETED":
                    break
                time.sleep(0.05)
            self.assertEqual(final_restarted["status"], "COMPLETED")
            mgr2.close_all()

            # Path 2: Uninterrupted reference path
            mgr_ref = SimManager(sim_runs_dir=root / "runs2", backtests_dir=root / "bt2")
            r_ref = mgr_ref.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2", auto_run=False)
            ref_id = r_ref["meta"]["run_id"]
            st_1823_ref = mgr_ref.advance_run(ref_id, delta_minutes=33)
            st_1853_ref = mgr_ref.advance_run(ref_id, delta_minutes=30)
            self.assertEqual(st_1823_after["live_book"], st_1823_ref["live_book"])
            self.assertEqual(st_1853_restarted["live_book"], st_1853_ref["live_book"])
            self.assertEqual(st_1853_restarted["summary"]["trades"], st_1853_ref["summary"]["trades"])
            self.assertEqual(st_1853_restarted["summary"]["agents"], st_1853_ref["summary"]["agents"])

            mgr_ref.start_run_background(ref_id)
            deadline = time.time() + 15.0
            final_ref = None
            while time.time() < deadline:
                final_ref = mgr_ref.get_run_state(ref_id)
                if final_ref["status"] == "COMPLETED":
                    break
                time.sleep(0.05)
            self.assertEqual(final_ref["status"], "COMPLETED")
            self.assertEqual(final_restarted["summary"]["result_digest"], final_ref["summary"]["result_digest"])
            self.assertEqual(final_restarted["summary"]["trades"], final_ref["summary"]["trades"])
            self.assertEqual(final_restarted["summary"]["agents"], final_ref["summary"]["agents"])
            mgr_ref.close_all()

            # Tamper guard: mutating checkpoint digest MUST block resume AND preserve original sim.db!
            mgr3 = SimManager(sim_runs_dir=root / "runs3", backtests_dir=root / "bt3")
            rt = mgr3.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2", auto_run=False)
            tid = rt["meta"]["run_id"]
            mgr3.step_run(tid, steps=5)
            mgr3.close_all()

            run_dir = root / "runs3" / tid
            db_bytes_before = (run_dir / "sim.db").read_bytes()
            ptr_file = run_dir / "current.json"
            gen_dir = run_dir / json.loads(ptr_file.read_text(encoding="utf-8"))["dir"] if ptr_file.exists() else run_dir
            ckpt_file = gen_dir / "checkpoint.json"
            self.assertTrue(ckpt_file.exists())
            ckpt_orig_text = ckpt_file.read_text(encoding="utf-8")
            ckpt = json.loads(ckpt_orig_text)
            ckpt["state_digest"] = "0000tampered0000"
            ckpt_file.write_text(json.dumps(ckpt), encoding="utf-8")

            mgr4 = SimManager(sim_runs_dir=root / "runs3", backtests_dir=root / "bt3")
            with self.assertRaises(Exception):
                mgr4.step_run(tid, steps=1)
            # Original sim.db MUST remain intact!
            self.assertEqual((run_dir / "sim.db").read_bytes(), db_bytes_before)

            # Orphan RUNNING status on disk after crash MUST recover as PAUSED (not stuck RUNNING!)
            from tokenx.c2c.sim.web_api import _compute_checkpoint_integrity_digest, _sha256_text

            ckpt_ok = json.loads(ckpt_orig_text)
            ckpt_ok["status"] = "RUNNING"
            ckpt_ok["checkpoint_integrity_digest"] = _compute_checkpoint_integrity_digest(ckpt_ok)
            ckpt_ok_text = json.dumps(ckpt_ok)
            ckpt_file.write_text(ckpt_ok_text, encoding="utf-8")
            meta_f = gen_dir / "meta.json"
            meta_d = json.loads(meta_f.read_text(encoding="utf-8"))
            meta_d["status"] = "RUNNING"
            meta_text = json.dumps(meta_d)
            meta_f.write_text(meta_text, encoding="utf-8")
            if ptr_file.exists():
                ptr_d = json.loads(ptr_file.read_text(encoding="utf-8"))
                ptr_d["status"] = "RUNNING"
                ptr_d["checkpoint_integrity_digest"] = ckpt_ok["checkpoint_integrity_digest"]
                ptr_d["checkpoint_sha256"] = _sha256_text(ckpt_ok_text)
                ptr_d["meta_sha256"] = _sha256_text(meta_text)
                if isinstance(ptr_d.get("files"), dict):
                    if "checkpoint.json" in ptr_d["files"]:
                        ptr_d["files"]["checkpoint.json"]["sha256"] = ptr_d["checkpoint_sha256"]
                    if "meta.json" in ptr_d["files"]:
                        ptr_d["files"]["meta.json"]["sha256"] = ptr_d["meta_sha256"]
                ptr_file.write_text(json.dumps(ptr_d), encoding="utf-8")
            mgr5 = SimManager(sim_runs_dir=root / "runs3", backtests_dir=root / "bt3")
            st_rec = mgr5.get_run_state(tid)
            self.assertEqual(st_rec["status"], "PAUSED")

    # ------------------------------------------------------------------
    # Bug F: Code fingerprint resume protection, duplicate seed rejection, non-zero CLI exit on failure
    # ------------------------------------------------------------------
    def test_f_code_fingerprint_resume_guard_duplicate_seeds_and_corrupt_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_f_") as td:
            out_dir = Path(td) / "bt_f"
            s1 = run_backtest_batch(
                batch_id="bt_f",
                mode="primary",
                out_dir=out_dir,
                preset="demo",
                shocks=["BASE"],
                seeds=[7, 11],
                experiments=["primary"],
                max_workers=1,
                bootstrap_resamples=200,
            )
            manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("code_fingerprint", manifest)
            self.assertEqual(len(manifest["code_fingerprint"]), 64)
            self.assertEqual(manifest.get("engine_version"), ENGINE_VERSION)

            # Tampering code_fingerprint in progress.json MUST block --resume!
            prog_f = out_dir / "progress.json"
            prog = json.loads(prog_f.read_text(encoding="utf-8"))
            self.assertEqual(prog["code_fingerprint"], manifest["code_fingerprint"])
            prog["code_fingerprint"] = "deadbeef" * 8
            prog_f.write_text(json.dumps(prog), encoding="utf-8")

            with self.assertRaises(ValueError):
                run_backtest_batch(
                    batch_id="bt_f",
                    mode="primary",
                    out_dir=out_dir,
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[7, 11],
                    experiments=["primary"],
                    max_workers=1,
                    resume=True,
                )

            # Corrupt progress.json MUST block --resume cleanly!
            prog_f.write_text("{corrupt json", encoding="utf-8")
            with self.assertRaises(ValueError):
                run_backtest_batch(
                    batch_id="bt_f",
                    mode="primary",
                    out_dir=out_dir,
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[7, 11],
                    experiments=["primary"],
                    max_workers=1,
                    resume=True,
                )

            # Duplicate seeds MUST be rejected (and CLI must return non-zero!)
            with self.assertRaises(ValueError):
                run_backtest_batch(
                    batch_id="bt_dup",
                    mode="primary",
                    out_dir=Path(td) / "bt_dup",
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[7, 7],
                    experiments=["primary"],
                    max_workers=1,
                )
            rc = sim_cli_main(["backtest", "--preset", "demo", "--seeds", "7,7", "--out-dir", str(Path(td) / "bt_cli_dup")])
            self.assertNotEqual(rc, 0)

    def test_e_mid_second_restart_and_legacy_readonly_protection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_emid_") as td:
            root = Path(td)
            # 1. Step strictly into a mid-second boundary (where next event is at the SAME second!), restart, finish!
            mgr1 = SimManager(sim_runs_dir=root / "r1", backtests_dir=root / "b1")
            c1 = mgr1.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2", auto_run=False)
            rid = c1["meta"]["run_id"]
            # Find a step where remaining heap still has another event at the SAME timestamp
            found_mid = False
            for _ in range(80):
                mgr1.step_run(rid, steps=1)
                mrun = mgr1._runs[rid]
                if mrun.engine and mrun.engine._heap and mrun.engine._heap[0].timestamp_s == mrun.engine._current_s:
                    found_mid = True
                    break
            self.assertTrue(found_mid, "Expected to find a mid-second boundary in demo seed 7")
            st_mid = mgr1.get_run_state(rid)
            mgr1.close_all()

            mgr2 = SimManager(sim_runs_dir=root / "r1", backtests_dir=root / "b1")
            self.assertEqual(mgr2.get_run_state(rid)["live_book"], st_mid["live_book"])
            mgr2.start_run_background(rid)
            deadline = time.time() + 15.0
            st_end = None
            while time.time() < deadline:
                st_end = mgr2.get_run_state(rid)
                if st_end["status"] == "COMPLETED":
                    break
                time.sleep(0.05)
            self.assertEqual(st_end["status"], "COMPLETED")
            mgr2.close_all()

            # Compare against uninterrupted reference
            bp = generate_world_blueprint(preset="demo", shock_name="BASE", master_seed=7)
            eng_ref = SimulationEngine(
                db_path=root / "ref.db",
                blueprint=bp,
                strategies={a.agent_id: build_strategy("B2" if a.side == "BUYER" else "S2") for a in bp.agents},
                strategy_params=load_strategy_params(),
            )
            try:
                ref_sum = eng_ref.run_to_end()
            finally:
                eng_ref.close()
            self.assertEqual(st_end["summary"]["result_digest"], ref_sum["result_digest"])

            # 2. Legacy v0.3 run without checkpoint.json: read-only open allowed, step/resume rejected!
            leg_dir = root / "r1" / "SIM-LEGACY-OLD"
            leg_dir.mkdir(parents=True)
            (leg_dir / "meta.json").write_text(
                json.dumps({"run_id": "SIM-LEGACY-OLD", "status": "PAUSED", "finished": False, "preset": "demo", "shock_name": "BASE", "master_seed": 7}),
                encoding="utf-8",
            )
            (leg_dir / "summary.json").write_text(json.dumps(ref_sum), encoding="utf-8")
            mgr3 = SimManager(sim_runs_dir=root / "r1", backtests_dir=root / "b1")
            st_leg = mgr3.get_run_state("SIM-LEGACY-OLD")
            self.assertEqual(st_leg["status"], "LEGACY_READONLY")
            with self.assertRaises(Exception):
                mgr3.step_run("SIM-LEGACY-OLD", steps=1)

    def test_f_resume_retries_failed_and_stats_two_sided_decomposition_did(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tokenx_v031_f2_") as td:
            root = Path(td)
            fresh_dir = root / "fresh"
            res_dir = root / "resumed"
            s_fresh = run_backtest_batch(
                batch_id="fresh",
                mode="quick",
                out_dir=fresh_dir,
                preset="demo",
                shocks=["BASE", "SELLER_RETURN"],
                seeds=[7, 11],
                experiments=["single_buyer", "single_seller", "market_wide"],
                include_ablations=True,
                max_workers=1,
                bootstrap_resamples=300,
            )
            self.assertTrue(s_fresh["validation_ok"])
            self.assertEqual(s_fresh["early_entry_violation_total"], 0)
            self.assertTrue((fresh_dir / "trades.csv").exists())
            self.assertTrue((fresh_dir / "markdown_events.csv").exists())

            # Check Section 4 stats: two-sided sum, 3 denominators, decomposition, DiD, markdown diagnostics!
            mw_b1s1 = s_fresh["market_wide_by_shock"]["BASE"]["B1+S1"]
            self.assertAlmostEqual(
                mw_b1s1["mean_buyer_total_utility_fen"] + mw_b1s1["mean_seller_total_utility_fen"],
                mw_b1s1["mean_welfare_fen"],
                places=1,
            )
            self.assertIn("abs_negative_utility_rate", s_fresh["single_buyer_by_shock"]["BASE"]["B2"])
            self.assertIn("settled_negative_utility_rate", s_fresh["single_buyer_by_shock"]["BASE"]["B2"])
            self.assertIn("underperform_rate", s_fresh["paired_comparisons_by_shock"]["BASE"]["SB_B2_minus_B1"])
            dec = s_fresh["primary_decomposition"]
            self.assertTrue(dec["available"])
            self.assertAlmostEqual(
                dec["mean_cash_payment_saving_fen"] + dec["mean_friction_saving_fen"] + dec["mean_task_value_delta_fen"],
                dec["mean_diff_fen"],
                places=2,
            )
            self.assertIn("SELLER_RETURN", s_fresh["shock_vs_base_did"])
            self.assertIn("SB_B2_minus_B1", s_fresh["shock_vs_base_did"]["SELLER_RETURN"])

            # Simulate interrupted progress.json with half completed + 1 failed -> resume MUST retry & match fresh!
            res_dir.mkdir(parents=True)
            prog = json.loads((fresh_dir / "progress.json").read_text(encoding="utf-8"))
            all_keys = sorted(prog["completed_runs"].keys())
            kept = {k: prog["completed_runs"][k] for k in all_keys[: len(all_keys) // 2]}
            failed_key = all_keys[len(all_keys) // 2]
            prog["completed_runs"] = kept
            prog["completed_count"] = len(kept)
            prog["failed_runs"] = {failed_key: "SimulatedCrash: transient"}
            prog["failed_count"] = 1
            (res_dir / "progress.json").write_text(json.dumps(prog), encoding="utf-8")

            s_res = run_backtest_batch(
                batch_id="resumed",
                mode="quick",
                out_dir=res_dir,
                preset="demo",
                shocks=["BASE", "SELLER_RETURN"],
                seeds=[7, 11],
                experiments=["single_buyer", "single_seller", "market_wide"],
                include_ablations=True,
                max_workers=2,
                resume=True,
                bootstrap_resamples=300,
            )
            self.assertTrue(s_res["validation_ok"])
            self.assertEqual(len(s_res["failed_runs"]), 0)
            self.assertEqual(s_res["primary_test_b2_vs_b1_base"], s_fresh["primary_test_b2_vs_b1_base"])
            self.assertEqual(s_res["market_wide_by_shock"], s_fresh["market_wide_by_shock"])


if __name__ == "__main__":
    unittest.main()
