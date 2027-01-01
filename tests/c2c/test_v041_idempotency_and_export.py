"""Section 1.2 deterministic tests: commit-bound idempotency, barrier concurrency, and atomic non-tearing export."""

from __future__ import annotations

import threading
import tempfile
import unittest
from pathlib import Path

from tokenx.c2c.errors import ConflictError
from tokenx.c2c.sim.web_api import CHECKPOINT_VERSION, SimManager


class TestV041IdempotencyAndExport(unittest.TestCase):
    def _create_1823(self, mgr: SimManager) -> tuple[str, dict]:
        cr = mgr.create_run(
            preset="demo",
            shock_name="BASE",
            master_seed=7,
            buyer_strategy="B2",
            seller_strategy="S2",
        )
        rid = cr["meta"]["run_id"]
        st23 = mgr.advance_run(rid, delta_minutes=33)
        self.assertEqual(st23["meta"]["sim_time_display"], "2026-12-31 18:23:00")
        self.assertEqual(st23["meta"]["events_processed"], 61)
        return rid, st23

    def test_1_pre_commit_post_commit_lost_response_and_old_key_replay_after_subsequent_op(self) -> None:
        """Exact Section 1.2 sequence: demo/seed=7 18:23(61) -> pre-commit fail -> post-commit fail -> lost response -> +15m -> replay old key."""
        with tempfile.TemporaryDirectory(prefix="tx_v041_idem_") as td:
            root = Path(td)
            # Clean reference to 18:53 and 19:08
            ref_mgr = SimManager(root / "ref_runs", root / "ref_bt")
            ref_rid, _ = self._create_1823(ref_mgr)
            ref_53 = ref_mgr.advance_run(ref_rid, delta_minutes=30)
            ref_08 = ref_mgr.advance_run(ref_rid, delta_minutes=15)
            ref_mgr.close_all()
            self.assertEqual(ref_53["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(ref_08["meta"]["sim_time_display"], "2026-12-31 19:08:00")

            # Live manager
            mgr = SimManager(root / "runs", root / "bt")
            rid, st23 = self._create_1823(mgr)

            # (a) Fail BEFORE current.json commit -> stays at 18:23 in-process AND after restart
            mgr.set_persist_hook(lambda stg, r, g: (_ for _ in ()).throw(OSError("pre-commit disk full")) if stg == "before_current_commit" else None)
            with self.assertRaises(OSError):
                mgr.advance_run(rid, delta_minutes=30, idempotency_key="adv-30-key")
            self.assertEqual(mgr.get_run_state(rid)["meta"]["sim_time_display"], "2026-12-31 18:23:00")
            self.assertEqual(mgr.get_run_state(rid)["meta"]["state_digest"], st23["meta"]["state_digest"])

            mgr_r1 = SimManager(root / "runs", root / "bt")
            self.assertEqual(mgr_r1.get_run_state(rid)["meta"]["sim_time_display"], "2026-12-31 18:23:00")
            mgr_r1.close_all()

            # (b) Retry same key with post-commit _save_idem AND compat-copy OSError -> commits 18:53 cleanly!
            mgr.set_persist_hook(lambda stg, r, g: (_ for _ in ()).throw(OSError("compat disk full")) if stg == "after_current_commit_compat" else None)
            mgr.set_idem_hook(lambda stg, r: (_ for _ in ()).throw(OSError("idem cache disk full")) if stg == "after_commit_save_idem" else None)
            res_53 = mgr.advance_run(rid, delta_minutes=30, idempotency_key="adv-30-key")
            self.assertEqual(res_53["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(res_53["meta"]["state_digest"], ref_53["meta"]["state_digest"])
            self.assertIn("compat_copy_warning", res_53["meta"])

            # Verify current.json carries v0.4.1-ckpt-1 + idempotency_receipts.json
            import json
            ptr = json.loads((root / "runs" / rid / "current.json").read_text(encoding="utf-8"))
            self.assertEqual(ptr["checkpoint_version"], CHECKPOINT_VERSION)
            self.assertIn("idempotency_receipts.json", ptr["files"])

            # (c) Simulated lost response + DELETE standalone _idempotency.json + cold restart -> same key MUST stay 18:53!
            idem_cache_f = root / "runs" / "_idempotency.json"
            if idem_cache_f.exists():
                idem_cache_f.unlink()
            mgr.close_all()

            mgr2 = SimManager(root / "runs", root / "bt")
            replay_53 = mgr2.advance_run(rid, delta_minutes=30, idempotency_key="adv-30-key")
            self.assertEqual(replay_53["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(replay_53["meta"]["state_digest"], ref_53["meta"]["state_digest"])
            self.assertEqual(mgr2.get_run_state(rid)["meta"]["sim_time_display"], "2026-12-31 18:53:00")

            # (d) Same key with DIFFERENT payload -> 409 ConflictError!
            with self.assertRaises(ConflictError):
                mgr2.advance_run(rid, delta_minutes=45, idempotency_key="adv-30-key")

            # (e) Execute another distinct operation (+15m -> 19:08), then replay OLD key 'adv-30-key'
            res_08 = mgr2.advance_run(rid, delta_minutes=15, idempotency_key="adv-15-key")
            self.assertEqual(res_08["meta"]["sim_time_display"], "2026-12-31 19:08:00")
            self.assertEqual(res_08["meta"]["state_digest"], ref_08["meta"]["state_digest"])

            # Restart and replay old key -> returns old 18:53 response WITHOUT rolling back or advancing 19:08!
            mgr2.close_all()
            mgr3 = SimManager(root / "runs", root / "bt")
            old_replay = mgr3.advance_run(rid, delta_minutes=30, idempotency_key="adv-30-key")
            self.assertEqual(old_replay["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(old_replay["meta"]["state_digest"], ref_53["meta"]["state_digest"])
            cur_after = mgr3.get_run_state(rid)
            self.assertEqual(cur_after["meta"]["sim_time_display"], "2026-12-31 19:08:00")
            self.assertEqual(cur_after["meta"]["state_digest"], ref_08["meta"]["state_digest"])
            mgr3.close_all()

    def test_2_barrier_concurrent_same_key_interleaving_commits_strictly_once(self) -> None:
        """Two threads interleaving identical advance_run(idempotency_key) with a deterministic barrier commit ONCE."""
        with tempfile.TemporaryDirectory(prefix="tx_v041_conc_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            rid, _ = self._create_1823(mgr)

            # Force thread 1 to pause RIGHT AFTER current.json commit (before releasing write_lock/slot) while thread 2 arrives
            entered_post_commit = threading.Event()
            allow_finish = threading.Event()

            def _hook(stage: str, r: str, g: int) -> None:
                if stage == "after_idem_commit":
                    entered_post_commit.set()
                    allow_finish.wait(timeout=5.0)

            mgr.set_persist_hook(_hook)

            results: list[dict] = []
            errors: list[BaseException] = []

            def _t1() -> None:
                try:
                    results.append(mgr.advance_run(rid, delta_minutes=30, idempotency_key="shared-conc-key"))
                except BaseException as exc:
                    errors.append(exc)

            def _t2() -> None:
                try:
                    entered_post_commit.wait(timeout=5.0)
                    # Release thread 1 shortly after thread 2 enters _acquire_idem_slot
                    timer = threading.Timer(0.05, allow_finish.set)
                    timer.start()
                    results.append(mgr.advance_run(rid, delta_minutes=30, idempotency_key="shared-conc-key"))
                except BaseException as exc:
                    errors.append(exc)

            th1 = threading.Thread(target=_t1)
            th2 = threading.Thread(target=_t2)
            th1.start()
            th2.start()
            th1.join(timeout=10.0)
            th2.join(timeout=10.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0]["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(results[1]["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertEqual(results[0]["meta"]["state_digest"], results[1]["meta"]["state_digest"])
            self.assertEqual(mgr.get_run_state(rid)["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            mgr.close_all()

    def test_3_create_run_and_create_experiment_same_key_dedup(self) -> None:
        """create_run and start_experiment_background deduplicate identical idempotency keys across concurrent & restart calls."""
        with tempfile.TemporaryDirectory(prefix="tx_v041_dedup_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")

            barrier = threading.Barrier(2)
            out_runs: list[dict] = []

            def _worker() -> None:
                barrier.wait()
                out_runs.append(
                    mgr.create_run(
                        preset="demo",
                        shock_name="BASE",
                        master_seed=7,
                        buyer_strategy="B2",
                        seller_strategy="S2",
                        idempotency_key="create-run-k1",
                    )
                )

            t1, t2 = threading.Thread(target=_worker), threading.Thread(target=_worker)
            t1.start()
            t2.start()
            t1.join(timeout=10.0)
            t2.join(timeout=10.0)

            self.assertEqual(len(out_runs), 2)
            self.assertEqual(out_runs[0]["meta"]["run_id"], out_runs[1]["meta"]["run_id"])
            self.assertEqual(len(mgr.list_runs()), 1)

            # Different payload on same key -> 409
            with self.assertRaises(ConflictError):
                mgr.create_run(preset="demo", shock_name="BASE", master_seed=11, idempotency_key="create-run-k1")

            # Restart & replay create_run key -> returns same run_id, zero duplicate created!
            mgr.close_all()
            mgr2 = SimManager(root / "runs", root / "bt")
            r3 = mgr2.create_run(
                preset="demo",
                shock_name="BASE",
                master_seed=7,
                buyer_strategy="B2",
                seller_strategy="S2",
                idempotency_key="create-run-k1",
            )
            self.assertEqual(r3["meta"]["run_id"], out_runs[0]["meta"]["run_id"])
            self.assertEqual(len(mgr2.list_runs()), 1)

            # Experiment deduplication
            e1 = mgr2.start_experiment_background(
                mode="primary",
                preset="demo",
                shocks=["BASE"],
                seeds=[7],
                experiments=["primary"],
                idempotency_key="create-exp-k1",
            )
            e2 = mgr2.start_experiment_background(
                mode="primary",
                preset="demo",
                shocks=["BASE"],
                seeds=[7],
                experiments=["primary"],
                idempotency_key="create-exp-k1",
            )
            self.assertEqual(e1["batch_id"], e2["batch_id"])
            with self.assertRaises(ConflictError):
                mgr2.start_experiment_background(
                    mode="primary",
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[11],
                    experiments=["primary"],
                    idempotency_key="create-exp-k1",
                )
            # Wait for background experiment to finish cleanly before temp dir cleanup
            import time
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                cur = mgr2.get_experiment(e1["batch_id"])
                if cur["status"] != "RUNNING":
                    break
                time.sleep(0.1)
            mgr2.close_all()

    def test_4_export_run_bundle_atomic_single_generation_under_interleaved_advance(self) -> None:
        """Interleaving +30m advance during export_run_bundle MUST produce a 100% consistent single-generation bundle item-by-item."""
        with tempfile.TemporaryDirectory(prefix="tx_v041_exp_") as td:
            root = Path(td)
            mgr = SimManager(root / "runs", root / "bt")
            rid, _ = self._create_1823(mgr)
            bundle_gen2 = mgr.export_run_bundle(rid)

            # Interleave an advance_run(+30m) right when export_run_bundle finishes atomic snapshot capture!
            adv_done = threading.Event()

            def _export_hook(r: str, gen: int) -> None:
                th = threading.Thread(
                    target=lambda: (
                        mgr.advance_run(r, delta_minutes=30, idempotency_key="interleaved-adv"),
                        adv_done.set(),
                    )
                )
                th.start()
                adv_done.wait(timeout=10.0)

            mgr.set_export_hook(_export_hook)
            bundle_during = mgr.export_run_bundle(rid)
            mgr.set_export_hook(None)
            bundle_gen3 = mgr.export_run_bundle(rid)

            # Verify gen2 and gen3 differ meaningfully (gen2=18:23, gen3=18:53 with 66 decisions & 17 tasks!)
            self.assertEqual(bundle_gen2["meta"]["sim_time_display"], "2026-12-31 18:23:00")
            self.assertEqual(bundle_gen3["meta"]["sim_time_display"], "2026-12-31 18:53:00")
            self.assertNotEqual(bundle_gen2["snapshot_generation"], bundle_gen3["snapshot_generation"])
            self.assertEqual(len(bundle_gen3["decisions_preview"]), 66)
            self.assertEqual(len(bundle_gen3["tasks_preview"]), 17)

            # The interleaved export MUST match EITHER gen2 OR gen3 item-by-item (NEVER torn!)
            self.assertIn(bundle_during["snapshot_generation"], (bundle_gen2["snapshot_generation"], bundle_gen3["snapshot_generation"]))
            target = bundle_gen2 if bundle_during["snapshot_generation"] == bundle_gen2["snapshot_generation"] else bundle_gen3
            for k in (
                "snapshot_generation",
                "snapshot_is_live_interim",
                "persisted_state_confirmed",
                "preview_truncation",
                "meta",
                "live_book",
                "summary",
                "decisions_preview",
                "tasks_preview",
                "events_preview",
                "receipts_preview",
            ):
                self.assertEqual(bundle_during[k], target[k], f"Torn export detected on field {k!r}!")
            mgr.close_all()


if __name__ == "__main__":
    unittest.main()
