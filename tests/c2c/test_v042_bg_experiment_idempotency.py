"""v0.4.2 Section 1.1 tests: Atomic background experiment job registry, dispatch-failure recovery,
concurrency, stale-worker guard, legacy orphaned receipt migration, and 18:23->18:53 regression.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tokenx.c2c.errors import ConflictError
from tokenx.c2c.sim.rng import canonical_sha256
from tokenx.c2c.sim.web_api import CHECKPOINT_VERSION, EXPERIMENT_REGISTRY_VERSION, SimManager


def _wait_experiment_terminal(mgr: SimManager, batch_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = mgr.get_experiment(batch_id)
        if last["status"] not in ("ACCEPTED", "RUNNING"):
            return last
        time.sleep(0.05)
    raise TimeoutError(f"Experiment {batch_id} did not terminate within {timeout}s: {last}")


class TestV042BgExperimentIdempotency(unittest.TestCase):
    def test_1_thread_start_failure_same_instance_and_cold_restart_recovery(self) -> None:
        """Exact Section 1.1 reproducer on two independent fixtures: same-instance retry & cold-restart retry."""
        kw = dict(mode="quick", preset="demo", shocks=["BASE"], seeds=[7], batch_id="T41", idempotency_key="T41")

        # Path A: same SimManager instance retry
        with tempfile.TemporaryDirectory(prefix="tx_v042_11a_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            try:
                with patch("threading.Thread.start", side_effect=RuntimeError("cannot start worker")):
                    with self.assertRaisesRegex(RuntimeError, "cannot start worker"):
                        mgr.start_experiment_background(**kw)

                # Immediately queryable in list & get as DISPATCH_FAILED (NEVER NotFound or fake RUNNING!)
                listed = mgr.list_experiments()
                self.assertEqual(len(listed), 1)
                self.assertEqual(listed[0]["batch_id"], "T41")
                self.assertTrue(listed[0]["accepted"])
                self.assertEqual(listed[0]["status"], "DISPATCH_FAILED")
                self.assertEqual(listed[0]["attempt_no"], 1)
                self.assertFalse(listed[0]["export_ready"])
                self.assertIn("cannot start worker", listed[0]["error_message"])

                got = mgr.get_experiment("T41")
                self.assertEqual(got["status"], "DISPATCH_FAILED")
                self.assertTrue(got["accepted"])
                self.assertEqual(got["attempt_no"], 1)
                self.assertFalse(got["export_ready"])
                self.assertTrue(got["plan_digest"])

                # Unpatched retry recovers SAME logical batch_id T41 with attempt_no=2 (resume=False)!
                res2 = mgr.start_experiment_background(**kw)
                self.assertEqual(res2["batch_id"], "T41")
                self.assertEqual(res2["attempt_no"], 2)
                self.assertIn(res2["status"], ("RUNNING", "COMPLETED"))
                done = _wait_experiment_terminal(mgr, "T41")
                self.assertEqual(done["status"], "COMPLETED")
                self.assertTrue(done["export_ready"])
                self.assertIsNotNone(done["summary"])
                self.assertEqual(len(mgr.list_experiments()), 1)
            finally:
                mgr.close_all()

        # Path B: cold restart BEFORE retry
        with tempfile.TemporaryDirectory(prefix="tx_v042_11b_") as td:
            root = Path(td)
            mgr1 = SimManager(root / "runs", root / "bt")
            with patch("threading.Thread.start", side_effect=RuntimeError("cannot start worker")):
                with self.assertRaisesRegex(RuntimeError, "cannot start worker"):
                    mgr1.start_experiment_background(**kw)
            mgr1.close_all()

            mgr2 = SimManager(root / "runs", root / "bt")
            try:
                listed = mgr2.list_experiments()
                self.assertEqual(len(listed), 1)
                self.assertEqual(listed[0]["batch_id"], "T41")
                self.assertEqual(listed[0]["status"], "DISPATCH_FAILED")
                self.assertFalse(listed[0]["export_ready"])

                got = mgr2.get_experiment("T41")
                self.assertEqual(got["status"], "DISPATCH_FAILED")
                self.assertEqual(got["attempt_no"], 1)

                res2 = mgr2.start_experiment_background(**kw)
                self.assertEqual(res2["batch_id"], "T41")
                self.assertEqual(res2["attempt_no"], 2)
                done = _wait_experiment_terminal(mgr2, "T41")
                self.assertEqual(done["status"], "COMPLETED")
                self.assertTrue(done["export_ready"])
                # Replaying key after COMPLETED returns COMPLETED without creating a 2nd attempt!
                res3 = mgr2.start_experiment_background(**kw)
                self.assertEqual(res3["status"], "COMPLETED")
                self.assertEqual(res3["attempt_no"], 2)
                self.assertTrue(res3["replayed"])
            finally:
                mgr2.close_all()

    def test_2_concurrent_same_key_conflict_409_batch_id_collision_and_cache_delete(self) -> None:
        """Concurrent same-key spawns at most 1 worker; same-key diff-payload -> 409; diff-key same batch_id -> 409; deleting secondary cache keeps idempotency."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_11c_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            worker_starts = []
            start_barrier = threading.Barrier(6)

            def _hook(stage: str, bid: str, attempt: int, token: str) -> None:
                if stage == "after_worker_running":
                    worker_starts.append((bid, attempt, token))

            mgr.set_experiment_hook(_hook)
            results: list[dict] = []
            errs: list[BaseException] = []

            def _call() -> None:
                try:
                    start_barrier.wait(timeout=5.0)
                    r = mgr.start_experiment_background(
                        mode="primary",
                        preset="demo",
                        shocks=["BASE"],
                        seeds=[7],
                        experiments=["primary"],
                        batch_id="CONC-B1",
                        idempotency_key="K-CONC",
                    )
                    results.append(r)
                except BaseException as exc:
                    errs.append(exc)

            threads = [threading.Thread(target=_call) for _ in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=20.0)

            self.assertEqual(errs, [])
            self.assertEqual(len(results), 6)
            self.assertEqual({r["batch_id"] for r in results}, {"CONC-B1"})
            done = _wait_experiment_terminal(mgr, "CONC-B1")
            self.assertEqual(done["status"], "COMPLETED")
            self.assertEqual(len(worker_starts), 1, f"Must spawn strictly 1 worker, saw {worker_starts}")

            # Same key + different payload -> 409 ConflictError
            with self.assertRaises(ConflictError) as cm1:
                mgr.start_experiment_background(
                    mode="primary",
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[11],
                    experiments=["primary"],
                    batch_id="CONC-B1",
                    idempotency_key="K-CONC",
                )
            self.assertEqual(cm1.exception.code, "IDEMPOTENCY_CONFLICT")

            # Different key targeting SAME batch_id -> 409 ConflictError (never overwrite completed result!)
            orig_summary = (root / "bt" / "CONC-B1" / "summary.json").read_bytes()
            with self.assertRaises(ConflictError) as cm2:
                mgr.start_experiment_background(
                    mode="primary",
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[11],
                    experiments=["primary"],
                    batch_id="CONC-B1",
                    idempotency_key="K-OTHER",
                )
            self.assertEqual(cm2.exception.code, "BATCH_ID_CONFLICT")
            self.assertEqual((root / "bt" / "CONC-B1" / "summary.json").read_bytes(), orig_summary)

            # Delete secondary caches (_idempotency.json + .idem_receipts) & cold restart -> still deduplicates & guards!
            mgr.close_all()
            if (root / "runs" / "_idempotency.json").exists():
                (root / "runs" / "_idempotency.json").unlink()
            shutil.rmtree(root / "runs" / ".idem_receipts", ignore_errors=True)

            mgr2 = SimManager(root / "runs", root / "bt")
            try:
                rep = mgr2.start_experiment_background(
                    mode="primary",
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[7],
                    experiments=["primary"],
                    batch_id="CONC-B1",
                    idempotency_key="K-CONC",
                )
                self.assertEqual(rep["batch_id"], "CONC-B1")
                self.assertEqual(rep["status"], "COMPLETED")
                self.assertTrue(rep["replayed"])
            finally:
                mgr2.close_all()

    def test_3_stale_worker_delayed_writeback_ignored_and_legacy_orphan_migrated(self) -> None:
        """Delayed write-back from superseded worker token is ignored; legacy v0.4.1 orphaned RUNNING receipt recovers cleanly."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_11d_") as td:
            root = Path(td)
            # Part A: Stale worker write-back guard
            mgr = SimManager(root / "runs", root / "bt")
            try:
                a1_entered = threading.Event()
                release_a1 = threading.Event()

                def _hook(stage: str, bid: str, attempt: int, token: str) -> None:
                    if stage == "after_worker_running" and attempt == 1:
                        a1_entered.set()
                        release_a1.wait(timeout=10.0)
                        raise RuntimeError("delayed failure from stale attempt 1")

                mgr.set_experiment_hook(_hook)
                mgr.start_experiment_background(
                    mode="primary", preset="demo", shocks=["BASE"], seeds=[7],
                    experiments=["primary"], batch_id="STALE-1", idempotency_key="K-STALE",
                )
                self.assertTrue(a1_entered.wait(timeout=5.0))

                # Supersede attempt 1 with a new worker_token (simulating takeover by attempt 2)
                with mgr._lock:
                    mex = mgr._experiments["STALE-1"]
                    mex.attempt_no = 2
                    mex.worker_token = "NEW-AUTHORITATIVE-TOKEN"
                    mex.status = "RUNNING"
                    mgr._persist_experiment_job(mex)

                # Release stale attempt 1 -> it raises RuntimeError, but MUST NOT overwrite status to FAILED!
                release_a1.set()
                time.sleep(0.25)
                got = mgr.get_experiment("STALE-1")
                self.assertEqual(got["status"], "RUNNING")
                self.assertEqual(got["attempt_no"], 2)
                self.assertEqual(got["error_message"], "")
            finally:
                mgr.close_all()

            # Part B: Legacy v0.4.1 orphaned RUNNING receipt in .idem_receipts & _idempotency.json
            runs2 = root / "runs2"
            bt2 = root / "bt2"
            (runs2 / ".idem_receipts").mkdir(parents=True, exist_ok=True)
            bt2.mkdir(parents=True, exist_ok=True)
            payload = {
                "mode": "primary", "market_mode": "LEGACY", "preset": "demo",
                "shocks": ["BASE"], "seeds": [7], "experiments": ["primary"], "batch_id": "ORPHAN-41",
            }
            sk = "create_experiment::*::K-ORPHAN"
            rec = {
                "scope_key": sk,
                "op": "create_experiment",
                "key": "K-ORPHAN",
                "request_hash": canonical_sha256(payload),
                "committed_generation": 1,
                "response": {"batch_id": "ORPHAN-41", "status": "RUNNING", "mode": "primary"},
            }
            (runs2 / "_idempotency.json").write_text(json.dumps({sk: rec}), encoding="utf-8")

            mgr_leg = SimManager(runs2, bt2)
            try:
                # Must NOT return stale RUNNING without starting real execution!
                r_mig = mgr_leg.start_experiment_background(
                    mode="primary", market_mode="LEGACY", preset="demo",
                    shocks=["BASE"], seeds=[7], experiments=["primary"],
                    batch_id="ORPHAN-41", idempotency_key="K-ORPHAN",
                )
                self.assertEqual(r_mig["batch_id"], "ORPHAN-41")
                self.assertEqual(r_mig["attempt_no"], 2)
                done = _wait_experiment_terminal(mgr_leg, "ORPHAN-41")
                self.assertEqual(done["status"], "COMPLETED")
                self.assertTrue(done["export_ready"])
                self.assertTrue((bt2 / "ORPHAN-41" / "manifest.json").exists())
            finally:
                mgr_leg.close_all()

    def test_4_restart_reconciliation_pre_ckpt_valid_ckpt_corrupt_ckpt_and_post_manifest(self) -> None:
        """Cold restart handles: (a) before first checkpoint, (b) valid mid-batch checkpoint, (c) corrupt checkpoint explicit error, (d) manifest published before terminal commit."""
        kw = dict(mode="primary", preset="demo", shocks=["BASE"], seeds=[7], experiments=["primary"])

        # (d) Crash right AFTER manifest.json published, BEFORE terminal COMPLETED write to .experiment_jobs!
        with tempfile.TemporaryDirectory(prefix="tx_v042_11e_") as td:
            root = Path(td)
            mgr1 = SimManager(root / "runs", root / "bt")
            hit_pre_term = threading.Event()

            def _crash_before_terminal(stage: str, bid: str, attempt: int, token: str) -> None:
                if stage == "before_terminal_commit":
                    hit_pre_term.set()
                    # Simulate sudden kill leaving persisted status=RUNNING even though manifest.json is published
                    with mgr1._lock:
                        mgr1._experiments[bid].worker_token = "SIMULATED-CRASH-NO-WRITEBACK"

            mgr1.set_experiment_hook(_crash_before_terminal)
            mgr1.start_experiment_background(**kw, batch_id="POST-MF", idempotency_key="K-POST-MF")
            self.assertTrue(hit_pre_term.wait(timeout=20.0))
            mgr1.close_all()

            # Confirm job file still says RUNNING while manifest.json exists on disk
            job_files = list((root / "bt" / ".experiment_jobs").glob("job_*.json"))
            self.assertEqual(len(job_files), 1)
            raw_job = json.loads(job_files[0].read_text(encoding="utf-8"))
            self.assertEqual(raw_job["registry_version"], EXPERIMENT_REGISTRY_VERSION)
            self.assertEqual(raw_job["status"], "RUNNING")
            self.assertTrue((root / "bt" / "POST-MF" / "manifest.json").exists())

            # Cold restart reconciles directly to COMPLETED & export_ready=True WITHOUT re-running!
            mgr2 = SimManager(root / "runs", root / "bt")
            try:
                got = mgr2.get_experiment("POST-MF")
                self.assertEqual(got["status"], "COMPLETED")
                self.assertTrue(got["export_ready"])
                self.assertEqual(got["attempt_no"], 1)
            finally:
                mgr2.close_all()

        # (b) & (c): Valid partial progress.json resumes cleanly; corrupted progress.json raises explicit ConflictError!
        with tempfile.TemporaryDirectory(prefix="tx_v042_11f_") as td:
            root = Path(td)
            # First run cleanly to obtain a genuine progress.json, then truncate 1 run to simulate mid-batch interruption
            m_seed = SimManager(root / "r_seed", root / "bt")
            m_seed.start_experiment_background(**kw, batch_id="PART-OK", idempotency_key="K-PART")
            _wait_experiment_terminal(m_seed, "PART-OK")
            m_seed.close_all()

            # Turn PART-OK into an interrupted 2/3 partial checkpoint (removing manifest/summary, dropping 1 run)
            bdir = root / "bt" / "PART-OK"
            for fdel in ("manifest.json", "summary.json", "report.md", "runs.csv"):
                (bdir / fdel).unlink()
            prog = json.loads((bdir / "progress.json").read_text(encoding="utf-8"))
            drop_k = sorted(prog["completed_runs"].keys())[0]
            del prog["completed_runs"][drop_k]
            prog["completed_count"] = len(prog["completed_runs"])
            (bdir / "progress.json").write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")

            # Mark job file as RUNNING to simulate process crash mid-batch
            jf = next((root / "bt" / ".experiment_jobs").glob("job_*.json"))
            jobj = json.loads(jf.read_text(encoding="utf-8"))
            jobj["status"] = "RUNNING"
            jf.write_text(json.dumps(jobj, ensure_ascii=False), encoding="utf-8")

            # Clone for corrupt-checkpoint test BEFORE resuming!
            corrupt_root = root / "corrupt_clone"
            shutil.copytree(root / "bt", corrupt_root / "bt")
            (corrupt_root / "bt" / "PART-OK" / "progress.json").write_text("{corrupt_json", encoding="utf-8")

            # Valid partial -> cold restart marks INTERRUPTED -> retry resumes cleanly to COMPLETED!
            m_ok = SimManager(root / "r_ok", root / "bt")
            try:
                self.assertEqual(m_ok.get_experiment("PART-OK")["status"], "INTERRUPTED")
                self.assertFalse(m_ok.get_experiment("PART-OK")["export_ready"])
                r_res = m_ok.start_experiment_background(**kw, batch_id="PART-OK", idempotency_key="K-PART")
                self.assertEqual(r_res["attempt_no"], 2)
                done = _wait_experiment_terminal(m_ok, "PART-OK")
                self.assertEqual(done["status"], "COMPLETED")
                self.assertTrue(done["export_ready"])
            finally:
                m_ok.close_all()

            # Corrupt partial -> cold restart marks INTERRUPTED -> retry raises explicit ConflictError & marks FAILED!
            m_bad = SimManager(corrupt_root / "r_bad", corrupt_root / "bt")
            try:
                self.assertEqual(m_bad.get_experiment("PART-OK")["status"], "INTERRUPTED")
                with self.assertRaises(ConflictError) as cm:
                    m_bad.start_experiment_background(**kw, batch_id="PART-OK", idempotency_key="K-PART")
                self.assertEqual(cm.exception.code, "CORRUPT_CHECKPOINT")
                self.assertEqual(m_bad.get_experiment("PART-OK")["status"], "FAILED")
                self.assertFalse(m_bad.get_experiment("PART-OK")["export_ready"])
                # Corrupt progress.json was NOT overwritten!
                self.assertEqual((corrupt_root / "bt" / "PART-OK" / "progress.json").read_text(encoding="utf-8"), "{corrupt_json")
            finally:
                m_bad.close_all()

    def test_5_demo_seed7_1823_precommit_fail_and_1853_lost_reply_regression(self) -> None:
        """Section 1.1 regression: demo seed=7 at 18:23 pre-commit fail stays 18:23; post-commit lost reply retries to 18:53 (never 19:23)."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_11reg_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            try:
                cr = mgr.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
                rid = cr["meta"]["run_id"]
                st23 = mgr.advance_run(rid, delta_minutes=33, idempotency_key="adv-1823")
                self.assertEqual(st23["meta"]["sim_time_display"], "2026-12-31 18:23:00")
                gen23 = st23["snapshot_generation"]

                # Pre-commit failure on +30m -> clock stays 18:23, generation unchanged
                mgr.set_persist_hook(lambda st, r, g: (_ for _ in ()).throw(OSError("pre-commit fail")) if st == "before_current_commit" else None)
                with self.assertRaises(OSError):
                    mgr.advance_run(rid, delta_minutes=30, idempotency_key="adv-1853")
                mgr.set_persist_hook(None)
                self.assertEqual(mgr.get_run_state(rid)["meta"]["sim_time_display"], "2026-12-31 18:23:00")
                self.assertEqual(mgr.get_run_state(rid)["snapshot_generation"], gen23)

                # Post-commit lost reply (error AFTER current.json commit!) -> cold restart + retry returns 18:53, NEVER 19:23!
                mgr.set_persist_hook(lambda st, r, g: (_ for _ in ()).throw(RuntimeError("lost reply after commit")) if st == "after_idem_commit" else None)
                with self.assertRaises(RuntimeError):
                    mgr.advance_run(rid, delta_minutes=30, idempotency_key="adv-1853")
                mgr.set_persist_hook(None)
                mgr.close_all()

                mgr2 = SimManager(root / "runs", root / "bt")
                try:
                    ptr = json.loads((root / "runs" / rid / "current.json").read_text(encoding="utf-8"))
                    self.assertEqual(ptr["checkpoint_version"], CHECKPOINT_VERSION)
                    st53 = mgr2.advance_run(rid, delta_minutes=30, idempotency_key="adv-1853")
                    self.assertEqual(st53["meta"]["sim_time_display"], "2026-12-31 18:53:00")
                    gen53 = st53["snapshot_generation"]
                    # Replaying old key adv-1823 returns 18:23 receipt WITHOUT changing current generation!
                    old_rep = mgr2.advance_run(rid, delta_minutes=33, idempotency_key="adv-1823")
                    self.assertEqual(old_rep["meta"]["sim_time_display"], "2026-12-31 18:23:00")
                    self.assertEqual(mgr2.get_run_state(rid)["snapshot_generation"], gen53)
                    self.assertEqual(mgr2.get_run_state(rid)["meta"]["sim_time_display"], "2026-12-31 18:53:00")
                finally:
                    mgr2.close_all()
            finally:
                mgr.close_all()


if __name__ == "__main__":
    unittest.main()
