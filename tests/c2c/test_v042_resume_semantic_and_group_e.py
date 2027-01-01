"""v0.4.2 Sections 1.3 & 2.1 tests:
- Semantic resume verification defeating recomputed record_integrity_digest (eligible_buyers_in_bin 3->999 & 3->2, locks 2->999)
  strictly read-only (recursive directory tree SHA-256 unchanged after rejection!).
- B4_1H exact equivalence to deep-copied DYNAMIC params dropping leading 1800s on BOTH WEEKLY & FIXED contracts.
- Group E 9x64 exact key set, zero D/E overlap, zero config/cache pollution (G1 vs M vs G2 order invariance),
  serial vs parallel vs mid-run resume, and D3_ULTRASHORT exact 130 (1h) + 129 (1.5h) lot counts across 5001..5064.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from tokenx.c2c.sim.engine import SimulationEngine
from tokenx.c2c.sim.experiment import (
    _compute_record_integrity_digest,
    build_experiment_jobs,
    run_backtest_batch,
)
from tokenx.c2c.sim.scenario import load_scenarios_config, load_strategy_params
from tokenx.c2c.sim.strategies import build_strategy
from tokenx.c2c.sim.workload import apply_world_intervention, generate_world_blueprint


def _tree_sha256_and_mtime(root: Path) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root).as_posix())] = (hashlib.sha256(p.read_bytes()).hexdigest(), int(st.st_mtime_ns))
    return out


class TestV042ResumeSemanticAndGroupE(unittest.TestCase):
    def test_1_forged_digest_eligible_buyers_999_and_2_rejected_readonly_preserving_tree(self) -> None:
        """Section 1.3: tampering eligible_buyers_in_bin (3->999 AND 3->2) or locks (2->999) WITH recomputed record_integrity_digest MUST fail BEFORE any write."""
        with tempfile.TemporaryDirectory(prefix="tx_v042_13_") as td:
            root = Path(td)
            clean_dir = root / "dyn_clean"
            run_backtest_batch(
                batch_id="v042-13-clean",
                mode="dynamic_quick",
                market_mode="DYNAMIC",
                out_dir=clean_dir,
                preset="demo",
                shocks=["BASE"],
                seeds=[7],
                experiments=["dynamic_17"],
                max_workers=2,
                resume=False,
                bootstrap_resamples=200,
            )

            prog_base = json.loads((clean_dir / "progress.json").read_text(encoding="utf-8"))
            rk = "BASE__s7__REF_B2_S2"
            orig_eb = int(prog_base["completed_runs"][rk]["intraday_15m_bins"][0]["eligible_buyers_in_bin"])
            self.assertGreaterEqual(orig_eb, 1)
            alt_valid_eb = orig_eb - 1 if orig_eb > 1 else orig_eb + 1

            for tag, mutate_fn, expected_field in (
                ("eb_999", lambda r: r["intraday_15m_bins"][0].__setitem__("eligible_buyers_in_bin", 999), "eligible_buyers_in_bin"),
                ("eb_range_valid_wrong", lambda r: r["intraday_15m_bins"][0].__setitem__("eligible_buyers_in_bin", alt_valid_eb), "eligible_buyers_in_bin"),
                ("locks_999", lambda r: r["intraday_15m_bins"][0].__setitem__("locks", 999), "locks"),
            ):
                t_dir = root / f"tamper_{tag}"
                shutil.copytree(clean_dir, t_dir)
                prog = json.loads((t_dir / "progress.json").read_text(encoding="utf-8"))
                rec = prog["completed_runs"][rk]
                mutate_fn(rec)
                # Attacker synchronizes record_integrity_digest!
                rec["record_integrity_digest"] = _compute_record_integrity_digest(rec)
                (t_dir / "progress.json").write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")

                tree_before = _tree_sha256_and_mtime(t_dir)
                with self.assertRaises(ValueError) as cm:
                    run_backtest_batch(
                        batch_id="v042-13-clean",
                        mode="dynamic_quick",
                        market_mode="DYNAMIC",
                        out_dir=t_dir,
                        preset="demo",
                        shocks=["BASE"],
                        seeds=[7],
                        experiments=["dynamic_17"],
                        max_workers=1,
                        resume=True,
                        bootstrap_resamples=200,
                    )
                err_txt = str(cm.exception)
                self.assertIn(rk, err_txt)
                self.assertIn(expected_field, err_txt)
                self.assertEqual(_tree_sha256_and_mtime(t_dir), tree_before, f"Directory mutated after rejected resume ({tag})!")

    def test_2_b4_1h_exact_equivalence_to_deepcopy_dynamic_params_both_contracts(self) -> None:
        """Section 2.1: B4_1H MUST produce bit-for-bit identical results to deep-copying DYNAMIC params and dropping leading 1800s on BOTH WEEKLY & FIXED."""
        cfg = load_scenarios_config("DYNAMIC")
        base_params = load_strategy_params("DYNAMIC")
        ref_params = copy.deepcopy(base_params)
        for k in ("weekly_short_grid_seconds", "fixed_short_grid_seconds"):
            self.assertEqual(ref_params[k][0], 1800)
            ref_params[k] = ref_params[k][1:]
        self.assertEqual(ref_params["weekly_short_grid_seconds"], [3600, 7200, 14400, 28800])
        self.assertEqual(ref_params["fixed_short_grid_seconds"], [3600, 7200, 14400, 21600])

        with tempfile.TemporaryDirectory(prefix="tx_v042_b41h_") as td:
            root = Path(td)
            for env_name in ("D0_BASE", "D3_ULTRASHORT"):
                for sd in (5001, 5007):
                    bp0 = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=sd, config=cfg, market_mode="DYNAMIC")
                    bp = bp0 if env_name == "D0_BASE" else apply_world_intervention(bp0, env_name=env_name)

                    # Run A: formal B4_1H + unmodified base_params
                    strats_a = {a.agent_id: build_strategy("B4_1H" if a.side == "BUYER" else "S4") for a in bp.agents}
                    eng_a = SimulationEngine(db_path=root / f"a_{env_name}_{sd}.db", blueprint=bp, strategies=strats_a, strategy_params=base_params)
                    try:
                        sum_a = eng_a.run_to_end()
                    finally:
                        eng_a.close()

                    # Run B: exact deep-copied params with [1:] + standard B4
                    strats_b = {a.agent_id: build_strategy("B4" if a.side == "BUYER" else "S4") for a in bp.agents}
                    eng_b = SimulationEngine(db_path=root / f"b_{env_name}_{sd}.db", blueprint=bp, strategies=strats_b, strategy_params=ref_params)
                    try:
                        sum_b = eng_b.run_to_end()
                    finally:
                        eng_b.close()

                    self.assertEqual(sum_a["welfare_fen"], sum_b["welfare_fen"])
                    self.assertEqual(sum_a["by_side"], sum_b["by_side"])
                    self.assertEqual(sum_a["by_contract"], sum_b["by_contract"])
                    self.assertEqual(sum_a["lots"], sum_b["lots"])
                    self.assertEqual(sum_a["trades"], sum_b["trades"])
                    # Ensure base_params was NOT mutated by B4_1H!
                    self.assertEqual(base_params["weekly_short_grid_seconds"][0], 1800)
                    self.assertEqual(base_params["fixed_short_grid_seconds"][0], 1800)
                    # Verify BOTH WEEKLY and FIXED contracts actively traded in this world!
                    self.assertGreater(sum_a["by_contract"]["WEEKLY"]["settled_count"], 0)
                    self.assertGreater(sum_a["by_contract"]["FIXED"]["settled_count"], 0)

    def test_3_group_e_exact_keys_no_overlap_order_invariance_resume_and_d3_130_129_lots(self) -> None:
        """Group E has exact 9x64=576 keys, zero overlap with Group D, zero cache pollution across G1/M/G2 order, and D3 has exact 130 1h + 129 1.5h lots."""
        cfg = load_scenarios_config("DYNAMIC")
        seeds_64 = list(range(5001, 5065))

        with tempfile.TemporaryDirectory(prefix="tx_v042_ge_") as td:
            root = Path(td)
            jobs_d, _ = build_experiment_jobs(
                mode="group_d_shift", preset="standard", shocks=["BASE", "SELLER_RETURN"],
                seeds=seeds_64, experiments=["group_d_36job"], include_ablations=False,
                out_dir=root / "d", scenarios_cfg=cfg, market_mode="DYNAMIC",
            )
            jobs_e, _ = build_experiment_jobs(
                mode="group_e_supplement", preset="standard", shocks=["BASE"],
                seeds=seeds_64, experiments=["group_e_9job"], include_ablations=False,
                out_dir=root / "e", scenarios_cfg=cfg, market_mode="DYNAMIC",
            )
            self.assertEqual(len(jobs_d), 2304)
            self.assertEqual(len(jobs_e), 576)
            keys_d = {j.run_key for j in jobs_d}
            keys_e = {j.run_key for j in jobs_e}
            self.assertEqual(len(keys_d & keys_e), 0, "Group D and Group E keys MUST NOT overlap!")

            # Exact 130 (1h) + 129 (1.5h) + 0 (3h) lots across all 64 D3_ULTRASHORT worlds!
            d3_counts: Counter[int] = Counter()
            d0_3h_count = 0
            for sd in seeds_64:
                bp0 = generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=sd, config=cfg, market_mode="DYNAMIC")
                bp3 = apply_world_intervention(bp0, env_name="D3_ULTRASHORT")
                for a in bp0.agents:
                    for lot in a.initial_lots:
                        avail = int(lot.available_at_s) if lot.available_at_s is not None else int(bp0.start_time_s)
                        if int(lot.quota_expires_at_s) - avail == 10800:
                            d0_3h_count += 1
                for a in bp3.agents:
                    for lot in a.initial_lots:
                        avail = int(lot.available_at_s) if lot.available_at_s is not None else int(bp3.start_time_s)
                        d3_counts[int(lot.quota_expires_at_s) - avail] += 1
            self.assertEqual(d0_3h_count, 259)
            self.assertEqual(d3_counts[3600], 130)
            self.assertEqual(d3_counts[5400], 129)
            self.assertEqual(d3_counts[10800], 0)

            # Same-process order invariance: G1 -> M -> G2 vs M -> G2 -> G1 (zero cache/param pollution!)
            params = load_strategy_params("DYNAMIC")
            bp_d3 = apply_world_intervention(
                generate_world_blueprint(preset="standard", shock_name="BASE", master_seed=5001, config=cfg, market_mode="DYNAMIC"),
                env_name="D3_ULTRASHORT",
            )

            def _run_code(bcode: str, tag: str) -> str:
                st = {a.agent_id: build_strategy(bcode if a.side == "BUYER" else "S4") for a in bp_d3.agents}
                eng = SimulationEngine(db_path=root / f"ord_{tag}.db", blueprint=bp_d3, strategies=st, strategy_params=params)
                try:
                    return eng.run_to_end()["result_digest"]
                finally:
                    eng.close()

            ord1 = {c: _run_code(c, f"1_{c}") for c in ("B4_1H", "B4", "B4_2H")}
            ord2 = {c: _run_code(c, f"2_{c}") for c in ("B4", "B4_2H", "B4_1H")}
            self.assertEqual(ord1, ord2)

            # Serial vs parallel vs mid-run resume on 2-seed group_e_supplement (18 jobs)
            s_ser = run_backtest_batch(
                batch_id="ge-ser", mode="group_e_supplement", market_mode="DYNAMIC",
                out_dir=root / "ge_ser", preset="standard", shocks=["BASE"], seeds=[5001, 5002],
                experiments=["group_e_9job"], max_workers=1, resume=False, bootstrap_resamples=200,
            )
            s_par = run_backtest_batch(
                batch_id="ge-par", mode="group_e_supplement", market_mode="DYNAMIC",
                out_dir=root / "ge_par", preset="standard", shocks=["BASE"], seeds=[5001, 5002],
                experiments=["group_e_9job"], max_workers=2, resume=False, bootstrap_resamples=200,
            )
            self.assertEqual(s_ser["group_e_summary"], s_par["group_e_summary"])

            # Mid-run resume equivalence
            shutil.copytree(root / "ge_ser", root / "ge_res")
            prog = json.loads((root / "ge_res" / "progress.json").read_text(encoding="utf-8"))
            keep9 = sorted(prog["completed_runs"].keys())[:9]
            prog["completed_runs"] = {k: prog["completed_runs"][k] for k in keep9}
            prog["completed_count"] = 9
            (root / "ge_res" / "progress.json").write_text(json.dumps(prog, ensure_ascii=False), encoding="utf-8")
            for fdel in ("manifest.json", "summary.json", "report.md"):
                (root / "ge_res" / fdel).unlink()
            s_res = run_backtest_batch(
                batch_id="ge-ser", mode="group_e_supplement", market_mode="DYNAMIC",
                out_dir=root / "ge_res", preset="standard", shocks=["BASE"], seeds=[5001, 5002],
                experiments=["group_e_9job"], max_workers=2, resume=True, bootstrap_resamples=200,
            )
            self.assertEqual(s_ser["group_e_summary"], s_res["group_e_summary"])


if __name__ == "__main__":
    unittest.main()
