"""Regression tests for TokenX v0.3.2 Fixes C (resume integrity), D (checkpoint/concurrency), and E (createRun/anonymization)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tokenx.c2c.errors import ConflictError
from tokenx.c2c.sim.cli import main as sim_cli_main
from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import run_backtest_batch
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.web_api import SimManager
from tokenx.c2c.sim.workload import generate_world_blueprint


class TestV032FixesCDE(unittest.TestCase):
    def test_c_resume_rejects_tampered_welfare_digests_rows_duplicate_keys_and_missing_ckpt(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory(prefix="tx_v032_c_") as td:
            root = Path(td)
            base_dir = root / "base_ok"
            rc_init = sim_cli_main(
                ["backtest", "--preset", "demo", "--seeds", "7", "--workers", "1", "--batch-id", "c_ok", "--out-dir", str(base_dir)]
            )
            self.assertEqual(rc_init, 0)
            s_ok = json.loads((base_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(s_ok["validation_ok"])
            self.assertTrue((base_dir / "lots.csv").exists(), "Batch must export lots.csv")

            def _copy_and_tamper(name: str, mutator) -> tuple[Path, str]:
                d = root / name
                shutil.copytree(base_dir, d)
                pf = d / "progress.json"
                raw_before = pf.read_text(encoding="utf-8")
                obj = json.loads(raw_before)
                mutator(obj, pf)
                return d, pf.read_text(encoding="utf-8")

            # 1. Tamper SB_B1 welfare_fen += 1000
            def m_welfare(obj, pf):
                obj["completed_runs"]["BASE__s7__SB_B1"]["welfare_fen"] += 1000
                pf.write_text(json.dumps(obj), encoding="utf-8")

            # 2. Tamper result_digest -> 64 zeros
            def m_res_digest(obj, pf):
                obj["completed_runs"]["BASE__s7__SB_B1"]["result_digest"] = "0" * 64
                pf.write_text(json.dumps(obj), encoding="utf-8")

            # 3. Tamper input_digest -> 64 zeros
            def m_in_digest(obj, pf):
                obj["completed_runs"]["BASE__s7__SB_B1"]["input_digest"] = "0" * 64
                pf.write_text(json.dumps(obj), encoding="utf-8")

            # 4. Tamper single agent row
            def m_agent(obj, pf):
                obj["completed_runs"]["BASE__s7__SB_B1"]["agents"][0]["net_utility_fen"] += 10
                pf.write_text(json.dumps(obj), encoding="utf-8")

            # 5. Tamper single trade row
            def m_trade(obj, pf):
                trs = obj["completed_runs"]["BASE__s7__SB_B1"]["trades"]
                self.assertTrue(len(trs) > 0)
                trs[0]["buyer_task_value_fen"] += 50
                pf.write_text(json.dumps(obj), encoding="utf-8")

            # 6. Duplicate JSON key in progress.json
            def m_dup_json(obj, pf):
                txt = json.dumps(obj)
                txt = txt.replace('{"batch_id":', '{"batch_id":"dup","batch_id":', 1)
                pf.write_text(txt, encoding="utf-8")

            for name, fn, expected_substrs in (
                ("t_welfare", m_welfare, ("BASE__s7__SB_B1", "welfare_fen")),
                ("t_res_dig", m_res_digest, ("BASE__s7__SB_B1", "result_digest")),
                ("t_in_dig", m_in_digest, ("BASE__s7__SB_B1", "input_digest")),
                ("t_agent", m_agent, ("BASE__s7__SB_B1", "net_utility_fen")),
                ("t_trade", m_trade, ("BASE__s7__SB_B1", "trades[")),
                ("t_dup_json", m_dup_json, ("重复键",)),
            ):
                d, prog_before = _copy_and_tamper(name, fn)
                summ_before = (d / "summary.json").read_text(encoding="utf-8")
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    rc = sim_cli_main(
                        ["backtest", "--preset", "demo", "--seeds", "7", "--workers", "1", "--batch-id", "c_ok", "--out-dir", str(d), "--resume"]
                    )
                err_txt = err_buf.getvalue()
                self.assertNotEqual(rc, 0, f"CLI --resume MUST fail on tampered case {name}")
                for sub in expected_substrs:
                    self.assertIn(sub, err_txt, f"Expected diagnostic {sub!r} in stderr for {name}, got: {err_txt}")
                # Original files MUST remain untouched!
                self.assertEqual((d / "progress.json").read_text(encoding="utf-8"), prog_before)
                self.assertEqual((d / "summary.json").read_text(encoding="utf-8"), summ_before)

            # 7. --resume on directory with NO progress.json MUST fail (never treat as fresh batch)
            empty_dir = root / "no_ckpt_dir"
            empty_dir.mkdir()
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc_empty = sim_cli_main(
                    ["backtest", "--preset", "demo", "--seeds", "7", "--workers", "1", "--batch-id", "c_empty", "--out-dir", str(empty_dir), "--resume"]
                )
            self.assertNotEqual(rc_empty, 0, "--resume without progress.json MUST fail")
            self.assertFalse((empty_dir / "summary.json").exists())

            # 8. Legitimate interrupted progress (1 missing + 1 failed) retries cleanly & matches from-scratch!
            retry_dir = root / "retry_ok"
            shutil.copytree(base_dir, retry_dir)
            pf_r = retry_dir / "progress.json"
            obj_r = json.loads(pf_r.read_text(encoding="utf-8"))
            del obj_r["completed_runs"]["BASE__s7__SB_B1"]
            obj_r["failed_runs"]["BASE__s7__SB_B1"] = "SimulatedCrash"
            obj_r["completed_count"] = len(obj_r["completed_runs"])
            obj_r["failed_count"] = 1
            pf_r.write_text(json.dumps(obj_r), encoding="utf-8")

            rc_r = sim_cli_main(
                ["backtest", "--preset", "demo", "--seeds", "7", "--workers", "1", "--batch-id", "c_ok", "--out-dir", str(retry_dir), "--resume"]
            )
            self.assertEqual(rc_r, 0, "Legitimate failed-job resume must succeed")
            s_retry = json.loads((retry_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s_retry["primary_test_b2_vs_b1_base"], s_ok["primary_test_b2_vs_b1_base"])

    def test_d_checkpoint_strategy_param_tamper_generational_atomicity_and_single_flight(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tx_v032_d_") as td:
            root = Path(td)
            sim_dir = root / "runs"
            bt_dir = root / "bt"

            # 1. Tampering ONLY strategy_params.buyer_budget_ratio (0.85 -> 0.01) at t=17:50 (zero trades!) MUST be rejected!
            m1 = SimManager(sim_dir, bt_dir)
            cr = m1.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2", auto_run=False)
            rid = cr["meta"]["run_id"]
            m1.close_all()

            run_dir = sim_dir / rid
            orig_db_bytes = (run_dir / "sim.db").read_bytes()
            # Tamper checkpoint.json (both top-level and active generation if present)
            cur_ptr = run_dir / "current.json"
            if cur_ptr.exists():
                gen_dir = run_dir / json.loads(cur_ptr.read_text(encoding="utf-8"))["dir"]
                ckpt_targets = [gen_dir / "checkpoint.json", run_dir / "checkpoint.json"]
            else:
                ckpt_targets = [run_dir / "checkpoint.json"]
            for cf in ckpt_targets:
                if cf.exists():
                    ck = json.loads(cf.read_text(encoding="utf-8"))
                    ck["strategy_params"]["buyer_budget_ratio"] = 0.01
                    cf.write_text(json.dumps(ck), encoding="utf-8")

            m2 = SimManager(sim_dir, bt_dir)
            with self.assertRaises(ConflictError):
                m2.advance_run(rid, delta_minutes=33)
            m2.close_all()
            self.assertEqual((run_dir / "sim.db").read_bytes(), orig_db_bytes, "Original sim.db MUST remain intact on verification failure")

            # 2. Generational crash consistency: if a newer partial generation exists (e.g. meta/summary written, no current.json swap),
            #    first GET after restart MUST return consistent generation (meta clock == live_book clock!)
            m3 = SimManager(sim_dir, bt_dir)
            cr2 = m3.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2", auto_run=False)
            rid2 = cr2["meta"]["run_id"]
            st_1750 = m3.get_run_state(rid2)
            m3.close_all()

            run_dir2 = sim_dir / rid2
            self.assertTrue((run_dir2 / "current.json").exists(), "v0.3.2 MUST write atomic generational current.json")
            # Simulate mid-write crash: top-level meta.json mutated to 18:23 while current.json still points to gen 1 (17:50)!
            fake_meta = dict(st_1750["meta"])
            fake_meta["sim_time_s"] = st_1750["meta"]["start_time_s"] + 33 * 60
            fake_meta["sim_time_display"] = "2026-12-31 18:23:00"
            (run_dir2 / "meta.json").write_text(json.dumps(fake_meta), encoding="utf-8")
            # Also leave an incomplete partial g000099 directory without updating current.json
            partial_gen = run_dir2 / "generations" / "g000099"
            partial_gen.mkdir(parents=True, exist_ok=True)
            (partial_gen / "meta.json").write_text(json.dumps(fake_meta), encoding="utf-8")

            m4 = SimManager(sim_dir, bt_dir)
            st_after = m4.get_run_state(rid2)
            self.assertEqual(
                st_after["meta"]["sim_time_s"],
                st_after["live_book"]["sim_time_s"],
                "Meta clock and live_book clock MUST come from the same confirmed generation!",
            )
            self.assertEqual(st_after["meta"]["sim_time_s"], st_1750["meta"]["sim_time_s"])
            m4.close_all()

            # 3. Single-flight concurrent first load after restart: two threads hit cache miss simultaneously via Barrier
            m5 = SimManager(sim_dir, bt_dir)
            barrier = threading.Barrier(2)
            orig_read_gen = m5._load_run_from_disk

            def hooked_load(r_id: str):
                # Synchronize right before loading so both threads truly race on cache miss
                return orig_read_gen(r_id)

            results: list[object] = []

            def worker_load():
                barrier.wait(timeout=5.0)
                results.append(m5._get_or_load_run(rid2))

            t1 = threading.Thread(target=worker_load)
            t2 = threading.Thread(target=worker_load)
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)
            self.assertEqual(len(results), 2)
            self.assertIs(results[0], results[1], "Concurrent first load MUST return the exact same ManagedRun instance & write_lock!")

            # 4. Competing start_run_background while write_lock is held by step/advance MUST raise ConflictError (NOT falsely report RUNNING!)
            mrun = results[0]
            mrun.write_lock.acquire()
            try:
                with self.assertRaises(ConflictError):
                    m5.start_run_background(rid2)
            finally:
                mrun.write_lock.release()
            m5.close_all()

    def test_e_buyer_observation_hides_counterparty_lot_id_and_preserves_determinism(self) -> None:
        cfg = load_scenarios_config()
        params = load_strategy_params()
        bp = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=1001, config=cfg)

        observed_wb07_pending_lot_ids: list[str] = []
        observed_wb07_purchased_lot_ids: list[str] = []
        leaks: list[str] = []

        class SpyWrapper:
            def __init__(self, inner, agent_id: str):
                self._inner = inner
                self.name = inner.name
                self._agent_id = agent_id

            def decide(self, obs):
                if self._agent_id == "wb_07":
                    for ps in obs.pending_settlements:
                        observed_wb07_pending_lot_ids.append(str(ps.get("lot_id", "")))
                    for l in obs.lots:
                        if l.holding_role == "PURCHASED":
                            observed_wb07_purchased_lot_ids.append(str(l.lot_id))
                    # Verify NO counterparty ID (ws_01..ws_08 / fs_01..fs_04 / SIMLOT-) appears in buyer Observation!
                    obs_blob = json.dumps(
                        {
                            "lots": [vars(l) for l in obs.lots],
                            "pending_settlements": list(obs.pending_settlements),
                            "open_buy_orders": list(obs.open_buy_orders),
                            "public_asks": [vars(a) for a in obs.public_asks],
                            "notified": [vars(n) for n in obs.notified_tasks],
                            "realized": [vars(r) for r in obs.realized_tasks],
                        },
                        ensure_ascii=False,
                    )
                    for bad_tok in ("ws_02", "WS_02", "SIMLOT-WS", "SIMLOT-FS"):
                        if bad_tok in obs_blob:
                            leaks.append(f"t={obs.now_s}: found {bad_tok}")
                return self._inner.decide(obs)

        strats_spy = {
            a.agent_id: SpyWrapper(build_strategy("B2" if a.side == "BUYER" else "S2"), a.agent_id)
            for a in bp.agents
        }
        strats_clean = {
            a.agent_id: build_strategy("B2" if a.side == "BUYER" else "S2")
            for a in bp.agents
        }

        with tempfile.TemporaryDirectory(prefix="tx_v032_e_") as td:
            e1 = SimulationEngine(db_path=Path(td) / "s1.db", blueprint=bp, strategies=strats_spy, strategy_params=params, record_snapshots=False)
            e2 = SimulationEngine(db_path=Path(td) / "s2.db", blueprint=bp, strategies=strats_clean, strategy_params=params, record_snapshots=False)
            try:
                s1 = e1.run_to_end()
                s2 = e2.run_to_end()
            finally:
                e1.close()
                e2.close()

        # Verify TRD-00000063 (wb_07 buying ws_02) actually occurred and audit still has internal SIMLOT-WS_02!
        wb07_trades = [t for t in s1["trades"] if t["buyer_user_id"] == "wb_07" and t["seller_user_id"] == "ws_02"]
        self.assertTrue(len(wb07_trades) >= 1, "Expected wb_07 to trade with ws_02 in BASE seed=1001")
        self.assertEqual(wb07_trades[0]["lot_id"], "SIMLOT-WS_02", "Audit layer MUST keep internal lot_id SIMLOT-WS_02")
        self.assertTrue(len(observed_wb07_purchased_lot_ids) > 0, "wb_07 should observe its purchased lot after settlement")
        self.assertEqual(leaks, [], f"Counterparty lot_id leaked into buyer Observation: {leaks[:5]}")
        self.assertEqual(s1["result_digest"], s2["result_digest"])

    def test_e_frontend_consecutive_create_run_out_of_order(self) -> None:
        script = Path(__file__).resolve().parent / "test_v032_frontend_sim_view.mjs"
        res = subprocess.run(["node", str(script)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"Node v0.3.2 frontend test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
