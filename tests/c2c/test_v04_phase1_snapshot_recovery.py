"""Phase 1.1 regression & fault-injection tests for TokenX v0.4.0 snapshot commit, rollback, and strict manifest verification."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from tokenx.c2c.errors import ConflictError
from tokenx.c2c.sim.web_api import SimManager


class TestV04Phase1SnapshotRecovery(unittest.TestCase):
    def test_pre_commit_oserror_rolls_back_same_process_and_retry_advances_once_to_1853(self) -> None:
        """Exact Section 1.1 reproducer: demo/seed=7 17:50 -> 18:23 (61 events), fail before current.json on +30m, retry lands 18:53."""
        with tempfile.TemporaryDirectory(prefix="tx_v04_p1_pre_") as td:
            root = Path(td)
            # Continuous uninterrupted reference run: 17:50 -> 18:53
            ref_mgr = SimManager(root / "ref_runs", root / "ref_bt")
            ref_cr = ref_mgr.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
            ref_id = ref_cr["meta"]["run_id"]
            ref_1853 = ref_mgr.advance_run(ref_id, delta_minutes=63)
            ref_events = ref_mgr.get_run_events(ref_id, stream="events", limit=200)["items"]
            ref_decisions = ref_mgr.get_run_events(ref_id, stream="decisions", limit=200)["items"]
            ref_mgr.close_all()

            # Fault-injected run: 17:50 -> 18:23 (verify 61 processed events)
            mgr = SimManager(root / "runs", root / "bt")
            cr = mgr.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
            rid = cr["meta"]["run_id"]
            st_1823 = mgr.advance_run(rid, delta_minutes=33)
            self.assertEqual(st_1823["meta"]["sim_time_display"], "2026-12-31 18:23:00")
            self.assertEqual(st_1823["meta"]["events_processed"], 61)

            # Inject ONE OSError right before replacing current.json during +30m advance!
            fired = {"count": 0}

            def fail_once_before_commit(stage: str, run_id: str, next_gen: int) -> None:
                if stage == "before_current_commit" and fired["count"] == 0:
                    fired["count"] += 1
                    raise OSError("Simulated disk I/O error right before atomic current.json swap")

            mgr.set_persist_hook(fail_once_before_commit)
            with self.assertRaises(OSError):
                mgr.advance_run(rid, delta_minutes=30, idempotency_key="adv-30-retry-key")
            self.assertEqual(fired["count"], 1)

            # 1) Same-process views MUST ALL stay at confirmed 18:23 / 61 events (NEVER 18:53!)
            same_proc = mgr.get_run_state(rid)
            self.assertEqual(same_proc["meta"]["sim_time_display"], "2026-12-31 18:23:00")
            self.assertEqual(same_proc["meta"]["events_processed"], 61)
            self.assertEqual(same_proc["meta"]["state_digest"], st_1823["meta"]["state_digest"])
            self.assertEqual(same_proc["live_book"], st_1823["live_book"])
            self.assertEqual(same_proc["summary"]["result_digest"], st_1823["summary"]["result_digest"])
            listed = next(r for r in mgr.list_runs() if r["run_id"] == rid)
            self.assertEqual(listed["sim_time_display"], "2026-12-31 18:23:00")

            # 2) Fresh-process SimManager MUST ALSO read 18:23 / 61 events identically!
            fresh_mgr = SimManager(root / "runs", root / "bt")
            fresh_st = fresh_mgr.get_run_state(rid)
            self.assertEqual(fresh_st["meta"]["sim_time_display"], "2026-12-31 18:23:00")
            self.assertEqual(fresh_st["meta"]["events_processed"], 61)
            self.assertEqual(fresh_st["meta"]["state_digest"], st_1823["meta"]["state_digest"])
            self.assertEqual(fresh_st["live_book"], st_1823["live_book"])
            fresh_mgr.close_all()

            # 3) Retry the EXACT SAME +30m relative advance in original process -> MUST advance ONCE to 18:53 (NOT 19:23!)
            mgr.set_persist_hook(None)
            retried_1853 = mgr.advance_run(rid, delta_minutes=30, idempotency_key="adv-30-retry-key")
            self.assertEqual(retried_1853["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(retried_1853["meta"]["events_processed"], ref_1853["meta"]["events_processed"])
            self.assertEqual(retried_1853["meta"]["state_digest"], ref_1853["meta"]["state_digest"])
            self.assertEqual(retried_1853["summary"]["result_digest"], ref_1853["summary"]["result_digest"])
            self.assertEqual(retried_1853["live_book"], ref_1853["live_book"])
            self.assertEqual(mgr.get_run_events(rid, stream="events", limit=200)["items"], ref_events)
            self.assertEqual(mgr.get_run_events(rid, stream="decisions", limit=200)["items"], ref_decisions)

            # 4) Repeating the same committed idempotency_key is strictly idempotent (stays at 18:53!)
            idem_again = mgr.advance_run(rid, delta_minutes=30, idempotency_key="adv-30-retry-key")
            self.assertEqual(idem_again["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(idem_again["meta"]["state_digest"], ref_1853["meta"]["state_digest"])
            mgr.close_all()

    def test_post_commit_compat_copy_failure_does_not_fail_or_duplicate_committed_advance(self) -> None:
        """Failure while writing top-level compat copies AFTER current.json commit MUST NOT fail the call."""
        with tempfile.TemporaryDirectory(prefix="tx_v04_p1_post_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            cr = mgr.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
            rid = cr["meta"]["run_id"]
            mgr.advance_run(rid, delta_minutes=33)

            def fail_compat(stage: str, run_id: str, next_gen: int) -> None:
                if stage == "after_current_commit_compat":
                    raise OSError("Simulated compat-copy disk full AFTER commit")

            mgr.set_persist_hook(fail_compat)
            res = mgr.advance_run(rid, delta_minutes=30, idempotency_key="post-commit-key")
            self.assertEqual(res["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertIn("compat_copy_warning", res["meta"])

            # Fresh manager reads committed 18:53 generation cleanly from current.json!
            mgr2 = SimManager(root / "runs", root / "bt")
            st2 = mgr2.get_run_state(rid)
            self.assertEqual(st2["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(st2["meta"]["state_digest"], res["meta"]["state_digest"])
            mgr.close_all()
            mgr2.close_all()

    def test_strict_manifest_detects_missing_truncated_corrupt_and_mixed_generation_files(self) -> None:
        """Declared files missing, truncated, corrupted, or mixed-gen MUST raise ConflictError (NEVER silent empty/zero)."""
        with tempfile.TemporaryDirectory(prefix="tx_v04_p1_man_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            cr = mgr.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
            rid = cr["meta"]["run_id"]
            mgr.advance_run(rid, delta_minutes=33)
            run_dir = root / "runs" / rid
            ptr = json.loads((run_dir / "current.json").read_text(encoding="utf-8"))
            gen_dir = run_dir / ptr["dir"]
            mgr.close_all()

            # Check manifest declares all 7 core files with sha256 + record_count
            for fname in ("meta.json", "checkpoint.json", "summary.json", "sim_events.jsonl", "decisions.jsonl", "tasks.jsonl", "receipts.jsonl"):
                self.assertIn(fname, ptr["files"])
                self.assertTrue(ptr["files"][fname]["required"])
                self.assertTrue(ptr["files"][fname]["sha256"])

            # Helper to clone run_dir into isolated tamper copy and verify fresh SimManager raises ConflictError
            import shutil

            def assert_tamper_rejected(tag: str, mutator) -> None:
                case_root = root / f"case_{tag}"
                shutil.copytree(root / "runs", case_root / "runs")
                target_run = case_root / "runs" / rid
                target_gen = target_run / ptr["dir"]
                mutator(target_run, target_gen)
                tmgr = SimManager(case_root / "runs", case_root / "bt")
                try:
                    with self.assertRaises(ConflictError, msg=f"Tamper {tag} MUST raise ConflictError"):
                        tmgr.get_run_state(rid)
                finally:
                    tmgr.close_all()

            # 1) Missing declared summary.json (must NOT silently return summary=None!)
            assert_tamper_rejected("missing_summary", lambda r, g: (g / "summary.json").unlink())
            # 2) Missing declared sim_events.jsonl (must NOT silently return 0 events!)
            assert_tamper_rejected("missing_events", lambda r, g: (g / "sim_events.jsonl").unlink())
            # 3) Truncated decisions.jsonl (drops last line)
            def trunc_dec(r, g):
                lines = (g / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
                (g / "decisions.jsonl").write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            assert_tamper_rejected("truncated_decisions", trunc_dec)
            # 4) Corrupt JSONL line in tasks.jsonl
            assert_tamper_rejected("corrupt_tasks", lambda r, g: (g / "tasks.jsonl").write_text("{broken json\n", encoding="utf-8"))
            # 5) Mixed generation: copy g000001 meta.json over g000002 meta.json AND update ptr meta_sha256 only
            def mix_gen(r, g):
                old_meta = (r / "generations/g000001/meta.json").read_text(encoding="utf-8")
                (g / "meta.json").write_text(old_meta, encoding="utf-8")
                p = json.loads((r / "current.json").read_text(encoding="utf-8"))
                import hashlib
                h = hashlib.sha256(old_meta.encode("utf-8")).hexdigest()
                p["files"]["meta.json"]["sha256"] = h
                p["meta_sha256"] = h
                (r / "current.json").write_text(json.dumps(p), encoding="utf-8")
            assert_tamper_rejected("mixed_gen", mix_gen)

    def test_step_background_drain_concurrency_409_and_single_flight_cold_load(self) -> None:
        """Verify step idempotency, background pause/drain, concurrent write 409, and single-flight cold load."""
        with tempfile.TemporaryDirectory(prefix="tx_v04_p1_conc_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            cr = mgr.create_run(preset="demo", shock_name="BASE", master_seed=7, buyer_strategy="B2", seller_strategy="S2")
            rid = cr["meta"]["run_id"]

            # Step idempotency
            s1 = mgr.step_run(rid, steps=3, idempotency_key="step-k1")
            s1_dup = mgr.step_run(rid, steps=3, idempotency_key="step-k1")
            self.assertEqual(s1["meta"]["events_processed"], 3)
            self.assertEqual(s1_dup["meta"]["events_processed"], 3)

            # Background run with barrier to assert 409 on concurrent write + guaranteed stopped on pause
            reached = threading.Event()
            release = threading.Event()

            def hook(r_id: str, ev_cnt: int) -> None:
                if r_id == rid and ev_cnt >= 8:
                    reached.set()
                    release.wait(timeout=5.0)

            mgr.set_step_hook(hook)
            mgr.start_run_background(rid)
            self.assertTrue(reached.wait(timeout=5.0))

            with self.assertRaises(ConflictError):
                mgr.advance_run(rid, delta_minutes=10)
            with self.assertRaises(ConflictError):
                mgr.step_run(rid, steps=1)

            # Pause waits until worker truly stops at event boundary
            mgr.set_step_hook(None)
            release.set()
            paused = mgr.pause_run(rid)
            self.assertIn(paused["status"], ("PAUSED", "COMPLETED"))

            # Finish to terminal drain via background run
            mgr.start_run_background(rid)
            for _ in range(200):
                st = mgr.get_run_state(rid)
                if st["status"] == "COMPLETED":
                    break
                import time
                time.sleep(0.05)
            final_st = mgr.get_run_state(rid)
            self.assertEqual(final_st["status"], "COMPLETED")
            self.assertTrue(final_st["meta"]["finished"])
            self.assertEqual(final_st["summary"]["terminal_drain"]["total_frozen_fen_end"], 0)
            mgr.close_all()

            # Single-flight cold load from fresh manager under thread barrier
            mgr2 = SimManager(root / "runs", root / "bt")
            bar = threading.Barrier(4)
            loaded_ids: list[int] = []
            lock_ids: list[int] = []
            mu = threading.Lock()

            def loader() -> None:
                bar.wait()
                m = mgr2._get_or_load_run(rid)
                with mu:
                    loaded_ids.append(id(m))
                    lock_ids.append(id(m.write_lock))

            ts = [threading.Thread(target=loader) for _ in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(len(set(loaded_ids)), 1)
            self.assertEqual(len(set(lock_ids)), 1)
            mgr2.close_all()


if __name__ == "__main__":
    unittest.main()
