"""Sections 1.1 & 1.3 regression tests: world cache key safety, dynamic checkpoint integrity, read-only resume guard, and invariances."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tokenx.c2c.sim.experiment import _WORLD_CACHE, _get_cached_world, run_backtest_batch
from tokenx.c2c.sim.scenario import load_scenarios_config
from tokenx.c2c.sim.workload import generate_world_blueprint

REPO_ROOT = Path(__file__).resolve().parents[2]


def _dir_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode("utf-8"))
            h.update(b"\x00")
            h.update(p.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


def _mp_worker_task(args: tuple[dict, float]) -> tuple[int, int, str]:
    cfg, rate = args
    c = copy.deepcopy(cfg)
    c["roles"]["WEEKLY_REGULAR_BUYER"]["base_rate_per_hour"] = rate
    bp = _get_cached_world(preset="standard", shock_name="BASE", master_seed=3001, scenarios_cfg=c, market_mode="DYNAMIC")
    return len(bp.tasks), sum(1 for t in bp.tasks if t.agent_id == "wb_01"), bp.input_digest


class TestV041WorldCacheAndResume(unittest.TestCase):
    def test_1_world_cache_repro_a_b_a_json_key_order_mutation_isolation_and_multiprocess(self) -> None:
        """Exact Section 1.3 regression: DYNAMIC standard BASE seed=3001 base_rate 3.5->1.0 yields 783/48 vs 625/19."""
        _WORLD_CACHE.clear()
        cfg_a = load_scenarios_config("DYNAMIC")
        cfg_b = copy.deepcopy(cfg_a)
        cfg_b["roles"]["WEEKLY_REGULAR_BUYER"]["base_rate_per_hour"] = 1.0
        # Semantically identical JSON with reversed key ordering
        cfg_a_reordered = json.loads(json.dumps(cfg_a))
        cfg_a_reordered = {k: cfg_a_reordered[k] for k in reversed(list(cfg_a_reordered.keys()))}
        cfg_a_reordered["roles"] = {k: cfg_a_reordered["roles"][k] for k in reversed(list(cfg_a_reordered["roles"].keys()))}

        # Direct bypass-cache ground truth
        raw_a = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=3001, config=cfg_a, market_mode="DYNAMIC")
        raw_b = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=3001, config=cfg_b, market_mode="DYNAMIC")
        self.assertEqual(len(raw_a.tasks), 783)
        self.assertEqual(sum(1 for t in raw_a.tasks if t.agent_id == "wb_01"), 48)
        self.assertEqual(len(raw_b.tasks), 625)
        self.assertEqual(sum(1 for t in raw_b.tasks if t.agent_id == "wb_01"), 19)

        # A -> B -> A via _get_cached_world
        bp_a1 = _get_cached_world(preset="standard", shock_name="BASE", master_seed=3001, scenarios_cfg=cfg_a, market_mode="DYNAMIC")
        bp_b = _get_cached_world(preset="standard", shock_name="BASE", master_seed=3001, scenarios_cfg=cfg_b, market_mode="DYNAMIC")
        bp_a2 = _get_cached_world(preset="standard", shock_name="BASE", master_seed=3001, scenarios_cfg=cfg_a, market_mode="DYNAMIC")
        bp_a_reord = _get_cached_world(preset="standard", shock_name="BASE", master_seed=3001, scenarios_cfg=cfg_a_reordered, market_mode="DYNAMIC")

        self.assertEqual(bp_a1.input_digest, raw_a.input_digest)
        self.assertEqual(len(bp_a1.tasks), 783)
        self.assertEqual(bp_b.input_digest, raw_b.input_digest)
        self.assertEqual(len(bp_b.tasks), 625)
        self.assertEqual(sum(1 for t in bp_b.tasks if t.agent_id == "wb_01"), 19)
        self.assertEqual(bp_a2.input_digest, raw_a.input_digest)
        self.assertEqual(bp_a_reord.input_digest, raw_a.input_digest)

        # Mutating returned blueprint metadata/delivery_config MUST NOT pollute cache
        bp_a1.metadata["poisoned"] = True
        bp_a1.delivery_config["shortage_prob"] = 0.99
        bp_a3 = _get_cached_world(preset="standard", shock_name="BASE", master_seed=3001, scenarios_cfg=cfg_a, market_mode="DYNAMIC")
        self.assertNotIn("poisoned", bp_a3.metadata)
        self.assertNotEqual(bp_a3.delivery_config["shortage_prob"], 0.99)

        # Multiprocess verification
        with ProcessPoolExecutor(max_workers=2) as ex:
            mp_res = list(ex.map(_mp_worker_task, [(cfg_a, 3.5), (cfg_a, 1.0), (cfg_a, 3.5), (cfg_a, 1.0)]))
        self.assertEqual(mp_res[0], (783, 48, raw_a.input_digest))
        self.assertEqual(mp_res[1], (625, 19, raw_b.input_digest))
        self.assertEqual(mp_res[2], (783, 48, raw_a.input_digest))
        self.assertEqual(mp_res[3], (625, 19, raw_b.input_digest))

    def test_2_dynamic_resume_rejects_bin0_locks_999_legacy_ckpt_nonfinite_bool_and_preserves_dir_readonly(self) -> None:
        """Exact Section 1.1 reproducer: bin 0 locks=999 in progress.json MUST reject --resume BEFORE writing disk."""
        with tempfile.TemporaryDirectory(prefix="tx_v041_res_") as td:
            root = Path(td)
            base_dir = root / "dyn_base"
            run_backtest_batch(
                batch_id="dyn_base",
                mode="dynamic_quick",
                market_mode="DYNAMIC",
                out_dir=base_dir,
                preset="demo",
                shocks=["BASE"],
                seeds=[7],
                experiments=["dynamic_17"],
                include_ablations=True,
                max_workers=1,
                bootstrap_resamples=200,
            )

            def _try_tampered_resume(tag: str, mutator, expected_substrs: tuple[str, ...]) -> None:
                d = root / f"bad_{tag}"
                shutil.copytree(base_dir, d)
                mutator(d / "progress.json")
                dig_before = _dir_digest(d)
                with self.assertRaises(ValueError) as ctx:
                    run_backtest_batch(
                        batch_id="dyn_base",
                        mode="dynamic_quick",
                        market_mode="DYNAMIC",
                        out_dir=d,
                        preset="demo",
                        shocks=["BASE"],
                        seeds=[7],
                        experiments=["dynamic_17"],
                        include_ablations=True,
                        max_workers=1,
                        resume=True,
                        bootstrap_resamples=200,
                    )
                err_msg = str(ctx.exception)
                for sub in expected_substrs:
                    self.assertIn(sub, err_msg, f"[{tag}] Missing {sub!r} in error: {err_msg}")
                # Strict read-only guard: ZERO bytes written or modified!
                self.assertEqual(_dir_digest(d), dig_before, f"[{tag}] --resume modified directory despite rejection!")

            # (a) Exact Section 1.1 table case: bin 0 locks -> 999
            def m_bin0_locks(pf: Path) -> None:
                p = json.loads(pf.read_text(encoding="utf-8"))
                p["completed_runs"]["BASE__s7__REF_B2_S2"]["intraday_15m_bins"][0]["locks"] = 999
                pf.write_text(json.dumps(p), encoding="utf-8")

            # (b) Simultaneous bin 0 locks=999 AND fake record_integrity_digest -> STILL caught semantically!
            def m_bin0_locks_plus_digest(pf: Path) -> None:
                from tokenx.c2c.sim.experiment import _compute_record_integrity_digest
                p = json.loads(pf.read_text(encoding="utf-8"))
                rec = p["completed_runs"]["BASE__s7__REF_B2_S2"]
                rec["intraday_15m_bins"][0]["locks"] = 999
                rec["record_integrity_digest"] = _compute_record_integrity_digest(rec)
                pf.write_text(json.dumps(p), encoding="utf-8")

            # (c) Legacy v0.4.0 progress.json lacking progress_schema_version
            def m_legacy_schema(pf: Path) -> None:
                p = json.loads(pf.read_text(encoding="utf-8"))
                p.pop("progress_schema_version", None)
                pf.write_text(json.dumps(p), encoding="utf-8")

            # (d) completed_count conflicts with len(completed_runs)
            def m_completed_cnt_conflict(pf: Path) -> None:
                p = json.loads(pf.read_text(encoding="utf-8"))
                p["completed_count"] = int(p["completed_count"]) - 1
                pf.write_text(json.dumps(p), encoding="utf-8")

            # (e) Bool masquerading as int in locks
            def m_bool_as_int(pf: Path) -> None:
                p = json.loads(pf.read_text(encoding="utf-8"))
                p["completed_runs"]["BASE__s7__REF_B2_S2"]["intraday_15m_bins"][0]["locks"] = True
                pf.write_text(json.dumps(p), encoding="utf-8")

            # (f) Non-finite float (NaN)
            def m_nonfinite(pf: Path) -> None:
                txt = pf.read_text(encoding="utf-8").replace('"elapsed_s":', '"nan_probe": NaN, "elapsed_s":', 1)
                pf.write_text(txt, encoding="utf-8")

            _try_tampered_resume("bin0_999", m_bin0_locks, ("BASE__s7__REF_B2_S2", "locks", "999"))
            _try_tampered_resume("bin0_999_redig", m_bin0_locks_plus_digest, ("BASE__s7__REF_B2_S2", "locks", "999"))
            _try_tampered_resume("legacy_schema", m_legacy_schema, ("progress_schema_version",))
            _try_tampered_resume("comp_cnt", m_completed_cnt_conflict, ("completed_count",))
            _try_tampered_resume("bool_int", m_bool_as_int, ("BASE__s7__REF_B2_S2", "int"))
            _try_tampered_resume("nan", m_nonfinite, ("非有限",))

            # (g) Missing progress.json MUST reject without creating files
            empty_d = root / "no_prog"
            empty_d.mkdir()
            with self.assertRaises(ValueError):
                run_backtest_batch(
                    batch_id="no_prog",
                    mode="dynamic_quick",
                    market_mode="DYNAMIC",
                    out_dir=empty_d,
                    preset="demo",
                    shocks=["BASE"],
                    seeds=[7],
                    experiments=["dynamic_17"],
                    include_ablations=True,
                    max_workers=1,
                    resume=True,
                    bootstrap_resamples=200,
                )
            self.assertEqual(list(empty_d.iterdir()), [])

            # (h) Legitimate interrupt & resume reproduces from-scratch identically!
            res_d = root / "legit_resume"
            shutil.copytree(base_dir, res_d)
            prog = json.loads((res_d / "progress.json").read_text(encoding="utf-8"))
            prog["completed_runs"].pop("BASE__s7__SB_B4")
            prog["completed_count"] = len(prog["completed_runs"])
            (res_d / "progress.json").write_text(json.dumps(prog), encoding="utf-8")
            s_res = run_backtest_batch(
                batch_id="dyn_base",
                mode="dynamic_quick",
                market_mode="DYNAMIC",
                out_dir=res_d,
                preset="demo",
                shocks=["BASE"],
                seeds=[7],
                experiments=["dynamic_17"],
                include_ablations=True,
                max_workers=2,
                resume=True,
                bootstrap_resamples=200,
            )
            self.assertTrue(s_res["validation_ok"])
            self.assertEqual((res_d / "intraday_15m.csv").read_text(encoding="utf-8"), (base_dir / "intraday_15m.csv").read_text(encoding="utf-8"))
            self.assertEqual((res_d / "shock_windows.csv").read_text(encoding="utf-8"), (base_dir / "shock_windows.csv").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
